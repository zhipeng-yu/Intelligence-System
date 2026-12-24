import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const source = html.slice(html.indexOf('    function workbenchAttachmentError('), html.indexOf('    const workbench = ('));
const ui = { crypto, FormData, setTimeout: fn => setTimeout(fn, 0), clearTimeout, formatSize: bytes => bytes / 1024 / 1024 + 'MB' };
runInNewContext(source, ui);
const { workbenchAttachmentError, workbenchCanSend, deliverWorkbenchDraft, mergeWorkbenchMessages } = ui;
const { workbenchModelChoice, chooseWorkbenchModel, workbenchEffortLabel } = ui;
const limits = { max_files: 5, max_bytes: 50 * 1024 * 1024, extensions: ['pdf', 'png', 'txt'] };
const file = { name: '试卷.PDF', size: 10 * 1024 * 1024 };
const fileOnly = { files: [file], text: '' };

function modelStatus() {
  return { online: true, catalog: [
    { id: 'brief', name: '简洁', is_default: false, default_effort: 'low', efforts: ['none', 'low'] },
    { id: 'full', name: '详细', is_default: true, default_effort: 'high', efforts: ['low', 'high', 'ultra'] },
    { id: 'fixed', name: '固定', is_default: false, default_effort: 'default', efforts: [] }
  ] };
}

test('the model picker uses advertised defaults, sends actual IDs and only offers supported efforts', async () => {
  const state = { status: modelStatus() };
  const { models, selected, level, error } = workbenchModelChoice(state);
  assert.equal(error, '');
  assert.equal(selected.name, '详细');
  assert.equal(level, 'high');
  chooseWorkbenchModel(state, selected);
  state.effort = 'ultra';
  chooseWorkbenchModel(state, selected);
  assert.equal(state.effort, 'ultra');
  const draft = message();
  let posted;
  await deliverWorkbenchDraft(draft, '', async (_, options) => {
    posted = options.body;
    return { request_id: draft.requestId, thread_id: 'created' };
  }, state);
  assert.equal(posted.get('model'), 'full');
  assert.equal(posted.get('effort'), 'ultra');
  chooseWorkbenchModel(state, models[0]);
  assert.equal(state.effort, 'low');
  assert.deepEqual(workbenchModelChoice(state).selected.efforts, ['none', 'low']);
  chooseWorkbenchModel(state, models[2]);
  assert.equal(state.effort, 'default');
  assert.equal(workbenchModelChoice(state).selected.efforts.length, 0);
  assert.equal(workbenchCanSend(state, fileOnly), true);
});

test('the composer omits preference controls and sends new turns and follow-ups with default tools, grade and style', async () => {
  assert.doesNotMatch(html, /wbPrefsNote|工具与用量|默认年级|表达偏好|清除偏好和工具设置/);
  const transfer = { model: 'full', effort: 'high', options: { budget: 'review', grade: '三', style: '图文' } };
  for (const thread of ['', 'existing']) {
    let posted;
    await deliverWorkbenchDraft(message(), thread, async (_, { body }) => {
      posted = body;
      return { request_id: body.get('request_id'), thread_id: thread || 'created' };
    }, transfer);
    assert.equal(posted.has('options'), false);
    assert.equal(posted.get('model'), 'full');
    assert.equal(posted.get('effort'), 'high');
  }
});

test('catalog refresh cannot silently change a model or reasoning level and an empty list blocks sending', () => {
  const state = { status: modelStatus(), model: 'full', effort: 'ultra' };
  const [brief, full] = state.status.catalog;
  brief.is_default = true;
  full.is_default = false;
  full.name = '更新后的名称';
  const current = workbenchModelChoice(state);
  assert.equal(current.selected.name, full.name);
  assert.equal(current.level, 'ultra');
  full.efforts = ['low', 'high'];
  assert.match(workbenchModelChoice(state).error, /强度/);
  assert.equal(workbenchCanSend(state, fileOnly), false);
  assert.equal(state.effort, 'ultra');
  chooseWorkbenchModel(state, full);
  assert.equal(state.effort, 'high');
  state.status.catalog = [brief];
  assert.match(workbenchModelChoice(state).error, /模型/);
  assert.equal(workbenchCanSend(state, fileOnly), false);
  assert.equal(state.model, 'full');
  chooseWorkbenchModel(state, brief);
  assert.equal(workbenchCanSend(state, fileOnly), true);
  state.status = { online: true, catalog: [], models: ['brief'] };
  assert.equal(workbenchCanSend(state, fileOnly), false);
  assert.equal(workbenchModelChoice(state).models.length, 0);
});

test('legacy model IDs keep their supported controls and newer effort names remain distinct', () => {
  for (const catalog of [undefined, null]) {
    const state = { status: { online: true, catalog, models: ['previous'] } };
    const { models, selected } = workbenchModelChoice(state);
    assert.equal(selected.id, 'default');
    assert.deepEqual([...selected.efforts], ['default', 'low', 'medium', 'high', 'xhigh']);
    chooseWorkbenchModel(state, models[1]);
    state.effort = 'xhigh';
    assert.equal(workbenchCanSend(state, fileOnly), true);
  }
  assert.deepEqual(['none', 'minimal', 'max', 'persistent', 'ultra', 'new-level'].map(workbenchEffortLabel),
    ['关闭', '极低', 'Max', 'Persistent', 'Ultra', 'new-level']);
});

test('the slider maps 极高 to the fourth stop and preserves extended or custom levels', () => {
  const common = ['low', 'medium', 'high', 'xhigh', 'max'];
  const all = [...common, 'ultra', 'persistent'];
  assert.deepEqual([...ui.workbenchSliderEfforts(all, 'xhigh')].map(workbenchEffortLabel),
    ['低', '中', '高', '极高', 'Max']);
  for (const level of ['ultra','persistent']) assert.deepEqual(ui.workbenchSliderEfforts(all, level), all);
  for (const efforts of [['low'], ['none','high','ultra'], ['low','medium','high','xhigh','ultra','new']])
    assert.deepEqual([...ui.workbenchSliderEfforts(efforts, 'low')], efforts);
});

test('workbench composer drops the privacy footer and keeps its attachment-limit description', () => {
  assert.doesNotMatch(html, /wbPrivacy|对话与文件会保存在你的账号下/);
  assert.match(html, /id="wbInput"[^>]*aria-describedby="wbLimit"/);
});

test('workbench validates file collections against server limits before accepting a selection, drop or paste', () => {
  assert.equal(workbenchAttachmentError(Array(5).fill(file), limits), '');
  assert.match(workbenchAttachmentError(Array(6).fill(file), limits), /5/);
  assert.match(workbenchAttachmentError([file, { ...file, size: limits.max_bytes }], limits), /50 MiB/);
  assert.match(workbenchAttachmentError([{ ...file, size: 0 }], limits), /空文件/);
  assert.match(workbenchAttachmentError([{ ...file, name: '封面.png.exe' }], limits), /暂不支持/);
  assert.match(workbenchAttachmentError([{ ...file, name: 'pdf' }], limits), /暂不支持/);
  assert.equal(workbenchAttachmentError([file, { ...file, name: '封面.png' }], limits), '');
});

test('the composer accepts both 100x boundaries and refuses a single extra byte or file', () => {
  const expanded = { ...limits, max_files: 500, max_bytes: 5000 * 1024 * 1024 };
  const full = { ...file, size: expanded.max_bytes };
  assert.equal(workbenchAttachmentError(Array(500).fill(file), expanded), '');
  assert.equal(workbenchAttachmentError([full], expanded), '');
  assert.match(workbenchAttachmentError(Array(501).fill({ ...file, size: 1 }), expanded), /500 个文件/);
  assert.match(workbenchAttachmentError([full, { ...file, size: 1 }], expanded), /5000 MiB/);
});

test('an interrupted 16th part replays the same bytes, then submits only once', async () => {
  const size = 15 * 8388608 + 5946519;
  const file = { name: '讲义.pdf', size, slice: (start, end) => ({ start, end }) };
  const draft = { text: '测试', files: [file] }, bytes = [], notices = [], delays = [], starts = [], parts = [];
  const client = { ...ui, setTimeout: (fn, ms) => { delays.push(ms); return setTimeout(fn, 0); } };
  runInNewContext(source, client);
  let submissions = 0, finishes = 0;
  await client.deliverWorkbenchDraft(draft, '', async (path, { method, body }) => {
    if (path === 'uploads') {
      starts.push(JSON.parse(body).upload_id);
      if (starts.length === 1) throw new TypeError('lost receipt');
      return { id: starts[0], part_size: 8388608, inline_finish: true };
    }
    if (method === 'PUT') {
      const part = Number(new URL(path, 'https://example.org/').searchParams.get('part'));
      parts.push(part);
      if (part === 16) {
        assert.deepEqual(body, { start: 15 * 8388608, end: size });
        if (parts.length === 16) throw Object.assign(new Error('gateway'), { status: 502 });
        if (parts.length === 17) throw Object.assign(new Error('busy'), { status: 429, retryAfter: 3000 });
        if (parts.length === 18) throw new DOMException('timeout', 'TimeoutError');
      }
      return { ok: true };
    }
    if (path.startsWith('uploads/')) {
      if (!finishes++) throw Object.assign(new Error('missing'), { incomplete: true });
      return { ok: true };
    }
    assert.equal(path, 'messages');
    submissions++;
    assert.deepEqual(JSON.parse(body.get('upload_ids')), [starts[0]]);
    return { thread_id: 'test', request_id: body.get('request_id') };
  }, { progress(n, total, _, count, retry) { bytes.push(n); if (retry) notices.push(retry); } });
  assert.equal(submissions, 1);
  assert.equal(starts.length, 2);
  assert.equal(starts[0], starts[1]);
  assert.deepEqual(parts, [...Array.from({ length: 16 }, (_, i) => i + 1), 16, 16, 16]);
  assert.deepEqual(delays, [1000, 1000, 3000, 4000, 1000]);
  assert.match(notices.join(' '), /讲义\.pdf.*第 16\/16 片.*自动重试 3\/3/);
  assert.equal(bytes.at(-1), size);
  assert.deepEqual(bytes, [...bytes].sort((a, b) => a - b));
});

test('permanent errors, long Retry-After and explicit cancellation stop before any message', async () => {
  for (const status of [400, 404, 409, 413, 415, 422, 429, 503]) {
    const controller = new AbortController();
    const file = { name: '课件.pdf', size: 35000000, slice: () => 'part' };
    const draft = { files: [file], text: '保留' };
    let attempts = 0;
    const result = deliverWorkbenchDraft(draft, '', async (path, options) => {
      if (path === 'uploads') return { id: crypto.randomUUID(), part_size: 8388608 };
      assert.equal(options.method, 'PUT');
      attempts++;
      throw Object.assign(new Error('故障'), { status, retryAfter: status === 429 ? 60000 : 0 });
    }, { signal: controller.signal, progress(...args) { if (args[4]) controller.abort(); } });
    await assert.rejects(result, status === 503 ? { name: 'AbortError' } : new RegExp('课件.pdf.*HTTP ' + status));
    assert.equal(attempts, 1);
    assert.equal(draft.staged.has(file), status === 503 || status === 429);
  }
});

test('manual retry resumes at the unconfirmed part, with the project, model and effort on final submission', async () => {
  const draft = { text: '分组练习', files: Array.from({ length: 6 }, (_, i) => new File(['abcde'], i + '.txt')) };
  const transfer = { projectId: 'math', model: 'test-model', effort: 'xhigh' };
  const parts = [], ids = [];
  let fail = true, submitted;
  async function request(path, options) {
    if (path.startsWith('requests/')) throw Object.assign(new Error('not submitted'), { status: 404 });
    if (path === 'uploads') {
      const id = crypto.randomUUID();
      ids.push(id);
      return { id, part_size: 2 };
    }
    if (path === 'messages') {
      submitted = options.body;
      return { thread_id: 'created', request_id: submitted.get('request_id') };
    }
    if (options.method === 'PUT') {
      parts.push([path, await options.body.text()]);
      if (fail && path === 'uploads/' + ids[0] + '?part=2') throw new TypeError('lost connection');
    }
    return { ok: true };
  }
  await assert.rejects(deliverWorkbenchDraft(draft, '', request, transfer), /0\.txt.*第 2\/3 片.*连接中断.*续传/);
  const receiptId = draft.requestId;
  fail = false;
  const result = await deliverWorkbenchDraft(draft, '', request, transfer);
  assert.equal(ids.length, 6);
  assert.equal(parts.length, 22);
  assert.deepEqual(parts.filter(([url]) => url.includes(ids[0])), [[1,'ab'], ...Array(5).fill([2,'cd']), [3,'e']].map(([n, text]) =>
    ['uploads/' + ids[0] + '?part=' + n, text]));
  assert.equal(result.request_id, receiptId);
  assert.deepEqual(JSON.parse(submitted.get('upload_ids')), ids);
  assert.equal(submitted.get('project_id'), 'math');
  assert.equal(submitted.get('model'), 'test-model');
  assert.equal(submitted.get('effort'), 'xhigh');
});

test('concurrent files keep selection order, monotonic bytes and explicit last-part acknowledgements', async () => {
  const draft = { text:'', files:Array.from({length:6}, (_,i) => new File(['ab'], i+'.txt')) };
  const ids = draft.files.map(() => crypto.randomUUID()), bytes = [], order = [];
  const first = Promise.withResolvers();
  let posted, finishes = 0;
  await deliverWorkbenchDraft(draft, '', async (path, options) => {
    if (path === 'uploads') {
      const n = parseInt(JSON.parse(options.body).name);
      if (n === 0) await first.promise;
      return { id:ids[n], part_size:1, inline_finish:true };
    }
    if (path === 'messages') {
      posted = JSON.parse(options.body.get('upload_ids'));
      return { request_id:draft.requestId, thread_id:'created' };
    }
    const n = ids.findIndex(id => path.includes(id));
    if (options.method === 'PUT') {
      if (path.endsWith('?part=1')) return { ok:true };
      assert.ok(path.endsWith('?part=2&finish=1'));
      order.push(n);
      if (n === 1) first.resolve();
      return { ok:true, ready:n !== 3 }; // older site during a rolling upgrade
    }
    finishes++;
    assert.equal(n, 3);
    return {ok:true};
  }, {progress:n => bytes.push(n)});
  assert.equal(order.length, 6);
  assert.notEqual(order[0], 0);
  assert.equal(finishes, 1);
  assert.deepEqual(posted, ids);
  assert.deepEqual(bytes, [...bytes].sort((a,b) => a-b));
  assert.equal(bytes.at(-1), 12);
});

test('offline, in-flight, and unloaded conversation states prevent both initial sends and follow-ups', () => {
  const state = { id: '', status: { online: true } };
  assert.equal(workbenchCanSend(state, fileOnly), true);
  assert.equal(workbenchCanSend(state, { text: '   ', files: [] }), false);
  for (const busy of [{ status: null }, { status: { online: false } }, { checking: true }, { posting: true }, { deleting: true }]) {
    assert.equal(workbenchCanSend({ ...state, ...busy }, fileOnly), false);
    assert.equal(workbenchCanSend({ ...state, id: 'old', detail: { thread: { status: 'completed' } }, ...busy }, fileOnly), false);
  }
  const resume = { ...state, id: 'old' };
  assert.equal(workbenchCanSend(resume, fileOnly), false);
  for (const status of ['processing','failed','completed']) {
    const detail = { thread: { status } };
    assert.equal(workbenchCanSend({ ...resume, detail }, { text: '改成 PDF', files: [] }), status !== 'processing');
  }
});

function message() {
  return { text: '  帮我排版  ', files: [new File(['A'], '第一题.txt'), new File(['B'], '第二题.txt')] };
}

test('a lost confirmation resolves by the original receipt without a second upload', async () => {
  const draft = message();
  const paths = [];
  const result = await deliverWorkbenchDraft(draft, '练习题', async (path, options) => {
    paths.push(path);
    if (path === 'messages') {
      assert.equal(options.method, 'POST');
      assert.equal(options.body.get('content'), '帮我排版');
      assert.equal(options.body.get('thread_id'), '练习题');
      assert.equal(options.body.get('request_id'), draft.requestId);
      assert.deepEqual(options.body.getAll('files').map(item => item.name), ['第一题.txt','第二题.txt']);
      throw new TypeError('lost response');
    }
    return { thread_id: '练习题', request_id: draft.requestId, status: 'processing' };
  });
  assert.match(draft.requestId, /^[0-9a-f-]{36}$/);
  assert.deepEqual(paths, ['messages', 'requests/' + draft.requestId]);
  assert.equal(result.request_id, draft.requestId);
});

test('an unconfirmed upload keeps files, checks again on a manual retry and reuses the request ID', async () => {
  const draft = message();
  const calls = [];
  let online = false;
  async function request(path, options) {
    calls.push(path);
    if (!online) throw new TypeError('connection lost');
    if (path !== 'messages') throw Object.assign(new Error('missing'), { status: 404 });
    return { thread_id: 'created', request_id: options.body.get('request_id') };
  }
  await assert.rejects(deliverWorkbenchDraft(draft, '', request), /暂时无法确认/);
  const first = draft.requestId;
  assert.equal(draft.files.length, 2);
  assert.equal(draft.text, '  帮我排版  ');
  assert.deepEqual(calls, ['messages', 'requests/' + first]);
  online = true;
  const res = await deliverWorkbenchDraft(draft, '', request);
  assert.deepEqual(calls.slice(2), ['requests/' + first, 'messages']);
  assert.equal(res.request_id, first);
});

test('a receipt that appears later wins over a manual resend, and a rejected upload remains editable', async () => {
  const draft = message();
  const badRequest = Object.assign(new Error('材料无效'), { status: 400 });
  await assert.rejects(deliverWorkbenchDraft(draft, '', async () => { throw badRequest; }), /材料无效/);
  assert.equal(draft.requestId, '');
  assert.equal(draft.files.length, 2);
  draft.requestId = 'previous';
  const result = await deliverWorkbenchDraft(draft, '', async path => {
    assert.equal(path, 'requests/previous');
    return { thread_id: 'already_saved', request_id: 'previous' };
  });
  assert.equal(result.thread_id, 'already_saved');
});

test('a malformed acknowledgement or mismatched receipt cannot clear a private draft', async () => {
  for (const response of [{}, { thread_id: 'other' }, { thread_id: 'expected', request_id: 'wrong' }]) {
    const draft = message();
    await assert.rejects(deliverWorkbenchDraft(draft, 'expected', async () => response), /暂时无法确认/);
    assert.ok(draft.requestId);
    assert.equal(draft.files.length, 2);
  }
});

test('motion follows the confirmed turn once, without replaying history on refresh or pagination', () => {
  const user = { id: 'q', role: 'user', request_id: 'new' };
  const answer = { id: 'a', role: 'assistant', request_id: 'new' };
  const pending = { thread: { id: 'chat', request_id: 'new', status: 'processing' }, messages: [user] };
  const done = { thread: { ...pending.thread, status: 'completed' }, messages: [user, answer] };
  const arrival = ui.workbenchArrival;
  assert.equal(arrival(null, done, 'open'), 'thread');
  assert.equal(arrival(null, pending, 'open', 'new'), 'sent');
  assert.equal(arrival(null, done, 'open', 'new'), 'sent');
  assert.equal(arrival(null, done, 'open', 'unrelated'), '');
  assert.equal(arrival(pending, done, 'sync'), 'reply');
  assert.equal(arrival(pending, pending, 'sync'), '');
  assert.equal(arrival(done, done, 'sync'), '');
  assert.equal(arrival(pending, done, 'earlier'), '');
  assert.equal(arrival(pending, { ...done, thread: { ...done.thread, id: 'different' } }, 'sync'), '');
  assert.equal(arrival(pending, { ...done, messages: [{ ...answer, request_id: 'other' }] }, 'sync'), '');
});

test('the composer travels from its measured position, cancels on interruption and respects reduced motion', () => {
  let cancelled = 0;
  const starts = [];
  const form = {
    getBoundingClientRect: () => ({ top: 600 }),
    animate(frames) {
      starts.push(frames[0].transform);
      return { cancel() { cancelled++; } };
    }
  };
  const reducedMotion = { matches: false };
  const context = { form, reducedMotion };
  runInNewContext(html.slice(html.indexOf('      let composerMove;'), html.indexOf("      reducedMotion.addEventListener('change'")), context);
  context.moveComposer(380);
  context.moveComposer(640);
  assert.equal(cancelled, 1);
  reducedMotion.matches = true;
  context.moveComposer(380);
  assert.equal(cancelled, 2);
  assert.deepEqual(starts, ['translateY(-220px)', 'translateY(40px)']);
});

test('polling a shifted last page preserves older messages and every file version without duplicating replies', () => {
  const page = (ids, cursor) => ({
    thread: { status: 'completed' }, next_cursor: cursor,
    messages: ids.map(id => ({ id, files: [{ id: 'version-' + id, name: '同名练习.pdf' }] }))
  });
  const current = page([3, 4], '3');
  const older = mergeWorkbenchMessages(current, page([1, 2], null), true);
  const refreshed = mergeWorkbenchMessages(older, page([4, 5], '4'), false);
  const again = mergeWorkbenchMessages(refreshed, page([4, 5], '4'), false);
  assert.deepEqual(Array.from(again.messages, item => item.files[0].id),
    ['version-1','version-2','version-3','version-4','version-5']);
  assert.equal(again.next_cursor, null);
  const disjoint = page([10, 11], '10');
  assert.equal(mergeWorkbenchMessages(again, disjoint, false), disjoint);
});

test('only the active and one rotating background receipt are checked while the workbench stays open', () => {
  const [a,b,c,d] = ['a','b','c','d'].map(id => ({ id, request_id: id, status: 'processing' }));
  d.status = 'completed';
  const state = { id: 'a', detail: { thread: a }, threads: [a,b,c,d], receiptIndex: 0 };
  const ids = () => Array.from(ui.workbenchReceipts(state), row => row.request_id);
  assert.deepEqual(ids(), ['a','b']);
  assert.deepEqual(ids(), ['a','c']);
  state.detail = null;
  state.id = '';
  state.receiptIndex = 0;
  assert.deepEqual(ids(), ['a']);
  a.status = b.status = c.status = 'completed';
  assert.deepEqual(ids(), []);
});

test('refreshing recent threads preserves later pages and the new status when an older thread moves to the front', () => {
  const rows = ids => ids.map(id => ({ id, status: 'completed' }));
  const state = { threads: rows(['a','b']), nextHistory: '2' };
  ui.mergeWorkbenchHistory(state, { threads: rows(['c','d']), next_cursor: '1' }, true);
  const updated = { id: 'c', status: 'processing' };
  ui.mergeWorkbenchHistory(state, { threads: [updated, ...rows(['a'])], next_cursor: '3' }, false);
  assert.deepEqual(Array.from(state.threads, thread => thread.id), ['c','a','b','d']);
  assert.equal(state.threads[0].status, 'processing');
  assert.equal(state.nextHistory, '1');
});

test('a deleted version stays removed when older pages are prepended or a stale copy of the timeline arrives', () => {
  const page = id => ({ messages: [{ id, files: [{ id: 'deleted' }, { id: 'keep' }] }], next_cursor: null });
  const removed = new Set(['deleted']);
  const latest = mergeWorkbenchMessages(null, page(2), false, removed);
  const all = mergeWorkbenchMessages(latest, page(1), true, removed);
  assert.deepEqual(Array.from(all.messages, msg => msg.files.length), [1, 1]);
  assert.equal(all.messages[0].files[0].id, 'keep');
  const stale = mergeWorkbenchMessages(all, page(2), false, removed);
  assert.equal(stale.messages[0].files[0].id, 'keep');
});
