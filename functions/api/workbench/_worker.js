import { json, randomToken, sameSecret, sha256Hex } from '../../_shared.js';
import { upload } from './_uploads.js';
import {
  attachments, bad, cleanup, download, expire, history, missing, offline, one, readBody,
  service, statement, storeFiles, uuid, validText
} from './_store.js';

const LEASE = 90000;
const DEADLINE = 1800000;
const CONTEXT_TURNS = 12;
const lost = () => bad('任务已失效。', 409);
const current = `id=?1 AND lease_hash=?2 AND status='running' AND lease_until>?3
  AND EXISTS(SELECT 1 FROM users u WHERE u.id=workbench_jobs.user_id AND u.enabled=1)`;

async function identity(id, lease) {
  if (!uuid(id) || typeof lease !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(lease)) throw lost();
  return [id, await sha256Hex(lease)];
}

async function heartbeat(env, body, demo) {
  if (body.demo !== demo || typeof body.ready !== 'boolean') return bad('执行模式不匹配。', 403);
  const models = body.models ?? [];
  if (!Array.isArray(models) || models.length > 32 || new Set(models).size !== models.length ||
      models.some(m => typeof m !== 'string' || m === 'default' || !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(m))) {
    return bad('可用模型清单无效。');
  }
  const db = env.DB;
  const now = Date.now();
  // One store belongs to one mode. A test worker can never pick up real jobs.
  const saved = await statement(db, `INSERT INTO workbench_service(singleton,ready,demo,seen_ms,models) VALUES(1,?1,?2,?3,?4)
    ON CONFLICT(singleton) DO UPDATE SET ready=excluded.ready,seen_ms=excluded.seen_ms,models=excluded.models
    WHERE workbench_service.demo=excluded.demo`,
    Number(body.ready), Number(demo), now, JSON.stringify(models)).run();
  if (!saved.meta.changes) return bad('执行模式与存储不匹配。', 403);
  await cleanup(env);
  await statement(db, 'DELETE FROM workbench_deleted_requests WHERE deleted_ms<?1', now - 86400000).run();
  return json({ ok: true });
}

async function claim(env) {
  if (!(await service(env)).online) return offline();
  const db = env.DB;
  await expire(db);
  const now = Date.now();
  const lease = randomToken();
  const hash = await sha256Hex(lease);
  // Selection and assignment are one statement. The partial unique index also
  // prevents two local processes from holding different jobs concurrently.
  const assigned = await statement(db, `UPDATE workbench_jobs
    SET status='running',started_ms=?1,lease_until=?2,lease_hash=?3
    WHERE seq=(SELECT j.seq FROM workbench_jobs j JOIN users u ON u.id=j.user_id
      WHERE j.status='queued' AND u.enabled=1 ORDER BY j.seq LIMIT 1)
    AND status='queued' AND NOT EXISTS(SELECT 1 FROM workbench_jobs WHERE status='running')`,
    now, now + LEASE, hash).run();
  if (!assigned.meta.changes) return json({ job: null });
  const row = await one(db, `SELECT id,thread_id,seq,model,effort FROM workbench_jobs WHERE status='running' AND lease_hash=?1`, hash);
  if (!row) return json({ job: null });
  const { messages } = await history(db, row.thread_id, row.seq + 1, CONTEXT_TURNS, true);
  if (messages.at(-1)?.id !== row.id + '-user' ||
      !await one(db, `SELECT 1 FROM workbench_jobs WHERE ${current}`, row.id, hash, Date.now())) return lost();
  return json({ job: { id: row.id, lease, thread_id: row.thread_id, model: row.model, effort: row.effort, messages } });
}

async function renew(db, body) {
  const [id, hash] = await identity(body.id, body.lease);
  const now = Date.now();
  const r = await statement(db, `UPDATE workbench_jobs SET lease_until=MIN(?4,started_ms+?5)
    WHERE ${current} AND started_ms+?5>?3`, id, hash, now, now + LEASE, DEADLINE).run();
  return r.meta.changes ? json({ ok: true }) : lost();
}

async function workerFile(env, request, fileId) {
  const [id, hash] = await identity(request.headers.get('X-Job-Id'), request.headers.get('X-Job-Lease'));
  const file = await one(env.DB, `SELECT f.* FROM workbench_files f WHERE f.id=?4 AND f.job_id IN (
    SELECT j.id FROM workbench_jobs j WHERE j.thread_id=(SELECT thread_id FROM workbench_jobs WHERE ${current})
    ORDER BY j.seq DESC LIMIT ?5)`, id, hash, Date.now(), fileId, CONTEXT_TURNS);
  return file ? download(env, file) : lost();
}

async function result(env, form) {
  const db = env.DB;
  const [id, hash] = await identity(form.get('id'), form.get('lease'));
  const prior = () => one(db, 'SELECT result_id,lease_until,user_id FROM workbench_jobs WHERE id=?1 AND lease_hash=?2', id, hash);
  const row = await prior();
  if (row?.result_id) return json({ ok: true });
  if (!row || row.lease_until <= Date.now()) return lost();
  const status = form.get('status');
  const content = form.get('content');
  if (!['completed', 'failed'].includes(status) || !validText(content, 60000) || !content.trim()) {
    return bad('结果格式不正确。');
  }
  if (status === 'failed' && (form.has('files') || form.has('upload_ids'))) return bad('失败任务不能携带文件。');
  const files = await attachments(form, env, row.user_id, id);
  // Unique per upload attempt. A concurrent retry that loses the conditional
  // UPDATE cannot attach its own files to the winner's answer.
  const marker = crypto.randomUUID();
  const saved = await storeFiles(env, files, id, 'assistant', () => [
    statement(db, `UPDATE workbench_jobs SET status=?4,reply=?5,updated_ms=?3,result_id=?6,lease_until=NULL
      WHERE ${current}`, id, hash, Date.now(), status, content.trim(), marker)
  ], marker);
  return saved[0].meta.changes || (await prior())?.result_id ? json({ ok: true }) : lost();
}

export async function worker(context, parts) {
  const { request, env } = context;
  const key = env.WORKBENCH_WORKER_KEY;
  if (typeof key !== 'string' || key.length < 32 ||
      !await sameSecret(request.headers.get('X-Workbench-Key') || '', key)) return bad('工作程序身份无效。', 401);
  const demo = env.WORKBENCH_DEMO === '1';
  if (!env.BUCKET || (!demo && env.WORKBENCH_ENABLED !== '1')) return offline();
  const [type, id] = parts;
  if (type === 'uploads' && (parts.length === 1 || (parts.length === 2 && uuid(id)))) {
    const [jobId, hash] = await identity(request.headers.get('X-Job-Id'), request.headers.get('X-Job-Lease'));
    const row = await one(env.DB, `SELECT user_id FROM workbench_jobs WHERE ${current}`, jobId, hash, Date.now());
    return row ? upload(context, parts, row.user_id, jobId) : lost();
  }
  if (request.method === 'GET' && parts.length === 2 && type === 'files' && uuid(id)) return workerFile(env, request, id);
  if (request.method !== 'POST' || parts.length !== 1) return missing();
  if (type === 'result') return result(env, await readBody(request, true));
  const body = await readBody(request, false);
  if (type === 'heartbeat') return heartbeat(env, body, demo);
  if (type === 'claim') return claim(env);
  if (type === 'renew') return renew(env.DB, body);
  return missing();
}
