import { readSignals, unpackActivity } from './_live.js';
import { pricedCatalog, SCALE } from './_pricing.js';
import { attachmentDisposition, json } from '../../_shared.js';
import { DIRECT_BYTES, MAX_BYTES, validateFile } from './_files.js';

export const MAX_FILES = 500;
export { MAX_BYTES };
export const uuid = value => typeof value === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value);
export const validText = (value, max) => typeof value === 'string' && value.length <= max && !value.includes('\0');
export const bad = (error, status = 400) => json({ error }, status);
export const missing = () => bad('内容不存在或已删除。', 404);
export const offline = () => bad('当前服务离线', 503);
export const iso = ms => new Date(ms).toISOString();
export const active = status => status === 'queued' || status === 'running';
export const statement = (db, sql, ...args) => db.prepare(sql).bind(...args);
export const one = (db, sql, ...args) => statement(db, sql, ...args).first();

// A rolling upgrade may briefly serve requests against migration 0014.
export const missingProgressTable = error => /no such table:\s*(?:main\.)?workbench_progress\b/i.test(String(error));

export async function service(env, { worker = false } = {}) {
  const demo = env.WORKBENCH_DEMO === '1';
  const enabled = (demo || env.WORKBENCH_ENABLED === '1') && !!env.BUCKET &&
    typeof env.WORKBENCH_WORKER_KEY === 'string' && env.WORKBENCH_WORKER_KEY.length >= 32;
  // Check the partial pending index alongside readiness. An empty queue needs
  // neither a write to expire leases nor an attempted assignment.
  const state = enabled && (worker ? await one(env.DB, `SELECT *,
    EXISTS(SELECT 1 FROM workbench_jobs WHERE status IN ('queued','running') AND status='queued') AS queued,
    EXISTS(SELECT 1 FROM workbench_jobs WHERE status IN ('queued','running') AND status='running' AND lease_until<=?1) AS overdue
    FROM workbench_service WHERE singleton=1`, Date.now())
    : await env.DB.prepare('SELECT * FROM workbench_service WHERE singleton=1').first());
  if (!state || state.demo !== Number(demo)) return { online: false, demo, models: [], catalog: null };
  const online = Boolean(state.ready && state.seen_ms > Date.now() - 20000);
  if (worker) return { online, parallel: state.parallel ?? 2, queued: state.queued, overdue: state.overdue, waiting: state.followup_count };
  const catalog = pricedCatalog(JSON.parse(state.catalog), demo);
  return { online: online && (demo || catalog.some(item => item.is_default)), demo,
    ...(state.branch_ms === state.seen_ms && { branch: true }),
    ...('followup_count' in state && { followups: true }),
    models: catalog?.map(item => item.id) ?? JSON.parse(state.models), catalog };
}

// A lost execution may already have consumed model time. Never enqueue it again automatically.
export async function expire(db) {
  const now = Date.now();
  // Match the partial workbench_pending index. Only running turns have
  // leases. An occupied worker is not grounds for dropping queued work.
  await statement(db, `UPDATE workbench_jobs SET status='failed',updated_ms=?1,
    reply='与处理程序失去联系，本次处理已中断。' ||
      CASE WHEN EXISTS(SELECT 1 FROM workbench_files f WHERE f.job_id=workbench_jobs.id AND f.role='user')
        THEN '本次附件已保留。' ELSE '' END || '服务在线后，可点击“重新发送”。',
    lease_hash=NULL,lease_until=NULL
    WHERE status IN ('queued','running') AND status='running' AND lease_until<=?1`, now).run();
}

export async function readBody(request, multipart, jsonLimit = 4096) {
  const type = request.headers.get('content-type') || '';
  const limit = multipart && jsonLimit !== Infinity ? DIRECT_BYTES + 512 * 1024 : jsonLimit;
  if (!(multipart ? /^multipart\/form-data;/i : /^application\/json\b/i).test(type)) {
    throw bad('请求格式无效。', 415);
  }
  const tooLarge = () => bad('请求过大，请减少附件或文字。', 413);
  if (Number(request.headers.get('content-length')) > limit) throw tooLarge();
  let total = 0;
  try {
    const bounded = new Response(request.body?.pipeThrough(new TransformStream({
      transform(chunk, controller) {
        total += chunk.byteLength;
        if (total > limit) throw new Error('size');
        controller.enqueue(chunk);
      }
    })), { headers: { 'Content-Type': type } });
    if (multipart) return await bounded.formData();
    const body = await bounded.json();
    if (!body || typeof body !== 'object' || Array.isArray(body)) throw new Error('json');
    return body;
  } catch {
    throw total > limit ? tooLarge() : bad('请求格式无效。');
  }
}

export async function attachments(form, env, userId, jobId = null, rejected = null) {
  const uploads = form.getAll('files');
  if (form.has('upload_ids')) {
    const fields = form.getAll('upload_ids');
    let ids;
    if (uploads.length || fields.length !== 1 || typeof fields[0] !== 'string') throw bad('附件列表无效。');
    try { ids = JSON.parse(fields[0]); } catch { throw bad('附件列表无效。'); }
    if (!Array.isArray(ids) || ids.length > MAX_FILES || !ids.every(id => uuid(id) ||
        (!jobId && typeof id === 'string' && id.startsWith('ref:') && uuid(id.slice(4)))) || new Set(ids).size !== ids.length) {
      throw bad('请检查附件列表，每次最多提交 500 个不同的文件。');
    }
    if (!ids.length) return [];
    const refs = ids.filter(id => id.startsWith('ref:')).map(id => id.slice(4));
    const sources = refs.length && await one(env.DB, `SELECT count(*) AS n,sum(f.size) AS bytes FROM workbench_files f
      JOIN workbench_jobs j ON j.id=f.job_id WHERE j.user_id=?1 AND f.id IN (SELECT value FROM json_each(?2))`,
      userId, JSON.stringify(refs));
    if (refs.length && sources.n !== refs.length) throw bad('所选版本已失效，请移除后重新选择。', 410);
    const total = await one(env.DB, `SELECT count(*) AS n,sum(u.size) AS bytes FROM workbench_uploads u
      JOIN workbench_cleanup c ON c.object_key=u.object_key
      WHERE u.user_id=?1 AND u.job_id IS ?2 AND u.ready=1 AND c.staging=1 AND c.due_ms>?3
        AND u.id IN (SELECT value FROM json_each(?4))`, userId, jobId, Date.now(), JSON.stringify(ids));
    if (total.n + refs.length !== ids.length) throw bad('附件尚未上传完成或已失效，请重新上传。', 410);
    if (total.bytes + (sources.bytes || 0) > MAX_BYTES) throw bad('附件合计不能超过 5000 MiB。', 413);
    return ids.map(id => id.startsWith('ref:')
      ? { id: crypto.randomUUID(), source: id.slice(4), staged: true } : { id, staged: true });
  }
  if (uploads.length > 5 || uploads.some(f => !(f instanceof File))) throw bad('超过 5 个文件请使用分片上传。');
  if (uploads.reduce((sum, f) => sum + f.size, 0) > DIRECT_BYTES) throw bad('超过 50 MiB 请使用分片上传。', 413);
  const files = [];
  for (const file of uploads) {
    const info = await validateFile(file);
    if (info.error && jobId && rejected && [400,413,415,422].includes(info.status)) {
      rejected.push(file.name);
      continue;
    }
    if (info.error) throw bad(!jobId && /\.pdf$/i.test(file.name) ? '「' + file.name + '」' + info.error : info.error, info.status);
    files.push({ ...info, file, id: crypto.randomUUID(), key: 'workbench/' + crypto.randomUUID() });
  }
  return files;
}

// Stage random keys before writing R2. Committed file rows remove their own
// cleanup entries in the same D1 transaction, even if the commit reply is lost.
export async function storeFiles(env, uploads, jobId, role, mutations, resultId = null) {
  const db = env.DB;
  if (!uploads.length) return db.batch(mutations());
  const waiting = role === 'followup';
  const target = waiting ? 'workbench_followup_files' : 'workbench_files';
  const jobs = waiting ? 'workbench_followups' : 'workbench_jobs';
  if (uploads[0].staged) {
    // An expired, deleted, consumed or foreign id must abort the WHOLE turn.
    // LEFT JOIN deliberately produces a NOT NULL violation in that case.
    // A failed lease UPDATE selects no job, so it consumes no uploads.
    if (waiting || (role === 'user' && uploads.some(u => u.source))) {
      // Resolve immutable sources again, inside the submission transaction. Never accept R2 keys.
      const manifest = JSON.stringify(uploads.map(u => [u.id, u.source || null]));
      return db.batch([...mutations(), statement(db, `INSERT INTO ${target}(id,job_id,role,name,mime,size,object_key)
        SELECT json_extract(a.value,'$[0]'),j.id,'user',coalesce(u.name,f.name),coalesce(u.mime,f.mime),
          coalesce(u.size,f.size),coalesce(u.object_key,f.object_key)
        FROM ${jobs} j CROSS JOIN json_each(?1) a
        LEFT JOIN workbench_uploads u ON json_extract(a.value,'$[1]') IS NULL AND u.id=json_extract(a.value,'$[0]')
          AND u.user_id=j.user_id AND u.ready=1 AND u.job_id IS NULL
        LEFT JOIN workbench_files f ON f.id=json_extract(a.value,'$[1]')
          AND EXISTS(SELECT 1 FROM workbench_jobs s WHERE s.id=f.job_id AND s.user_id=j.user_id)
        WHERE j.id=?2 ${waiting ? '' : "AND j.status='queued'"} ORDER BY a.key`, manifest,jobId)]);
    }
    const ids = JSON.stringify(uploads.map(u => u.id));
    return db.batch([...mutations(), statement(db, `INSERT INTO workbench_files(id,job_id,role,name,mime,size,object_key)
      SELECT u.id,j.id,?3,u.name,u.mime,u.size,u.object_key FROM workbench_jobs j CROSS JOIN json_each(?1) a
      LEFT JOIN workbench_uploads u ON u.id=a.value AND u.user_id=j.user_id AND u.ready=1
        AND u.job_id IS CASE WHEN ?3='assistant' THEN j.id ELSE NULL END
      WHERE j.id=?2 AND j.result_id IS ?4 ORDER BY a.key`, ids, jobId, role, resultId)]);
  }
  await db.batch(uploads.map(u => statement(db,
    'INSERT INTO workbench_cleanup(object_key,due_ms,staging) VALUES(?1,?2,1)', u.key, Date.now() + 3600000)));
  try {
    // Direct forms contain at most five objects. Drain all writes before
    // discarding any keys, including when a sibling upload fails.
    const writes = await Promise.allSettled(uploads.map(async u =>
      env.BUCKET.put(u.key, u.file.stream(), { httpMetadata: { contentType: u.mime } })));
    const failed = writes.find(result => result.status === 'rejected');
    if (failed) throw failed.reason;
    const files = uploads.map(u => statement(db, `INSERT INTO ${target}(id,job_id,role,name,mime,size,object_key)
      SELECT ?1,id,?3,?4,?5,?6,?7 FROM ${jobs} WHERE id=?2 AND ${waiting ? 'NULL' : 'result_id'} IS ?8`,
      u.id, jobId, waiting ? 'user' : role, u.name, u.mime, u.size, u.key, resultId));
    const committed = await db.batch([...mutations(), ...files]);
    if (committed.at(-1).meta.changes) return committed;
    await discard(env, uploads);
    return committed;
  } catch (error) {
    await discard(env, uploads);
    throw error;
  }
}

async function discard(env, uploads) {
  try {
    await env.DB.batch(uploads.map(u => statement(env.DB,
      'UPDATE workbench_cleanup SET due_ms=0,staging=0 WHERE object_key=?1', u.key)));
    await cleanup(env);
  } catch { /* Staging rows are retried by cleanup. */ }
}

export async function cleanup(env, batches = 1) {
  if (!env.BUCKET) return;
  const db = env.DB;
  // Multipart uploads are not visible to delete(key). Abort a bounded number
  // first, then also delete the object in case complete() lost its response.
  const { results: pending } = await statement(db, `SELECT c.object_key,u.multipart_id FROM workbench_cleanup c
    JOIN workbench_uploads u ON u.object_key=c.object_key WHERE c.due_ms<=?1 AND u.multipart_id IS NOT NULL
    ORDER BY c.due_ms LIMIT 5`, Date.now()).all();
  for (const { object_key: key, multipart_id: id } of pending) {
    try {
      await env.BUCKET.resumeMultipartUpload(key, id).abort();
    } catch (error) {
      // An absent upload may already have completed or been aborted.
      if (!/NoSuchUpload|does not exist|not found|10024/i.test(String(error))) {
        await statement(db, 'UPDATE workbench_cleanup SET staging=0,due_ms=?2 WHERE object_key=?1',
          key, Date.now() + 15000).run();
        continue;
      }
    }
    await statement(db, 'UPDATE workbench_uploads SET multipart_id=NULL WHERE object_key=?1', key).run();
  }
  // R2 accepts batches of keys. Bound work per request, including while the
  // desktop is offline. Back off failed batches so newer deletions can proceed.
  const batchSize = 1000;
  for (let i = 0; i < batches; i++) {
    const { results } = await statement(db,
      `SELECT object_key FROM workbench_cleanup c WHERE due_ms<=?1 AND NOT EXISTS(
        SELECT 1 FROM workbench_uploads u WHERE u.object_key=c.object_key AND u.multipart_id IS NOT NULL
      ) ORDER BY due_ms LIMIT ?2`, Date.now(), batchSize).all();
    if (!results.length) break;
    const keys = results.map(row => row.object_key);
    const selected = 'WHERE object_key IN (SELECT value FROM json_each(?1))';
    try {
      await env.BUCKET.delete(keys);
      await statement(db, 'DELETE FROM workbench_cleanup ' + selected, JSON.stringify(keys)).run();
    } catch {
      await statement(db, 'UPDATE workbench_cleanup SET due_ms=?2,staging=0 ' + selected,
        JSON.stringify(keys), Date.now() + 15000).run();
    }
    if (keys.length < batchSize) break;
  }
}

export async function download(env, file, { preview = false, workerRequest = null, rangeHeader = null } = {}) {
  if (!file) return missing();
  const media = preview && /^(video|audio)\//.test(file.mime);
  const seek = media || preview && (file.mime === 'application/pdf' || file.mime.startsWith('text/'));
  // Media players seek by byte offsets. Keep the worker's resume syntax separate.
  // Never forward caller-controlled range syntax to R2.
  const requested = workerRequest?.headers.get('Range') ?? (seek ? rangeHeader : null);
  let range;
  if (requested != null) {
    const match = /^bytes=(\d{1,16})-$/i.exec(requested);
    const part = seek && /^bytes=(\d{1,16})-(\d{1,16})$/.exec(requested);
    const end = part ? Math.min(Number(part[2]),file.size-1) : file.size-1;
    const offset = part ? Number(part[1]) : match ? Number(match[1]) : NaN;
    if (!Number.isSafeInteger(offset) || offset > end) {
      return json({ error: '附件下载位置无效。' }, 416,
        { 'Accept-Ranges': 'bytes', 'Content-Range': 'bytes */' + file.size });
    }
    range = { offset, length: end - offset + 1 };
  }
  const obj = await env.BUCKET.get(file.object_key, range && { range });
  if (!obj) return missing();
  const length = range?.length ?? file.size;
  let body = obj.body;
  if (workerRequest || seek) {
    // The loopback preview's in-memory bucket returns a whole byte array.
    // Production must stream R2's own range, even for multi-GiB objects.
    const demo = env.WORKBENCH_DEMO === '1';
    if (demo && range && !obj.range && body?.byteLength === file.size) body = body.slice(range.offset, range.offset + length);
    if (!body || (obj.size != null && obj.size !== file.size) ||
        (body.byteLength != null && body.byteLength !== length) ||
        (range && !demo && !obj.range) ||
        (obj.range && (obj.range.offset !== (range?.offset ?? 0) || obj.range.length !== length))) {
      await body?.cancel?.();
      return bad('附件暂时无法完整读取，请稍后重试。', 503);
    }
  }
  const inline = media || preview && ['application/pdf', 'image/jpeg', 'image/png', 'image/webp', 'image/svg+xml'].includes(file.mime);
  return new Response(body, { status: range ? 206 : 200, headers: {
    'Content-Type': file.mime, 'Content-Length': String(length),
    ...((workerRequest || seek) && { 'Accept-Ranges': 'bytes' }),
    ...(range && { 'Content-Range': `bytes ${range.offset}-${range.offset + length - 1}/${file.size}` }),
    'Content-Disposition': inline ? 'inline' : attachmentDisposition(file.name),
    'Content-Security-Policy': "default-src 'none'; sandbox",
    'Cross-Origin-Resource-Policy': 'same-origin', 'X-Content-Type-Options': 'nosniff',
    'Cache-Control': workerRequest ? 'private, no-store, no-transform' : 'private, no-store'
  } });
}

export async function history(db, threadId, cursor, count, worker = false, knownEarlier = false) {
  const read = extra => statement(db, `SELECT seq,id,request_id,content,created_ms,updated_ms,reply,model,effort,status,feedback${extra}
    FROM workbench_jobs WHERE thread_id=?1 AND seq<?2 ORDER BY seq DESC LIMIT ?3`,
    threadId, cursor, knownEarlier ? count : count + 1).all();
  const { results: rows } = await read(worker ? ',activity' : `,point_rate,activity,receipt`).catch(error => {
    if (worker && /no such column: activity\b/i.test(String(error))) return read('');
    if (/no such (column: (activity|receipt)|table: workbench_signals)/i.test(String(error))) return read(',point_rate');
    throw error;
  }).catch(error => {
    if (!/no such column: point_rate\b/i.test(String(error))) throw error;
    return read(''); // unmetered local fixtures
  });
  const more = knownEarlier || rows.length > count;
  if (rows.length > count) rows.pop();
  const messages = [];
  if (rows.length) {
    const grouped = new Map();
    const scoped = [threadId, rows.at(-1).seq, rows[0].seq];
    const turns = 'JOIN workbench_jobs j ON j.id=x.job_id WHERE j.thread_id=?1 AND j.seq BETWEEN ?2 AND ?3';
    const supplements = new Map();
    const replies = new Map(), sources = new Map();
    try {
      // Bound each response independently of the size of the conversation.
      let after = 0;
      for (;;) {
        const { results } = await statement(db, `SELECT x.rowid AS pos,x.job_id,x.part,x.content FROM workbench_reply_parts x
          ${turns} AND x.rowid>?4 ORDER BY x.rowid LIMIT 4`, ...scoped, after).all();
        for (const row of results) {
          if (!replies.has(row.job_id)) replies.set(row.job_id, []);
          replies.get(row.job_id)[row.part - 1] = row.content;
          after = row.pos;
        }
        if (results.length < 4) break;
      }
      if (!worker && rows.some(row => row.reply?.includes('codex-file-citation') || replies.has(row.id))) {
        const {results} = await statement(db, `SELECT x.job_id,x.path,f.id,f.name,f.mime,f.size FROM workbench_sources x
          JOIN workbench_jobs j ON j.id=x.job_id JOIN workbench_files f ON f.object_key=x.object_key
          JOIN workbench_jobs origin ON origin.id=f.job_id AND origin.user_id=j.user_id
            AND origin.thread_id=j.thread_id AND origin.seq<=j.seq
          WHERE j.thread_id=?1 AND j.seq BETWEEN ?2 AND ?3`, ...scoped).all();
        for (const {job_id, path, ...file} of results) {
          if (!sources.has(job_id)) sources.set(job_id, {});
          sources.get(job_id)[path] = file;
        }
      }
    } catch (error) {
      if (!/no such table: (?:main\.)?workbench_reply_parts\b/i.test(String(error))) throw error;
    }
    for (const row of rows) await unpackActivity(db, row);
    if (worker) await workerSupplements(db, scoped, turns, rows, supplements);
    else if ('activity' in rows[0]) await readSignals(db, rows);
    // Keep each D1 response bounded even with 500 inputs and 500 outputs per turn.
    let after = 0;
    for (;;) {
      const { results: files } = await statement(db, `SELECT f.rowid AS pos,f.id,f.job_id,f.role,f.name,f.mime,f.size FROM workbench_files f
        JOIN workbench_jobs j ON j.id=f.job_id WHERE j.thread_id=?1 AND j.seq>=?2 AND j.seq<=?3 AND f.rowid>?4
        ORDER BY f.rowid LIMIT 1000`, threadId, rows.at(-1).seq, rows[0].seq, after).all();
      for (const { job_id, role, pos, ...file } of files) {
        const key = job_id + role;
        if (!grouped.has(key)) grouped.set(key, []);
        grouped.get(key).push(file);
        after = pos;
      }
      if (files.length < 1000) break;
    }
    const push = (row, role, content, time) => {
      const message = { id: row.id + '-' + role, role, content, files: grouped.get(row.id + role) || [] };
      if (role === 'assistant' && row.status === 'failed') message.system_status = true;
      if (worker && role === 'assistant' && row.activity) message.content = JSON.parse(row.activity).original ?? content;
      if (worker && role === 'user' && supplements.has(row.id)) message.supplements = supplements.get(row.id);
      if (!worker) Object.assign(message, { request_id: row.request_id, created_at: iso(time),
        model: row.model, effort: row.effort, ...(row.point_rate && { multiplier: row.point_rate / SCALE }),
        ...(role === 'assistant' && { feedback: row.feedback,
          ...(sources.has(row.id) && { sources: sources.get(row.id) }),
          ...(row.receipt && { receipt: JSON.parse(row.receipt) }),
          ...(row.activity && { activity: JSON.parse(row.activity) }),
          ...(row.signals?.length && { signals: row.signals }) }) });
      messages.push(message);
    };
    for (const row of [...rows].reverse()) {
      push(row, 'user', row.content, row.created_ms);
      if (row.reply !== null) push(row, 'assistant', row.reply + (replies.get(row.id)?.join('') || ''), row.updated_ms);
    }
  }
  return { messages, next_cursor: more && rows.length ? String(rows.at(-1).seq) : null };
}

async function workerSupplements(db, scoped, turns, rows, supplements) {
  // A long chat may have many confirmed messages. Read each table in
  // stable pages before merging by the actual order of RPC writes.
  const page = async (select, count) => {
    const rows = [];
    for (;;) {
      const {results} = await statement(db, `SELECT x.rowid AS pos,${select}
        AND x.rowid>?4 ORDER BY x.rowid LIMIT ?5`, ...scoped, rows.at(-1)?.pos || 0, count).all();
      rows.push(...results);
      if (results.length < count) return rows;
    }
  };
  let signals, answers = [];
  const accepted = `FROM workbench_signals x ${turns} AND x.kind='steer' AND x.outcome='accepted'`;
  try {
    signals = await page(`x.job_id,x.nonce,x.message,x.sent_at ${accepted}`, 16);
    answers = await page(`x.job_id,x.sent_at,x.questions,x.answers FROM workbench_answer_receipts x ${turns}`, 4);
  } catch (error) {
    if (/no such table: (?:main\.)?workbench_signals\b/i.test(String(error))) return;
    if (!/no such column: x.sent_at\b/i.test(String(error))) throw error;
    signals = await page(`x.job_id,x.nonce,x.message ${accepted}`, 16);
  }
  const activity = new Map(rows.map(row => [row.id, row.activity ? JSON.parse(row.activity).steps : []]));
  const add = (id, at, input) => {
    if (!supplements.has(id)) supplements.set(id, []);
    supplements.get(id).push({ at, ...input });
  };
  for (const row of signals) {
    const event = activity.get(row.job_id)?.find(event => event.kind === 'signal' && event.nonce === row.nonce);
    add(row.job_id, row.sent_at ?? ((event?.at || 0) * 1000), { kind: 'steer', text: row.message });
  }
  const recorded = new Map();
  for (const row of answers) {
    if (!recorded.has(row.job_id)) recorded.set(row.job_id, new Set());
    recorded.get(row.job_id).add(row.sent_at);
    const questions = JSON.parse(row.questions);
    JSON.parse(row.answers).forEach((text, i) => add(row.job_id, row.sent_at,
      { kind: 'answer', question: questions[i].title, text }));
  }
  for (const [id, events] of activity) {
    for (const event of events) {
      if (event.kind === 'answer' && event.state === 'completed' && event.quote) {
        // The process may have died after a live update but before closing
        // this particular question or reporting its final receipt.
        if (event.sentAt ? recorded.get(id)?.has(event.sentAt) : recorded.has(id)) continue;
        add(id, event.sentAt ?? (event.at || 0) * 1000, { kind: 'answer', question: event.quote, text: event.title });
      }
    }
  }
  for (const [id, entries] of supplements) {
    supplements.set(id, entries.sort((a, b) => a.at - b.at).map(({ at, ...input }) => input));
  }
}
