import { json, randomToken, sameSecret, sha256Hex } from '../../_shared.js';
import { upload } from './_uploads.js';
import { promote } from './_followups.js';
import { hasPreview, officeWorker } from './_office.js';
import { rates } from './_pricing.js';
import { pointBudget, recordUsage } from './_quota.js';
import { activity, confirm, signals, packActivity } from './_live.js';
import { recordAnswers, validAnswerReceipt, workerQuestion } from './_questions.js';
import {
  attachments, bad, cleanup, download, expire, history, missing, missingProgressTable, offline, one, readBody,
  service, statement, storeFiles, uuid, validText
} from './_store.js';

const LEASE = 90000;
const CONTEXT_TURNS = 12;
const CAPACITIES = [1, 2, 4, 8];
const lost = () => bad('任务已失效。', 409);
const current = `id=?1 AND lease_hash=?2 AND status='running' AND lease_until>?3
  AND EXISTS(SELECT 1 FROM users u WHERE u.id=workbench_jobs.user_id AND u.enabled=1)`;

async function identity(id, lease) {
  if (!uuid(id) || typeof lease !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(lease)) throw lost();
  return [id, await sha256Hex(lease)];
}

const modelId = value => typeof value === 'string' && value !== 'default' && /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(value);
const effortId = value => typeof value === 'string' && value !== 'default' && /^[a-z][a-z0-9_-]{0,31}$/.test(value);

function validCatalog(catalog) {
  if (!Array.isArray(catalog) || catalog.length > 128) return false;
  const ids = new Set();
  let defaults = 0;
  for (const item of catalog) {
    if (!item || typeof item !== 'object' || Object.keys(item).length !== 5) return false;
    const { id, name, efforts, default_effort, is_default } = item;
    if (!modelId(id) || ids.has(id) || typeof is_default !== 'boolean' ||
        typeof name !== 'string' || !name || name !== name.trim() || Array.from(name).length > 100 ||
        /[^\p{L}\p{M}\p{N}\p{P}\p{S} ]/u.test(name) ||
        !Array.isArray(efforts) || efforts.length > 16 || !efforts.every(effortId) ||
        new Set(efforts).size !== efforts.length ||
        (efforts.length ? !efforts.includes(default_effort) : default_effort !== 'default')) return false;
    ids.add(id);
    if (is_default) defaults++;
  }
  return !catalog.length || defaults === 1;
}

async function heartbeat(env, body, demo) {
  if (body.demo !== demo || typeof body.ready !== 'boolean') return bad('执行模式不匹配。', 403);
  const { parallel = 2, max_parallel = parallel } = body;
  if (!CAPACITIES.includes(parallel) || !CAPACITIES.includes(max_parallel) || max_parallel < parallel) {
    return bad('并行任务数量无效。');
  }
  const catalog = body.catalog;
  if (catalog !== undefined && !validCatalog(catalog)) return bad('可用模型和推理强度清单无效。');
  const models = catalog?.map(item => item.id) ?? body.models ?? [];
  if (!catalog && (!Array.isArray(models) || models.length > 32 || new Set(models).size !== models.length ||
      !models.every(modelId))) return bad('可用模型清单无效。');
  const db = env.DB;
  const now = Date.now();
  // One store belongs to one mode. A test worker can never pick up real jobs.
  let saved, capacity = max_parallel;
  const priced = body.metered === true && body.points === true &&
    catalog?.some(item => item.is_default && Object.hasOwn(rates, item.id));
  const save = (extended, branch = false) => statement(db, `INSERT INTO workbench_service(singleton,ready,demo,seen_ms,models,catalog${extended ? ',parallel' : ''}${branch ? ',branch_ms' : ''})
    VALUES(1,?1,?2,?3,?4,?5${extended ? ',?7' : ''}${branch ? ',?3' : ''})
    ON CONFLICT(singleton) DO UPDATE SET ready=excluded.ready,seen_ms=excluded.seen_ms,
      models=CASE WHEN ?6 THEN excluded.models ELSE workbench_service.models END,
      catalog=CASE WHEN ?6 THEN excluded.catalog ELSE workbench_service.catalog END
      ${extended ? ',parallel=excluded.parallel' : ''}
      ${branch ? ',branch_ms=excluded.branch_ms' : ''}
    WHERE workbench_service.demo=excluded.demo`,
    Number(Boolean(body.ready && (demo || priced) && catalog?.length !== 0)), Number(demo), now, JSON.stringify(models),
    catalog ? JSON.stringify(catalog) : null, Number(body.ready), ...(extended ? [capacity] : [])).run();
  try {
    saved = await save(true, body.branch === true && body.ready);
  } catch (error) {
    // A rolling upgrade may still be serving the 0017 or pre-0017 schema.
    if (capacity === 8 && /CHECK constraint failed: parallel IN \(1,2,4\)/i.test(String(error))) {
      capacity = 4;
      saved = await save(true);
    } else if (/table workbench_service has no column named branch_ms\b/i.test(String(error))) {
      saved = await save(true);
    } else if (/table workbench_service has no column named parallel\b/i.test(String(error))) {
      capacity = Math.min(capacity, 2);
      saved = await save(false);
    } else throw error;
  }
  if (!saved.meta.changes) return bad('执行模式与存储不匹配。', 403);
  await cleanup(env);
  await statement(db, 'DELETE FROM workbench_deleted_requests WHERE deleted_ms<?1', now - 86400000).run();
  const preview = body.office && body.ready && await hasPreview(db).catch(() => false);
  return json({ ok: true, parallel: capacity, ...(preview && { preview: true }) });
}

// Files are immutable and a chat can have only one unfinished job. Counting
// through the saved turn detects removals even after a newer turn adds files.
const nativeFileCount = `(SELECT count(*) FROM workbench_jobs older
  JOIN workbench_files f ON f.job_id=older.id
  WHERE older.thread_id=workbench_jobs.thread_id AND older.seq<=workbench_jobs.seq)`;
const nativeScope = row => sha256Hex(JSON.stringify(['workbench/native', row.user_id, row.thread_id]));

async function branchContext(db, job) {
  if (!('branch_from' in job)) return {};
  if (!job.branch_from) {
    const inherited = await one(db, `SELECT 1 FROM workbench_jobs WHERE thread_id=?1 AND branch_from IS NOT NULL`, job.thread_id);
    return inherited ? { branch_chat: true } : {};
  }
  const source = await one(db, `SELECT s.thread_id,s.user_id,s.status,
      (SELECT count(*) FROM workbench_jobs WHERE thread_id=s.thread_id AND seq<s.seq) AS position,
      (SELECT count(*) FROM workbench_jobs WHERE thread_id=s.thread_id) AS turns,
      (SELECT id FROM workbench_jobs WHERE thread_id=s.thread_id ORDER BY seq DESC LIMIT 1) AS head,
      (SELECT id FROM workbench_jobs WHERE thread_id=s.thread_id AND seq<s.seq ORDER BY seq DESC LIMIT 1) AS prior
    FROM workbench_jobs s WHERE s.id=?1 AND s.user_id=?2`, job.branch_from, job.user_id);
  if (!source) return { branch: { missing: true } };
  const { user_id, ...point } = source;
  // Only the immutable copied prefix, never later turns of the source, is a
  // recovery source if an interrupted or failed turn has no native cut.
  const prefix = await one(db, `SELECT count(*) AS n, count(DISTINCT s.seq) AS copies
    FROM workbench_jobs j LEFT JOIN workbench_jobs s ON s.seq=j.copied_from
      AND s.user_id=j.user_id AND s.thread_id=?4 AND s.seq<(SELECT seq FROM workbench_jobs WHERE id=?5)
    WHERE j.thread_id=?1 AND j.user_id=?2 AND j.seq<?3`,job.thread_id,job.user_id,job.seq,point.thread_id,job.branch_from);
  return { branch: { ...point, scope: await nativeScope(source), job_id: job.branch_from,
    verified_prefix: prefix.n === point.position && prefix.copies === prefix.n } };
}

async function nativeCheck(db, { entries, retain_running, workspace, stopped }) {
  if (!Array.isArray(entries) || entries.length > 32 || !entries.every(e =>
    uuid(e?.thread_id) && uuid(e.job_id) && Number.isSafeInteger(e.files) && e.files >= 0 &&
    typeof e.scope === 'string' && /^[a-f0-9]{64}$/.test(e.scope)) ||
    new Set(entries.map(e => e.job_id)).size !== entries.length) return bad('会话核对清单无效。');
  const stop = stopped === true ? ",EXISTS(SELECT 1 FROM workbench_signals s WHERE s.job_id=workbench_jobs.id AND s.kind='stop' AND s.outcome='accepted') AS stopped" : '';
  const { results } = await statement(db, `SELECT id, user_id, thread_id, status, ${nativeFileCount} AS files${stop}
    FROM workbench_jobs WHERE status IN ('completed','running','failed') AND id IN (SELECT value FROM json_each(?1))`,
    JSON.stringify(entries.map(e => e.job_id))).all();
  const jobs = new Map(results.map(row => [row.id, row]));
  const keep = [];
  for (const entry of entries) {
    const row = jobs.get(entry.job_id);
    if (row?.thread_id === entry.thread_id &&
        (row.status === 'running' ? retain_running === true :
          (stopped === true ? row.status === 'failed' && row.stopped : row.status === 'completed' || workspace === true)
          && row.files === entry.files) &&
        await nativeScope(row) === entry.scope) keep.push(row.id);
  }
  return json({ ok: true, keep });
}

// A resumed official thread already holds the transcript. Keep the same
// chronological attachment numbering as history(), including text-only turns.
// A cold recovery can still page the entire prefix under this exact lease.
async function nativeManifest(db, row) {
  const files = [];
  let after = 0;
  const turns = new Map();
  for (;;) {
    const {results} = await statement(db, `WITH positions AS (
        SELECT id,seq,status,row_number() OVER (ORDER BY seq) AS turn FROM workbench_jobs
        WHERE thread_id=?1 AND user_id=?2 AND seq<=?3
      ) SELECT f.rowid AS pos,p.seq,p.turn,p.status,f.role,f.id,f.name,f.mime,f.size
      FROM positions p JOIN workbench_files f ON f.job_id=p.id
      WHERE f.rowid>?4 ORDER BY f.rowid LIMIT 1000`,
      row.thread_id, row.user_id, row.seq, after).all();
    for (const {pos,seq,turn,status,role,...file} of results) {
      after = pos;
      if (seq === row.seq) {
        files.push(file);
        continue;
      }
      const number = 2*turn - Number(role === 'user');
      if (!turns.has(number)) turns.set(number, {number,role,files:[],
        ...(status==='failed' && role==='assistant' && {system_status:true})});
      turns.get(number).files.push(file);
    }
    if (results.length < 1000) break;
  }
  const manifest = [...turns.values()].sort((a,b) => a.number-b.number);
  return {messages:[{id:row.id+'-user',role:'user',content:row.content,files}], manifest};
}

async function claim(env, { parallel = 1, native = false, wait, manifest }) {
  if (!CAPACITIES.includes(parallel)) return bad('并行任务数量无效。');
  const db = env.DB;
  // A persistent native worker can wait within one HTTP request. Only repeat
  // the read, never the non-idempotent assignment. Older clients poll as usual.
  const interval = native === true && (wait === 'active' ? 140 : wait === 'idle' ? 400 : 0);
  const deadline = Date.now() + 2000;
  let state;
  for (;;) {
    state = await service(env, { worker: true });
    if (!state.online) return offline();
    if (state.overdue) await expire(db);
    if (state.waiting && await promote(db)) break;
    if (state.queued) break;
    if (!interval) return json({ job: null });
    await new Promise(resolve => setTimeout(resolve, interval));
    if (Date.now() >= deadline) return json({ job: null, waited: true });
  }
  const now = Date.now();
  const lease = randomToken();
  const hash = await sha256Hex(lease);
  // Count only active leases and rank only queued chats. Pick the least
  // represented teacher, then the oldest request, inside the same write.
  // Before 0016, OR IGNORE leaves a conflicting second job queued.
  // Older databases have no turn_options. Return only the explicit fields
  // below to the client, even though RETURNING reads the full assigned row.
  const row = await one(db, `UPDATE OR IGNORE workbench_jobs
    SET status='running',started_ms=?1,lease_until=?2,lease_hash=?3
    WHERE seq=(
      SELECT j.seq FROM workbench_jobs j JOIN users u ON u.id=j.user_id
      WHERE j.status IN ('queued','running') AND j.status='queued' AND u.enabled=1
      ORDER BY (SELECT count(*) FROM workbench_jobs r
                WHERE r.user_id=j.user_id AND r.status='running'), j.seq LIMIT 1
    )
    AND status='queued' AND (SELECT count(*) FROM workbench_jobs WHERE status='running')<?4 RETURNING *`,
    now, now + LEASE, hash, Math.min(parallel, state.parallel));
  if (!row) return json({ job: null });
  const project = native === true && 'receipt' in row ? `,(SELECT p.instructions FROM workbench_threads t
    JOIN workbench_projects p ON p.id=t.project_id AND p.user_id=t.user_id
    WHERE t.id=workbench_jobs.thread_id AND t.user_id=workbench_jobs.user_id) AS instructions` : '';
  const compact = native === true && manifest === true && 'receipt' in row;
  const prior = compact ? `,(SELECT j.id FROM workbench_jobs j WHERE j.thread_id=workbench_jobs.thread_id
    AND j.user_id=workbench_jobs.user_id AND j.seq<workbench_jobs.seq ORDER BY j.seq DESC LIMIT 1) AS prior` : '';
  const page = compact ? await nativeManifest(db, row)
    : await history(db, row.thread_id, row.seq + 1, CONTEXT_TURNS, true);
  const {messages} = page;
  const active = await one(db, `SELECT ${native === true ? nativeFileCount : '1'} AS files${project}${prior}
    FROM workbench_jobs WHERE ${current}`, row.id, hash, Date.now());
  if (!active || messages.at(-1)?.id !== row.id + '-user') return lost();
  const next_cursor = compact ? (active.prior ? String(row.seq) : null) : page.next_cursor;
  if (compact && page.manifest.reduce((n,m)=>n+m.files.length,messages[0].files.length) !== active.files) return lost();
  // Original branch inputs are attached to the new question itself.
  if (parallel > 1) {
    for (const message of messages.slice(0, -1)) {
      if (message.files.length) message.defer_files = true;
    }
  }
  return json({ job: { id: row.id, lease, thread_id: row.thread_id, model: row.model, effort: row.effort, messages, next_cursor,
    ...(compact && {native_prior:active.prior, native_manifest:page.manifest}),
    ...await branchContext(db, row),
    ...(active.instructions && { project_instructions: active.instructions }),
    ...(row.point_rate && { point_rates: { ...rates, [row.model]: row.point_rate } }),
    ...(native === true && 'receipt' in row && { live: true }),
    ...(native === true && { native_scope: await nativeScope(row), native_files: active.files }),
    ...(native === true && env.WORKBENCH_DEMO === '1' && { native_request_id: row.request_id }),
    ...(native === true && row.selected_files && { selected_files: JSON.parse(row.selected_files) }),
    ...(row.turn_options && { options: JSON.parse(row.turn_options) }) } });
}

// Older pages and file versions are scoped to the active job. Neither the
// browser nor the model can choose an account or an arbitrary conversation.
async function priorMessages(db, body) {
  const [id, hash] = await identity(body.id, body.lease);
  const cursor = Number(body.cursor);
  if (!Number.isSafeInteger(cursor) || cursor < 1) return bad('历史位置无效。');
  const job = await one(db, `SELECT thread_id,seq FROM workbench_jobs WHERE ${current}`, id, hash, Date.now());
  if (!job || cursor > job.seq) return lost();
  const page = await history(db, job.thread_id, cursor, CONTEXT_TURNS, true);
  if (!await one(db, `SELECT 1 FROM workbench_jobs WHERE ${current}`, id, hash, Date.now())) return lost();
  return json({ ok: true, ...page });
}

const stages = new Set([
  '正在处理','正在接收附件','正在恢复传输','正在阅读附件','正在查找资料','正在生成图片','正在制作文件','正在检查成品','正在计算','正在核对','正在回答'
]);

async function progress(db, body) {
  const [id, hash] = await identity(body.id, body.lease);
  const { revision, stage, text, snapshot, base } = body;
  const delta = base !== undefined;
  const live = body.activity !== undefined;
  const reuse = snapshot !== undefined;
  const summary = live ? activity(body.activity) : null;
  if ((delta && (live || reuse || !Number.isSafeInteger(base) || base<1 || base>=revision)) ||
      (reuse && (live || !uuid(snapshot))) ||
      (body.frame !== undefined && (!live || !validText(body.frame, 140000) || !/^[A-Za-z0-9+/]+=*$/.test(body.frame))) ||
      Object.keys(body).length !== 5 + Number(body.usage !== undefined) + Number(live || reuse || delta) + Number(body.frame !== undefined) ||
      !Number.isSafeInteger(revision) || revision < 1 ||
      !stages.has(stage) || !validText(text, live ? Infinity : 60000)) return bad('处理进度无效。');
  // Authorize and replace in one statement. A delayed upload cannot overwrite
  // a newer snapshot, extend the lease or resurrect a completed job.
  try {
    const now = Date.now();
    const packed = packActivity(db, id, summary, text, body.frame);
    // A text-only update may name only this lease's current, draft-free
    // event set. Never resolve a snapshot by ID outside the assigned job.
    // Append only to the exact acknowledged single-row draft. A lost
    // response or changed base requires a new full snapshot, never a replay.
    const update = delta ? statement(db, `UPDATE workbench_progress SET revision=?4,stage=?5,text=text||?6
      WHERE job_id=?1 AND revision=?7 AND length(text)+length(?6)<=60000
      AND EXISTS(SELECT 1 FROM workbench_jobs WHERE ${current} AND activity IS NOT NULL
        AND coalesce(json_extract(activity,'$.draft'),0)=0)`, id, hash, now, revision, stage, text, base)
      : reuse ? statement(db, `UPDATE workbench_progress SET revision=?4,stage=?5,text=?6
      WHERE job_id=?1 AND revision<?4 AND EXISTS(SELECT 1 FROM workbench_jobs WHERE ${current}
        AND json_extract(activity,'$.snapshot')=?7 AND json_extract(activity,'$.draft')=0)`,
      id, hash, now, revision, stage, text, snapshot)
      : statement(db, `INSERT INTO workbench_progress(job_id,revision,stage,text${live ? ',frame' : ''})
      SELECT id,?4,?5,?6${live ? ',?7' : ''} FROM workbench_jobs WHERE ${current}
      ON CONFLICT(job_id) DO UPDATE SET revision=excluded.revision,stage=excluded.stage,text=excluded.text
        ${live ? ',frame=excluded.frame' : ''}
      WHERE excluded.revision>workbench_progress.revision`, id, hash, now, revision, stage, packed.text,
      ...(live ? [body.frame ?? null] : []));
    const ops = [update];
    if (live) {
      ops.push(statement(db, `UPDATE workbench_jobs SET activity=?5 WHERE ${current}
        AND EXISTS(SELECT 1 FROM workbench_progress WHERE job_id=?1 AND revision=?4) AND changes()>0`,
        id, hash, now, revision, packed.raw), ...packed.writes);
    }
    if (body.usage !== undefined) ops.push(recordUsage(db, id, hash, now, current, body.usage, false));
    const saved = ops.length === 1 ? await update.run() : (await db.batch(ops))[0];
    if (saved.meta.changes) {
      const savedSnapshot = snapshot ?? packed.snapshot;
      const ack = {ok:true, snapshot:savedSnapshot, ...((delta || live || reuse) && text.length<=60000 && {base:revision})};
      if (body.usage === undefined) return json(ack);
      const active = await pointBudget(db, id, hash, current);
      return active ? json({ ...ack, ...active }) : lost();
    }
  } catch (error) {
    if (!missingProgressTable(error)) throw error;
  }
  // A stale revision is harmless. Reject a lost lease even on an older DB.
  return await one(db, `SELECT 1 FROM workbench_jobs WHERE ${current}`, id, hash, Date.now())
    ? json({ ok: true, ...((reuse || delta) && {resync:true}) }) : lost();
}

async function renew(db, body, demo) {
  const [id, hash] = await identity(body.id, body.lease);
  const now = Date.now();
  // The download and heartbeat threads may renew concurrently. A delayed
  // earlier request must not shorten a lease already extended by a newer one.
  const extend = statement(db, `UPDATE workbench_jobs SET lease_until=MAX(lease_until,?4)
    WHERE ${current}`, id, hash, now, now + LEASE);
  const r = body.usage === undefined ? await extend.run()
    : (await db.batch([extend, recordUsage(db, id, hash, now, current, body.usage, false)]))[0];
  if (!r.meta.changes) return lost();
  if (demo && body.usage === undefined && !body.points) return json({ ok: true });
  const active = await pointBudget(db, id, hash, current);
  return active ? json({ ok: true, ...active }) : lost();
}

async function viewedImage(env, request) {
  const [id, hash] = await identity(request.headers.get('X-Job-Id'), request.headers.get('X-Job-Lease'));
  const db = env.DB;
  if (!await one(db, `SELECT 1 FROM workbench_jobs WHERE ${current}`, id, hash, Date.now())) return lost();
  const jpeg = new Uint8Array(await request.arrayBuffer());
  if (jpeg.length < 5 || jpeg[0] !== 255 || jpeg[1] !== 216 || jpeg[2] !== 255 ||
      jpeg.at(-2) !== 255 || jpeg.at(-1) !== 217) return bad('图像预览无效。');
  // Stage before writing to R2. Recheck the lease when attaching the preview.
  const previewId = crypto.randomUUID(), key = 'workbench/viewed/' + previewId;
  await statement(db, 'INSERT INTO workbench_cleanup(object_key,due_ms,staging) VALUES(?1,?2,1)',
    key, Date.now() + 3600000).run();
  await env.BUCKET.put(key, jpeg);
  const saved = await statement(db, `INSERT INTO workbench_viewed_images(job_id,preview_id,object_key,size)
    SELECT id,?4,?5,?6 FROM workbench_jobs WHERE ${current}`, id, hash, Date.now(), previewId, key, jpeg.length).run();
  if (saved.meta.changes) return json({ ok:true, previewId });
  await statement(db, 'UPDATE workbench_cleanup SET due_ms=0 WHERE object_key=?1', key).run();
  return lost();
}

async function workerFile(env, request, fileId) {
  const [id, hash] = await identity(request.headers.get('X-Job-Id'), request.headers.get('X-Job-Lease'));
  const file = await one(env.DB, `SELECT f.* FROM workbench_files f
    JOIN workbench_jobs j ON j.id=f.job_id
    JOIN (SELECT thread_id,seq FROM workbench_jobs WHERE ${current}) active
      ON j.thread_id=active.thread_id AND j.seq<=active.seq WHERE f.id=?4`, id, hash, Date.now(), fileId);
  return file ? download(env, file, { workerRequest: request }) : lost();
}

async function result(env, form) {
  const db = env.DB;
  const [id, hash] = await identity(form.get('id'), form.get('lease'));
  const prior = () => one(db, 'SELECT result_id,lease_until,user_id FROM workbench_jobs WHERE id=?1 AND lease_hash=?2', id, hash);
  const partial = form.get('partial') === '1' && form.get('status') === 'completed';
  const receipt = async () => json({ ok: true, ...(partial && await one(db,
    "SELECT count(*) AS delivered FROM workbench_files WHERE job_id=?1 AND role='assistant'", id)) });
  const row = await prior();
  if (row?.result_id) return receipt();
  if (!row || row.lease_until <= Date.now()) return lost();
  const status = form.get('status');
  const content = form.get('content');
  if (!['completed', 'failed'].includes(status) || typeof content !== 'string' || content.includes('\0') || (status === 'failed' && !content.trim())) {
    return bad('结果格式不正确。');
  }
  if (status === 'failed' && (form.has('files') || form.has('upload_ids'))) return bad('失败任务不能携带文件。');
  let usage;
  if (form.has('usage') || env.WORKBENCH_DEMO !== '1') {
    const raw = form.get('usage');
    if (typeof raw !== 'string' || raw.length > 1024 || form.getAll('usage').length !== 1) return bad('任务用量无效。');
    try { usage = JSON.parse(raw); } catch { return bad('任务用量无效。'); }
    if (!usage || (status === 'completed' && usage.tokens === 0)) return bad('任务用量无效。');
  }
  const live = form.has('activity');
  let summary = live ? activity(form.get('activity')) : null;
  let ack, answers, sources;
  try {
    ack = JSON.parse(form.get('ack') || '[]');
    answers = JSON.parse(form.get('answer_ack') || '[]');
    sources = JSON.parse(form.get('sources') || '{}');
    if (!sources || Array.isArray(sources) || typeof sources !== 'object' ||
        !Object.entries(sources).every(([path, file]) => /^in\/\d{6,}\.[a-z0-9]+$/.test(path) && uuid(file))) throw new Error();
    if (!Array.isArray(answers) || !answers.every(validAnswerReceipt)) throw new Error();
  } catch { return bad('操作回执无效。'); }
  const rejected = [];
  const files = await attachments(form, env, row.user_id, id, partial ? rejected : null);
  const publicResult = summary && JSON.parse(summary);
  if (!content.trim() && !files.length && !publicResult?.original?.trim() && !publicResult?.steps?.some(s => s.kind === 'question')) {
    return bad('结果缺少正文、附件或追问。');
  }
  if (rejected.length && summary) {
    const view = publicResult;
    for (const name of rejected) view.steps.push({ agent: 0, kind: 'delivery', state: 'failed', title: name + ' · 未通过网站文件校验' });
    summary = JSON.stringify(view);
  }
  // Unique per upload attempt. A concurrent retry that loses the conditional
  // UPDATE cannot attach its own files to the winner's answer.
  const marker = crypto.randomUUID();
  // SQLite length() counts Unicode scalars, as does a Unicode-mode regex.
  const chunks = content.match(/[^]{1,60000}/gu) || [''];
  const packed = packActivity(db, id, summary);
  const saved = await storeFiles(env, files, id, 'assistant', () => {
    const now = Date.now();
    const finish = statement(db, `UPDATE workbench_jobs SET status=?4,reply=?5,updated_ms=?3,result_id=?6,lease_until=NULL
      ${live ? ',activity=?7' : ''} WHERE ${current}`, id, hash, now, status, chunks[0], marker, ...(live ? [packed.raw] : []));
    const ops = usage ? [recordUsage(db, id, hash, now, current, usage, true)] : [];
    if (ack.length) ops.push(confirm(db, id, hash, now, current, ack));
    if (answers.length) ops.push(recordAnswers(db, id, hash, now, current, answers));
    ops.push(finish, ...packed.writes);
    if (Object.keys(sources).length) {
      ops.push(statement(db, `INSERT INTO workbench_sources(job_id,path,object_key)
        SELECT j.id,a.key,f.object_key FROM workbench_jobs j CROSS JOIN json_each(?3) a
        JOIN workbench_files f ON f.id=a.value JOIN workbench_jobs origin ON origin.id=f.job_id
        WHERE j.id=?1 AND j.result_id=?2 AND origin.user_id=j.user_id AND origin.thread_id=j.thread_id
          AND origin.seq<=j.seq AND (origin.seq<j.seq OR f.role='user')`, id, marker, JSON.stringify(sources)));
    }
    for (let pos = 1; pos < chunks.length; pos += 4) {
      ops.push(statement(db, `INSERT INTO workbench_reply_parts(job_id,part,content)
        SELECT j.id,?3+a.key,a.value FROM workbench_jobs j CROSS JOIN json_each(?4) a
        WHERE j.id=?1 AND j.result_id=?2 ORDER BY a.key`, id, marker, pos, JSON.stringify(chunks.slice(pos,pos+4))));
    }
    return ops;
  }, marker);
  return saved[Number(!!usage) + Number(!!ack.length) + Number(!!answers.length)].meta.changes || (await prior())?.result_id ? receipt() : lost();
}

export async function worker(context, parts) {
  const { request, env } = context;
  const key = env.WORKBENCH_WORKER_KEY;
  if (typeof key !== 'string' || key.length < 32 ||
      !await sameSecret(request.headers.get('X-Workbench-Key') || '', key)) return bad('工作程序身份无效。', 401);
  const demo = env.WORKBENCH_DEMO === '1';
  if (!env.BUCKET || (!demo && env.WORKBENCH_ENABLED !== '1')) return offline();
  const [type, id] = parts;
  if (type === 'office') return officeWorker(context, parts);
  if (type === 'uploads' && (parts.length === 1 || (parts.length === 2 && uuid(id)))) {
    const [jobId, hash] = await identity(request.headers.get('X-Job-Id'), request.headers.get('X-Job-Lease'));
    const row = await one(env.DB, `SELECT user_id FROM workbench_jobs WHERE ${current}`, jobId, hash, Date.now());
    return row ? upload(context, parts, row.user_id, jobId) : lost();
  }
  if (request.method === 'GET' && parts.length === 2 && type === 'files' && uuid(id)) return workerFile(env, request, id);
  if (request.method === 'PUT' && parts.length === 1 && type === 'viewed-images') return viewedImage(env, request);
  if (request.method !== 'POST' || parts.length !== 1) return missing();
  if (type === 'result') return result(env, await readBody(request, true, Infinity));
  if (type === 'signals') {
    const body = await readBody(request, false, 65536);
    return signals(env.DB, await identity(body.id, body.lease), current, body.ack);
  }
  if (type === 'question') {
    // Ten questions, each with ten labelled descriptions, including JSON escapes.
    const body = await readBody(request, false, 960000 + 8192);
    return workerQuestion(env.DB, body, await identity(body.id, body.lease), current);
  }
  if (type === 'live-progress') return progress(env.DB, await readBody(request, false, Infinity));
  if (type === 'progress') return progress(env.DB, await readBody(request, false, 360000 + 1024));
  if (type === 'heartbeat') return heartbeat(env, await readBody(request, false, 320 * 1024), demo);
  if (type === 'native-check') return nativeCheck(env.DB, await readBody(request, false, 16 * 1024));
  const body = await readBody(request, false);
  if (type === 'claim') return claim(env, body);
  if (type === 'history') return priorMessages(env.DB, body);
  if (type === 'renew') return renew(env.DB, body, demo);
  return missing();
}
