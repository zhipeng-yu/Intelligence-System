import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { fixture } from './network-fixture.mjs';
import { onRequest } from '../functions/api/workbench/[[path]].js';

const id = () => crypto.randomUUID();
const form = values => {
  const body = new FormData();
  for (const [key, value] of Object.entries(values)) body.set(key, value);
  return body;
};

async function setup(t, version = 16) {
  const { env, db } = await fixture(t, false, false);
  const sql = db.sql;
  const migrate = name => sql.exec(readFileSync(new URL('../migrations/' + name + '.sql', import.meta.url), 'utf8'));
  for (const name of ['0011_workbench', '0012_workbench_uploads', '0013_workbench_organization',
    '0014_workbench_models']) migrate(name);
  const upgrade = () => migrate('0015_workbench_progress');
  const parallelChats = () => migrate('0016_workbench_parallel_chats');
  const fourChats = () => migrate('0017_workbench_four_chats');
  const eightChats = () => migrate('0018_workbench_eight_chats');
  if (version >= 15) upgrade();
  if (version >= 16) parallelChats();
  if (version >= 17) fourChats();
  if (version >= 18) eightChats();
  if (version >= 19) migrate('0019_workbench_options');
  env.WORKBENCH_DEMO = '1';
  env.WORKBENCH_WORKER_KEY = id();
  env.BUCKET = { async put() {}, async delete() {} };

  async function call(path, { user = 0, worker = false, body, method, headers = {} } = {}, status = 200) {
    const h = new Headers(headers);
    if (worker) h.set('X-Workbench-Key', env.WORKBENCH_WORKER_KEY);
    else if (user !== null) {
      h.set('Cookie', 'ledu_session=session-' + user);
      if (!h.has('X-Workbench-User')) h.set('X-Workbench-User', 'u' + user);
    }
    if (body !== undefined && !(body instanceof FormData)) {
      h.set('Content-Type', 'application/json');
      body = JSON.stringify(body);
    }
    const request = new Request('http://127.0.0.1/api/workbench/' + path,
      { method: method || (body ? 'POST' : 'GET'), headers: h, body });
    const response = await onRequest({ request, env });
    assert.match(response.headers.get('Cache-Control'), /no-store/);
    const result = await response.json();
    assert.equal(response.status, status, path + ' ' + (result.error || response.status));
    return result;
  }
  const worker = (path, body, status = 200) => call('worker/' + path, { worker: true, body }, status);
  const send = (user = 0, fields = {}) => call('messages', { user,
    body: form({ request_id: id(), content: '请写一首小诗', ...fields }) }, 202);
  const claim = async parallel => (await worker('claim', { parallel })).job;
  const progress = (job, fields = {}, status) => worker('progress', {
    id: job.id, lease: job.lease, revision: 1, stage: '正在回答', text: '春风', ...fields
  }, status);
  const path = req => 'threads/' + req.thread_id + '/progress?request_id=' + req.request_id;
  const poll = (req, after = 0, user = 0, status) => call(path(req) + '&after=' + after, { user }, status);
  const finish = (job, status = 'completed') => worker('result', form({
    id: job.id, lease: job.lease, status, content: '最终答复'
  }));
  const count = () => sql.prepare('SELECT count(*) n FROM workbench_progress').get().n;
  await worker('heartbeat', { ready: true, demo: true });
  const download = async (job, file, range, worker = true) => {
    const headers = worker ? {
      'X-Workbench-Key': env.WORKBENCH_WORKER_KEY, 'X-Job-Id': job.id, 'X-Job-Lease': job.lease
    } : { Cookie: 'ledu_session=session-0' };
    if (range != null) headers.Range = range;
    const url = 'http://127.0.0.1/api/workbench/' + (worker ? 'worker/' : '') + 'files/' + file.id;
    return onRequest({ env, request: new Request(url, { headers }) });
  };
  return { env, sql, upgrade, parallelChats, fourChats, eightChats, call, worker, send, claim, progress, path, poll, finish, count, download };
}

const empty = (req, status = 'processing') => ({ request_id: req.request_id, status, revision: 0 });

test('0019 isolates finite preferences per turn, clears them at completion and never exposes them in text', async t => {
  const { call, sql, send, claim, finish, progress, poll } = await setup(t, 19);
  for (const options of ['null','[]','{"budget":"ultra"}','{"grade":"0"}','{"tool":"shell"}','{"__proto__":"x"}']) {
    await call('messages',{body:form({ request_id:id(), content:'短答', options })},400);
  }
  const choices = { grade:'三', style:'图文', budget:'review' };
  const receipt = await send(0, {options:JSON.stringify(choices)});
  await send(1);
  const job = await claim(2), other = await claim(2);
  assert.deepEqual(job.options, choices);
  assert.equal(other.options, undefined);
  assert.equal(job.messages[0].content, '请写一首小诗');
  const draft = '```quiz\n哪一个？\nA. 一\nB. 二\n答案：B\n```';
  await progress(job, {text:draft});
  assert.equal((await poll(receipt)).text, draft);
  await poll(receipt, 0, 1, 404);
  await finish(job);
  assert.equal(sql.prepare('SELECT turn_options FROM workbench_jobs WHERE id=?').get(job.id).turn_options, null);
  const page = await call('threads/' + receipt.thread_id);
  assert.ok(page.messages.every(row => !row.options && !row.turn_options));
  await finish(other);
  await send(0, {options:JSON.stringify(choices)});
  await finish(await claim(), 'failed');
  assert.equal(sql.prepare('SELECT count(*) n FROM workbench_jobs WHERE turn_options IS NOT NULL').get().n, 0);
});

test('public snapshots replace older revisions, stay out of history and disappear with the result', async t => {
  const { call, send, claim, progress, poll, finish, count } = await setup(t);
  const req = await send();
  assert.deepEqual(await poll(req), empty(req));
  const job = await claim();
  assert.deepEqual(await poll(req), empty(req));
  assert.deepEqual(await progress(job, { text: '', stage: '正在核对' }), { ok: true });
  assert.deepEqual(await poll(req), { ...empty(req), revision: 1, text: '', stage: '正在核对' });
  await Promise.all([4, 7, 6, 3].map(revision => progress(job, { revision, text: '草稿' + revision })));
  assert.deepEqual(await progress(job, { revision: 7, text: '重试不得覆盖' }), { ok: true });
  assert.deepEqual(await poll(req, 2), { ...empty(req), revision: 7, text: '草稿7', stage: '正在回答' });
  for (const after of [7, 8]) assert.deepEqual(await poll(req, after), { ...empty(req), revision: 7 });
  assert.equal(count(), 1);
  const history = await call('threads/' + req.thread_id);
  assert.equal(history.messages.length, 1);
  assert.ok(!JSON.stringify(history).includes('草稿'));
  await finish(job);
  assert.equal(count(), 0);
  assert.deepEqual(await poll(req, 7), empty(req, 'completed'));
  await progress(job, { revision: 8 }, 409);
  assert.equal((await call('threads/' + req.thread_id)).messages.at(-1).content, '最终答复');
  const followup = await send(0, { thread_id: req.thread_id });
  const next = await claim();
  await progress(next);
  assert.deepEqual(await poll(req), empty(req, 'completed'));
  assert.equal((await poll(followup)).text, '春风');
  await finish(next, 'failed');
  assert.deepEqual(await poll(followup), empty(followup, 'failed'));
  assert.equal(count(), 0);
});

test('progress requires worker key, live matching lease, teacher cookie, account, thread and request', async t => {
  const { call, send, claim, progress, path, poll, count } = await setup(t);
  const req = await send();
  const other = await send(1, { request_id: req.request_id });
  const first = await claim(2);
  const second = await claim(2);
  await call('worker/progress', { body: { id: first.id, lease: first.lease } }, 401);
  await progress(first, { lease: second.lease }, 409);
  await progress(second, { id: first.id }, 409);
  await progress(first, { lease: 'invalid' }, 409);
  assert.equal(count(), 0);
  await progress(first);
  await progress(second, { text: '另一首诗' });
  await call(path(req), { user: null }, 401);
  await call(path(req), { worker: true }, 401);
  await call(path(req), { headers: { 'X-Workbench-User': 'u1' } }, 403);
  await call(path(req), { method: 'DELETE' }, 404);
  await call(path(req), { method: 'POST' }, 404);
  await poll(req, 0, 1, 404);
  await poll(other, 0, 0, 404);
  await poll({ ...req, request_id: id() }, 0, 0, 404);
  await poll({ ...req, thread_id: id() }, 0, 0, 404);
  assert.deepEqual(await poll(req), { ...empty(req), revision: 1, stage: '正在回答', text: '春风' });
  assert.equal((await poll(other, 0, 1)).text, '另一首诗');
  await call('threads/' + req.thread_id, { method: 'DELETE' });
  assert.equal(count(), 1);
  await progress(first, { revision: 2 }, 409);
  await poll(req, 0, 0, 404);
  assert.equal((await poll(other, 0, 1)).text, '另一首诗');
});

test('stage allowlist, length and revision bounds apply before any snapshot write', async t => {
  const { call, send, claim, progress, path, poll, count } = await setup(t);
  const req = await send();
  const job = await claim();
  for (const revision of [0, -1, 1.3, 1e20, false, '1', null]) await progress(job, { revision }, 400);
  for (const after of ['-1', '1.3', '1e2', '9007199254740992', '', '2&after=3']) {
    await poll(req, after, 0, 400);
  }
  await call(path(req) + '&request_id=' + id(), {}, 400);
  await call('threads/' + req.thread_id + '/progress', {}, 400);
  for (const fields of [{ text: 'x'.repeat(60001) }, { text: 'a\0b' }, { text: null }, { stage: '任意状态' },
    { stage: ['正在回答'] }, { stage: undefined }, { debug: '内部字段' }]) {
    await progress(job, fields, 400);
  }
  await progress(job, { text: 'x'.repeat(370000) }, 413);
  assert.equal(count(), 0);
  let revision = 0;
  for (const stage of ['正在处理','正在查找资料','正在生成图片','正在制作文件','正在检查成品','正在计算','正在核对','正在回答']) {
    await progress(job, { stage, revision: ++revision });
    assert.equal((await poll(req)).stage, stage);
  }
  const text = '测'.repeat(60000);
  await progress(job, { text, revision: ++revision });
  assert.equal((await poll(req)).text, text);
  assert.deepEqual(await poll(req, revision), { ...empty(req), revision });
  assert.equal(count(), 1);
});

test('lease and queue expiry, file deletion and account disablement revoke drafts', async t => {
  const { sql, call, send, claim, progress, poll, count } = await setup(t);
  const req = await send();
  const job = await claim();
  await progress(job);
  sql.exec('UPDATE workbench_jobs SET lease_until=0');
  await progress(job, { revision: 2 }, 409);
  assert.deepEqual(await poll(req), empty(req, 'failed'));
  assert.equal(count(), 0);
  const queued = await send();
  sql.exec("UPDATE workbench_jobs SET created_ms=0 WHERE status='queued'");
  assert.deepEqual(await poll(queued), empty(queued, 'failed'));

  const attachment = await send(0, { files: new File(['hello'], '例子.txt', { type: 'text/plain' }) });
  const active = await claim();
  await progress(active);
  await call('files/' + active.messages[0].files[0].id, { method: 'DELETE' });
  assert.deepEqual(await poll(attachment), empty(attachment, 'failed'));
  assert.equal(count(), 0);
  const disabled = await send();
  const last = await claim();
  await progress(last);
  sql.exec("UPDATE users SET enabled=0 WHERE id='u0'");
  assert.equal(count(), 0);
  await poll(disabled, 0, 0, 401);
  await progress(last, { revision: 2 }, 409);
});

test('0015 still enforces the per-teacher cap during rollout, old claims remain serial', async t => {
  const { sql, send, worker, claim, finish } = await setup(t, 15);
  const a = await send(), b = await send(), c = await send(1), d = await send(2);
  for (const parallel of [0, -1, 3, '2', null]) await worker('claim', { parallel }, 400);
  const jobs = (await Promise.all([claim(2), claim(2), claim(2), claim(2)])).filter(Boolean);
  assert.deepEqual(jobs.map(job => job.thread_id).sort(), [a.thread_id, c.thread_id].sort());
  const first = jobs.find(job => job.thread_id === a.thread_id);
  const other = jobs.find(job => job.thread_id === c.thread_id);
  assert.equal(await claim(), null);
  const force = thread => sql.prepare(`UPDATE workbench_jobs SET status='running',lease_hash='fake',
    started_ms=1,lease_until=2 WHERE thread_id=?`).run(thread);
  assert.throws(() => force(d.thread_id), /workbench full/);
  await finish(other);
  assert.throws(() => force(b.thread_id), /UNIQUE/);
  assert.equal(await claim(), null);
  const third = await claim(2);
  assert.equal(third.thread_id, d.thread_id);
  await finish(first);
  assert.equal(await claim(1), null);
  const fourth = await claim(2);
  assert.equal(fourth.thread_id, b.thread_id);
  assert.equal(await claim(2), null);
  await finish(third);
  await finish(fourth);
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(), []);
});

test('live upgrade from 0014 retains active job and queued work, with no progress table required beforehand', async t => {
  const { upgrade, send, claim, progress, poll, finish, count } = await setup(t, 14);
  const req = await send();
  const next = await send(1);
  const active = await claim();
  assert.equal(await claim(2), null);
  assert.deepEqual(await progress(active), { ok: true });
  await progress(active, { lease: 'x'.repeat(43) }, 409);
  assert.deepEqual(await poll(req), empty(req));
  upgrade();
  await progress(active, { revision: 2 });
  assert.equal((await poll(req)).revision, 2);
  assert.equal(await claim(), null);
  const other = await claim(2);
  assert.equal(other.thread_id, next.thread_id);
  await finish(active);
  assert.deepEqual(await poll(req), empty(req, 'completed'));
  await finish(other);
  assert.equal(count(), 0);
});

test('0016 upgrade frees a spare slot for a second chat without replacing the first lease', async t => {
  const { sql, parallelChats, call, send, claim, worker, progress, poll, finish, download } = await setup(t, 15);
  const a = await send(0, { files: new File(['A'], '练习.txt', { type: 'text/plain' }) });
  const b = await send(0, { content: '另一个会话' });
  const first = await claim(2);
  await progress(first, { text: '第一份草稿' });
  assert.equal(await claim(2), null);
  parallelChats();
  assert.equal(await claim(), null);
  assert.equal(await claim(1), null);
  await worker('renew', { id: first.id, lease: first.lease });
  assert.equal((await poll(a)).text, '第一份草稿');
  const second = await claim(2);
  assert.equal(second.thread_id, b.thread_id);
  assert.deepEqual(second.messages.map(message => message.content), ['另一个会话']);
  assert.equal((await download(second, first.messages[0].files[0], 'bytes=0-')).status, 409);
  await progress(second, { text: '第二份草稿' });
  await progress(second, { lease: first.lease, revision: 2 }, 409);
  assert.equal((await poll(a)).text, '第一份草稿');
  assert.equal((await poll(b)).text, '第二份草稿');
  await call('messages', { body: form({ thread_id: b.thread_id, request_id: id(), content: '同会话' }) }, 409);
  await call('threads/' + a.thread_id, { method: 'DELETE' });
  await worker('renew', { id: first.id, lease: first.lease }, 409);
  await worker('renew', { id: second.id, lease: second.lease });
  assert.equal((await poll(b)).text, '第二份草稿');
  await finish(second);
  assert.deepEqual(await poll(b), empty(b, 'completed'));
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(), []);
});

test('0016 racing claims use at most two slots and prefer other teachers before same-teacher FIFO', async t => {
  const { sql, send, claim, finish } = await setup(t);
  const [a, b, c, d, e] = [await send(), await send(), await send(), await send(1), await send(2)];
  const compete = async () => (await Promise.all([claim(2), claim(2), claim(2), claim(2)])).filter(Boolean);
  const jobs = await compete();
  assert.deepEqual(jobs.map(j => j.thread_id).sort(), [a.thread_id, d.thread_id].sort());
  await finish(jobs.find(j => j.thread_id === d.thread_id));
  const other = await claim(2);
  assert.equal(other.thread_id, e.thread_id);
  await finish(other);
  const additional = await compete();
  assert.deepEqual(additional.map(j => j.thread_id), [b.thread_id]);
  assert.equal(await claim(), null);
  assert.equal(await claim(2), null);
  assert.throws(() => sql.prepare(`UPDATE workbench_jobs SET status='running',lease_hash='fake',
    started_ms=1,lease_until=2 WHERE thread_id=?`).run(c.thread_id), /workbench full/);
  await finish(jobs.find(j => j.thread_id === a.thread_id));
  assert.equal(await claim(1), null);
  const last = await claim(2);
  assert.equal(last.thread_id, c.thread_id);
  await finish(additional[0]);
  await finish(last);
  assert.equal(await claim(2), null);
});

test('0016 permits parallel chats but still enforces one pending turn per conversation in SQL', async t => {
  const { sql, send, claim, finish } = await setup(t);
  const req = await send();
  const duplicate = () => sql.prepare(`INSERT INTO workbench_jobs
    (id,thread_id,user_id,request_id,content,created_ms,updated_ms,status)
    VALUES(?,?,'u0',?,'重复任务',?,?,'queued')`).run(id(), req.thread_id, id(), Date.now(), Date.now());
  assert.throws(duplicate, /UNIQUE constraint failed: workbench_jobs.thread_id/);
  const first = await claim(2);
  assert.throws(duplicate, /UNIQUE constraint failed: workbench_jobs.thread_id/);
  await finish(first);
  assert.equal(duplicate().changes, 1);
  assert.equal((await claim(2)).thread_id, req.thread_id);
});

const advertise = (worker, parallel = 4) => worker('heartbeat', { ready: true, demo: true, parallel });
const race = async (claim, slots = 4) => (await Promise.all(Array.from({ length: 12 }, () => claim(slots)))).filter(Boolean);
const offerEight = worker => worker('heartbeat', { ready: true, demo: true, parallel: 4, max_parallel: 8 });

test('0018 preserves four leases, enables eight after handshake and queues the ninth chat of one teacher', async t => {
  const { sql, worker, send, claim, eightChats, call, progress, poll, finish } = await setup(t, 17);
  assert.equal((await offerEight(worker)).parallel, 4);
  const requests = [];
  for (let i = 0; i < 9; i++) requests.push(await send(1, { content: '任务' + i }));
  const first = await race(claim, 8);
  assert.equal(first.length, 4);
  await progress(first[0]);
  const status = () => sql.prepare('SELECT * FROM workbench_service').get();
  const before = status();
  eightChats();
  assert.deepEqual(status(), before);
  assert.equal(await claim(8), null);
  assert.equal((await offerEight(worker)).parallel, 8);
  assert.equal(status().parallel, 8);
  const all = [...first, ...await race(claim, 8)];
  assert.deepEqual(all.map(j => j.thread_id).sort(), requests.slice(0, 8).map(r => r.thread_id).sort());
  assert.equal(new Set(all.map(j => j.lease)).size, 8);
  for (const job of all) await worker('renew', { id: job.id, lease: job.lease });
  assert.equal((await poll(requests.find(r => r.thread_id === first[0].thread_id), 0, 1)).text, '春风');
  await call('messages', { user: 1, body: form({ thread_id: first[0].thread_id, request_id: id(), content: '重复' }) }, 409);
  assert.throws(() => sql.prepare(`UPDATE workbench_jobs SET status='running',lease_hash='test',
    started_ms=1,lease_until=2 WHERE thread_id=?`).run(requests[8].thread_id), /workbench full/);
  assert.throws(() => sql.prepare(`INSERT INTO workbench_jobs
    (id,thread_id,user_id,request_id,content,created_ms,updated_ms,status,lease_hash,started_ms,lease_until)
    VALUES(?,?,'u1',?,'题目',?,?,'running','test',1,2)`).run(
    id(), requests[8].thread_id, id(), Date.now(), Date.now()), /workbench full/);
  await finish(all[0]);
  const next = await race(claim, 8);
  assert.deepEqual(next.map(j => j.thread_id), [requests[8].thread_id]);
  await advertise(worker, 4);
  await send(2);
  await Promise.all(all.slice(1, 5).map(j => finish(j)));
  assert.equal(await claim(8), null);
  await finish(next[0]);
  assert.ok(await claim(4));
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(), []);
});

test('eight slots share capacity across accounts, keep replies private and refill without preemption', async t => {
  const { worker, send, claim, progress, poll, finish } = await setup(t, 18);
  for (const value of [0, 3, 5, 9, 16, '8', null, true]) {
    await worker('claim', { parallel: value }, 400);
    await worker('heartbeat', { ready: true, demo: true, parallel: 4, max_parallel: value }, 400);
  }
  assert.equal((await offerEight(worker)).parallel, 8);
  const chats = [];
  for (const user of [0,0,0,0,0,1,1,1,1,1]) chats.push(await send(user));
  const jobs = await race(claim, 8);
  assert.deepEqual(jobs.map(j => j.thread_id).sort(), chats.filter((_, i) => i % 5 < 4).map(r => r.thread_id).sort());
  for (const job of jobs) {
    const i = chats.findIndex(c => c.thread_id === job.thread_id);
    const owner = Number(i >= 5);
    await progress(job, { text: '回复' + i });
    assert.equal((await poll(chats[i], 0, owner)).text, '回复' + i);
    await poll(chats[i], 0, 1 - owner, 404);
  }
  const late = await send(2);
  assert.equal(await claim(8), null);
  await finish(jobs.find(j => j.thread_id === chats[5].thread_id));
  const third = await claim(8);
  assert.equal(third.thread_id, late.thread_id);
  await finish(third);
  assert.equal((await claim(8)).thread_id, chats[9].thread_id);
});

test('0017 upgrades two live leases in place and fills four distinct chats of one teacher only after negotiation', async t => {
  const { sql, fourChats, worker, call, send, claim, progress, poll, finish } = await setup(t);
  for (const value of [0, 3, 5, '4', null, true]) {
    await worker('claim', { parallel: value }, 400);
    await worker('heartbeat', { ready: true, demo: true, parallel: value }, 400);
  }
  assert.equal((await advertise(worker)).parallel, 2);
  const requests = [];
  for (let i = 0; i < 6; i++) requests.push(await send(0, { content: '题目' + i }));
  const a = await claim(4), b = await claim(4);
  assert.equal(await claim(4), null);
  await progress(a);
  fourChats();
  assert.equal(await claim(4), null);
  assert.equal((await advertise(worker)).parallel, 4);
  assert.equal(sql.prepare('SELECT parallel FROM workbench_service').get().parallel, 4);
  assert.equal('parallel' in await call('status'), false);
  await worker('renew', { id: a.id, lease: a.lease });
  assert.equal((await poll(requests[0])).text, '春风');
  await call('messages', { body: form({ thread_id: a.thread_id, request_id: id(), content: '重复' }) }, 409);
  assert.equal(await claim(2), null);
  const more = await race(claim);
  assert.deepEqual(more.map(j => j.thread_id).sort(), requests.slice(2, 4).map(r => r.thread_id).sort());
  assert.equal(new Set([a, b, ...more].map(j => j.lease)).size, 4);
  assert.throws(() => sql.prepare(`UPDATE workbench_jobs SET status='running',lease_hash='test',
    started_ms=1,lease_until=2 WHERE thread_id=?`).run(requests[4].thread_id), /workbench full/);
  assert.throws(() => sql.prepare(`INSERT INTO workbench_jobs
    (id,thread_id,user_id,request_id,content,created_ms,updated_ms,status,lease_hash,started_ms,lease_until)
    VALUES(?,?,'u0',?,'题目',?,?,'running','test',1,2)`).run(
    id(), requests[4].thread_id, id(), Date.now(), Date.now()), /workbench full/);
  await finish(b);
  const [next] = await race(claim);
  assert.equal(next.thread_id, requests[4].thread_id);
  // Older workers can resume claiming at two without interrupting live jobs.
  await worker('heartbeat', { ready: true, demo: true });
  await Promise.all(more.map(job => finish(job)));
  assert.equal(await claim(4), null);
  await finish(next);
  assert.equal((await claim(2)).thread_id, requests[5].thread_id);
  await finish(a);
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(), []);
});

test('four slots balance concurrent teachers, keep drafts and files private and refill without preemption', async t => {
  const { sql, worker, send, claim, call, progress, poll, finish, download } = await setup(t, 17);
  await advertise(worker);
  const queued = [];
  for (const user of [0, 0, 0, 0, 1, 1, 1]) {
    queued.push(await send(user, { content: '聊天' + queued.length,
      files: new File(['文本' + queued.length], '同名.txt', { type: 'text/plain' }) }));
  }
  const running = await race(claim);
  const jobs = queued.map(req => running.find(j => j.thread_id === req.thread_id));
  const order = [0, 1, 4, 5];
  assert.deepEqual(jobs.map((j, i) => j ? i : null).filter(i => i !== null), order);
  for (const i of order) {
    const other = jobs[i ^ 4];
    assert.deepEqual(jobs[i].messages.map(m => m.content), ['聊天' + i]);
    await progress(jobs[i], { text: '草稿' + i });
    await progress(jobs[i], { lease: other.lease, revision: 2 }, 409);
    const file = jobs[i].messages[0].files[0];
    assert.equal((await download(other, file)).status, 409);
    await call('files/' + file.id, { user: i < 4 ? 1 : 0 }, 404);
    await poll(queued[i], 0, i < 4 ? 1 : 0, 404);
    assert.equal((await poll(queued[i], 0, i < 4 ? 0 : 1)).text, '草稿' + i);
  }
  const late = await send(2);
  assert.equal(await claim(4), null);
  await finish(jobs[5]);
  const third = await claim(4);
  assert.equal(third.thread_id, late.thread_id);
  await finish(third);
  // 2 vs 1 takes precedence over an older queued request of the first teacher.
  const second = await claim(4);
  assert.equal(second.thread_id, queued[6].thread_id);
  await call('threads/' + queued[1].thread_id, { method: 'DELETE' });
  await worker('renew', { id: jobs[1].id, lease: jobs[1].lease }, 409);
  assert.equal((await claim(4)).thread_id, queued[2].thread_id);
  assert.equal((await poll(queued[0])).text, '草稿0');
  sql.exec("UPDATE users SET enabled=0 WHERE id='u1'");
  await progress(second, { revision: 2 }, 409);
  assert.equal((await claim(4)).thread_id, queued[3].thread_id);
  assert.equal((await poll(queued[0])).text, '草稿0');
});

test('parallel claims defer only historical attachments, keeping retries, legacy and history unchanged', async t => {
  const { sql, send, claim, call, worker, finish } = await setup(t, 17);
  await advertise(worker);
  const textFile = name => new File(['abc'], name + '.txt', { type: 'text/plain' });
  const { thread_id } = await send(0, { files: textFile('原件') });
  const original = await claim(2);
  assert.equal('defer_files' in original.messages[0], false);
  await worker('result', form({ id: original.id, lease: original.lease, status: 'completed',
    content: '已完成', files: textFile('成品') }));
  await send(0, { thread_id, content: '新要求', files: textFile('本轮') });
  const next = await claim(4);
  assert.deepEqual(next.messages.map(m => m.defer_files), [true, true, undefined]);
  assert.deepEqual(next.messages.map(m => m.files[0].name), ['原件.txt', '成品.txt', '本轮.txt']);
  const cursor = sql.prepare('SELECT seq FROM workbench_jobs WHERE id=?').get(next.id).seq;
  const history = await worker('history', { id: next.id, lease: next.lease, cursor });
  assert.deepEqual(history.messages.map(m => m.files), next.messages.slice(0, -1).map(m => m.files));
  assert.ok(history.messages.every(m => !('defer_files' in m)));
  const visible = await call('threads/' + thread_id);
  assert.ok(visible.messages.every(m => !('defer_files' in m)));
  await finish(next);
  await send(0, { thread_id, content: '不需要文件的新问题' });
  const plain = await claim(2);
  assert.deepEqual(plain.messages.map(m => m.defer_files), [true, true, true, undefined, undefined]);
  await finish(plain, 'failed');
  await send(0, { thread_id, content: '请按上一条要求重新处理，沿用当时的附件。' });
  const retry = await claim(4);
  assert.ok(retry.messages.every(m => !('defer_files' in m)));
  assert.deepEqual(retry.messages[2].files, next.messages[2].files);
  await finish(retry);
  await send(0, { thread_id, content: '普通追问' });
  const legacy = await claim();
  assert.ok(legacy.messages.every(m => !('defer_files' in m)));
  assert.deepEqual(legacy.messages[0].files, original.messages[0].files);
});

test('only leased workers can resume an 11 MiB R2 attachment with exact 206 ranges', async t => {
  const { env, send, claim, download, finish } = await setup(t);
  const size = 11560279;
  const bytes = new Uint8Array(size).fill(65);
  const offset = 8 * 1024 * 1024 + 71;
  bytes[offset] = 66;
  bytes[size - 1] = 67;
  let stored, key, requested;
  env.BUCKET.put = async (name, body) => {
    key = name;
    stored = new Uint8Array(await new Response(body).arrayBuffer());
  };
  env.BUCKET.get = async (name, options) => {
    assert.equal(name, key);
    requested = options?.range;
    const part = requested ? stored.subarray(requested.offset, requested.offset + requested.length) : stored;
    return { size: stored.length, range: requested, body: new Response(part).body };
  };
  await send(0, { files: new File([bytes], '练习.txt', { type: 'text/plain' }) });
  await send(1);
  const job = await claim(2);
  const other = await claim(2);
  const file = job.messages[0].files[0];
  assert.equal(file.size, size);
  const full = await download(job, file);
  assert.equal(full.status, 200);
  assert.equal(full.headers.get('Content-Length'), String(size));
  assert.equal(full.headers.get('Accept-Ranges'), 'bytes');
  assert.equal(full.headers.get('Content-Range'), null);
  assert.deepEqual(new Uint8Array(await full.arrayBuffer()), bytes);
  for (const start of [offset, size - 1, 0]) {
    const response = await download(job, file, 'bytes=' + start + '-');
    assert.equal(response.status, 206);
    assert.deepEqual(requested, { offset: start, length: size - start });
    assert.equal(response.headers.get('Content-Length'), String(size - start));
    assert.equal(response.headers.get('Content-Range'), 'bytes ' + start + '-' + (size - 1) + '/' + size);
    assert.equal(response.headers.get('Content-Type'), 'text/plain');
    assert.match(response.headers.get('Cache-Control'), /no-store.*no-transform/);
    assert.deepEqual(new Uint8Array(await response.arrayBuffer()), bytes.subarray(start));
  }
  const teacher = await download(job, file, 'bytes=8-', false);
  assert.equal(teacher.status, 200);
  assert.equal(teacher.headers.get('Accept-Ranges'), null);
  assert.equal(teacher.headers.get('Content-Range'), null);
  await teacher.body.cancel();
  for (const header of ['bytes=-2', 'bytes=1-3', 'bytes=4-,8-', 'bytes=3.5-', 'bytes=' + size + '-',
    'bytes=18446744073709551615-', 'lines=1-']) {
    const response = await download(job, file, header);
    assert.equal(response.status, 416);
    assert.equal(response.headers.get('Content-Range'), 'bytes */' + size);
  }
  for (const ticket of [other, { ...job, lease: other.lease }]) {
    const response = await download(ticket, file, 'bytes=1-');
    assert.equal(response.status, 409);
    assert.equal(response.headers.get('Content-Range'), null);
  }
  await finish(job);
  assert.equal((await download(job, file, 'bytes=1-')).status, 409);
});

test('R2 length mismatches are rejected and offsets larger than 32 bits remain intact', async t => {
  const { env, sql, send, claim, download } = await setup(t);
  await send(0, { files: new File(['abcd'], '大附件.txt', { type: 'text/plain' }) });
  const job = await claim();
  const file = job.messages[0].files[0];
  delete env.WORKBENCH_DEMO;
  env.WORKBENCH_ENABLED = '1';
  const range = { offset: 2, length: 2 };
  for (const result of [{ size: 3, range }, { size: 4 }, { size: 4, range: { ...range, offset: 1 } },
    { size: 4, range: { ...range, length: 3 } }, { size: 4, range, body: new Uint8Array(4) }]) {
    env.BUCKET.get = async () => ({ body: new Uint8Array(2), ...result });
    assert.equal((await download(job, file, 'bytes=2-')).status, 503);
  }
  const size = 5000 * 1024 * 1024;
  sql.prepare('UPDATE workbench_files SET size=? WHERE id=?').run(size, file.id);
  env.BUCKET.get = async (_, options) => {
    assert.deepEqual(options.range, { offset: size - 2, length: 2 });
    return { size, range: options.range, body: new Uint8Array([65, 66]) };
  };
  const response = await download(job, file, 'bytes=' + (size - 2) + '-');
  assert.equal(response.status, 206);
  assert.equal(response.headers.get('Content-Range'), 'bytes 5242879998-5242879999/5242880000');
  assert.equal(await response.text(), 'AB');
});

test('delayed renewals cannot shrink a lease or exceed the deadline, expired jobs retain retry attachments', async t => {
  const { env, sql, worker, call, send, claim, progress, poll, download, count } = await setup(t);
  const req = await send(0, { files: new File(['abcd'], '原件.txt', { type: 'text/plain' }) });
  const job = await claim();
  const ticket = { id: job.id, lease: job.lease };
  const leaseUntil = () => sql.prepare('SELECT lease_until n FROM workbench_jobs WHERE id=?').get(job.id).n;
  const later = Date.now() + 100000;
  sql.prepare('UPDATE workbench_jobs SET lease_until=? WHERE id=?').run(later, job.id);
  await worker('renew', ticket);
  assert.equal(leaseUntil(), later);
  await progress(job);
  assert.equal(leaseUntil(), later);
  const start = Date.now() - 1790000;
  sql.prepare('UPDATE workbench_jobs SET started_ms=?,lease_until=? WHERE id=?').run(start, start + 1795000, job.id);
  await worker('renew', ticket);
  assert.equal(leaseUntil(), start + 1800000);
  assert.equal(count(), 1);
  sql.exec('UPDATE workbench_jobs SET lease_until=0');
  assert.deepEqual(await poll(req), empty(req, 'failed'));
  const reply = (await call('threads/' + req.thread_id)).messages.at(-1).content;
  assert.match(reply, /失去联系.*附件已保留.*重新发送/);
  assert.equal(count(), 0);
  await send(0, { thread_id: req.thread_id, content: '请按上一条要求重新处理，沿用当时的附件。' });
  const retry = await claim();
  assert.equal(retry.messages[0].files[0].id, job.messages[0].files[0].id);
  env.BUCKET.get = async () => ({ body: new TextEncoder().encode('abcd') });
  assert.equal(await (await download(retry, retry.messages[0].files[0], 'bytes=1-')).text(), 'bcd');
  const queued = await send(1);
  sql.exec(`UPDATE workbench_jobs SET started_ms=0,lease_until=1800000 WHERE status='running';
    UPDATE workbench_jobs SET created_ms=0 WHERE status='queued'`);
  const timeout = (await call('threads/' + req.thread_id)).messages.at(-1).content;
  const waiting = (await call('threads/' + queued.thread_id, { user: 1 })).messages.at(-1).content;
  assert.match(timeout, /处理已达到 30 分钟时限/);
  assert.match(waiting, /排队已满 30 分钟.*未开始/);
  assert.doesNotMatch(waiting, /附件已保留/);
});
