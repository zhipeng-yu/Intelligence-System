import { json } from '../../_shared.js';
import { EXTENSIONS } from './_files.js';
import {
  MAX_BYTES, MAX_FILES, active, attachments, bad, cleanup, download, expire, history,
  iso, missing, offline, one, readBody, service, statement, storeFiles, uuid, validText
} from './_store.js';

const lastTurn = `SELECT t.id,t.title,j.seq,j.request_id,j.updated_ms,j.status FROM workbench_threads t
  JOIN workbench_jobs j ON j.seq=(SELECT MAX(seq) FROM workbench_jobs WHERE thread_id=t.id)
  WHERE t.user_id=?1`;
const publicStatus = status => active(status) ? 'processing' : status;
const threadView = row => ({
  id: row.id, title: row.title, request_id: row.request_id, updated_at: iso(row.updated_ms), status: publicStatus(row.status)
});

function cursor(url) {
  const value = Number(url.searchParams.get('cursor') ?? Number.MAX_SAFE_INTEGER);
  if (!Number.isSafeInteger(value) || value <= 0) throw bad('分页位置无效。');
  return value;
}

async function list(db, userId, url) {
  const { results } = await statement(db, lastTurn + ' AND j.seq<?2 ORDER BY j.seq DESC LIMIT 31', userId, cursor(url)).all();
  return json({ threads: results.slice(0, 30).map(threadView), next_cursor: results.length > 30 ? String(results[29].seq) : null });
}

async function receipt(db, userId, requestId) {
  const row = await one(db, 'SELECT thread_id, request_id, status FROM workbench_jobs WHERE user_id=?1 AND request_id=?2',
    userId, requestId);
  if (row) return json({ ...row, status: publicStatus(row.status) });
  const deleted = await one(db, 'SELECT 1 FROM workbench_deleted_requests WHERE user_id=?1 AND request_id=?2', userId, requestId);
  return deleted ? bad('该请求已删除。', 410) : null;
}

async function accept({ request, env }, userId) {
  const db = env.DB;
  const form = await readBody(request, true);
  const requestId = form.get('request_id');
  const existing = form.get('thread_id') ?? '';
  const content = form.get('content') ?? '';
  if (!uuid(requestId) || (existing !== '' && !uuid(existing)) || !validText(content, 20000)) {
    return bad('请求编号或内容无效，文字最多 20000 字。');
  }
  const prior = await receipt(db, userId, requestId);
  if (prior) return prior;
  if (!(await service(env)).online) return offline();
  const threadId = existing || crypto.randomUUID();
  if (existing) {
    const thread = await one(db, lastTurn + ' AND t.id=?2', userId, threadId);
    if (!thread) return missing();
    if (active(thread.status)) return bad('本对话还有正在处理的请求。', 409);
  }
  const files = await attachments(form);
  const text = content.trim();
  if (!text && !files.length) return bad('请填写需求或添加附件。');
  const jobId = crypto.randomUUID();
  const title = Array.from(text.replace(/\s+/g, ' ')).slice(0, 36).join('') || '附件对话';
  try {
    await storeFiles(env, files, jobId, 'user', () => {
      const now = Date.now();
      const commands = [];
      if (!existing) commands.push(statement(db,
        'INSERT INTO workbench_threads(id,user_id,title) VALUES(?1,?2,?3)', threadId, userId, title));
      commands.push(statement(db, `INSERT INTO workbench_jobs(id,thread_id,user_id,request_id,content,created_ms,updated_ms,status)
        VALUES(?1,?2,?3,?4,?5,?6,?6,'queued')`, jobId, threadId, userId, requestId, text, now));
      return commands;
    });
  } catch {
    const saved = await receipt(db, userId, requestId);
    if (saved) return saved;
    if (!(await service(env)).online) return offline();
    if (existing) {
      const thread = await one(db, lastTurn + ' AND t.id=?2', userId, threadId);
      if (!thread) return missing();
      if (active(thread.status)) return bad('本对话还有正在处理的请求。', 409);
    }
    return bad('任务尚未保存，请重试。', 503);
  }
  return json({ thread_id: threadId, request_id: requestId, status: 'processing' }, 202);
}

async function remove(env, userId, type, id) {
  const db = env.DB;
  if (type === 'threads') {
    const result = await statement(db, 'DELETE FROM workbench_threads WHERE id=?1 AND user_id=?2', id, userId).run();
    if (!result.meta.changes) return missing();
  } else {
    // Revoke the active lease before removing any part of its context.
    const results = await db.batch([
      statement(db, `UPDATE workbench_jobs SET status='failed',reply='附件已删除，本次处理已停止。',updated_ms=?3,
        lease_hash=NULL,lease_until=NULL WHERE user_id=?2 AND status IN ('queued','running') AND thread_id=(
          SELECT j.thread_id FROM workbench_jobs j JOIN workbench_files f ON j.id=f.job_id WHERE f.id=?1 AND j.user_id=?2
        )`, id, userId, Date.now()),
      statement(db, `DELETE FROM workbench_files WHERE id=?1 AND job_id IN (
        SELECT id FROM workbench_jobs WHERE user_id=?2)`, id, userId)
    ]);
    if (!results[1].meta.changes) return missing();
  }
  // Access was revoked in D1. A failed sweep must not imply deletion failed.
  await cleanup(env, 4).catch(() => {});
  return json({ ok: true });
}

export async function teacher(context, userId, parts) {
  const { request, env } = context;
  const db = env.DB;
  const [type, id] = parts;
  if (parts.length > 2 || (parts.length === 2 && !uuid(id))) return missing();
  const url = new URL(request.url);
  const get = request.method === 'GET';
  if (get && type === 'status' && !id) {
    const availability = await service(env);
    if (!availability.online) {
      const sweep = cleanup(env).catch(() => {});
      if (context.waitUntil) context.waitUntil(sweep);
      else await sweep;
    }
    return json({ ...availability, user_id: userId, extensions: EXTENSIONS, max_files: MAX_FILES, max_bytes: MAX_BYTES });
  }
  if (get && type === 'files' && id) {
    const file = await one(db, `SELECT f.* FROM workbench_files f JOIN workbench_jobs j ON j.id=f.job_id
      WHERE f.id=?1 AND j.user_id=?2`, id, userId);
    return download(env, file, url.searchParams.get('preview') === '1');
  }
  if (request.headers.get('X-Workbench-User') !== userId) return bad('登录账号已变更，请刷新页面。', 403);
  if (request.method === 'DELETE' && id && ['threads', 'files'].includes(type)) return remove(env, userId, type, id);
  if (get && type === 'requests' && id) {
    await expire(db);
    return await receipt(db, userId, id) || missing();
  }
  if (request.method === 'POST' && type === 'messages' && !id) {
    await expire(db);
    return accept(context, userId);
  }
  if (get && type === 'threads') {
    await expire(db);
    if (!id) return list(db, userId, url);
    const thread = await one(db, lastTurn + ' AND t.id=?2', userId, id);
    if (!thread) return missing();
    const before = Math.min(thread.seq + 1, cursor(url));
    const page = await history(db, id, before, 30);
    return json({ thread: threadView(thread), ...page });
  }
  return missing();
}
