import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import { setImmediate as flush } from 'node:timers/promises';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const slice = (begin, end) => html.slice(html.indexOf(begin), html.indexOf(end, html.indexOf(begin)));
const progress = slice('    function workbenchPartial(', '    function workbenchReceipts(');
const formatter = slice('      function formattedReply(', '      let reading;');
const detail = slice('      let liveReply;', '      async function loadDetail(');
const thread = { id: 'chat', request_id: 'turn', status: 'processing', title: '测试' };
const packet = (revision, text, stage = '正在回答') => ({ ...thread, revision, text, stage });

// Drive the actual page functions with deferred requests, including replies
// which arrive *after* an abort. No sleep, network or browser dependencies.
function harness() {
  const calls = [], changes = [], done = [], timers = new Map();
  const ui = {
    AbortController, URL,
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    request(path, { signal }) {
      const { promise, resolve, reject } = Promise.withResolvers();
      calls.push({ path, signal, resolve, reject });
      return promise;
    }
  };
  runInNewContext(progress, ui);
  const watch = ui.watchWorkbenchProgress(thread, ui.request, () => true,
    (text, stage) => changes.push([text, stage]), () => done.push(1));
  function tick(delay = 750) {
    assert.equal(timers.size, 1);
    const [[fn, ms]] = timers;
    assert.equal(ms, delay);
    timers.delete(fn);
    fn();
  }
  return { ui, watch, calls, changes, done, timers, tick };
}

test('one progress request at a time, full snapshots only on newer revisions, terminal state re-fetches the reply', async () => {
  const { watch, changes, done, timers, calls, tick } = harness();
  watch.sync();
  watch.sync();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, 'threads/chat/progress?request_id=turn&after=0');
  calls[0].resolve({ ...packet(2, '答'), reasoning: 'private', arguments: 'never show' });
  await flush();
  assert.equal(watch.healthy(), true);
  tick();
  assert.ok(calls[1].path.endsWith('after=2'));
  calls[1].resolve({ request_id: 'turn', revision: 2, status: 'processing' });
  await flush();
  assert.deepEqual(changes, [['答','正在回答']]);
  tick();
  calls[2].resolve(packet(5, '答案', 'unexpected tool arguments'));
  await flush();
  tick();
  calls[3].resolve(packet(6, '', '正在检查成品'));
  await flush();
  assert.deepEqual(changes, [['答','正在回答'],['答案','正在处理'],['','正在检查成品']]);
  tick();
  calls[4].resolve({ request_id: 'turn', revision: 0, status: 'completed', text: 'not authoritative' });
  await flush();
  watch.sync();
  assert.equal(watch.healthy(), false);
  assert.deepEqual(done, [1]);
  assert.equal(changes.length, 3);
  assert.equal(timers.size, 0);
  assert.equal(calls.length, 5);
});

test('aborted, cross-turn, and out-of-order updates do not rewind text or rearm an old poll', async () => {
  const { watch, calls, changes, done, tick, timers } = harness();
  watch.sync();
  watch.pause();
  assert.equal(calls[0].signal.aborted, true);
  watch.sync();
  calls[1].resolve(packet(5, '已核对'));
  await flush();
  calls[0].resolve({ ...packet(8, '过期'), status: 'failed' });
  await flush();
  tick();
  calls[2].resolve(packet(4, '旧稿'));
  await flush();
  assert.equal(watch.healthy(), false);
  tick(1500);
  calls[3].resolve({ ...packet(10, '另一请求'), request_id: 'other' });
  await flush();
  tick(3000);
  calls[4].reject(new TypeError('offline'));
  await flush();
  tick(6000);
  assert.ok(calls[5].path.endsWith('after=5'));
  calls[5].resolve(packet(6, '已核对并修改'));
  await flush();
  assert.deepEqual(changes, [['已核对','正在回答'],['已核对并修改','正在回答']]);
  assert.deepEqual(done, []);
  tick();
  watch.pause();
  calls[6].resolve(packet(9, '不可见的回复'));
  await flush();
  assert.equal(timers.size, 0);
  assert.equal(changes.length, 2);
});

test('expired or missing progress falls back to authenticated detail and ordinary receipt checks', async () => {
  for (const status of [404, 410, 'failed']) {
    const { watch, done, calls, changes, timers } = harness();
    watch.sync();
    if (status === 'failed') calls[0].resolve({ ...packet(3, 'discard'), status });
    else calls[0].reject({ status });
    await flush();
    watch.sync();
    assert.equal(calls.length, 1);
    assert.equal(changes.length, 0);
    assert.equal(done.length, 1);
    assert.equal(timers.size, 0);
    assert.equal(watch.healthy(), false);
  }
});

// Minimal text-only document. Unknown HTML insertion methods deliberately
// throw so streamed content must use the same safe builder as the final reply.
function node(localName, text = '', className = '') {
  const el = {
    localName, className, childNodes: [], isConnected: true, classList: { add() {} },
    setAttribute(name, value) { this[name] = value; },
    append(...children) { for (const c of children) this.insertBefore(c, null); },
    insertBefore(c, next) {
      if (typeof c !== 'string') { c.remove(); c.parent = this; }
      this.childNodes.splice(next ? this.childNodes.indexOf(next) : this.childNodes.length, 0, c);
    },
    remove() {
      if (!this.parent) return;
      this.parent.childNodes.splice(this.parent.childNodes.indexOf(this), 1);
      this.parent = null;
    },
    replaceWith(c) { this.parent.insertBefore(c, this); this.remove(); },
    replaceChildren(...children) { this.childNodes.length = 0; this.append(...children); },
    get lastChild() { return this.childNodes.at(-1); },
    set textContent(value) { this.replaceChildren(value); },
    get textContent() { return this.childNodes.map(c => c.textContent ?? c).join(''); },
    querySelectorAll() { return []; }, querySelector() { return null; }, addEventListener() {}
  };
  if (text) el.append(text);
  return el;
}

test('streamed Markdown keeps committed paragraphs, handles code fences and rewrites, and never executes HTML', () => {
  const ui = { node, URL };
  runInNewContext(progress + formatter, ui);
  const draft = { body: node('div'), text: '', offset: 0, fixed: 0 };
  const render = text => ui.workbenchPartial(draft, text, ui.formattedReply);
  const prefix = '**结果**\r\n\r\n';
  const fenced = '\x60\x60\x60html\n<img onerror=alert(1)>\n\nx';
  render(prefix + fenced);
  const stable = draft.body.childNodes[0];
  assert.equal(stable.textContent, '结果');
  assert.equal(draft.fixed, 1);
  render(prefix + fenced + 'y\n\x60\x60\x60\n\n[来源](https://example.org/doc)');
  assert.equal(draft.body.childNodes[0], stable);
  assert.deepEqual(draft.body.childNodes.map(el => el.localName), ['p', 'pre', 'p']);
  assert.equal(draft.body.childNodes[1].textContent, '<img onerror=alert(1)>\n\nxy');
  const last = draft.body.lastChild;
  assert.equal(last.childNodes[1].rel, 'noopener noreferrer nofollow');
  render(draft.text);
  assert.equal(draft.body.lastChild, last);
  render('更正后的答复');
  assert.equal(draft.body.textContent, '更正后的答复');
  render('');
  assert.equal(draft.body.childNodes.length, 0);
});

function page() {
  const test = harness();
  const { ui } = test;
  const transcript = node('div'), stream = { scrollHeight: 1000, scrollTop: 0, clientHeight: 380 };
  const question = { role: 'user', id: 'q', content: '提问', request_id: 'turn', files: [] };
  const state = { id: 'chat', detail: { thread, messages: [question] }, threads: [], status: { online: true } };
  Object.assign(ui, { node, state, stream, transcript, el: () => node('div'), visible: () => true,
    updateLatest() {}, reveal() {}, stopReading() {}, replyActions: () => node('div','复制'),
    fileCard: file => node('div', file.name), actionButton: label => node('button',label), retryMessage() {},
    loadDetail: mode => test.done.push(mode) });
  runInNewContext(formatter + detail + '\nfunction updateControls() { liveReply?.watch.sync(); }', ui);
  ui.renderDetail('open');
  return { ...test, transcript, stream, state };
}

test('live article updates without taking scroll or focus and is replaced once by verified content with files', async () => {
  const { ui, calls, tick, done, state, stream, transcript } = page();
  const [question, article] = transcript.childNodes;
  stream.scrollTop = 180;
  calls[0].resolve(packet(1, '未完成'));
  await flush();
  assert.equal(article.textContent, '未完成正在回答');
  assert.equal(stream.scrollTop, 180);
  tick();
  calls[1].resolve({ ...packet(2, 'discard'), status: 'completed' });
  await flush();
  assert.deepEqual(done, ['sync']);
  const previous = state.detail;
  state.detail = { thread: { ...thread, status: 'completed' }, messages: [...previous.messages,
    { role: 'assistant', id: 'a', request_id: 'turn', content: '成品', files: [{ mime: 'application/pdf', name: '练习.pdf' }] }] };
  ui.renderDetail('sync', 'reply', previous);
  assert.equal(transcript.childNodes[0], question);
  assert.equal(transcript.childNodes.length, 2);
  assert.equal(transcript.lastChild.textContent, '成品练习.pdf复制');
  assert.equal(stream.scrollTop, 180);
});

test('switching chats, rechecking ownership, hiding the page or losing connectivity suspends live rendering', async () => {
  for (const pause of [
    ui => { ui.state.id = 'another'; }, ui => { ui.state = null; },
    ui => { ui.state.status.online = false; }, ui => { ui.state.checking = true; },
    ui => { ui.visible = () => false; }, ui => { ui.releaseLiveReply(); }
  ]) {
    const { ui, calls, transcript, timers } = page();
    pause(ui);
    ui.updateControls();
    assert.equal(calls[0].signal.aborted, true);
    calls[0].resolve(packet(1, '上一账号的回复'));
    await flush();
    assert.equal(transcript.lastChild.textContent, '正在处理');
    assert.equal(timers.size, 0);
  }
});
