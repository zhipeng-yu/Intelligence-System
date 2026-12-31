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

// Fetch by authorized job IDs instead of aggregating all signals into one
// SQLite cell. A page boundary is a transfer detail, never a history cutoff.
export async function readSignals(db, rows) {
  if (!rows.length) return;
  const lists = new Map(rows.map(row => [row.id, row.signals = []]));
  let cursor = 0;
  for (;;) {
    const {results} = await statement(db, `SELECT rowid AS pos,job_id,kind,message,outcome,nonce
      FROM workbench_signals WHERE job_id IN (SELECT value FROM json_each(?1)) AND rowid>?2
      ORDER BY rowid LIMIT 16`, JSON.stringify([...lists.keys()]), cursor).all();
    for (const {pos, job_id, ...signal} of results) {
      lists.get(job_id).push(signal);
      cursor = pos;
    }
    if (results.length < 16) return;
  }
}

// Keep common updates in one row. Oversized responses are split on Unicode
// scalar boundaries. All parts commit in the same batch as the guarded swap.
export function packActivity(db, id, raw, text = '', frame = '') {
  // During an answer even a medium command log would otherwise travel
  // to the browser with every character. Keep it once under its snapshot.
  const inline = text ? 4096 : 48000;
  if (!raw || raw.length + frame.length <= inline && text.length <= 60000) return {raw, text, writes:[]};
  const events = raw.match(/[^]{1,60000}/gu);
  const draft = text.length > 60000 ? text.match(/[^]{1,60000}/gu) : [];
  const snapshot = crypto.randomUUID();
  const marker = JSON.stringify({snapshot, parts:events.length, draft:draft.length});
  const writes = [];
  for (const series of [events, draft]) {
    const start = series === events ? 0 : -draft.length;
    for (let i = 0; i < series.length; i += 4) {
      writes.push(statement(db, `INSERT INTO workbench_event_parts(job_id,snapshot,part,content)
        SELECT j.id,?3,?4+a.key,a.value FROM workbench_jobs j CROSS JOIN json_each(?5) a
        WHERE j.id=?1 AND j.activity=?2`, id, marker, snapshot, start+i, JSON.stringify(series.slice(i,i+4))));
    }
  }
  // Only immutable event parts can outlive a draft revision. Negative
  // (draft) parts must always be replaced together with their marker.
  return {raw:marker, text:draft.length ? '' : text, writes, snapshot:draft.length ? undefined : snapshot};
}

export async function unpackActivity(db, row, live = false, known) {
  if (!row.activity?.startsWith('{"snapshot":')) return;
  const {snapshot, parts, draft} = JSON.parse(row.activity);
  if (live && !draft) {
    row.snapshot = snapshot;
    if (snapshot === known) {
      row.activity = null;
      return;
    }
  }
  const events = [], text = [];
  let cursor = live ? -draft : 0;
  while (cursor < parts) {
    const {results} = await statement(db, `SELECT part,content FROM workbench_event_parts
      WHERE job_id=?1 AND snapshot=?2 AND part>=?3 ORDER BY part LIMIT 4`, row.id, snapshot, cursor).all();
    // A concurrent replacement can retire a snapshot. Never acknowledge
    // an incomplete revision or join parts of different revisions.
    if (!results.length) throw bad('进度已更新，请重试。', 503);
    for (const entry of results) {
      if (entry.part !== cursor++) throw bad('进度已更新，请重试。', 503);
      (entry.part < 0 ? text : events).push(entry.content);
    }
  }
  if (text.length) row.text = text.join('');
  row.activity = events.join('');
}

const eventKinds = new Set(['commentary', 'answer', 'signal', 'commandExecution', 'imageView', 'imageGeneration',
  'fileChange', 'webSearch', 'contextCompaction', 'mcpToolCall', 'dynamicToolCall', 'collabAgentToolCall',
  'sleep', 'plan', 'planRevision', 'question', 'delivery', 'notice']);

function publicRow(row) {
  const { title, state, agent, kind } = row;
  const result = {title, state, agent};
  if (!eventKinds.has(kind) || agent && !['planRevision','commentary'].includes(kind)) return result;
  if (kind === 'question' && Array.isArray(row.options)) result.options = row.options.filter(v => validText(v, Infinity));
  if (kind === 'planRevision') {
    if (!Array.isArray(row.rows) || !row.rows.length || !row.rows.every(p => validText(p.title, Infinity) &&
        validText(p.state,24) && p.agent === agent)) throw bad('计划记录无效。');
    result.rows = row.rows.map(({title,state,agent}) => ({title,state,agent}));
  }
  if (!agent && validText(row.detail, Infinity)) result.detail = row.detail;
  result.kind = kind;
  if (Number.isSafeInteger(row.at) && row.at > 0) result.at = row.at;
  if (kind === 'commandExecution') {
    for (const field of ['command', 'output']) {
      if (validText(row[field], Infinity)) result[field] = row[field];
    }
    for (const field of ['exitCode', 'durationMs']) {
      if (Number.isSafeInteger(row[field])) result[field] = row[field];
    }
  }
  if (kind === 'imageView') {
    if (uuid(row.fileId)) result.fileId = row.fileId;
    else if (uuid(row.previewId)) result.previewId = row.previewId;
    else if (row.previewPending === true) result.previewPending = true;
  }
  if (kind === 'signal' && uuid(row.nonce)) result.nonce = row.nonce;
  if (kind === 'answer' && validText(row.quote, 1000)) {
    result.quote = row.quote;
    if (Number.isSafeInteger(row.sentAt) && row.sentAt > 0) result.sentAt = row.sentAt;
  }
  return result;
}

export function activity(raw) {
  if (!validText(raw, Infinity)) throw bad('事件格式无效。');
  try {
    const view = JSON.parse(raw);
    if (['steps','plan','agents'].every(k => Array.isArray(view[k]) && view[k].every(row =>
      validText(row?.title, Infinity) && validText(row.state, 24) && Number.isSafeInteger(row.agent) && row.agent >= 0))) {
      const simple = ({title,state,agent}) => ({title,state,agent});
      return JSON.stringify({ steps:view.steps.map(publicRow), plan:view.plan.map(simple),
        agents:view.agents.map(simple), ...(validText(view.original,Infinity) && {original:view.original}),
        ...(view.thinking === true && {thinking:true}) });
    }
  } catch {}
  throw bad('事件格式无效。');
}
