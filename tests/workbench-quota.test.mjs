import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fixture } from './network-fixture.mjs';
import { onRequest } from '../functions/api/workbench/[[path]].js';
import { onRequestGet, onRequestPost } from '../functions/api/admin/users/index.js';
import { onRequestPatch } from '../functions/api/admin/users/[id].js';

const uuid = () => crypto.randomUUID();
const form = fields => {
  const result = new FormData();
  for (const [k,v] of Object.entries(fields)) result.set(k,v);
  return result;
};
const usage = (tokens, complete = true) => ({ tokens, complete, images: 0 });
const previous = { low: 2000000, medium: 7000000, high: 20000000 };
const presets = { low: 10000000, medium: 35000000, high: 100000000 };
const dir = new URL('../migrations/', import.meta.url);

async function setup(t, through = '9999') {
  const { db, env } = await fixture(t, false, false);
  for (const name of readdirSync(dir).sort().filter(n => n >= '0011' && n.slice(0,4) <= through && n.endsWith('.sql'))) {
    db.sql.exec(readFileSync(new URL(name, dir), 'utf8'));
  }
  Object.assign(env, { ADMIN_KEY: uuid(), PHONE_PEPPER: uuid(), WORKBENCH_ENABLED: '1',
    WORKBENCH_WORKER_KEY: uuid(), BUCKET: { async put() {}, async delete() {} } });
  const sql = db.sql;
  async function request(path, body, { user = 1, key = true, method, admin, id, expected = 200 } = {}) {
    const headers = new Headers();
    if (user !== null) {
      headers.set('Cookie', 'ledu_session=session-' + user);
      headers.set('X-Workbench-User', 'u' + user);
    }
    if (key && path.startsWith('worker/')) headers.set('X-Workbench-Key',env.WORKBENCH_WORKER_KEY);
    if (admin && key) headers.set('Authorization','Bearer ' + env.ADMIN_KEY);
    if (body && !(body instanceof FormData)) {
      headers.set('Content-Type','application/json');
      body = JSON.stringify(body);
    }
    const request = new Request('https://example.test/api/workbench/' + path,
      { method: method || (body ? 'POST' : 'GET'), headers, body });
    const response = await (admin || onRequest)({ request, env, params: { id } });
    const data = await response.json();
    assert.equal(response.status, expected, path + ' ' + (data.error || response.status));
    return data;
  }
  const admin = (body, options = {}) => request('admin', body, { user: 0, admin: onRequestPatch,
    id: 'u1', method: 'PATCH', ...options });
  const adjust = (n, options) => admin({ weekly_tokens: n }, options);
  const list = options => admin(undefined, { admin: onRequestGet, method: 'GET', ...options });
  const balance = async user => (await request('status', null, { user })).quota;
  const heartbeat = (metered = true) => request('worker/heartbeat', { ready: true, demo: false,
    parallel: 4, max_parallel: 8, metered });
  const send = (fields = {}, expected = 202, user = 1) => request('messages',
    form({ request_id: uuid(), content: '练习', ...fields }), { expected, user });
  const claim = async () => (await request('worker/claim', { parallel: 8 })).job;
  const finish = (job, report, expected = 200, status = 'completed') => request('worker/result', form({
    id: job.id, lease: job.lease, status, content: '结果', ...(report !== undefined && { usage: JSON.stringify(report) })
  }), { expected });
  const remove = thread => request('threads/' + thread.thread_id, null, {method:'DELETE'});
  await heartbeat();
  return { sql, env, admin, adjust, list, balance, send, claim, finish, request, remove, heartbeat };
}

test('admin session and key are both required, default and custom amounts use only the target ID', async t => {
  const { admin, list, adjust, balance, send, sql } = await setup(t);
  await list({ user:null, expected:401 });
  await list({ key:false, expected:401 });
  await list({ user:1, expected:403 });
  await adjust(9,{ user:1, expected:403 });
  await adjust(9,{ key:false, expected:401 });
  await adjust(9,{ id:uuid(), expected:404 });
  for (const v of [-1, 0.2, '300', null, true, 1000000001]) await adjust(v, {expected:400});
  await admin({ enabled:false, weekly_tokens:100 }, {expected:400});
  for (const [index, limit] of [undefined, 0, presets.high].entries()) {
    const data = await admin({phone:'1390000000'+index, note:'合成', weekly_tokens:limit},
      {admin:onRequestPost,method:'POST',expected:201});
    const entry = (await list()).users.find(r=>r.id===data.user.id);
    assert.equal(entry.quota.limit,limit ?? presets.low);
    assert.equal(entry.phone_last4,'000'+index);
    assert.ok(!('phone_hmac' in entry));
  }
  assert.equal(sql.prepare('SELECT count(*) n FROM users').get().n,11);
  assert.deepEqual((await list()).presets,presets);
  assert.equal((await balance()).limit,presets.low);
  await adjust(presets.medium);
  assert.equal((await balance()).limit,presets.medium);
  assert.equal((await balance(2)).limit,presets.low);
  await send();
  assert.equal((await balance()).remaining,presets.medium);
  assert.equal((await balance()).reserved,0);
});

for (const [from, migration, old, nextTiers] of [
  ['0020', '0021_workbench_fixed_quotas.sql', { low:1820000, medium:7280000, high:18200000 }, previous],
  ['0021', '0022_workbench_weekly_limits.sql', previous, presets]
]) test(migration + ' updates only old tiers and preserves usage and active jobs', async t => {
  const { adjust, list, balance, send, claim, finish, request, sql } = await setup(t, from);
  assert.deepEqual((await list()).presets,old);
  assert.equal((await balance()).limit,old.low);
  for (const [id, limit] of Object.entries({u1:old.low,u2:old.medium,u3:old.high,u4:0,u5:7280001})) {
    await adjust(limit,{ id });
  }
  await send();
  await finish(await claim(),{ ...usage(555), images:1 });
  await send();
  const { id, lease } = await claim();
  await request('worker/renew',{id,lease,usage:usage(41000)});
  await send({},202,2);
  const snapshot = () => [
    sql.prepare('SELECT * FROM workbench_token_weeks ORDER BY user_id').all(),
    sql.prepare('SELECT job_id,user_id,week,tokens,images,incomplete FROM workbench_token_holds ORDER BY user_id').all()
  ];
  const before = snapshot();
  sql.exec(readFileSync(new URL(migration,dir),'utf8'));
  assert.deepEqual(snapshot(),before);
  assert.deepEqual((await list()).presets,nextTiers);
  for (const [user, limit] of [nextTiers.low,nextTiers.low,nextTiers.medium,nextTiers.high,0,7280001].entries()) {
    const q = await balance(user);
    assert.deepEqual(q.presets,nextTiers);
    assert.equal(q.limit,limit);
  }
  assert.equal((await balance()).remaining,nextTiers.low-555-41000);
  assert.equal((await balance(2)).remaining,nextTiers.medium);
  assert.equal((await request('worker/renew',{id,lease})).token_budget,nextTiers.low-555);
  await finish({id,lease},usage(42000));
  assert.equal((await balance()).used,42555);
  const next = await claim();
  await finish(next,usage(100));
  assert.equal((await balance(2)).remaining,nextTiers.medium-100);
  // After the one-time migration even an old tier amount is a valid custom limit.
  await adjust(old.medium);
  assert.equal((await balance()).limit,old.medium);
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(),[]);
});

test('server admits each request once, fences changes during upload and preserves other users', async t => {
  const { adjust, request, balance, send, claim, finish, remove, sql, env } = await setup(t);
  await adjust(1000);
  const a = await send({ usage:'0', user_id:'u2', weekly_tokens:'500000' });
  assert.equal((await balance()).reserved,0);
  assert.equal((await balance()).remaining,1000);
  assert.equal((await send({ request_id:a.request_id },200)).thread_id,a.thread_id);
  const j = await claim();
  assert.equal(j.thread_id,a.thread_id);
  assert.ok(!('user_id' in j));
  await finish(j,usage(123));
  await finish(j,usage(999));
  assert.equal((await balance()).used,123);
  assert.equal((await balance()).reserved,0);
  await remove(a);
  assert.equal((await balance()).used,123);
  assert.equal((await balance(2)).used,0);
  await adjust(100);
  await send({},429);
  await adjust(500);
  assert.equal((await balance()).remaining,377);
  env.BUCKET.put = async () => { await adjust(0); };
  await send({files:new File(['ok'],'a.txt',{ type:'text/plain' })},429);
  assert.equal(sql.prepare('SELECT count(*) n FROM workbench_threads').get().n,0);
  assert.equal(sql.prepare('SELECT count(*) n FROM workbench_token_holds').get().n,0);
  await request('status',null,{user:null,expected:401});
});

test('parallel chats share the full week without any per-job reserve, and exhaustion blocks admission and claims', async t => {
  const { sql, adjust, balance, send, claim, finish, request } = await setup(t);
  await adjust(72800);
  const a = await send(), b = await send(), queued = await send();
  assert.equal((await balance()).remaining,72800);
  const j = await claim();
  assert.equal(j.thread_id,a.thread_id);
  const other = await claim();
  assert.equal(other.thread_id,b.thread_id);
  const report = (job,tokens) => request('worker/renew',{id:job.id,lease:job.lease,usage:usage(tokens)});
  assert.equal((await report(j,54000)).token_budget,72800);
  assert.equal((await report(other,12000)).token_budget,18800);
  assert.equal((await report(j,55000)).token_budget,60800);
  assert.equal((await balance()).remaining,5800);
  assert.equal((await balance()).reserved,0);
  await report(other,17800);
  assert.equal((await balance()).remaining,0);
  assert.equal(await claim(),null);
  assert.equal((await request('requests/'+queued.request_id)).status,'failed');
  await send({},429);
  await finish(j,usage(62000));
  await finish(other,usage(18000));
  assert.equal((await balance()).used,80000);
  // Direct insert exercises the same atomic check used for competing submissions.
  assert.throws(()=>sql.prepare(`INSERT INTO workbench_jobs(id,thread_id,user_id,request_id,content,
    created_ms,updated_ms,status) VALUES(?,?,'u1',?,'test',?,?,'queued')`)
    .run(uuid(),a.thread_id,uuid(),Date.now(),Date.now()), /weekly quota exhausted/);
  await adjust(80001);
  const c = await send();
  await adjust(0);
  assert.equal((await balance()).reserved,0);
  assert.equal(await claim(),null);
  assert.equal((await request('requests/'+c.request_id)).status,'failed');
  assert.equal((await balance()).reserved,0);
});

test('weekly boundary is Monday at midnight in Beijing; in-flight usage stays in the submission week', async t => {
  const reset = Date.parse('2026-12-27T16:00:00Z');
  t.mock.method(Date,'now',()=>reset-1);
  const { adjust, send, claim, balance, finish, sql } = await setup(t);
  await adjust(600);
  assert.equal((await balance()).resets_at,new Date(reset).toISOString());
  await send();
  const job = await claim();
  Date.now.mock.mockImplementation(()=>reset);
  assert.equal((await balance()).remaining,600);
  assert.equal((await balance()).resets_at,'2027-01-03T16:00:00.000Z');
  await finish(job, usage(120));
  assert.equal((await balance()).used,0);
  await send();
  await finish(await claim(),usage(50));
  assert.equal((await balance()).remaining,550);
  assert.deepEqual(sql.prepare('SELECT used FROM workbench_token_weeks ORDER BY week').all().map(r=>r.used),[120,50]);
});

test('worker validates cumulative receipts, ignores stale or duplicate updates and counts failures only once', async t => {
  const { balance, send, claim, finish, request, heartbeat } = await setup(t);
  await heartbeat(false);
  await send({},503);
  await heartbeat();
  await send();
  const {id,lease} = await claim();
  for (const bad of [undefined,{},null,usage(-1),usage(0,false),usage(4.1),usage('4'),usage(1,null),
      {...usage(33),images:-1},{...usage(2),other:'abc'}]) await finish({id,lease},bad,400);
  await request('worker/renew',{id, lease, usage:usage(40000)},{key:false,expected:401});
  assert.equal((await request('worker/renew',{id, lease, usage:usage(40000)})).token_budget,presets.low);
  await request('worker/renew',{id, lease, usage:usage(12000)});
  assert.equal((await balance()).reserved,0);
  assert.equal((await balance()).used,40000);
  await finish({id,lease}, usage(45000,false),200,'failed');
  await finish({id,lease}, usage(76543));
  await request('worker/renew',{id, lease, usage:usage(88000)},{expected:409});
  assert.equal((await balance()).used,45000);
  assert.equal((await balance()).incomplete,true);
  await send();
  await finish(await claim(),usage(0),200,'failed');
  assert.equal((await balance()).used,45000);
});

test('deletion, disable and lease expiry release holds without erasing worker-reported partial usage', async t => {
  const { balance, send, claim, finish, remove, request, sql, admin } = await setup(t);
  await remove(await send());
  assert.equal((await balance()).reserved,0);
  assert.equal((await balance()).incomplete,false);
  for (const cause of ['delete','timeout','disable']) {
    const task = await send();
    const {id,lease} = await claim();
    await request('worker/progress',{id,lease,stage:'正在生成图片',text:'',revision:1,usage:usage(123)});
    const step = await request('threads/'+task.thread_id+'/progress?request_id='+task.request_id);
    assert.ok(!('usage' in step));
    if (cause === 'delete') await remove(task);
    if (cause === 'timeout') {
      sql.prepare('UPDATE workbench_jobs SET lease_until=0 WHERE id=?').run(id);
      await request('threads');
    }
    if (cause === 'disable') await admin({enabled:false});
    await finish({id,lease},usage(130),409);
  }
  const saved = sql.prepare("SELECT * FROM workbench_token_weeks WHERE user_id='u1'").get();
  assert.equal(saved.used,369);
  assert.equal(saved.incomplete,1);
  assert.equal(sql.prepare('SELECT count(*) n FROM workbench_token_holds').get().n,0);
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(),[]);
});
