import { json } from '../../_shared.js';
import { bad, cleanup, missing, one, readBody, statement, uuid, validText } from './_store.js';

// The parent may finish while the browser is uploading. Bind the intent to
// that chat and pause on a failed turn even if the stop beat the upload.
export function enqueue(db, job, thread, user, request, text, model, effort, rate, options) {
  return statement(db, `INSERT INTO workbench_followups
    (id,thread_id,user_id,request_id,content,created_ms,model,effort,point_rate,turn_options,position,selected_files,paused)
    VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,
      (SELECT coalesce(max(position),0)+1 FROM workbench_followups WHERE thread_id=?2),
      (SELECT json_group_array(file_id) FROM workbench_file_heads WHERE thread_id=?2),
      coalesce((SELECT paused FROM workbench_followups WHERE thread_id=?2 ORDER BY position LIMIT 1),
        (SELECT CASE WHEN status='failed' THEN '前一轮已停止或未完成' ELSE '' END
         FROM workbench_jobs WHERE thread_id=?2 ORDER BY seq DESC LIMIT 1)))`,
    job,thread,user,request,text,Date.now(),model,effort,rate,options || null);
}

// Only a fresh, explicitly submitted turn can enter the normal lease path.
// Recheck the head, revision, account and chat in the write to serialize
// competing workers, moves, edits, cancellation and an ordinary submission.
const ready = ` FROM workbench_followups q JOIN users u ON u.id=q.user_id
  WHERE q.paused='' AND u.enabled=1
    AND NOT EXISTS(SELECT 1 FROM workbench_followups p WHERE p.thread_id=q.thread_id AND p.position<q.position)
    AND NOT EXISTS(SELECT 1 FROM workbench_jobs j WHERE j.thread_id=q.thread_id AND j.status IN ('queued','running'))`;

export async function promote(db) {
  const head = await one(db, 'SELECT q.id,q.revision,q.thread_id' + ready + ' ORDER BY q.created_ms,q.rowid LIMIT 1');
  if (!head) return false;
  try {
    const result = await statement(db, `INSERT INTO workbench_jobs
      (id,user_id,thread_id,request_id,content,created_ms,updated_ms,status,model,effort,point_rate,turn_options,selected_files)
      SELECT q.id,q.user_id,q.thread_id,q.request_id,q.content,q.created_ms,?3,'queued',
        q.model,q.effort,q.point_rate,q.turn_options,q.selected_files` + ready + ' AND q.id=?1 AND q.revision=?2',
      head.id,head.revision,Date.now()).run();
    return result.meta.changes > 0;
  } catch (error) {
    const reason = /weekly quota exhausted/.test(error) ? '提交当周的额度不足'
      : /model unavailable/.test(error) ? '所选模型或推理强度暂不可用' : '';
    if (!reason) throw error;
    await statement(db, `UPDATE workbench_followups SET paused=?1,revision=revision+1 WHERE thread_id=?2
      AND EXISTS(SELECT 1 FROM workbench_followups WHERE id=?3 AND revision=?4)`,
      reason,head.thread_id,head.id,head.revision).run();
    return false;
  }
}

export async function followups(env, user, thread, request) {
  const db = env.DB;
  const current = await one(db, `SELECT request_id FROM workbench_jobs
    WHERE thread_id=?1 AND user_id=?2 ORDER BY seq DESC LIMIT 1`,thread,user);
  if (!current) return missing();
  const list = async () => {
    const {results} = await statement(db, `SELECT request_id,content,model,effort,paused,revision,
      (SELECT json_group_array(json_object('id',id,'name',name,'size',size,'mime',mime))
        FROM workbench_followup_files WHERE job_id=q.id) AS files
      FROM workbench_followups q WHERE thread_id=?1 AND user_id=?2 ORDER BY position`,thread,user).all();
    return json({ ...current, items:results.map(row => ({...row,files:JSON.parse(row.files)})) });
  };
  if (request.method === 'GET') return list();
  if (request.method !== 'PATCH') return missing();
  const {action,request_id,revision,content,active_id} = await readBody(request,false,128000);
  if (!uuid(request_id) || !Number.isSafeInteger(revision)) return bad('排队消息无效。');
  const key = [thread,user,request_id,revision];
  const match = 'thread_id=?1 AND user_id=?2 AND request_id=?3 AND revision=?4';
  const conflict = () => bad('队列已变化，请查看最新消息。',409);
  let result;
  if (action === 'delete') {
    result = await statement(db,'DELETE FROM workbench_followups WHERE '+match,...key).run();
    if (result.meta.changes) await cleanup(env).catch(()=>{});
  } else if (action === 'edit' && validText(content,20000)) {
    result = await statement(db,`UPDATE workbench_followups SET content=?5,revision=revision+1 WHERE `+match+
      ` AND (?6 OR EXISTS(SELECT 1 FROM workbench_followup_files WHERE job_id=workbench_followups.id))`,
      ...key,content,Number(!!content.trim())).run();
  } else if (action === 'resume') {
    result = await statement(db,`UPDATE workbench_followups SET paused='',revision=revision+1 WHERE thread_id=?1
      AND paused<>'' AND EXISTS(SELECT 1 FROM workbench_followups WHERE `+match+')',...key).run();
  } else if (action === 'up' || action === 'down') {
    const order = action === 'up' ? '< a.position ORDER BY b.position DESC' : '> a.position ORDER BY b.position';
    const pair = await one(db,`SELECT a.position AS src,b.position AS dst,b.id AS other,b.revision AS rev
      FROM (SELECT * FROM workbench_followups WHERE `+match+`) a JOIN workbench_followups b
      ON a.thread_id=b.thread_id WHERE b.position `+order+' LIMIT 1',...key);
    if (!pair) return conflict();
    result = await statement(db,`UPDATE workbench_followups
      SET position=CASE position WHEN ?5 THEN ?6 ELSE ?5 END, revision=revision+1
      WHERE thread_id=?1 AND position IN (?5,?6) AND
        (SELECT count(*) FROM workbench_followups WHERE (`+match+` AND position=?5)
          OR (id=?7 AND revision=?8 AND position=?6))=2`,...key,pair.src,pair.dst,pair.other,pair.rev).run();
  } else if (action === 'steer' && uuid(active_id)) {
    // Move plain text only. Never silently drop attachments on a live steer.
    const nonce = crypto.randomUUID();
    [result] = await db.batch([
      statement(db,`INSERT INTO workbench_signals(job_id,nonce,kind,message)
        SELECT j.id,?6,'steer',q.content FROM (SELECT * FROM workbench_followups WHERE `+match+`) q
        JOIN workbench_jobs j ON j.thread_id=q.thread_id AND j.user_id=q.user_id AND j.request_id=?5
        WHERE (j.status='queued' OR (j.status='running' AND j.lease_until>?7))
          AND NOT EXISTS(SELECT 1 FROM workbench_followup_files WHERE job_id=q.id)`,...key,active_id,nonce,Date.now()),
      statement(db,`DELETE FROM workbench_followups WHERE `+match+` AND EXISTS(
        SELECT 1 FROM workbench_signals s JOIN workbench_jobs j ON j.id=s.job_id
        WHERE j.user_id=?2 AND j.request_id=?5 AND s.nonce=?6)`,...key,active_id,nonce)
    ]);
  } else return bad('队列操作无效。');
  return result.meta.changes ? list() : conflict();
}
