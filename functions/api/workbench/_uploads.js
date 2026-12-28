import { json } from '../../_shared.js';
import { metadata, textPart, validateContent } from './_files.js';
import { bad, cleanup, missing, offline, one, readBody, service, statement, uuid } from './_store.js';

const PART_SIZE = 8 * 1024 * 1024;
const TTL = 24 * 3600000;
const conflict = () => bad('分片不完整或与已上传内容不一致，请重新上传。', 409);
const unavailable = () => bad('附件暂时无法读写，请稍后重试。', 503);

async function begin(env, data, userId, jobId) {
  const info = metadata(data);
  if (info.error) return bad(info.error, info.status);
  const db = env.DB;
  // A lost start response can be replayed for this exact teacher upload.
  // Workers and older clients still receive server-generated IDs.
  const requested = !jobId && data.upload_id !== undefined;
  const id = requested ? data.upload_id : crypto.randomUUID();
  if (!uuid(id)) return bad('上传编号无效。');
  function started() { return json({ id, part_size: PART_SIZE, inline_finish: true }); }
  async function previous() {
    const row = await one(db, `SELECT u.id,u.user_id,u.job_id,u.name,u.size,u.mime,c.staging,c.due_ms,
      EXISTS(SELECT 1 FROM workbench_files WHERE id=?1) AS consumed FROM (SELECT ?1 AS id) r
      LEFT JOIN workbench_uploads u ON u.id=r.id LEFT JOIN workbench_cleanup c ON c.object_key=u.object_key`, id);
    if (row.consumed) return conflict();
    if (!row.id) return null;
    return row.user_id === userId && row.job_id === jobId && row.name === info.name &&
      row.size === info.size && row.mime === info.mime && row.staging && row.due_ms > Date.now()
      ? started() : conflict();
  }
  if (requested) {
    const existing = await previous();
    if (existing) return existing;
  }
  const key = 'workbench/' + crypto.randomUUID();
  const session = await env.BUCKET.createMultipartUpload(key, { httpMetadata: { contentType: info.mime } });
  try {
    await db.batch([
      statement(db, 'INSERT INTO workbench_cleanup(object_key,due_ms,staging) VALUES(?1,?2,1)', key, Date.now() + TTL),
      statement(db, `INSERT INTO workbench_uploads(id,user_id,job_id,object_key,name,mime,size,multipart_id)
        VALUES(?1,?2,?3,?4,?5,?6,?7,?8)`, id, userId, jobId, key, info.name, info.mime, info.size, session.uploadId)
    ]);
  } catch (error) {
    // Concurrent starts can race the lookup. Only discard the losing R2 session.
    const saved = requested && await one(db, 'SELECT object_key FROM workbench_uploads WHERE id=?1', id);
    if (saved?.object_key === key) return started();
    await session.abort().catch(() => {});
    if (saved) return (await previous()) || conflict();
    throw error;
  }
  return started();
}

async function readPart(request, expected) {
  if (!request.body || request.headers.get('content-encoding') ||
      (request.headers.has('content-length') && Number(request.headers.get('content-length')) !== expected)) {
    throw bad('分片大小不正确。');
  }
  const data = new Uint8Array(expected);
  let seen = 0;
  for await (const chunk of request.body) {
    if (seen + chunk.byteLength > expected) throw bad('分片过大。', 413);
    data.set(chunk, seen);
    seen += chunk.byteLength;
  }
  if (seen !== expected) throw bad('分片大小不正确。');
  return data;
}

async function putPart(env, row, request) {
  const db = env.DB;
  const params = new URL(request.url).searchParams;
  const rawPart = params.get('part');
  const part = Number(rawPart);
  const count = Math.ceil(row.size / PART_SIZE);
  if (!Number.isInteger(part) || part < 1 || part > count || String(part) !== rawPart) return bad('分片编号无效。');
  const previous = part > 1 && await one(db, `SELECT text_state FROM workbench_upload_parts
    WHERE upload_id=?1 AND part=?2 AND etag IS NOT NULL`, row.id, part - 1);
  if (part > 1 && !previous) return conflict();
  const data = await readPart(request, Math.min(PART_SIZE, row.size - (part - 1) * PART_SIZE));
  const state = textPart(row.name, data, previous ? JSON.parse(previous.text_state) : null, part === count);
  if (state?.error) return bad(state.error);
  // Reserve the part by content before writing it. Concurrent or late retries
  // can only repeat identical bytes, including at a UTF-8 boundary.
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', data));
  const digest = btoa(String.fromCharCode(...hash));
  await statement(db, `INSERT INTO workbench_upload_parts(upload_id,part,digest,text_state)
    SELECT id,?2,?3,?4 FROM workbench_uploads WHERE id=?1 AND multipart_id IS NOT NULL
    ON CONFLICT(upload_id,part) DO NOTHING`, row.id, part, digest, JSON.stringify(state)).run();
  const saved = await one(db, 'SELECT etag,digest FROM workbench_upload_parts WHERE upload_id=?1 AND part=?2', row.id, part);
  if (saved?.digest !== digest) return conflict();
  if (!saved.etag) {
    const session = env.BUCKET.resumeMultipartUpload(row.object_key, row.multipart_id);
    const result = await session.uploadPart(part, data);
    const marked = await statement(db, 'UPDATE workbench_upload_parts SET etag=?3 WHERE upload_id=?1 AND part=?2',
      row.id, part, result.etag).run();
    if (!marked.meta.changes) return conflict();
  }
  // A retry of a lost last PUT must verify the same bytes, then resume
  // completion even if R2 already confirmed the part.
  if (part === count && params.get('finish') === '1') return finish(env, row);
  return json({ ok: true });
}

// Provide the random reads used by the same ZIP/Office validator as small
// attachments. A single read-ahead window covers many neighbouring records.
function remoteFile(bucket, row) {
  const size = row.size;
  const window = /^(image|audio|video)\//.test(row.mime) || row.mime === 'application/pdf'
    ? Math.min(size, 2048) : 4 * 1024 * 1024;
  let buffer, offset;
  async function read(start, length) {
    if (!buffer || start < offset || start + length > offset + buffer.length) {
      offset = start;
      const requested = Math.min(size - start, Math.max(length, window));
      try {
        const object = await bucket.get(row.object_key, { range: { offset, length: requested } });
        if (object?.size !== size) throw unavailable();
        buffer = new Uint8Array(await new Response(object.body).arrayBuffer());
        if (buffer.length !== requested) throw unavailable();
      } catch { throw unavailable(); }
    }
    return buffer.slice(start - offset, start - offset + length);
  }
  return {
    size,
    slice(start, end = size) {
      start = start < 0 ? Math.max(0, start + size) : Math.min(size, start);
      end = Math.max(start, Math.min(size, end));
      return {
        async arrayBuffer() {
          if (end === start) return new ArrayBuffer(0);
          if (end - start > PART_SIZE) throw new Error('Invalid archive record');
          return (await read(start, end - start)).buffer;
        },
        stream() {
          let cursor = start;
          return new ReadableStream({
            async pull(controller) {
              if (cursor >= end) return controller.close();
              const block = await read(cursor, Math.min(65536, end - cursor));
              cursor += block.length;
              controller.enqueue(block);
            }
          });
        }
      };
    }
  };
}

async function revoke(env, row) {
  const saved = await statement(env.DB, 'UPDATE workbench_cleanup SET due_ms=0,staging=0 WHERE object_key=?1',
    row.object_key).run();
  if (!saved.meta.changes) return missing();
  await cleanup(env).catch(() => {});
  return json({ ok: true });
}

async function finish(env, row) {
  if (row.ready) return json({ ok: true, ready: true });
  const db = env.DB;
  if (row.multipart_id) {
    const { results: parts } = await statement(db, `SELECT part AS partNumber,etag FROM workbench_upload_parts
      WHERE upload_id=?1 AND etag IS NOT NULL ORDER BY part`, row.id).all();
    if (parts.length !== Math.ceil(row.size / PART_SIZE)) return conflict();
    const session = env.BUCKET.resumeMultipartUpload(row.object_key, row.multipart_id);
    try {
      const result = await session.complete(parts);
      if (result.size !== row.size) throw unavailable();
    } catch {
      // A timeout can hide a successful completion. Only this random key and
      // its expected full length can confirm a previous commit.
      const probe = await env.BUCKET.get(row.object_key, { range: { offset: 0, length: 1 } });
      if (!probe || probe.size !== row.size) return unavailable();
      await probe.body.cancel();
    }
    await statement(db, 'UPDATE workbench_uploads SET multipart_id=NULL WHERE id=?1', row.id).run();
  }
  const checked = await validateContent(row, remoteFile(env.BUCKET, row), true);
  if (checked.error) {
    if (checked.status < 500) await revoke(env, row);
    return bad(checked.error, checked.status);
  }
  const saved = await statement(db, `UPDATE workbench_uploads SET ready=1 WHERE id=?1 AND object_key IN
    (SELECT object_key FROM workbench_cleanup WHERE object_key=?2 AND staging=1 AND due_ms>?3)`,
    row.id, row.object_key, Date.now()).run();
  return saved.meta.changes ? json({ ok: true, ready: true }) : conflict();
}

export async function upload({ env, request }, parts, userId, jobId = null) {
  const [, id] = parts;
  const method = request.method;
  if (!jobId && method !== 'DELETE' && !(await service(env)).online) return offline();
  if (method === 'POST' && parts.length === 1) {
    return begin(env, await readBody(request, false), userId, jobId);
  }
  if (parts.length !== 2 || !uuid(id)) return missing();
  const row = await one(env.DB, `SELECT u.* FROM workbench_uploads u JOIN workbench_cleanup c
    ON c.object_key=u.object_key WHERE u.id=?1 AND u.user_id=?2 AND u.job_id IS ?3
    AND c.staging=1 AND c.due_ms>?4`, id, userId, jobId, Date.now());
  if (!row) return missing();
  if (!jobId && method === 'GET') {
    const { results } = await statement(env.DB, `SELECT part,digest FROM workbench_upload_parts
      WHERE upload_id=?1 AND etag IS NOT NULL ORDER BY part`, id).all();
    return json({ ok:true, ready:!!row.ready, size:row.size, name:row.name, step:PART_SIZE, parts:results });
  }
  if (method === 'DELETE') return revoke(env, row);
  if (method === 'PUT') return putPart(env, row, request);
  if (method !== 'POST') return missing();
  await readBody(request, false);
  return finish(env, row);
}
