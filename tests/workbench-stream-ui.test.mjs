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
    AbortController, URL, Date:class extends Date { static now(){return 10000;} },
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
    nodeType: 1, localName, className, childNodes: [], dataset: {}, isConnected: true, classList: { add() {}, contains: name => className.split(' ').includes(name) },
    setAttribute(name, value) { this[name] = value; },
    append(...children) { for (const c of children) this.insertBefore(c, null); },
    insertBefore(c, next) {
      if (typeof c === 'string') c = {
        nodeType: 3, data: c, get length() { return this.data.length; },
        get textContent() { return this.data; }, appendData(s) { this.data += s; }
      };
      c.remove?.();
      c.parent = c.parentElement = this;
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
    querySelectorAll() { return []; }, querySelector() { return null; }, addEventListener() {}, scrollIntoView() {}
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

test('Markdown tables preserve literal pipes, alignment, inline formatting and escaped punctuation', () => {
  const ui = { node, URL };
  runInNewContext(formatter, ui);
  const body = ui.formattedReply('| 项目 | 内容 | 结果 |\n|:--|:-:|-:|\n' +
    '| ***重点*** | `x|y`<br>a\\|b | ~~旧~~ **新** |\n| _注_ | a_b_c | \\* |');
  const table = body.lastChild.lastChild;
  const [head, rows] = table.childNodes;
  assert.equal(head.lastChild.childNodes[0].scope, 'col');
  assert.deepEqual(rows.childNodes.map(row => row.childNodes.length), [3, 3]);
  const [a, b, c] = rows.childNodes[0].childNodes;
  assert.equal(a.childNodes[1].childNodes[1].localName, 'em');
  assert.equal(b.align, 'center');
  assert.equal(b.textContent, 'x|ya|b');
  assert.equal(b.childNodes[3].localName, 'br');
  assert.equal(c.align, 'right');
  assert.equal(c.childNodes[1].localName, 'del');
  assert.equal(rows.lastChild.textContent, '注a_b_c*');
});

test('a blank line in an open equation, nested list or four-backtick fence is not a commit point', () => {
  const ui = { node, URL, katex: { render(tex, output, options) {
    assert.equal(options.output, 'mathml');
    assert.equal(options.displayMode, true);
    output.append(tex.trim());
  } } };
  runInNewContext(progress + formatter, ui);
  const draft = { body: node('div'), text: '', offset: 0, fixed: 0 };
  const paint = text => ui.workbenchPartial(draft, text, ui.formattedReply);
  paint('段落\n\n\\[\na+b\n\n');
  assert.equal(draft.fixed, 1);
  paint(draft.text + '=c\n\\]\n\n3. 步骤一\n\n   - 甲\n');
  const equation = draft.body.childNodes[1];
  assert.equal(equation.className, 'wb-equation');
  assert.equal(equation.textContent, 'a+b\n\n=c');
  paint(draft.text + '   - 乙\n4. 步骤二\n\n````md\n```js\n\n');
  const list = draft.body.childNodes[2];
  assert.equal(list.start, 3);
  assert.equal(list.childNodes.length, 2);
  assert.equal(list.childNodes[0].lastChild.localName, 'ul');
  assert.equal(list.childNodes[0].lastChild.textContent, '甲乙');
  assert.equal(draft.fixed, 3);
  paint(draft.text + '```\n````');
  assert.equal(draft.body.lastChild.textContent, '```js\n\n```');
  assert.equal(draft.body.childNodes[1], equation);
});

test('unavailable math library preserves source, currency and code without embedding markup', () => {
  const ui = { node, URL };
  runInNewContext(formatter, ui);
  const prose = '$5 和 $10。$x^2$，\\(\\frac{2}{3}\\)，`$y$`，<img src=x>';
  assert.equal(ui.formattedReply(prose).textContent, prose.replaceAll('`',''));
  assert.equal(ui.formattedReply('$$\n\\unknown{x}\n$$').textContent, '$$\n\\unknown{x}\n$$');
});

function page(arrival = '') {
  const test = harness();
  const { ui } = test;
  const frames = [];
  const transcript = node('div'), stream = { scrollHeight: 1000, scrollTop: 0, clientHeight: 380, focus() {} };
  const question = { role: 'user', id: 'q', content: '提问', request_id: 'turn', files: [] };
  const records = new Map();
  const tab = { pending(key,value) {
    if (value === undefined) return records.get(key);
    if (value === null) records.delete(key); else records.set(key,structuredClone(value));
    return true;
  }};
  const state = { tab, id: 'chat', detail: { thread, messages: [question] }, threads: [], status: { online: true } };
  Object.assign(ui, { node, state, stream, transcript, el: () => node('div'), visible: () => true, autoPreview:()=>false,
    document:{createElementNS:(_, tag) => node(tag)}, base:'/api/workbench/', fileUrl:id => '/api/workbench/files/' + id,
    requestAnimationFrame(fn) { return frames.push(fn); },
    reducedMotion: { matches: false },
    updateDraftControls() {}, updateLatest() {}, reveal() {}, stopReading() {}, replyActions: () => node('div','复制'),
    fileCard: file => node('div', file.name, 'wb-file wb-delivery'), actionButton: label => node('button',label), iconButton: () => node('button'),
    loadDetail: mode => test.done.push(mode) });
  runInNewContext(formatter + detail + '\nfunction updateControls() { liveReply?.watch.sync(); }', ui);
  ui.renderDetail('open', arrival);
  function complete(content, status = 'completed', arrival = 'reply') {
    const previous = state.detail;
    state.detail = { thread: { ...thread, status }, messages: [question,
      { role: 'assistant', id: 'a', request_id: 'turn', content, files: [] }] };
    ui.renderDetail('sync', arrival, previous);
    return transcript.lastChild.childNodes[0];
  }
  return { ...test, transcript, stream, state, frames, complete };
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

test('selection near the end pauses follow until the reader clears it', async () => {
  const { ui, calls, tick, stream, transcript } = page();
  stream.scrollTop = 615;
  transcript.contains = () => true;
  ui.getSelection = () => ({ isCollapsed:false, anchorNode:transcript.firstChild });
  calls[0].resolve(packet(1, '正在阅读'));
  await flush();
  assert.equal(stream.scrollTop, 615);
  ui.getSelection = () => null;
  tick();
  calls[1].resolve(packet(2, '正在阅读下一段'));
  await flush();
  assert.equal(stream.scrollTop, stream.scrollHeight);
});

test('snapshots and verified replies are readable immediately, without hiding or replaying the tail', async () => {
  const { calls, tick, transcript, frames, complete } = page('sent');
  const body = transcript.lastChild.childNodes[0];
  calls[0].resolve(packet(1, '**课堂**\n\n第一步'));
  await flush();
  assert.equal(body.textContent, '课堂第一步');
  assert.ok(!body.lastChild.hidden);
  const heading = body.childNodes[0];
  tick();
  calls[1].resolve(packet(2, '**课堂**\n\n第一步，先看图。'));
  await flush();
  assert.equal(body.textContent, '课堂第一步，先看图。');
  assert.equal(body.childNodes[0], heading);
  const final = complete('**课堂**\n\n第一步，先看图。再提问。');
  assert.equal(final.textContent, '课堂第一步，先看图。再提问。');
  assert.equal(frames.length, 0);
});

test('instant completions retain whole graphemes, active links and final Markdown', () => {
  const { complete, frames } = page();
  const body = complete('👩‍🏫e\u0301[参考](https://example.org/doc)\n\n`示例`', 'completed', 'sent');
  const link = body.childNodes[0].childNodes[1];
  assert.equal(link.textContent, '参考');
  assert.ok(!link.inert);
  assert.equal(body.textContent, '👩‍🏫e\u0301参考示例');
  assert.equal(frames.length, 0);
});

test('reset, corrected and failed snapshots discard pending characters and never animate a failure', async () => {
  const { calls, tick, transcript, frames, complete } = page();
  const body = transcript.lastChild.childNodes[0];
  const revisions = ['旧回复', '新内容', '', '👩', '👩‍🏫继续'];
  for (const [i, target] of revisions.entries()) {
    if (i) tick();
    calls[i].resolve(packet(i + 1, target));
    await flush();
    assert.equal(body.textContent, target);
  }
  assert.equal(complete('本次失败', 'failed').textContent, '本次失败');
  assert.equal(frames.length, 0);
});

test('opening history, reduced motion, interruption and abnormally large bursts leave no stale animation', async () => {
  const old = page('thread');
  old.calls[0].resolve(packet(1, '已显示的部分'));
  await flush();
  assert.equal(old.transcript.lastChild.childNodes[0].textContent, '已显示的部分');
  assert.equal(old.complete('历史全文', 'completed', 'thread').textContent, '历史全文');
  assert.equal(old.frames.length, 0);
  const { ui, frames, complete } = page();
  const body = complete('一次收齐的答案');
  assert.equal(body.textContent, '一次收齐的答案');
  assert.notEqual(body['aria-busy'], 'true');
  ui.reducedMotion.matches = true;
  assert.equal(complete('减少动态效果').textContent, '减少动态效果');
  assert.equal(frames.length, 0);
  const big = page();
  const all = '文'.repeat(60000);
  const text = big.complete(all);
  assert.equal(text.textContent, all);
  assert.equal(big.frames.length, 0);
  const leaving = page();
  leaving.complete('还有一些字');
  leaving.ui.releaseLiveReply();
  assert.equal(leaving.frames.length, 0);
});

test('draining stops new submissions but an existing lease can still ask and receive an answer', async () => {
  const { ui, calls, transcript, state } = page();
  state.status = { online: false };
  ui.updateControls();
  assert.equal(calls[0].signal.aborted, false);
  calls[0].resolve({ ...packet(1, ''), question: { id: 'date', blocking: true,
    questions: [{ title: '哪天？', options: [] }] } });
  await flush();
  const form = transcript.lastChild.lastChild;
  assert.equal(form.localName, 'form');
  form.childNodes[2].lastChild.value = '周二';
  ui.jsonRequest = (method, data) => ({ method, data });
  let posted;
  ui.request = async (path, options) => { posted = { path, ...options }; };
  await form.onsubmit({ preventDefault() {} });
  assert.equal(posted.path, 'questions/turn');
  assert.equal(posted.method, 'POST');
  assert.equal(posted.data.question_id, 'date');
  assert.deepEqual([...posted.data.answers], ['周二']);
  assert.equal(form.parent, null);
});

test('switching chats, rechecking ownership, hiding the page or losing connectivity suspends live rendering', async () => {
  for (const pause of [
    ui => { ui.state.id = 'another'; }, ui => { ui.state = null; },
    ui => { ui.state.status = { online: false, disconnected: true }; }, ui => { ui.state.checking = true; },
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

test('a confirmed queued detail saves one poll and rechecks immediately on reconnect', async () => {
  const {ui, calls, timers, tick} = harness();
  const paints = [];
  const watch = ui.watchWorkbenchProgress({...thread,queued:true}, ui.request, () => true,
    (_, label) => paints.push(label), () => {}, null, () => {});
  watch.sync();
  watch.sync();
  assert.deepEqual(paints,['正在排队']);
  assert.equal(calls.length,0);
  tick(75);
  calls[0].resolve({...thread,queued:false,revision:0});
  await flush();
  assert.deepEqual(paints,['正在排队','正在处理']);
  watch.pause();
  assert.equal(timers.size,0);
  watch.sync();
  assert.equal(calls.length,2);
});

test('initial short answers have a fast polling window and no synthetic intermediate text', async () => {
  const { calls, transcript, tick } = page();
  const idle = { ...thread, queued:false, revision:0, signals:[] };
  for (let i=0;i<5;i++) {
    calls[i].resolve(idle);
    await flush();
    assert.equal(transcript.lastChild.childNodes[0].textContent,'');
    tick(35);
  }
  calls[5].resolve({...packet(1,'夏夏'),queued:false,signals:[]});
  await flush();
  assert.equal(transcript.lastChild.childNodes[0].textContent,'夏夏');
  tick(35);
});

test('live polls follow actual queue and tool events, slow down when idle and preserve the current question', async () => {
  const { calls, transcript, tick, ui } = page();
  const article = transcript.lastChild;
  const idle = { ...thread, queued:true, revision:0, signals:[] };
  calls[0].resolve(idle);
  await flush();
  assert.match(article.textContent, /正在排队/);
  tick(75);
  const question = { id:'ask', blocking:true, questions:[{title:'哪天？',options:[]}] };
  const activity = { plan:[{title:'核对日期', state:'inProgress', agent:0}],
    steps:[{title:'执行命令', state:'completed', agent:1}], agents:[{title:'并行子任务',state:'completed',agent:1}] };
  calls[1].resolve({ ...packet(1,''), queued:false, signals:[], question, activity, tokens:0, units:0 });
  await flush();
  const form = article.lastChild;
  assert.equal(form.localName, 'form');
  assert.match(article.textContent, /计划 0\/1/);
  assert.match(article.textContent, /子任务 1 · 执行命令/);
  assert.doesNotMatch(article.textContent, /正在排队|已上报/);
  form.childNodes[2].lastChild.value = '周二';
  const draft = {};
  ui.draft = () => draft;
  for (const [i, delay] of [350,500,950,1500].entries()) {
    tick(delay);
    const call = calls[i+2];
    assert.match(call.path, /after=1&live=1&asked=ask/);
    if (i) assert.match(call.path, /settled=n/);
    call.resolve({ ...thread, revision:1, queued:false, question:{id:'ask',blocking:true},
      ...(!i && {signals:[{nonce:'n',kind:'steer',message:'更正',outcome:'accepted'}]}) });
    await flush();
    assert.equal(article.lastChild,form);
    assert.equal(form.childNodes[2].lastChild.value,'周二');
  }
  tick(1500);
  calls.at(-1).resolve({ ...packet(2,''), queued:false, activity:{...activity,plan:[]}, tokens:150,units:15000 });
  await flush();
  assert.equal(form.parent,null);
  assert.doesNotMatch(article.textContent, /150 Token|150 点|已上报/);
  assert.match(article.textContent, /已接收更正/);
  assert.doesNotMatch(article.textContent,/核对日期/);
});

test('usage never adds a chat row, including old receipts and subtasks, while public prose stays intact', async () => {
  const { ui, state, transcript, calls, complete } = page();
  const receipt = {tokens:86285, units:34514000, incomplete:true};
  calls[0].resolve({...packet(1,''),...receipt});
  await flush();
  assert.equal(transcript.lastChild.childNodes.length, 2);
  const prose = '关于 150 Token 和 150 点的说明。';
  complete(prose);
  state.detail.messages[1] = {...state.detail.messages[1], receipt};
  ui.renderDetail('sync');
  assert.equal(transcript.lastChild.childNodes[0].textContent, prose);
  const activity = {agents:[{agent:1,title:'并行子任务 · 200 Token',state:'inProgress'}],plan:[],
    steps:[{agent:0,kind:'commentary',title:prose,state:'update'}]};
  const log = ui.executionView({...receipt,activity},true);
  assert.match(log.textContent,/子任务 1/);
  assert.match(log.textContent,/150 Token 和 150 点/);
  assert.doesNotMatch(log.textContent,/200 Token|86,285|345,140|回报不全|已上报/);
});

test('web search keeps its icon and expansion through progress, completion and history', () => {
  const {ui} = page();
  const step = {agent:0,kind:'webSearch',title:'网络搜索',detail:'招生简章\nhttps://example.org',state:'inProgress',at:1};
  const packet = steps => ({activity:{steps,agents:[],plan:[]}});
  const log = ui.executionView(packet([step]),true);
  const group = log.lastChild, mark = group.childNodes[0].childNodes[0];
  assert.equal(mark.localName,'svg');
  assert.equal(group.open,false);
  assert.equal(group.parts.label.textContent,'正在搜索网页');
  assert.equal(group.parts.hint.textContent,'招生简章');
  group.open = true;
  const finished = {...step,state:'completed'};
  log.paint(packet([finished,{...finished,at:2}]),false);
  assert.equal(group.childNodes[0].childNodes[0],mark);
  assert.equal(group.open,true);
  assert.equal(group.parts.label.textContent,'已搜索网页 2 次');
  assert.equal(group.parts.hint.hidden,true);
  assert.match(group.lastChild.textContent,/https:\/\/example.org/);
  assert.equal(ui.executionView(packet([finished])).lastChild.parts.label.textContent,'已搜索网页');
  assert.equal(ui.executionView(packet([{...step,state:'failed'}])).lastChild.parts.label.textContent,'网页搜索失败');
});

test('viewed images use their own references, never guessed attachments, with one legacy fallback', () => {
  const {ui} = page();
  const item = {agent:0,kind:'imageView',title:'查看图片',state:'completed'};
  const packet = steps => ({activity:{steps,agents:[],plan:[]}});
  const log = ui.executionView(packet([{...item,previewPending:true}]),true);
  assert.match(log.textContent,/预览加载中/);
  const group = log.lastChild;
  group.open = true;
  log.paint(packet([{...item,fileId:'older'},...['a','b','c','d'].map(previewId=>({...item,previewId}))]),false);
  assert.equal(group.parts.label.textContent,'已查看 5 张图像');
  const thumbs = group.lastChild.childNodes;
  assert.deepEqual(thumbs.map(btn=>btn.lastChild.src),['/api/workbench/files/older?preview=1',
    ...['a','b','c','d'].map(id=>'/api/workbench/viewed-images/'+id)]);
  thumbs[1].lastChild.onerror();
  assert.match(group.lastChild.textContent,/图像 2 暂无预览/);
  log.paint(packet(Array(5).fill(item)),false);
  assert.equal(group.lastChild.textContent,'这组图像未保存预览。');
});

test('only rendered events are acknowledged and text-only updates preserve the visible log', async () => {
  const { calls, tick, transcript } = page();
  const article = transcript.lastChild;
  const activity = {plan:[],agents:[],steps:[{agent:0,title:'已执行',kind:'commentary',state:'update'}]};
  calls[0].resolve({...packet(1,'一'),queued:false,activity,snapshot:'first'});
  await flush();
  tick(35);
  assert.match(calls[1].path, /snapshot=first/);
  calls[1].resolve({...packet(2,'一二'),queued:false,snapshot:'first'});
  await flush();
  assert.match(article.textContent,/已执行.*一二/);
  tick(35);
  assert.match(calls[2].path, /snapshot=first/);
  calls[2].resolve({...packet(3,'一二三'),queued:false,activity:{plan:[],agents:[],steps:[]}});
  await flush();
  tick(35);
  assert.doesNotMatch(calls[3].path, /snapshot=/);
  assert.doesNotMatch(article.textContent,/已执行/);
});

test('live commentary updates in place, thinking requires a public event and the answer follows real snapshots', async () => {
  const { calls, tick, transcript } = page();
  const article = transcript.lastChild, stage = article.lastChild;
  const live = (revision, title, text, thinking=false) => ({
    ...packet(revision,text,text ? '正在回答' : '正在处理'), queued:false, signals:[],
    activity:{plan:[],agents:[],thinking,steps:[{title,agent:0,kind:'commentary',at:10,state:'update'}]}
  });
  calls[0].resolve(live(1,'先看图',''));
  await flush();
  const note = article.childNodes[0].childNodes[0];
  assert.equal(note.textContent,'先看图');
  assert.equal(stage.textContent,'正在处理');
  tick(35);
  calls[1].resolve(live(2,'先看图，再核对数据。','',true));
  await flush();
  assert.equal(article.childNodes[0].childNodes[0],note);
  assert.equal(note.textContent,'先看图，再核对数据。');
  assert.equal(stage.textContent,'正在思考');
  assert.equal(stage.hidden,false);
  tick(35);
  calls[2].resolve(live(3,note.textContent,'**结果**'));
  await flush();
  assert.equal(article.childNodes[1].textContent,'结果');
  assert.equal(stage.hidden,true);
  tick(35);
  calls[3].resolve({...thread,revision:3,queued:false});
  await flush();
  tick(35);
  calls[4].resolve({...thread,revision:3,queued:false});
  await flush();
  tick(75);
});

test('history logs open on demand and unchanged articles survive paging while edits rebuild their actions', () => {
  const { ui, state, transcript, complete } = page();
  complete('表格');
  const activity = { agents:[], plan:[],
    steps:Array.from({length:64}, (_,i) => ({agent:0,title:'工具'+i,state:'completed'})) };
  // A reloaded detail includes execution data the previous page did not have.
  state.detail.messages[1] = { ...state.detail.messages[1], activity };
  ui.renderDetail('sync');
  const article = transcript.lastChild;
  const details = article.childNodes[0].childNodes[0];
  assert.equal(details.hidden, false);
  assert.equal(details.lastChild.childNodes.length, 0);
  details.open = true;
  details.ontoggle();
  assert.equal(details.lastChild.childNodes.length, 64);
  assert.match(details.textContent, /工具63/);
  state.detail.messages = structuredClone(state.detail.messages);
  ui.renderDetail('sync');
  assert.equal(transcript.lastChild, article);
  state.detail.messages.unshift({role:'user',id:'old',content:'更早的问题',files:[]});
  ui.renderDetail('earlier');
  assert.equal(transcript.lastChild, article);
  assert.equal(details.open,true);
  state.detail.messages.at(-1).files = [{id:'new',mime:'text/plain',name:'新附件'}];
  ui.renderDetail('sync');
  assert.notEqual(transcript.lastChild, article);
  assert.match(transcript.lastChild.textContent, /新附件/);
});

test('a lost steer response can be retried once by nonce and reconciled by progress without another POST', async () => {
  const { ui, calls, tick, transcript } = page();
  const posted = [], d = { files:[] };
  const notice = node('span'), input = { value:'改成 42' };
  Object.assign(ui, {
    draft: () => d, input, crypto, notice: text => { notice.textContent = text || ''; },
    el: () => notice, updateDraft() {}, jsonRequest: (_, data) => data,
    request: async (path, payload) => {
      assert.equal(path,'signals/turn');
      posted.push(payload);
      throw new TypeError('lost response');
    }
  });
  calls[0].resolve({ ...thread, revision:0, queued:false, signals:[] });
  await flush();
  await Promise.all([ui.sendSignal('steer'),ui.sendSignal('steer')]);
  assert.equal(posted.length, 1);
  assert.equal(input.value,'改成 42');
  await ui.sendSignal('steer');
  assert.equal(posted[1].nonce,posted[0].nonce);
  tick(120);
  calls.at(-1).resolve({ ...thread, revision:0, queued:false, signals:[{ ...posted[0], outcome:'accepted' }] });
  await flush();
  assert.equal(input.value,'');
  assert.equal(d.steer,undefined);
  assert.match(transcript.textContent, /已接收改成 42/);
  input.value = '下一项';
  await ui.sendSignal('stop');
  tick(120);
  calls.at(-1).resolve({ ...thread, revision:0, queued:false, signals:[{ ...posted[2], outcome:'pending' }] });
  await flush();
  await ui.sendSignal('stop');
  await ui.sendSignal('steer');
  assert.equal(posted.length,3);
  assert.equal(input.value,'下一项');
  assert.match(transcript.textContent,/等待处理 · 停止任务/);
});

test('overlapping status refreshes share a request and recover once, with no offline detail or duplicate active receipt', async () => {
  const paths = [], current = { id:thread.id, detail:{thread}, pollRevision:0 };
  let status = Promise.withResolvers();
  const ui = {
    state:current, visible:()=>true, pollTimer:null, clearTimeout(){}, setTimeout(){},
    request(path) { paths.push(path); return status.promise; },
    el:()=>({}), picker:{}, renderAccount(){}, syncComposer(){}, syncQueue(){}, updateControls(){},
    loadHistory(){ paths.push('history'); }, loadDetail(){ paths.push('detail'); },
    workbenchReceipts:()=>[thread], liveReply:{ watch:{healthy:()=>true} }
  };
  runInNewContext(slice('      async function checkReceipt(', '      function setSidebar('),ui);
  const online = {online:true,extensions:[],max_bytes:1};
  const first = ui.poll(true);
  await ui.poll(true);
  status.resolve(online);
  await first;
  assert.deepEqual(paths.splice(0), ['status','history']);
  await ui.poll();
  assert.deepEqual(paths.splice(0), ['status']);
  status = Promise.withResolvers();
  const offline = ui.poll(true);
  status.reject(new Error('offline'));
  await offline;
  assert.deepEqual(paths.splice(0), ['status']);
  assert.equal(current.status.disconnected,true);
  status = Promise.withResolvers();
  const recovery = ui.poll();
  await ui.poll(true);
  status.resolve(online);
  await recovery;
  assert.deepEqual(paths, ['status','history','detail']);
});
