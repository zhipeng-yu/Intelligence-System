import { json } from '../../_shared.js';
import { bad, missing, one, readBody, statement, uuid, validText } from './_store.js';

export async function steer(db, user, requestId, request) {
  const { nonce, kind, message = '' } = await readBody(request, false, 128000);
  if (!uuid(nonce) || !validText(message, 20000) ||
      !(kind === 'stop' ? message === '' : kind === 'steer' && message.trim())) return bad('操作内容无效。');
  const now = Date.now();
  const sql = `INSERT INTO workbench_signals(job_id,nonce,kind,message)
    SELECT id,?3,?4,?5 FROM workbench_jobs WHERE user_id=?1 AND request_id=?2 AND
    (status='queued' OR (status='running' AND lease_until>?6))
    ON CONFLICT(job_id,nonce) DO NOTHING`;
  const args = [user, requestId, nonce, kind, message, now];
  if (kind === 'stop') {
    // Claim and queued cancellation serialize on the same job.
    await db.batch([statement(db, sql, ...args), statement(db, `UPDATE workbench_signals SET outcome='accepted' WHERE nonce=?3 AND kind='stop'
      AND job_id=(SELECT id FROM workbench_jobs WHERE user_id=?1 AND request_id=?2 AND status='queued')`,
      user, requestId, nonce), statement(db, `UPDATE workbench_jobs SET status='failed',reply='已停止排队。',updated_ms=?3
      WHERE user_id=?1 AND request_id=?2 AND status='queued' AND EXISTS
      (SELECT 1 FROM workbench_signals WHERE job_id=workbench_jobs.id AND nonce=?4 AND kind='stop')`, user, requestId, now, nonce)]);
  } else {
    const inserted = await one(db, sql + ' RETURNING outcome', ...args);
    if (inserted) return json(inserted);
  }
  const result = await one(db, `SELECT s.outcome FROM workbench_jobs j JOIN workbench_signals s ON s.job_id=j.id
    WHERE j.user_id=?1 AND j.request_id=?2 AND s.nonce=?3 AND s.kind=?4 AND s.message=?5`,
    user, requestId, nonce, kind, message);
  return result ? json(result) : missing();
}

export function confirm(db, id, hash, now, current, ack) {
  if (!Array.isArray(ack) || !ack.every(a => uuid(a?.nonce) && ['accepted','missed'].includes(a.outcome) &&
    (a.sent_at === undefined || Number.isSafeInteger(a.sent_at) && a.sent_at > 0))) {
    throw bad('操作回执无效。');
  }
  const times = ack.some(a => a.sent_at !== undefined)
    ? ",sent_at=CASE WHEN kind='steer' AND json_extract(a.value,'$.outcome')='accepted' THEN json_extract(a.value,'$.sent_at') END" : '';
  return statement(db, `UPDATE workbench_signals SET outcome=json_extract(a.value,'$.outcome')${times}
    FROM json_each(?4) a WHERE job_id=?1 AND nonce=json_extract(a.value,'$.nonce') AND outcome='pending'
    AND EXISTS (SELECT 1 FROM workbench_jobs WHERE ${current})`, id, hash, now, JSON.stringify(ack));
}

export async function signals(db, [id, hash], current, ack) {
  const now = Date.now();
  if (ack?.length) await confirm(db, id, hash, now, current, ack).run();
  const row = await one(db, `SELECT (SELECT json_object('kind',kind,'nonce',nonce,'message',message)
    FROM workbench_signals WHERE job_id=?1 AND outcome='pending' ORDER BY kind='stop' DESC,rowid LIMIT 1) AS command
    FROM workbench_jobs WHERE ${current}`, id, hash, now);
  return row ? json({ ok: true, command: row.command && JSON.parse(row.command) }) : bad('任务已失效。',409);
}

export const recentSignals = `(SELECT json_group_array(json_object('kind',kind,'message',message,'outcome',outcome,'nonce',nonce))
  FROM (SELECT kind,message,outcome,nonce FROM workbench_signals WHERE job_id=workbench_jobs.id ORDER BY rowid DESC LIMIT 10))`;

const eventKinds = new Set(['commentary', 'answer', 'signal', 'commandExecution', 'imageView', 'imageGeneration',
  'fileChange', 'webSearch', 'contextCompaction', 'mcpToolCall', 'dynamicToolCall', 'collabAgentToolCall',
  'sleep', 'plan', 'delivery']);

function publicRow(row) {
  const { title, state, agent, kind } = row;
  const result = {title, state, agent};
  if (agent || !eventKinds.has(kind)) return result;
  result.kind = kind;
  if (Number.isSafeInteger(row.at) && row.at > 0) result.at = row.at;
  if (kind === 'commandExecution') {
    for (const field of ['command', 'output']) {
      if (validText(row[field], 48000)) result[field] = row[field];
    }
    for (const field of ['exitCode', 'durationMs']) {
      if (Number.isSafeInteger(row[field])) result[field] = row[field];
    }
  }
  if (kind === 'imageView' && uuid(row.fileId)) result.fileId = row.fileId;
  if (kind === 'signal' && uuid(row.nonce)) result.nonce = row.nonce;
  if (kind === 'answer' && validText(row.quote, 1000)) result.quote = row.quote;
  return result;
}

export function activity(raw) {
  if (!validText(raw, 48000)) throw bad('事件格式无效。');
  try {
    const view = JSON.parse(raw);
    if (['steps','plan','agents'].every(k => Array.isArray(view[k]) && view[k].every(row =>
      validText(row?.title, 48000) && validText(row.state, 24) && Number.isSafeInteger(row.agent) && row.agent >= 0))) {
      const simple = ({title,state,agent}) => ({title,state,agent});
      return JSON.stringify({ steps:view.steps.map(publicRow), plan:view.plan.map(simple),
        agents:view.agents.map(simple), ...(view.thinking === true && {thinking:true}) });
    }
  } catch {}
  throw bad('事件格式无效。');
}
