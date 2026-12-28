import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fixture } from './network-fixture.mjs';
import { onRequest } from '../functions/api/workbench/[[path]].js';
import { onRequestGet, onRequestPost } from '../functions/api/admin/users/index.js';
import { onRequestPatch } from '../functions/api/admin/users/[id].js';

const expectedRates = {
  'gpt-6.3-astra': 4, 'gpt-6.2-astra': 4, 'gpt-6.2-sol': 1, 'gpt-6.1-terra': 0.5,
  'gpt-6.1-sol': 1, 'gpt-6-astra': 5, 'gpt-6-sol': 1, 'gpt-6-luna': 0.05, 'gpt-5.6-luna': 0.12
};
const catalog = Object.keys(expectedRates).map(id => ({ id, name: id, efforts: ['medium'],
  default_effort: 'medium', is_default: id === 'gpt-6.2-sol' }));
const uuid = () => crypto.randomUUID();
const form = fields => {
  const result = new FormData();
  for (const [k,v] of Object.entries(fields)) result.set(k,v);
  return result;
};
const usage = (tokens, complete = true) => ({ tokens, complete, images: 0 });
const previous = { low: 2000000, medium: 7000000, high: 20000000 };
const legacy = { low: 10000000, medium: 35000000, high: 100000000, super: 500000000 };
const presets = { plus: 40000000, pro: 200000000, max: 800000000 };
const dir = new URL('../migrations/', import.meta.url);

async function setup(t, through = '9999') {
  const { db, env } = await fixture(t, false, false);
  for (const name of readdirSync(dir).sort().filter(n => n >= '0011' && n.slice(0,4) <= through && n.endsWith('.sql'))) {
    db.sql.exec(readFileSync(new URL(name, dir), 'utf8'));
  }
  Object.assign(env, { ADMIN_KEY: uuid(), PHONE_PEPPER: uuid(), WORKBENCH_ENABLED: '1',
    WORKBENCH_WORKER_KEY: uuid(), BUCKET: { async put() {}, async delete() {} } });
  const sql = db.sql;
  async function request(path, body, { user = 1, account = user, key = true, method, admin, id, expected = 200 } = {}) {
    const headers = new Headers();
    if (user !== null) {
      headers.set('Cookie', 'ledu_session=session-' + user);
      headers.set('X-Workbench-User', 'u' + account);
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
    parallel: 4, max_parallel: 8, metered, points: true, catalog });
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
  for (const [index, limit] of [undefined, 0, presets.pro, presets.max].entries()) {
    const data = await admin({phone:'1390000000'+index, note:'合成', weekly_tokens:limit},
      {admin:onRequestPost,method:'POST',expected:201});
    const entry = (await list()).users.find(r=>r.id===data.user.id);
    assert.equal(entry.quota.limit,limit ?? presets.plus);
    assert.equal(entry.phone_last4,'000'+index);
    assert.ok(!('phone_hmac' in entry));
  }
  assert.equal(sql.prepare('SELECT count(*) n FROM users').get().n,12);
  assert.deepEqual((await list()).presets,presets);
  assert.equal((await balance()).limit,presets.plus);
  await adjust(presets.pro);
  assert.equal((await balance()).limit,presets.pro);
  assert.equal((await balance(2)).limit,presets.plus);
  await send();
  assert.equal((await balance()).remaining,presets.pro);
  assert.equal((await balance()).reserved,0);
});

test('0035 upgrades default and explicit tiers, preserving pauses, custom amounts and weekly spend', async t => {
  const { sql, send, claim, finish, balance, list, adjust } = await setup(t, '0034');
  const migration = readFileSync(new URL('0035_workbench_plan_tiers.sql', dir), 'utf8');
  for (const [i, limit] of [legacy.low, legacy.medium, legacy.high, legacy.super, 0, 7280001].entries()) {
    await adjust(limit, { id: 'u' + (i + 1) });
  }
  const rejectsBusy = () => {
    sql.exec('BEGIN');
    assert.throws(() => sql.exec(migration), /CHECK constraint failed/);
    sql.exec('ROLLBACK');
  };
  await send();
  rejectsBusy();
  const job = await claim();
  rejectsBusy();
  await finish(job, usage(1234));
  const weeks = () => sql.prepare('SELECT * FROM workbench_token_weeks ORDER BY user_id,week').all();
  const before = weeks();
  sql.exec(migration);
  assert.deepEqual(weeks(), before);
  const expected = [presets.plus, presets.plus, presets.plus, presets.pro, presets.max, 0, 7280001, presets.plus];
  const data = await list();
  assert.deepEqual(data.presets, presets);
  for (const [i, limit] of expected.entries()) {
    const q = await balance(i);
    assert.equal(q.limit, limit);
    assert.deepEqual(q.presets, presets);
    assert.deepEqual(data.users.find(u => u.id === 'u' + i).quota, q);
  }
  assert.equal((await balance()).remaining, presets.plus - 1234);
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(), []);
});

const halfDay = 12 * 3600000;
const monday = Date.parse('2026-12-28T00:00:00+08:00');
const nextMonday = monday + 14 * halfDay;
test('0036 requires idle leases, keeps 800M as Max and processes simultaneous requests independently', async t => {
  let now = monday;
  t.mock.method(Date, 'now', () => now);
  const { sql, request, send, claim, finish, adjust, balance, heartbeat } = await setup(t, '0035');
  await adjust(presets.max, { id: 'u2' });
  await adjust(presets.pro, { id: 'u3' });
  const migration = readFileSync(new URL('0036_workbench_quota_upgrade.sql', dir), 'utf8');
  await send();
  sql.exec('BEGIN');
  assert.throws(() => sql.exec(migration), /CHECK constraint failed/);
  sql.exec('ROLLBACK');
  await finish(await claim(), usage(33000000));
  sql.exec(migration);
  assert.equal((await balance(2)).limit, presets.max);
  assert.equal((await balance(2)).temporary, false);
  spend(sql, 71000000000, 2);
  spend(sql, 17000000000, 3);
  for (const [i,limit] of [presets.plus, presets.max, presets.pro].entries()) {
    await request('quota-upgrade', { limit }, { user: i+1 });
  }
  now += halfDay;
  await heartbeat();
  assert.equal(sql.prepare('SELECT count(*) n FROM workbench_quota_requests').get().n, 0);
  assert.equal((await balance()).remaining, 167000000);
  assert.equal((await balance(2)).remaining, 1290000000);
  assert.equal((await balance(3)).remaining, 630000000);
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(), []);
});

function spend(sql, units, user = 1) {
  sql.prepare(`INSERT INTO workbench_token_weeks(user_id,week,point_units)
    VALUES(?,?,?) ON CONFLICT(user_id,week) DO UPDATE SET point_units=excluded.point_units`)
    .run('u' + user, Math.floor((Date.now()-316800000)/604800000), units);
}

test('only the signed-in teacher can apply above 80%, including live usage, once per tier', async t => {
  let now = monday;
  t.mock.method(Date, 'now', () => now);
  const { request, sql, balance, heartbeat, send, claim, finish, list } = await setup(t);
  const apply = (options = {}) => request('quota-upgrade', { limit: presets.plus }, options);
  await apply({ user: null, expected: 401 });
  await apply({ account: 2, expected: 403 });
  await request('quota-upgrade', { limit: presets.plus, user_id: 'u2', due_ms: 0 }, { expected: 400 });
  spend(sql, presets.plus * 80);
  assert.deepEqual((await balance()).upgrade, { next: 'Pro', pending: false, eligible: false });
  await apply({ expected: 409 });
  spend(sql, presets.plus * 80 + 1);
  assert.ok((await balance()).upgrade.eligible);
  spend(sql, presets.plus * 80);
  await send();
  const job = await claim();
  await request('worker/renew', { id: job.id, lease: job.lease, usage: usage(1) });
  const pending = (await Promise.all([apply(), apply(), apply()]))[0].quota;
  assert.deepEqual(pending.upgrade, { next: 'Pro', pending: true, eligible: false });
  assert.doesNotMatch(JSON.stringify(pending), /due|processed|43200000|12 小时/);
  assert.deepEqual((await list()).users.find(u => u.id === 'u1').quota, pending);
  assert.equal((await balance(2)).upgrade.pending, false);
  await finish(job, usage(1));
  now += halfDay - 1;
  await apply();
  await heartbeat();
  assert.equal((await balance()).limit, presets.plus);
  now++;
  await heartbeat();
  assert.equal(sql.prepare("SELECT weekly_tokens FROM workbench_token_limits WHERE user_id='u1'").get().weekly_tokens, presets.pro);
  await heartbeat();
  assert.equal((await balance()).remaining, presets.pro - 32000001);
  spend(sql, presets.pro * 80 + 1);
  await apply({ expected: 409 });
  await request('quota-upgrade', { limit: presets.pro });
  now += halfDay;
  assert.equal((await balance()).limit, presets.max); // No heartbeat.
  now = nextMonday;
  assert.equal((await balance()).remaining, presets.max);
  assert.equal(sql.prepare('SELECT count(*) n FROM workbench_quota_requests').get().n, 0);
});

test('manual first assignment, upgrade, pause and change-back discard pending upgrades', async t => {
  let now = monday;
  t.mock.method(Date, 'now', () => now);
  const { request, sql, balance, adjust, heartbeat } = await setup(t);
  for (const user of [1,2,3,4]) {
    if (user > 1) await adjust(presets.pro, { id: 'u' + user });
    spend(sql, 18000000000, user);
    await request('quota-upgrade', { limit: user === 1 ? presets.plus : presets.pro }, { user });
  }
  now += halfDay - 1;
  await adjust(presets.pro);
  await adjust(presets.max, { id: 'u2' });
  await adjust(presets.pro, { id: 'u2' });
  await adjust(0, { id: 'u3' });
  await adjust(12345, { id: 'u4' });
  now++;
  await heartbeat();
  for (const [i, limit] of [presets.pro, presets.pro, 0, 12345].entries()) {
    const q = await balance(i+1);
    assert.equal(q.limit, limit);
    assert.equal(q.upgrade.pending, false);
    if (i >= 2) await request('quota-upgrade', { limit }, { user: i+1, expected: 409 });
  }
});

test('temporary Ultra preserves usage, funds real holds up to 2B and expires on Beijing Monday', async t => {
  let now = nextMonday - halfDay - 1;
  t.mock.method(Date, 'now', () => now);
  const { request, sql, adjust, balance, heartbeat, send, claim, finish } = await setup(t);
  await adjust(presets.max);
  spend(sql, 80000000000);
  await send({}, 429);
  await request('quota-upgrade', { limit: presets.max });
  now += halfDay;
  await heartbeat();
  const q = await balance();
  assert.equal(q.temporary, true);
  assert.equal(q.limit, 2000000000);
  assert.equal(q.remaining, 1200000000);
  assert.equal(q.upgrade.next, null);
  assert.equal(sql.prepare("SELECT weekly_tokens FROM workbench_token_limits WHERE user_id='u1'").get().weekly_tokens, presets.max);
  await request('quota-upgrade', { limit: presets.max }, { expected: 409 });
  await send();
  const { id, lease } = await claim();
  const renew = () => request('worker/renew', { id, lease });
  assert.equal((await renew()).point_budget, 120000000000);
  now++;
  assert.equal((await balance()).remaining, presets.max);
  assert.equal((await balance()).temporary, false);
  assert.equal((await renew()).point_budget, 120000000000);
  await finish({ id, lease }, usage(1200000000));
  assert.equal((await balance()).used, 0);
  assert.equal(sql.prepare("SELECT point_units FROM workbench_token_weeks WHERE user_id='u1'").get().point_units, 200000000000);
});

test('a Sunday request effective on Monday covers the new week only, including its full 2B budget', async t => {
  let now = nextMonday - halfDay;
  t.mock.method(Date, 'now', () => now);
  const { request, sql, adjust, balance, list, heartbeat, send, claim, finish } = await setup(t);
  await adjust(presets.max);
  spend(sql, presets.max * 80 + 1);
  await request('quota-upgrade', { limit: presets.max });
  now += halfDay;
  assert.equal((await list()).users.find(u=>u.id==='u1').quota.remaining, 2000000000);
  await heartbeat();
  await send();
  const { id, lease } = await claim();
  assert.equal((await request('worker/renew', { id, lease })).point_budget, 200000000000);
  await finish({ id, lease }, usage(2000000000));
  await send({}, 429);
  assert.equal((await balance()).upgrade.eligible, false);
  now += 14 * halfDay;
  assert.equal((await balance()).remaining, presets.max);
});

test('upgrading from Pro to Max preserves spend and grants the remaining 600 million points', async t => {
  const { adjust, balance, send, claim, finish, request } = await setup(t);
  const { pro, max } = (await balance()).presets;
  await adjust(pro);
  await send();
  await finish(await claim(), usage(pro));
  await send({}, 429);
  await adjust(max);
  const q = await balance();
  assert.equal(q.limit, 800000000);
  assert.equal(q.used, pro);
  assert.equal(q.remaining, 600000000);
  await send();
  const { id, lease } = await claim();
  const renewal = await request('worker/renew', { id, lease });
  assert.equal(renewal.point_budget, q.remaining * 100);
  await finish({ id, lease }, usage(q.remaining));
  assert.equal((await balance()).remaining, 0);
  await send({}, 429);
});

for (const [from, migration, old, nextTiers] of [
  ['0020', '0021_workbench_fixed_quotas.sql', { low:1820000, medium:7280000, high:18200000 }, previous],
  ['0021', '0022_workbench_weekly_limits.sql', previous, legacy]
]) test(migration + ' updates only old tiers and preserves usage and active jobs', async t => {
  // Seed legacy databases with their own SQL protocol, before point-aware Pages.
  const { sql } = await setup(t, from);
  const limit = id => sql.prepare("SELECT weekly_tokens FROM workbench_token_plans WHERE user_id=?").get(id).weekly_tokens;
  assert.equal(limit('u0'),old.low);
  for (const [id, amount] of Object.entries({u1:old.low,u2:old.medium,u3:old.high,u4:0,u5:7280001})) {
    sql.prepare('INSERT INTO workbench_token_limits VALUES(?,?)').run(id,amount);
  }
  seedOldTurn(sql, 'u1', 555, true);
  const id = seedOldTurn(sql, 'u1', 41000, false);
  seedOldTurn(sql, 'u2', 0, false);
  const snapshot = () => [
    sql.prepare('SELECT * FROM workbench_token_weeks ORDER BY user_id').all(),
    sql.prepare('SELECT job_id,user_id,week,tokens,images,incomplete FROM workbench_token_holds ORDER BY user_id').all()
  ];
  const before = snapshot();
  sql.exec(readFileSync(new URL(migration,dir),'utf8'));
  assert.deepEqual(snapshot(),before);
  for (const [user, amount] of [nextTiers.low,nextTiers.low,nextTiers.medium,nextTiers.high,0,7280001].entries()) {
    assert.equal(limit('u'+user),amount);
  }
  sql.prepare("UPDATE workbench_token_holds SET tokens=42000 WHERE job_id=?").run(id);
  sql.prepare("UPDATE workbench_jobs SET status='completed',reply='ok' WHERE id=?").run(id);
  assert.equal(sql.prepare("SELECT used FROM workbench_token_weeks WHERE user_id='u1'").get().used,42555);
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(),[]);
});

function seedOldTurn(sql, user, tokens, done) {
  const id = uuid();
  sql.prepare("INSERT INTO workbench_threads(id,user_id,title) VALUES(?,?,'旧聊天')").run(id,user);
  sql.prepare(`INSERT INTO workbench_jobs(id,thread_id,user_id,request_id,content,created_ms,updated_ms,status,model,effort)
    VALUES(?,?,?,?,'练习',?,?,'queued','gpt-6-astra','medium')`).run(id,id,user,uuid(),Date.now(),Date.now());
  if (tokens) {
    sql.prepare(`UPDATE workbench_jobs SET status='running',started_ms=?,lease_until=?,lease_hash=? WHERE id=?`)
      .run(Date.now(),Date.now()+90000,uuid(),id);
    sql.prepare("UPDATE workbench_token_holds SET tokens=?,images=1,incomplete=0 WHERE job_id=?").run(tokens,id);
    if (done) sql.prepare("UPDATE workbench_jobs SET status='completed',reply='ok' WHERE id=?").run(id);
  }
  return id;
}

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
  assert.equal((await report(j,54000)).point_budget,7280000);
  assert.equal((await report(other,12000)).point_budget,1880000);
  assert.equal((await report(j,55000)).point_budget,6080000);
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
    created_ms,updated_ms,status,model,effort) VALUES(?,?,'u1',?,'test',?,?,'queued','gpt-6.2-sol','medium')`)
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
  assert.equal((await request('worker/renew',{id, lease, usage:usage(40000)})).point_budget,presets.plus*100);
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
test('0026 preserves allowances, legacy usage, files and history at 1× and rejects live cutovers', async t => {
  const { sql, request, heartbeat, send, finish, claim, balance, remove, list } = await setup(t,'0024');
  const migration = readFileSync(new URL('0026_workbench_points.sql',dir),'utf8');
  for (const [i,limit] of [legacy.low,legacy.medium,legacy.high,0,7280001].entries()) {
    sql.prepare("INSERT INTO workbench_token_limits VALUES(?,?)").run('u'+(i+1),limit);
  }
  const old = seedOldTurn(sql, 'u1', 1234, true);
  sql.prepare("INSERT INTO workbench_cleanup(object_key,due_ms,staging) VALUES('test',?,1)").run(Date.now()+60000);
  sql.prepare(`INSERT INTO workbench_files(id,job_id,role,name,mime,size,object_key)
    VALUES(?,?,'user','合成.txt','text/plain',4,'test')`).run(uuid(),old);
  sql.exec("UPDATE workbench_token_weeks SET incomplete=1");
  const queued = seedOldTurn(sql,'u2',0,false);
  sql.exec("BEGIN");
  assert.throws(()=>sql.exec(migration),/CHECK constraint failed/);
  sql.exec("ROLLBACK");
  sql.prepare("DELETE FROM workbench_threads WHERE id=?").run(queued);
  const snapshot = () => ['users','workbench_token_limits','workbench_files','workbench_threads'].map(
    table=>sql.prepare('SELECT * FROM '+table+' ORDER BY rowid').all());
  const saved = snapshot();
  sql.exec(migration);
  assert.deepEqual(snapshot(),saved);
  await send({},503);
  await heartbeat();
  assert.equal((await list()).users.find(u => u.id === 'u1').quota.limit,legacy.low);
  for (const [i,limit] of [legacy.low,legacy.medium,legacy.high,0,7280001].entries()) {
    assert.equal((await balance(i+1)).limit,limit);
  }
  const q = await balance();
  assert.equal(q.used,1234);
  assert.equal(q.incomplete,true);
  assert.equal(sql.prepare('SELECT images FROM workbench_token_weeks').get().images,1);
  const follow = await send({thread_id:old,model:'gpt-6-astra'});
  await finish(await claim(),usage(7));
  const history = (await request('threads/'+old)).messages;
  assert.deepEqual(history.map(m=>m.multiplier),[1,1,5,5]);
  assert.equal(history[0].files[0].name,'合成.txt');
  await remove(follow);
  assert.equal((await balance()).used,1269);
  assert.deepEqual(sql.prepare('PRAGMA foreign_key_check').all(),[]);
});

test('all priced models, switched continuations, unpriced discovery and forged multipliers', async t => {
  const { request, send, claim, finish, balance, list } = await setup(t);
  const sync = (points,models) => request('worker/heartbeat',{ready:true,demo:false,metered:true,points,catalog:models});
  await sync(false,catalog);
  await send({},503);
  const fresh = {...catalog[0],id:'unpriced'};
  await sync(true,[fresh,...catalog]);
  const state = await request('status');
  assert.deepEqual(Object.fromEntries(state.catalog.map(m=>[m.id,m.multiplier])),expectedRates);
  assert.ok(!state.models.includes('unpriced'));
  await send({model:'unpriced'},400);
  let thread_id = '', units = 0;
  for (const [model,rate] of Object.entries(expectedRates)) {
    thread_id = (await send({thread_id,model,multiplier:'0',point_rate:'1'})).thread_id;
    const j = await claim();
    assert.equal(j.model,model);
    assert.equal(j.point_rates[model],rate*100);
    const ticket = {id:j.id,lease:j.lease};
    await request('worker/progress',{...ticket,stage:'正在回答',text:'',revision:1,usage:usage(5)});
    assert.equal((await balance()).used,(units+5*(rate*100))/100);
    await request('worker/renew',{...ticket,usage:usage(3)});
    await finish(j,usage(11));
    await finish(j,usage(30));
    units += 11*(rate*100);
    assert.equal((await balance()).used,units/100);
    assert.equal((await balance()).remaining,(presets.plus*100-units)/100);
  }
  assert.equal((await list()).users.find(u=>u.id==='u1').quota.used,units/100);
  const history = (await request('threads/'+thread_id)).messages;
  assert.deepEqual(history.filter(m=>m.role==='assistant').map(m=>m.multiplier),Object.values(expectedRates));
});

test('eight concurrent leases share integer hundredths, block the ninth and settle once', async t => {
  const { request, send, claim, finish, adjust, remove, balance, sql } = await setup(t);
  await adjust(8);
  const submissions = await Promise.all(Array.from({length:9},()=>send({model:'gpt-6-luna'})));
  const jobs = await Promise.all(Array.from({length:8},claim));
  assert.equal(new Set(jobs.map(j=>j.id)).size,8);
  assert.equal(await claim(),null);
  const report = (job,n) => request('worker/renew',{id:job.id,lease:job.lease,usage:usage(n)});
  for (let n=1;n<=19;n++) await Promise.all(jobs.map(j=>report(j,n)));
  assert.equal((await balance()).used,7.6);
  assert.equal((await balance()).remaining,0.4);
  await Promise.all(jobs.flatMap(j=>[report(j,20),report(j,20),report(j,4)]));
  assert.equal((await balance()).remaining,0);
  assert.equal((await report(jobs[0],20)).point_budget,100);
  await send({},429);
  await Promise.all(jobs.slice(0,7).map((j,i)=>finish(j,usage(20),200,i%2?'failed':'completed')));
  assert.equal(await claim(),null);
  const queued = submissions.find(s=>!jobs.some(j=>j.thread_id===s.thread_id));
  assert.equal((await request('requests/'+queued.request_id)).status,'failed');
  await remove(jobs[7]);
  assert.equal((await balance()).used,8);
  assert.equal(sql.prepare("SELECT used FROM workbench_token_weeks").get().used,160);
  assert.equal(sql.prepare("SELECT count(*) n FROM workbench_token_holds").get().n,0);
  await adjust(9);
  assert.equal((await balance()).remaining,1);
});

test('mixed subagents, partial failures and stale receipts count only their reported increments', async t => {
  const { send, claim, request, finish, balance, adjust, remove } = await setup(t);
  await adjust(10);
  const row = await send({model:'gpt-5.6-luna'});
  const {id,lease} = await claim();
  const report = (tokens,other_models) => ({...usage(tokens),other_models});
  for (const bad of [null,[],{'gpt-6-sol':-1},{unknown:1},{'gpt-6-astra':3},{'gpt-6-sol':1.2}]) {
    await finish({id,lease},report(2,bad),400);
  }
  const partial = report(5,{'gpt-6.3-astra':1,'gpt-6-luna':2});
  await request('worker/progress',{id,lease,stage:'正在回答',text:'',revision:1,usage:partial});
  assert.equal((await balance()).used,4.34);
  await send({model:'gpt-6.2-sol'});
  const next = await claim();
  assert.equal((await request('worker/renew',{id:next.id,lease:next.lease})).point_budget,566);
  await finish(next,usage(2));
  await finish({id,lease},report(7,{'gpt-6.3-astra':1,'gpt-6-luna':3}),200,'failed');
  await remove(row);
  assert.equal((await balance()).used,6.51);
  assert.equal((await balance()).remaining,3.49);
});
