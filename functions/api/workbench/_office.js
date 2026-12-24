import { json, randomToken, sha256Hex } from '../../_shared.js';
import { bad, download, missing, offline, one, readBody, service, statement, uuid } from './_store.js';

// No model turn, token hold or chat mutation. Different versions of the same
// filename have different ids. Page access always follows the source's owner.
const source = 'JOIN workbench_jobs j ON j.id=f.job_id';
const pending = "status IN ('queued','running') AND (status='queued' OR lease_until<=?1)";
const owned = `file_id=?1 AND lease_hash=?2 AND status='running' AND lease_until>?3
  AND EXISTS(SELECT 1 FROM workbench_files f ${source} JOIN users u ON u.id=j.user_id
    WHERE f.id=?1 AND u.enabled=1)`;
const lost = () => bad('预览任务已失效。', 409);
const leaseMs = 90000;

export async function officePreview({ request, env }, userId, [, id, , page]) {
  const db = env.DB;
  if (request.method === 'GET' && /^[1-9]\d*$/.test(page)) {
    const file = await one(db, `SELECT p.object_key,p.size,'image/png' AS mime,'page.png' AS name
      FROM workbench_preview_pages p JOIN workbench_previews v ON v.file_id=p.file_id
      JOIN workbench_files f ON f.id=p.file_id ${source}
      WHERE p.file_id=?1 AND p.page=?2 AND j.user_id=?3 AND v.status='completed'`, id, Number(page), userId);
    return download(env, file, { preview: true });
  }
  if (request.method !== 'POST' || page !== undefined) return missing();
  if (request.headers.get('X-Workbench-User') !== userId) return bad('登录账号已变更，请刷新页面。', 403);
  const read = () => one(db, `SELECT f.name,v.status,v.pages,v.updated_ms
    FROM workbench_files f ${source} LEFT JOIN workbench_previews v ON v.file_id=f.id
    WHERE f.id=?1 AND j.user_id=?2`, id, userId);
  let row = await read();
  if (!row || !/\.(docx|xlsx|pptx)$/i.test(row.name)) return missing();
  const now = Date.now();
  if (row.status !== 'completed' && !(await service(env, { worker: true })).online) return offline();
  if (!row.status || (row.status === 'failed' && row.updated_ms <= now - 30000)) {
    await statement(db, `INSERT INTO workbench_previews(file_id,status,updated_ms)
      SELECT f.id,'queued',?3 FROM workbench_files f ${source} WHERE f.id=?1 AND j.user_id=?2
      ON CONFLICT(file_id) DO UPDATE SET status='queued',updated_ms=excluded.updated_ms
      WHERE status='failed' AND updated_ms<=?3-30000`, id, userId, now).run();
    row = await read();
    if (!row) return missing();
  }
  return json({ status: row.status, pages: row.pages, ...(row.status === 'failed' &&
    { error: 'Office 暂时无法生成原版式。可先查看内容或下载原件。' }) });
}

export async function hasPreview(db) {
  return !!await one(db, `SELECT 1 FROM workbench_previews WHERE ${pending} LIMIT 1`, Date.now());
}

async function claim(db) {
  const lease = randomToken(), hash = await sha256Hex(lease), now = Date.now();
  const file = await one(db, `UPDATE workbench_previews SET status='running',updated_ms=?1,
    lease_until=?2,lease_hash=?3 WHERE file_id=(
      SELECT file_id FROM workbench_previews v WHERE ${pending}
        AND EXISTS(SELECT 1 FROM workbench_files f ${source} JOIN users u ON u.id=j.user_id
          WHERE f.id=v.file_id AND u.enabled=1)
      ORDER BY updated_ms LIMIT 1) RETURNING file_id`, now, now + leaseMs, hash);
  if (!file) return json({ ok: true, job: null });
  await statement(db, `DELETE FROM workbench_preview_pages WHERE file_id=?1 AND EXISTS(
    SELECT 1 FROM workbench_previews WHERE ${owned})`, file.file_id, hash, Date.now()).run();
  const job = await one(db, 'SELECT id,name,mime,size FROM workbench_files WHERE id=?1', file.file_id);
  return json({ ok: true, job: job && { ...job, lease } });
}

async function savePage(env, request, ticket, page) {
  const db = env.DB;
  if (!await one(db, `SELECT 1 FROM workbench_previews WHERE ${owned}`, ...ticket)) return lost();
  const png = new Uint8Array(await request.arrayBuffer());
  if (![137,80,78,71,13,10,26,10].every((n,i) => png[i] === n)) return bad('预览图片无效。');
  const key = 'workbench/preview/' + crypto.randomUUID();
  // Register cleanup before writing. An expired lease, deleted file or lost
  // acknowledgement must never leave an object without an owner.
  await statement(db, 'INSERT INTO workbench_cleanup(object_key,due_ms,staging) VALUES(?1,?2,1)',
    key, Date.now() + 3600000).run();
  await env.BUCKET.put(key, png);
  const [id, hash] = ticket;
  const now = Date.now();
  const result = await statement(db, `INSERT OR IGNORE INTO workbench_preview_pages(file_id,page,object_key,size)
    SELECT file_id,?4,?5,?6 FROM workbench_previews WHERE ${owned}`,
    id, hash, now, page, key, png.length).run();
  if (result.meta.changes) return json({ ok: true });
  await statement(db, 'UPDATE workbench_cleanup SET due_ms=0 WHERE object_key=?1', key).run();
  return await one(db, `SELECT 1 FROM workbench_previews WHERE ${owned} AND EXISTS(
    SELECT 1 FROM workbench_preview_pages WHERE file_id=?1 AND page=?4)`, id, hash, now, page)
    ? json({ ok: true }) : lost();
}

export async function officeWorker({ request, env }, [, action, number]) {
  const db = env.DB;
  if (action === 'claim' && request.method === 'POST') return claim(db);
  const id = request.headers.get('X-Job-Id'), lease = request.headers.get('X-Job-Lease');
  if (!uuid(id) || !/^[a-zA-Z0-9_-]{43}$/.test(lease || '')) return lost();
  const ticket = [id, await sha256Hex(lease), Date.now()];
  if (action === 'source' && request.method === 'GET') {
    const row = await one(db, `SELECT * FROM workbench_files WHERE id IN (
      SELECT file_id FROM workbench_previews WHERE ${owned})`, ...ticket);
    return row ? download(env, row, { workerRequest: request }) : lost();
  }
  if (action === 'page' && request.method === 'PUT' && /^[1-9]\d*$/.test(number))
    return savePage(env, request, ticket, Number(number));
  if (request.method !== 'POST') return missing();
  if (action === 'renew') {
    const result = await statement(db, `UPDATE workbench_previews SET lease_until=?4 WHERE ${owned}`,
      ...ticket, Date.now() + leaseMs).run();
    return result.meta.changes ? json({ok:true}) : lost();
  }
  if (action !== 'finish') return missing();
  const { pages } = await readBody(request, false);
  if (!Number.isSafeInteger(pages) || pages < 0) return bad('预览页数无效。');
  const result = await statement(db, `UPDATE workbench_previews SET status=?4,pages=?5,
    updated_ms=?3,lease_until=NULL,lease_hash=NULL WHERE ${owned}
    AND (?5=0 OR (SELECT count(*) FROM workbench_preview_pages WHERE file_id=?1 AND page<=?5)=?5)`,
    ...ticket, pages ? 'completed' : 'failed', pages).run();
  if (!result.meta.changes) return lost();
  if (!pages) await statement(db, `DELETE FROM workbench_preview_pages WHERE file_id=?1 AND EXISTS(
    SELECT 1 FROM workbench_previews WHERE file_id=?1 AND status='failed')`, id).run();
  return json({ ok: true });
}
