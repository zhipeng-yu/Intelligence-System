import { json } from '../../_shared.js';
import { EXTENSIONS } from './_files.js';
import { upload } from './_uploads.js';
import { enqueue, followups } from './_followups.js';
import { officePreview } from './_office.js';
import { currentFiles, version } from './_versions.js';
import { rates, SCALE } from './_pricing.js';
import { exhausted, quota, requestUpgrade } from './_quota.js';
import { readSignals, unpackActivity, steer } from './_live.js';
import { missingQuestionsTable, teacherAnswer } from './_questions.js';
import {
  MAX_BYTES, MAX_FILES, active, attachments, bad, cleanup, download, expire, history,
  iso, missing, missingProgressTable, offline, one, readBody, service, statement, storeFiles, uuid, validText
} from './_store.js';

const turns = (extra = '') => `SELECT t.id,t.title,t.pinned,t.project_id,j.seq,j.request_id,j.updated_ms,j.status,j.lease_until${extra} FROM workbench_threads t
  JOIN workbench_jobs j ON j.seq=(SELECT MAX(seq) FROM workbench_jobs WHERE thread_id=t.id)
  WHERE t.user_id=?1`;
const lastTurn = turns();
const railTurn = turns(',t.archived,t.read_seq');
const missingNavigation = error => /no such (table: (?:main\.)?workbench_navigation\b|column: (?:t\.)?(archived|read_seq|reading_position)\b)/i.test(String(error));
const unread = row => !active(row.status) && row.seq > row.read_seq;
const publicStatus = status => active(status) ? 'processing' : status;
const projectView = row => ({ id: row.id, name: row.name, pinned: !!row.pinned });
const threadView = row => ({
  id: row.id, title: row.title, pinned: !!row.pinned, project_id: row.project_id,
  ...(row.archived != null && { archived: !!row.archived, unread: unread(row) }),
  request_id: row.request_id, updated_at: iso(row.updated_ms), status: publicStatus(row.status)
});

function cursor(url) {
  const value = Number(url.searchParams.get('cursor') ?? Number.MAX_SAFE_INTEGER);
  if (!Number.isSafeInteger(value) || value <= 0) throw bad('分页位置无效。');
  return value;
}

// Keep pre-0029 databases usable during rollout. The version changes on
// project/thread edits, new submissions or terminal receipts, never on scroll.
async function navigationVersion(db, userId) {
  try {
    const row = await one(db, `SELECT n.revision,n.seen,
      (SELECT MAX(seq) FROM workbench_jobs WHERE user_id=?1) AS latest,
      (SELECT COUNT(*) FROM workbench_jobs WHERE user_id=?1 AND status IN ('queued','running')) AS pending
      FROM users u LEFT JOIN workbench_navigation n ON n.user_id=u.id WHERE u.id=?1`, userId);
    if (row) return [row.revision || 0, row.seen || 0, row.latest || 0, row.pending].join('.');
  } catch (error) {
    if (!missingNavigation(error)) throw error;
  }
}

async function readThread(db, userId, id) {
  const query = turns(',t.archived,t.read_seq,t.reading_position,t.reading_revision');
  const read = sql => one(db, sql + ' AND t.id=?2', userId, id);
  return read(query).catch(error => {
    if (!missingNavigation(error)) throw error;
    return read(lastTurn);
  });
}

async function list(db, userId, url, navigation = true) {
  const search = (url.searchParams.get('search') || '').trim();
  const archive = url.searchParams.get('archived') === '1';
  const sql = navigation ? railTurn : lastTurn;
  const scope = archive ? ' AND t.archived=1' : !search && navigation ? ' AND t.archived=0' : '';
  if (!validText(search, 200)) return bad('搜索内容过长。');
  // Include the overlap so a search spanning a reply part boundary also matches.
  const continuations = ` OR EXISTS(SELECT 1 FROM workbench_reply_parts p
    LEFT JOIN workbench_reply_parts prev ON prev.job_id=p.job_id AND prev.part=p.part-1
    WHERE p.job_id=m.id AND instr(lower(substr(coalesce(prev.content,m.reply),-length(?3)) || p.content),lower(?3)))`;
  const query = extra => {
    const filter = search ? ` AND (instr(lower(t.title),lower(?3)) OR EXISTS(
      SELECT 1 FROM workbench_jobs m WHERE m.thread_id=t.id AND
      (instr(lower(m.content),lower(?3)) OR instr(lower(m.reply),lower(?3))${extra} OR EXISTS(
        SELECT 1 FROM workbench_files f WHERE f.job_id=m.id AND instr(lower(f.name),lower(?3))))))` : '';
    return statement(db, sql + scope + ' AND j.seq<?2' + filter + ' ORDER BY j.seq DESC LIMIT 31',
      userId, cursor(url), ...(search ? [search] : [])).all();
  };
  const { results } = await query(continuations).catch(error => {
    if (/no such table: (?:main\.)?workbench_reply_parts\b/i.test(String(error))) return query('');
    throw error;
  });
  const page = { threads: results.slice(0, 30).map(threadView), next_cursor: results.length > 30 ? String(results[29].seq) : null };
  if (!archive && !search && !url.searchParams.has('cursor')) {
    const { results: projects } = await statement(db,
      'SELECT id,name,pinned FROM workbench_projects WHERE user_id=?1 ORDER BY pinned DESC,rowid DESC', userId).all();
    const notify = navigation ? " OR (j.seq>t.read_seq AND j.status IN ('completed','failed'))" : '';
    const { results: organized } = await statement(db, sql + ` AND (
      t.pinned=1 OR t.project_id IS NOT NULL OR j.status IN ('queued','running')${notify}
    ) ORDER BY j.seq DESC`, userId).all();
    page.projects = projects.map(projectView);
    page.pinned = organized.filter(row => !row.archived && row.pinned).map(threadView);
    page.grouped = organized.filter(row => !row.archived && row.project_id).map(threadView);
    page.processing = organized.filter(row => !row.archived && active(row.status)).map(threadView);
    if (navigation) {
      page.unread = organized.filter(unread).map(threadView);
      const current = url.searchParams.get('current');
      if (uuid(current)) {
        const row = results.find(r => r.id === current) || organized.find(r => r.id === current) ||
          await one(db, railTurn + ' AND t.id=?2', userId, current);
        page.current = row ? threadView(row) : null;
      }
    }
  }
  return json(page);
}

const hasProject = (db, user, id) => uuid(id) && one(db,
  'SELECT 1 FROM workbench_projects WHERE id=?1 AND user_id=?2', id, user);

function label(value) {
  if (!validText(value, 200) || !value.trim() || Array.from(value.trim()).length > 80 ||
      /[\u0000-\u001f\u007f]/.test(value)) throw bad('请输入 1 到 80 个字符的名称。');
  return value.trim();
}

async function library(db, userId, url) {
  const thread = url.searchParams.get('thread'), project = url.searchParams.get('project');
  if (!!thread === !!project || !uuid(thread || project)) return missing();
  const context = project && await one(db, 'SELECT instructions FROM workbench_projects WHERE id=?1 AND user_id=?2', project, userId);
  if (project && !context) return missing();
  const {results} = url.searchParams.get('current') === '1' ? await currentFiles(db,userId,thread,project,cursor(url))
    : await statement(db, `SELECT f.rowid AS pos,f.id,f.name,f.mime,f.size,f.role,t.id AS thread_id,t.title,
    j.updated_ms FROM workbench_files f JOIN workbench_jobs j ON j.id=f.job_id JOIN workbench_threads t ON t.id=j.thread_id
    WHERE t.user_id=?1 AND t.${thread ? 'id' : 'project_id'}=?2 AND f.rowid<?3 ORDER BY f.rowid DESC LIMIT 51`,
    userId, thread || project, cursor(url)).all();
  return json({ ...context, files:results.slice(0,50), next_cursor: results.length > 50 ? results[49].pos : null });
}

async function project(db, userId, request, id) {
  const method = request.method;
  if (id && !await hasProject(db, userId, id)) return missing();
  if (id && method === 'DELETE') {
    await statement(db, 'DELETE FROM workbench_projects WHERE id=?1 AND user_id=?2', id, userId).run();
    return json({ ok: true });
  }
  if (method !== (id ? 'PATCH' : 'POST')) return missing();
  const data = await readBody(request, false);
  if (!Object.keys(data).length || Object.keys(data).some(k => !['name','pinned'].includes(k)) ||
      ('pinned' in data && typeof data.pinned !== 'boolean')) return bad('项目设置无效。');
  const name = id && !('name' in data) ? null : label(data.name);
  const pinned = 'pinned' in data ? Number(data.pinned) : null;
  const saved = await one(db, id
    ? `UPDATE OR IGNORE workbench_projects SET name=COALESCE(?3,name),pinned=COALESCE(?4,pinned)
       WHERE id=?1 AND user_id=?2 RETURNING id,name,pinned`
    : `INSERT OR IGNORE INTO workbench_projects(id,user_id,name,pinned)
       VALUES(?1,?2,?3,COALESCE(?4,0)) RETURNING id,name,pinned`, id || crypto.randomUUID(), userId, name, pinned);
  if (!saved) return bad('已有同名项目，请换一个名称。', 409);
  return json({ project: projectView(saved) });
}

async function editThread(db, userId, id, request) {
  const data = await readBody(request, false);
  if (!Object.keys(data).length || Object.keys(data).some(k => !['title','project_id','pinned','archived'].includes(k)) ||
      ('archived' in data && typeof data.archived !== 'boolean') ||
      ('pinned' in data && typeof data.pinned !== 'boolean')) return bad('对话设置无效。');
  if ('project_id' in data && data.project_id !== null && !await hasProject(db, userId, data.project_id)) return missing();
  const changes = await statement(db, `UPDATE workbench_threads SET
    title=COALESCE(?3,title), pinned=COALESCE(?4,pinned), project_id=CASE WHEN ?5 THEN ?6 ELSE project_id END
    ${'archived' in data ? ', archived=?7' : ''} WHERE id=?1 AND user_id=?2`, id, userId, 'title' in data ? label(data.title) : null,
    'pinned' in data ? Number(data.pinned) : null, Number('project_id' in data), data.project_id ?? null,
    ...('archived' in data ? [Number(data.archived)] : [])).run();
  if (!changes.meta.changes) return missing();
  const thread = await readThread(db, userId, id);
  return thread ? json({ thread: threadView(thread) }) : missing();
}

async function saveNavigation(db, userId, id, request) {
  const { read, position, revision } = await readBody(request, false);
  if (read !== undefined) {
    if (!uuid(read)) return bad('回执编号无效。');
    // A delayed acknowledgement must never mark a newer answer as read.
    const turn = await one(db, `SELECT seq FROM workbench_jobs WHERE thread_id=?1 AND user_id=?2
      AND request_id=?3 AND status IN ('completed','failed')`, id, userId, read);
    if (!turn) return missing();
    await statement(db, 'UPDATE workbench_threads SET read_seq=?3 WHERE id=?1 AND user_id=?2 AND read_seq<?3',
      id, userId, turn.seq).run();
    return json({ read });
  }
  if (!Number.isSafeInteger(revision) || revision < 0 || !position) return bad('阅读位置无效。');
  let marker = { bottom: true };
  if (position.bottom !== true) {
    const { message, offset, height } = position;
    const match = typeof message === 'string' && /^([a-f0-9-]+)-(user|assistant)$/i.exec(message);
    if (!match || !uuid(match[1]) || !Number.isFinite(offset) || !Number.isFinite(height) || height <= 0) {
      return bad('阅读位置无效。');
    }
    const job = await one(db, 'SELECT reply IS NOT NULL AS answered FROM workbench_jobs WHERE id=?1 AND thread_id=?2 AND user_id=?3',
      match[1], id, userId);
    if (!job || (match[2] === 'assistant' && !job.answered)) return missing();
    marker = { message, offset, height };
  }
  const saved = await one(db, `UPDATE workbench_threads SET reading_position=?3,reading_revision=reading_revision+1
    WHERE id=?1 AND user_id=?2 AND reading_revision=?4 RETURNING reading_revision AS revision`,
    id, userId, JSON.stringify(marker), revision);
  if (saved) return json(saved);
  const latest = await one(db, 'SELECT reading_revision AS revision, reading_position FROM workbench_threads WHERE id=?1 AND user_id=?2', id, userId);
  return latest ? json({ conflict: true, revision: latest.revision, position: JSON.parse(latest.reading_position) }, 409) : missing();
}

async function receipt(db, userId, requestId) {
  const sql = 'SELECT thread_id,request_id,status FROM workbench_jobs WHERE user_id=?1 AND request_id=?2';
  let row;
  try {
    row = await one(db,sql + " UNION ALL SELECT thread_id,request_id,'waiting' FROM workbench_followups WHERE user_id=?1 AND request_id=?2",
      userId,requestId);
  } catch (error) {
    if (!/no such table: (?:main\.)?workbench_followups\b/i.test(error)) throw error;
    row = await one(db,sql,userId,requestId);
  }
  if (row) return json({ ...row, status: publicStatus(row.status) });
  const deleted = await one(db, 'SELECT 1 FROM workbench_deleted_requests WHERE user_id=?1 AND request_id=?2', userId, requestId);
  return deleted ? bad('该请求已删除。', 410) : null;
}

async function progress(db, userId, threadId, url) {
  const requestId = url.searchParams.get('request_id');
  const after = url.searchParams.get('after') ?? '0';
  if (!uuid(requestId) || url.searchParams.getAll('request_id').length !== 1 ||
      url.searchParams.getAll('after').length > 1 || !/^(0|[1-9]\d{0,15})$/.test(after) ||
      !Number.isSafeInteger(Number(after))) return bad('请求编号或进度位置无效。');

  // The unique (user_id, request_id) index and the snapshot primary key
  // serve a poll. Do not transfer the draft from D1 for unchanged revisions.
  const match = ' WHERE j.user_id=?1 AND j.request_id=?2 AND j.thread_id=?3';
  const keys = [userId, requestId, threadId];
  const now = Date.now();
  // A request for teacher input can arrive or close between text revisions.
  // A pending optional prompt must not hide a blocking one.
  const live = url.searchParams.get('live') === '1';
  // The client only acknowledges a fully settled signal list. Its last
  // nonce changes on every insert, independently of progress revisions.
  const settled = url.searchParams.get('settled');
  const asked = url.searchParams.get('asked');
  const snapshot = async questions => one(db, `SELECT j.id,j.status,j.lease_until,p.revision,p.stage,
    CASE WHEN p.revision>?4 THEN p.text END AS text
    ${live ? `,CASE WHEN p.revision>?4 THEN j.activity END AS activity,
      CASE WHEN p.revision>?4 THEN p.frame END AS frame,h.tokens,h.point_units,
      (SELECT nonce FROM workbench_signals WHERE job_id=j.id ORDER BY rowid DESC LIMIT 1) AS last_signal` : ''}
    ${questions ? ',q.question_id,q.blocking,' + (live ? 'CASE WHEN q.question_id=?6 THEN NULL ELSE q.questions END AS questions' : 'q.questions') : ''}
    FROM workbench_jobs j LEFT JOIN workbench_progress p ON p.job_id=j.id AND j.status='running'
    AND j.lease_until>?5
    ${live ? 'LEFT JOIN workbench_token_holds h ON h.job_id=j.id' : ''}
    ${questions ? `LEFT JOIN workbench_questions q ON q.job_id=j.id AND j.status='running'
      AND j.lease_until>?5 AND q.questions IS NOT NULL AND q.answers IS NULL` : ''}
    ${match} ${questions ? 'ORDER BY q.blocking DESC,q.rowid LIMIT 1' : ''}`, ...keys, Number(after), now,
    ...(live && questions ? [asked] : []));
  let row;
  try {
    row = await snapshot(true).catch(error => {
      if (!missingQuestionsTable(error)) throw error;
      return snapshot(false);
    });
  } catch (error) {
    if (!missingProgressTable(error)) throw error;
    row = await one(db, 'SELECT j.status,j.lease_until FROM workbench_jobs j' + match, ...keys);
  }
  // Only issue expiry writes when the observed job is actually overdue.
  if (row?.status === 'running' && row.lease_until <= now) {
    await expire(db);
    row = await one(db, 'SELECT j.status FROM workbench_jobs j' + match, ...keys);
  }
  if (!row) return missing();
  if (live && row.last_signal === null) row.signals = [];
  else if (live && row.last_signal && row.last_signal !== settled) await readSignals(db, [row]);
  if (row.activity) await unpackActivity(db, row, true, Number(after) ? url.searchParams.get('snapshot') : null);
  // Only reuse bytes when the browser confirms the complete previous prefix.
  // A corrected draft or missing acknowledgement returns the full revision.
  const offset = Number(url.searchParams.get('prefix'));
  let append;
  if (live && Number(after) && Number.isSafeInteger(offset) && offset >= 512 && offset <= row.text?.length &&
      !/[\uD800-\uDBFF]/.test(row.text[offset-1])) {
    const bytes = new TextEncoder().encode(row.text.slice(0,offset));
    const hash = btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))));
    if (hash === url.searchParams.get('digest')) {
      append = offset;
      row.text = row.text.slice(offset);
    }
  }
  return json({ request_id: requestId, status: publicStatus(row.status), revision: row.revision ?? 0,
    ...(live && { queued: row.status === 'queued', tokens: row.tokens, units: row.point_units,
      ...(row.signals != null && { signals: row.signals }),
      snapshot: row.snapshot, ...(row.activity && { activity: JSON.parse(row.activity), frame: row.frame }) }),
    ...(row.question_id && { question: { id: row.question_id, blocking: !!row.blocking,
      ...(row.questions && { questions: JSON.parse(row.questions) }) } }),
    ...(row.text != null && { text: row.text, stage: row.stage, ...(append && {append}) }) });
}

function resolveSelection(available, model, effort) {
  if (available.catalog) {
    const selected = available.catalog.find(item => model === 'default' ? item.is_default : item.id === model);
    if (!selected || (effort !== 'default' && !selected.efforts.includes(effort))) return null;
    // Bind defaults at submission time so a subsequent sync cannot retarget a queued task.
    return { model: selected.id, effort: effort === 'default' ? selected.default_effort : effort };
  }
  if (!['default', ...available.models].includes(model) ||
      !['default','low','medium','high','xhigh'].includes(effort)) return null;
  return { model, effort };
}

const invalidSelection = () => bad('所选模型或推理强度不可用，请重新选择。');

function turnOptions(form) {
  if (!form.has('options')) return '';
  const raw = form.get('options');
  if (typeof raw !== 'string' || raw.length > 160 || form.getAll('options').length !== 1) return null;
  const allowed = { grade: [...'一二三四五六'], style: ['简洁','讲解','图文'], budget: ['local','review'] };
  try {
    const options = JSON.parse(raw);
    if (!options || typeof options !== 'object' || Array.isArray(options) ||
        Object.entries(options).some(([k,v]) => !Object.hasOwn(allowed,k) || !allowed[k].includes(v))) return null;
    return JSON.stringify(options);
  } catch { return null; }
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
  const available = await service(env);
  if (!available.online) return offline();
  const budget = await quota(env, userId);
  if (!budget && !available.demo) return offline();
  if (budget?.remaining === 0) return exhausted(budget);
  const projectId = form.get('project_id') || null;
  if (projectId && (existing || !await hasProject(db, userId, projectId))) return missing();
  const selection = resolveSelection(available, form.get('model') ?? 'default', form.get('effort') ?? 'default');
  if (!selection || form.getAll('model').length > 1 || form.getAll('effort').length > 1) return invalidSelection();
  const { model, effort } = selection;
  const rate = Object.hasOwn(rates, model) ? rates[model] : available.demo ? SCALE : null;
  if (!rate) return invalidSelection();
  const options = turnOptions(form);
  if (options === null) return bad('本轮教学偏好或工具设置无效。');
  const threadId = existing || crypto.randomUUID();
  const queue = form.has('after_request');
  if (queue && (!available.followups || !existing || !uuid(form.get('after_request')) ||
      !await one(db, 'SELECT 1 FROM workbench_jobs WHERE user_id=?1 AND thread_id=?2 AND request_id=?3',
        userId,threadId,form.get('after_request')))) return missing();
  if (existing) {
    const thread = await one(db, lastTurn + ' AND t.id=?2', userId, threadId);
    if (!thread) return missing();
    if (!queue && active(thread.status)) return bad('本对话还有正在处理的请求。', 409);
  }
  const files = await attachments(form, env, userId);
  const text = content;
  if (!text.trim() && !files.length) return bad('请填写需求或添加附件。');
  const jobId = crypto.randomUUID();
  const title = Array.from(text.trim().replace(/\s+/g, ' ')).slice(0, 36).join('') || '附件对话';
  try {
    await storeFiles(env, files, jobId, queue ? 'followup' : 'user', () => {
      if (queue) return [enqueue(db,jobId,threadId,userId,requestId,text,model,effort,rate,options)];
      const now = Date.now();
      const commands = [];
      if (!existing) commands.push(statement(db,
        'INSERT INTO workbench_threads(id,user_id,title,project_id) VALUES(?1,?2,?3,?4)', threadId, userId, title, projectId));
      commands.push(statement(db, `INSERT INTO workbench_jobs(id,thread_id,user_id,request_id,content,created_ms,updated_ms,status,model,effort${budget ? ',point_rate' : ''})
        VALUES(?1,?2,?3,?4,?5,?6,?6,'queued',?7,?8${budget ? ',?9' : ''})`,
        jobId, threadId, userId, requestId, text, now, model, effort, ...(budget ? [rate] : [])));
      if (options) commands.push(statement(db,
        'UPDATE workbench_jobs SET turn_options=?1 WHERE id=?2 AND user_id=?3', options, jobId, userId));
      return commands;
    });
  } catch (error) {
    const saved = await receipt(db, userId, requestId);
    if (saved) return saved;
    if (/pending followup/.test(error)) return bad('本对话已有下一轮消息，请按顺序排队。',409);
    const balance = await quota(env, userId);
    if (balance?.remaining === 0) return exhausted(balance);
    const latest = await service(env);
    if (!latest.online) return offline();
    const current = resolveSelection(latest, model, effort);
    if (!current || current.model !== model || current.effort !== effort) return invalidSelection();
    if (existing) {
      const thread = await one(db, lastTurn + ' AND t.id=?2', userId, threadId);
      if (!thread) return missing();
      if (active(thread.status)) return bad('本对话还有正在处理的请求。', 409);
    }
    return bad('任务尚未保存，请重试。', 503);
  }
  return json({ thread_id: threadId, request_id: requestId, status: queue ? 'waiting' : 'processing' }, 202);
}

// The browser identifies one of its own questions. No official thread id,
// turn id, R2 key or client-assembled history is accepted from the website.
const copyId = `lower(hex(randomblob(4))||'-'||hex(randomblob(2))||'-4'||substr(hex(randomblob(2)),2)||
  '-8'||substr(hex(randomblob(2)),2)||'-'||hex(randomblob(6)))`;

async function branch({ request, env }, userId, source) {
  const db = env.DB;
  const data = await readBody(request, false, 121000);
  const requestId = data.request_id;
  if (!uuid(requestId) || ('content' in data && !validText(data.content, 20000))) return bad('请求编号或内容无效。');
  const prior = await receipt(db, userId, requestId);
  if (prior) return prior;
  const available = await service(env);
  if (!available.online) return offline();
  if (!available.branch) return bad('当前处理器不支持原生分支，原聊天已保留。', 409);
  const budget = await quota(env, userId);
  if (!budget && !available.demo) return offline();
  if (budget?.remaining === 0) return exhausted(budget);
  const choice = resolveSelection(available, data.model ?? 'default', data.effort ?? 'default');
  if (!choice) return invalidSelection();
  const rate = Object.hasOwn(rates, choice.model) ? rates[choice.model] : available.demo ? SCALE : null;
  if (!rate) return invalidSelection();
  const old = await one(db, `SELECT j.id,j.thread_id,j.seq,j.content,j.input_removed,j.status,
      EXISTS(SELECT 1 FROM workbench_files f WHERE f.job_id=j.id AND f.role='user') has_files
      FROM workbench_jobs j WHERE j.user_id=?1 AND j.request_id=?2`, userId, source);
  if (!old) return missing();
  if (active(old.status)) return bad('这条消息仍在处理中。', 409);
  if (old.input_removed) return bad('原附件已删除，无法完整重发。请新建聊天并重新添加。', 409);
  const text = 'content' in data ? data.content : old.content;
  if (!text.trim() && !old.has_files) return bad('请填写需求或添加附件。');
  const thread = crypto.randomUUID(), job = crypto.randomUUID(), now = Date.now();
  try {
    await db.batch([
      statement(db, `INSERT INTO workbench_threads(id,user_id,title,project_id)
        SELECT ?1,t.user_id,'分支 · '||substr(t.title,1,75),t.project_id FROM workbench_threads t
        JOIN workbench_jobs j ON t.id=j.thread_id AND j.user_id=t.user_id
        WHERE j.id=?2 AND j.user_id=?3 AND j.input_removed=0 AND NOT EXISTS(
          SELECT 1 FROM workbench_jobs a WHERE a.thread_id=t.id AND a.status IN ('queued','running'))`,
        thread, old.id, userId),
      statement(db, `INSERT INTO workbench_jobs(id,thread_id,user_id,request_id,content,created_ms,updated_ms,
          status,reply,model,effort,point_rate,activity,receipt,feedback,copied_from,input_removed)
        SELECT ${copyId},?1,user_id,${copyId},content,created_ms,updated_ms,status,reply,model,effort,point_rate,
          activity,receipt,feedback,seq,input_removed FROM workbench_jobs
        WHERE thread_id=?2 AND user_id=?3 AND seq<?4 ORDER BY seq`, thread, old.thread_id, userId, old.seq),
      statement(db, `INSERT INTO workbench_signals(job_id,nonce,kind,message,outcome)
        SELECT j.id,s.nonce,s.kind,s.message,s.outcome FROM workbench_jobs j
        JOIN workbench_jobs o ON o.seq=j.copied_from JOIN workbench_signals s ON s.job_id=o.id
        WHERE j.thread_id=?1 ORDER BY s.rowid`, thread),
      statement(db, `INSERT INTO workbench_jobs(id,thread_id,user_id,request_id,content,created_ms,updated_ms,
          status,model,effort,point_rate,branch_from)
        VALUES(?1,?2,?3,?4,?5,?6,?6,'queued',?7,?8,?9,?10)`, job, thread, userId, requestId, text, now,
        choice.model, choice.effort, rate, old.id),
      statement(db, `INSERT INTO workbench_files(id,job_id,role,name,mime,size,object_key)
        SELECT ${copyId},j.id,f.role,f.name,f.mime,f.size,f.object_key FROM workbench_jobs j
        JOIN workbench_jobs o ON o.seq=coalesce(j.copied_from,?2) AND o.user_id=j.user_id
        JOIN workbench_files f ON f.job_id=o.id WHERE j.thread_id=?1 AND (j.id<>?3 OR f.role='user')
        ORDER BY f.rowid`, thread, old.seq, job)
    ]);
  } catch (error) {
    const saved = await receipt(db, userId, requestId);
    if (saved) return saved;
    if (/model unavailable/.test(String(error))) return invalidSelection();
    const balance = await quota(env, userId);
    if (balance?.remaining === 0) return exhausted(balance);
    return bad('未创建分支。请刷新原聊天，确认附件仍在且处理已结束。', 409);
  }
  return json({ thread_id: thread, request_id: requestId, status: 'processing' }, 202);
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

export async function teacher(context, user, parts) {
  const userId = user.id;
  const { request, env } = context;
  const db = env.DB;
  const [type, id] = parts;
  const url = new URL(request.url);
  const get = request.method === 'GET';
  const poll = get && type === 'threads' && parts.length === 3 && parts[2] === 'progress';
  if (type === 'files' && uuid(id) && parts[2] === 'preview' && parts.length <= 4)
    return officePreview(context, userId, parts);
  if ((parts.length > 2 && !poll) || (parts.length >= 2 && !uuid(id))) return missing();
  if (get && type === 'status' && !id) {
    const [availability, balance, navigation] = await Promise.all([service(env), quota(env, userId), navigationVersion(db, userId)]);
    if (!balance && !availability.demo) availability.online = false;
    if (!availability.online) {
      const sweep = cleanup(env).catch(() => {});
      if (context.waitUntil) context.waitUntil(sweep);
      else await sweep;
    }
    const display = (user.note || '').trim().replace(/\d{7,}/g, '***').slice(0, 40);
    return json({ ...availability, quota: balance, navigation_version: navigation, user_id: userId, display_name: display, phone_last4: user.phone_last4,
      extensions: EXTENSIONS, max_files: MAX_FILES, max_bytes: MAX_BYTES });
  }
  if (get && type === 'viewed-images' && id) {
    const file = await one(db, `SELECT v.object_key,v.size,'image/jpeg' AS mime,'preview.jpg' AS name
      FROM workbench_viewed_images v JOIN workbench_jobs j ON j.id=v.job_id
      WHERE v.preview_id=?1 AND j.user_id=?2 LIMIT 1`, id, userId);
    return download(env, file, { preview:true });
  }
  if (get && type === 'files' && id) {
    let file = await one(db, `SELECT f.* FROM workbench_files f JOIN workbench_jobs j ON j.id=f.job_id
      WHERE f.id=?1 AND j.user_id=?2`, id, userId);
    if (!file) {
      // The same immutable ID survives promotion. Recheck both tables in
      // one snapshot in case the worker claimed the attachment meanwhile.
      try {
        file = await one(db, `SELECT f.* FROM workbench_followup_files f JOIN workbench_followups q ON q.id=f.job_id
          WHERE f.id=?1 AND q.user_id=?2 UNION ALL SELECT f.* FROM workbench_files f JOIN workbench_jobs j ON j.id=f.job_id
          WHERE f.id=?1 AND j.user_id=?2`,id,userId);
      } catch (error) {
        if (!/no such table: (?:main\.)?workbench_followup_files\b/i.test(error)) throw error;
      }
    }
    return download(env, file, { preview: url.searchParams.get('preview') === '1', rangeHeader: request.headers.get('Range') });
  }
  if (request.headers.get('X-Workbench-User') !== userId) return bad('登录账号已变更，请刷新页面。', 403);
  if (type === 'followups' && id) return followups(env,userId,id,request);
  if (request.method === 'POST' && type === 'quota-upgrade' && !id)
    return requestUpgrade(env, userId, await readBody(request, false));
  if (get && type === 'navigation' && !id) {
    return json(await one(db, `SELECT COUNT(*) FILTER (WHERE seq>read_seq AND status IN ('completed','failed')) AS unread,
      COUNT(*) FILTER (WHERE status IN ('queued','running')) AS pending FROM (${railTurn})`, userId));
  }
  if (request.method === 'POST' && type === 'branches' && id) return branch(context, userId, id);
  if (request.method === 'POST' && type === 'signals' && id) return steer(db, userId, id, request);
  if (get && type === 'library' && !id) return library(db, userId, url);
  if (type === 'versions' && id) return version(db,userId,id,request);
  if (request.method === 'PATCH' && type === 'instructions' && id) {
    const { instructions } = await readBody(request, false, 120100);
    if (!validText(instructions, 20000)) return bad('项目说明无效。');
    const result = await statement(db, 'UPDATE workbench_projects SET instructions=?3 WHERE id=?1 AND user_id=?2',
      id, userId, instructions).run();
    return result.meta.changes ? json({ok:true}) : missing();
  }
  if (poll) return progress(db, userId, id, url);
  if (request.method === 'POST' && type === 'questions' && id) return teacherAnswer(db, userId, id, request);
  if (type === 'uploads') return upload(context, parts, userId);
  if (type === 'projects') return project(db, userId, request, id);
  if (request.method === 'PATCH' && type === 'threads' && id) return editThread(db, userId, id, request);
  if (request.method === 'PATCH' && type === 'navigation' && id) return saveNavigation(db, userId, id, request);
  if (request.method === 'PATCH' && type === 'feedback' && id) {
    const { feedback } = await readBody(request, false);
    if (![-1,0,1].includes(feedback)) return bad('反馈内容无效。');
    const saved = await statement(db, `UPDATE workbench_jobs SET feedback=?3 WHERE user_id=?1 AND request_id=?2
      AND status='completed'`, userId, id, feedback).run();
    return saved.meta.changes ? json({ feedback }) : missing();
  }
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
    if (!id) {
      await expire(db);
      return list(db, userId, url).catch(error => {
        if (!missingNavigation(error)) throw error;
        return url.searchParams.get('archived') === '1' ? missing() : list(db, userId, url, false);
      });
    }
    let thread = await readThread(db, userId, id);
    if (thread?.status === 'running' && thread.lease_until <= Date.now()) {
      await expire(db);
      thread = await readThread(db, userId, id);
    }
    if (!thread) return missing();
    const before = Math.min(thread.seq + 1, cursor(url));
    // A completed turn's text and event log are immutable. On the same
    // open chat revalidate the visible prefix (including deletes and votes)
    // without repeatedly joining every old command output and reply part.
    let reuse, count = 30;
    const tail = url.searchParams.get('tail');
    if (uuid(tail) && !url.searchParams.has('cursor')) {
      const from = url.searchParams.get('from');
      const range = uuid(from);
      const {results} = await statement(db, `SELECT j.request_id,j.feedback,
        (SELECT count(*) FROM workbench_files f WHERE f.job_id=j.id) AS files
        FROM workbench_jobs j WHERE j.thread_id=?1 AND j.user_id=?2 AND j.seq<?3
        ${range ? 'AND j.seq>=(SELECT seq FROM workbench_jobs WHERE thread_id=?1 AND user_id=?2 AND request_id=?4)' : ''}
        ORDER BY j.seq DESC ${range ? '' : 'LIMIT 30'}`, id, userId, before, ...(range ? [from] : [])).all();
      const index = results.findIndex(r=>r.request_id===tail);
      if (index > 0 && index < 30) {
        count = index;
        reuse = results.slice(index).reverse();
      }
    }
    const page = await history(db, id, before, count, false, !!reuse);
    return json({ thread: { ...threadView(thread), ...(thread.status === 'queued' && { queued:true }) }, ...page,
      ...(reuse && {reuse}),
      ...(thread.reading_revision != null && !url.searchParams.has('cursor') &&
      { reading: { revision: thread.reading_revision, position: JSON.parse(thread.reading_position || 'null') } }) });
  }
  return missing();
}
