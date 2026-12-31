import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fixture, migrateWorkbench } from './network-fixture.mjs';
import { sha256Hex } from '../functions/_shared.js';
import { onRequest } from '../functions/api/workbench/[[path]].js';

const id = () => crypto.randomUUID();
const entry = (job, files = job.native_files) => ({
  job_id: job.id, thread_id: job.thread_id, scope: job.native_scope, files
});

function form(fields, attachment) {
  const data = new FormData();
  for (const [key, value] of Object.entries(fields)) data.set(key, value);
  if (attachment) data.append('files', new File([attachment], '同名.txt', { type: 'text/plain' }));
  return data;
}

async function setup(t, questions = true) {
  const { db, env } = await fixture(t, false, false);
  migrateWorkbench(db.sql, questions ? undefined : '0024_workbench_questions.sql');
  const deleted = [];
  Object.assign(env, { WORKBENCH_ENABLED: '1', WORKBENCH_WORKER_KEY: id(),
    BUCKET: { async put() {}, async delete(keys) { deleted.push(...keys); } } });
  async function call(path, body, { user = 0, auth = path.startsWith('worker/'), method, status = 200 } = {}) {
    const headers = new Headers();
    if (auth) headers.set('X-Workbench-Key', env.WORKBENCH_WORKER_KEY);
    else {
      headers.set('Cookie', 'ledu_session=session-' + user);
      headers.set('X-Workbench-User', 'u' + user);
    }
    if (body && !(body instanceof FormData)) {
      headers.set('Content-Type', 'application/json');
      body = JSON.stringify(body);
    }
    const request = new Request('https://test.invalid/api/workbench/' + path,
      { body, headers, method: method || (body ? 'POST' : 'GET') });
    const response = await onRequest({ request, env });
    const data = await response.json();
    assert.equal(response.status, status, path + ' ' + (data.error || response.status));
    return data;
  }
  await call('worker/heartbeat', { ready: true, demo: false, metered: true, points: true, branch: true,
    catalog: [{id:'gpt-6.2-sol',name:'GPT-6.2 Sol',efforts:['medium'],default_effort:'medium',is_default:true}], parallel: 4, max_parallel: 8 });
  const send = (thread_id = '', attachment, user = 0) => call('messages',
    form({ thread_id, request_id: id(), content: '练习' }, attachment), { status: 202, user });
  const claim = async (native = true) => (await call('worker/claim', { native, parallel: 8 })).job;
  const finish = (job, attachment, status = 'completed') => call('worker/result', form({
    id: job.id, lease: job.lease, status, content: '答复',
    usage: JSON.stringify({ tokens: 17, complete: true, images: 0 })
  }, attachment));
  const check = (entries, options) => call('worker/native-check', { entries }, options);
  const remove = path => call(path, null, { method: 'DELETE' });
  return { db, env, call, send, claim, finish, check, remove, deleted };
}

test('follow-ups are durable, ordered, scoped, editable and leased exactly once after completion', async t => {
  const {db,call,send,claim,finish,remove} = await setup(t);
  const first = await send(), job = await claim();
  const path = 'followups/'+first.thread_id;
  const fields = content => ({thread_id:first.thread_id,after_request:first.request_id,request_id:id(),content});
  const a = fields('附件'), b = fields('先做'), c = fields('取消');
  const add = (item,file) => call('messages',form(item,file),{status:202});
  const change = (item,action,more={},status=200) => call(path,{...item,action,...more},{method:'PATCH',status});
  assert.equal((await add(a,'原件')).status,'waiting');
  assert.equal((await call('messages',form(a))).status,'waiting');
  await add(b); await add(c,'删除');
  await call(path,null,{user:1,status:404});
  await call('messages',form(fields('其他账号')),{user:1,status:404});
  assert.equal((await call('requests/'+a.request_id)).status,'waiting');
  const {items} = await call(path);
  assert.deepEqual(items.map(i=>i.content),['附件','先做','取消']);
  assert.deepEqual(items[0].files.map(f=>f.name),['同名.txt']);
  assert.ok(!('object_key' in items[0].files[0]));
  await call('files/'+items[0].files[0].id,null,{user:1,status:404});
  await change(items[0],'steer',{active_id:first.request_id},409);
  await change(items[2],'delete');
  await call('requests/'+c.request_id,null,{status:410});
  const moved = await change(items[1],'up');
  assert.deepEqual(moved.items.map(i=>i.content),['先做','附件']);
  await change(items[1],'delete',{},409);
  await change(moved.items[0],'edit',{content:'改好'});
  assert.equal(await claim(),null);
  await finish(job);
  await call('messages',form({thread_id:first.thread_id,request_id:id(),content:'抢先'}),{status:409});
  const jobs = (await Promise.all([claim(),claim(),claim()])).filter(Boolean);
  assert.equal(jobs.length,1);
  assert.equal(jobs[0].messages.at(-1).content,'改好');
  assert.equal((await call('requests/'+b.request_id)).status,'processing');
  await finish(jobs[0]);
  const last = await claim();
  assert.equal(last.messages.at(-1).files[0].name,'同名.txt');
  assert.equal(last.messages.at(-1).files[0].id,items[0].files[0].id);
  assert.equal(last.model,'gpt-6.2-sol');
  await finish(last);
  assert.equal(db.sql.prepare('SELECT followup_count n FROM workbench_service').get().n,0);
  assert.equal((await call(path)).items.length,0);
  await remove('threads/'+first.thread_id);
});

test('stop pauses queued messages including late uploads, manual resume keeps shared bytes and steer is atomic', async t => {
  const {db,call,send,claim,finish,remove,deleted} = await setup(t);
  const source = await send('','版本'), sourceJob = await claim();
  const file = sourceJob.messages.at(-1).files[0];
  await finish(sourceJob);
  const first = await send(), job = await claim(), path = 'followups/'+first.thread_id;
  const queue = fields => call('messages',form({request_id:id(),after_request:first.request_id,thread_id:first.thread_id,...fields}),{status:202});
  await queue({upload_ids:JSON.stringify(['ref:'+file.id])});
  await remove('threads/'+source.thread_id);
  assert.equal(deleted.length,0);
  await finish(job,null,'failed');
  await queue({content:'再补充'});
  const {items} = await call(path);
  assert.ok(items.every(i=>i.paused));
  assert.equal(await claim(),null);
  const resumed = await call(path,{...items[0],action:'resume'},{method:'PATCH'});
  assert.ok(resumed.items.every(i=>!i.paused));
  const next = await claim();
  assert.equal(next.messages.at(-1).files[0].name,file.name);
  const move = {...resumed.items[1],action:'steer',active_id:items[0].request_id};
  await call(path,move,{method:'PATCH'});
  await call(path,move,{method:'PATCH',status:409});
  assert.equal(db.sql.prepare('SELECT message FROM workbench_signals WHERE job_id=?').get(next.id).message,'再补充');
  await finish(next);
  await remove('threads/'+first.thread_id);
  assert.equal(deleted.length,1);
});

test('queued multipart files retain the selected version through admission changes, no hold before promotion', async t => {
  const {call,db,send,claim,finish} = await setup(t);
  const original = await send('','old');
  await finish(await claim(),'new');
  const thread = original.thread_id;
  const [old,current] = (await call('threads/'+thread)).messages.map(m=>m.files[0].id);
  await call('versions/'+old,{});
  const first = await send(thread), running = await claim();
  const uploads = [id(),id()];
  for (const key of uploads) {
    db.sql.prepare('INSERT INTO workbench_cleanup VALUES(?,?,1)').run(key,Date.now()+60000);
    db.sql.prepare("INSERT INTO workbench_uploads(id,user_id,object_key,name,mime,size,ready) VALUES(?,'u0',?,?,'text/plain',6,1)")
      .run(key,key,key+'.txt');
  }
  await call('messages',form({thread_id:thread,request_id:id(),after_request:first.request_id,
    upload_ids:JSON.stringify([uploads[0],'ref:'+old,uploads[1]])}),{status:202});
  await call('versions/'+current,{});
  await finish(running);
  const path = 'followups/'+thread;
  const resume = async reason => {
    const [item] = (await call(path)).items;
    assert.match(item.paused,reason);
    assert.equal(db.sql.prepare('SELECT count(*) AS n FROM workbench_token_holds').get().n,0);
    await call(path,{...item,action:'resume'},{method:'PATCH'});
  };
  db.sql.exec("INSERT INTO workbench_token_limits VALUES('u0',0)");
  assert.equal(await claim(),null);
  db.sql.exec("DELETE FROM workbench_token_limits WHERE user_id='u0'");
  await resume(/额度/);
  const catalog = db.sql.prepare('SELECT catalog FROM workbench_service').get().catalog;
  db.sql.exec("UPDATE workbench_service SET catalog='[]'");
  assert.equal(await claim(),null);
  db.sql.prepare('UPDATE workbench_service SET catalog=?').run(catalog);
  await resume(/模型/);
  const queued = await claim();
  assert.deepEqual(queued.selected_files,[old]);
  assert.equal(queued.effort,'medium');
  assert.deepEqual(queued.messages.at(-1).files.map(f=>f.name),[uploads[0]+'.txt','同名.txt',uploads[1]+'.txt']);
  await finish(queued);
  assert.equal((await call('status')).quota.used,51);
});

test('working previews require a live lease, follow the owner and survive only while referenced', async t => {
  const {env, db, call, send, claim, finish, remove, deleted} = await setup(t);
  const objects = new Map();
  env.BUCKET.put = async (key, data) => objects.set(key,data);
  env.BUCKET.get = async key => ({body:objects.get(key)});
  const req = await send(), job = await claim();
  const jpeg = Uint8Array.from([255,216,255,224,0,2,255,217]);
  const url = 'https://test.invalid/api/workbench/';
  const upload = (lease=job.lease, body=jpeg) => onRequest({env,request:new Request(url+'worker/viewed-images',{
    method:'PUT', body, headers:{'X-Job-Id':job.id,'X-Job-Lease':lease,'X-Workbench-Key':env.WORKBENCH_WORKER_KEY}
  })});
  assert.equal((await upload('B'.repeat(43))).status,409);
  assert.equal((await upload(job.lease,new Uint8Array(8))).status,400);
  assert.equal(objects.size,0);
  const {previewId} = await (await upload()).json();
  assert.ok(previewId);
  const route = 'viewed-images/'+previewId;
  const read = () => onRequest({env,request:new Request(url+route,{headers:{Cookie:'ledu_session=session-0'}})});
  const response = await read();
  assert.equal(response.headers.get('Content-Type'),'image/jpeg');
  assert.deepEqual(new Uint8Array(await response.arrayBuffer()),jpeg);
  await call(route,null,{user:1,status:404});
  const step = {agent:0,title:'查看图片',kind:'imageView',previewId,state:'completed'};
  const activity = JSON.stringify({steps:[{...step,path:'private.png'}],plan:[],agents:[]});
  const ticket = {id:job.id,lease:job.lease,activity};
  await call('worker/live-progress',{...ticket,stage:'正在处理',revision:1,text:''});
  assert.deepEqual((await call(poll(req)+'&live=1')).activity.steps,[step]);
  await call('worker/result',form({...ticket,status:'completed',content:'已核对',
    usage:JSON.stringify({tokens:17,complete:true,images:0})}));
  assert.equal((await upload()).status,409);
  assert.equal(db.sql.prepare('SELECT count(*) n FROM workbench_files').get().n,0);
  const second = await send(req.thread_id);
  const next = await claim();
  assert.equal(next.native_files,0);
  assert.doesNotMatch(JSON.stringify(next.messages),/previewId|private\.png/);
  await finish(next);
  const fork = await call('branches/'+second.request_id,{request_id:id()},{status:202});
  await finish(await claim());
  await remove('threads/'+req.thread_id);
  assert.deepEqual((await call('threads/'+fork.thread_id)).messages[1].activity.steps,[step]);
  assert.equal((await read()).status,200);
  assert.equal(deleted.length,0);
  await remove('threads/'+fork.thread_id);
  assert.deepEqual(deleted,[...objects.keys()]);
  assert.equal((await read()).status,404);
});

test('queue freezes explicit file heads and gives same-account references independent immutable IDs', async t => {
  const {db, call, send, claim, finish, remove} = await setup(t);
  const {thread_id} = await send('', 'first');
  await finish(await claim(), 'second');
  const [a,b] = (await call('threads/'+thread_id)).messages.map(m=>m.files[0].id);
  await call('versions/'+a,{});
  await send(thread_id);
  await call('versions/'+b,{});
  const job = await claim();
  assert.deepEqual(job.selected_files,[a]);
  await finish(job);
  const refs = () => form({request_id:id(), upload_ids:JSON.stringify(['ref:'+b,'ref:'+a])});
  await call('messages',refs(),{user:1,status:410});
  await call('messages',refs(),{status:202});
  const copy = await claim();
  const files = copy.messages[0].files;
  assert.equal(files.length,2);
  const key = uuid => db.sql.prepare('SELECT object_key FROM workbench_files WHERE id=?').get(uuid)?.object_key;
  assert.deepEqual(files.map(f=>key(f.id)), [key(b),key(a)]);
  assert.ok(files.every(f=>![a,b].includes(f.id)));
  await finish(copy);
  await remove('threads/'+thread_id);
  assert.ok(files.every(f=>key(f.id)));
  await call('messages',refs(),{status:410});
});

test('long draft prefix needs an exact digest, final original survives history and cold input', async t => {
  const {call,send,claim,finish} = await setup(t);
  const req = await send(), job = await claim(), live = poll(req)+'&live=1&after=1';
  const view = {steps:[],plan:[],agents:[]};
  const text = '段落🙂'.repeat(18100);
  const hash = Buffer.from(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text))).toString('base64');
  const base = {id:job.id,lease:job.lease};
  await call('worker/live-progress',{...base,stage:'正在回答',revision:2,text:text+'续',activity:JSON.stringify(view)});
  const prefix = live+'&prefix='+text.length+'&digest=';
  const delta = await call(prefix+encodeURIComponent(hash));
  assert.equal(delta.append,text.length);
  assert.equal(delta.text,'续');
  assert.equal((await call(prefix+'x')).text,text+'续');
  const original = text+'[图](out/missing.png)';
  await call('worker/result',form({...base,status:'completed',content:text+'图',
    usage:JSON.stringify({tokens:17,complete:true,images:0}),activity:JSON.stringify({...view,original})}));
  const message = (await call('threads/'+req.thread_id)).messages.at(-1);
  assert.equal(message.content,text+'图');
  assert.equal(message.activity.original,original);
  await send(req.thread_id);
  const next = await claim();
  assert.equal(next.messages.at(-2).content,original);
  await finish(next);
});

test('idle claims are read-only, a waiting native claim picks up one new job and still expires lost leases', async t => {
  const { db, call, send, claim } = await setup(t);
  const prepare = db.prepare.bind(db), sql = [];
  db.prepare = source => { sql.push(source); return prepare(source); };
  assert.equal(await claim(), null);
  assert.equal(sql.length, 1);
  assert.match(sql[0], /^SELECT/);
  const waiting = call('worker/claim', { parallel:8, native:true, wait:'active' });
  await new Promise(resolve => setTimeout(resolve, 40));
  const req = await send();
  const { job } = await waiting;
  assert.equal(job.thread_id, req.thread_id);
  assert.equal(sql.filter(s => /UPDATE OR IGNORE workbench_jobs/.test(s)).length, 1);
  assert.equal(await claim(), null);
  db.sql.exec("UPDATE workbench_jobs SET lease_until=0");
  assert.equal(await claim(), null);
  assert.equal(db.sql.prepare("SELECT status FROM workbench_jobs").get().status, 'failed');
  db.sql.exec("UPDATE workbench_service SET ready=0");
  await call('worker/claim', { parallel:8, native:true, wait:'idle' }, {status:503});
});

test('authenticated detail reports queued work and expires a lost running lease without exposing it', async t => {
  const { db, call, send, claim } = await setup(t);
  const req = await send(), path = 'threads/' + req.thread_id;
  await call(path, null, {user:1,status:404});
  assert.equal((await call(path)).thread.queued, true);
  await claim();
  const running = (await call(path)).thread;
  assert.equal(running.queued, undefined);
  assert.equal(running.lease_until, undefined);
  db.sql.exec('UPDATE workbench_jobs SET lease_until=0');
  assert.equal((await call(path)).thread.status, 'failed');
});

test('successive failed branches verify only the immediately preceding source prefix', async t => {
  const {db,call,send,claim,finish} = await setup(t);
  const first = await send('','输入');
  await finish(await claim(),'第一版');
  let from = await send(first.thread_id,'第二轮输入');
  await finish(await claim(),null,'failed');
  for (let i=0;i<3;i++) {
    const branch = await call('branches/'+from.request_id,{request_id:id(),content:'独立修改 '+i},{status:202});
    const next = await claim();
    assert.equal(next.branch.thread_id,from.thread_id);
    assert.equal(next.branch.verified_prefix,true);
    assert.deepEqual(next.messages.map(m=>m.content),['练习','答复','独立修改 '+i]);
    assert.equal(next.native_files,3);
    await finish(next,null,'failed');
    from = branch;
  }
  const broken = await call('branches/'+from.request_id,{request_id:id()},{status:202});
  db.sql.prepare('UPDATE workbench_jobs SET copied_from=NULL WHERE thread_id=? AND copied_from IS NOT NULL').run(broken.thread_id);
  const job = await claim();
  assert.equal(job.branch.verified_prefix,false);
  await finish(job,null,'failed');
});

test('branches copy an authorized prefix and exact question inputs without new charges for history', async t => {
  const { db, call, send, claim, finish, remove, deleted } = await setup(t);
  const first = await send('', '源文件');
  const parent = await claim();
  await finish(parent, '第一版');
  const second = await send(first.thread_id, '本轮原件');
  const source = await claim();
  await finish(source, '第二版');
  const third = await send(first.thread_id, '未来文件');
  const head = await claim();
  await finish(head);
  const path = 'branches/' + second.request_id;
  const data = {request_id: id(), model: 'gpt-6.2-sol', effort:'medium', content:'修改第二问'};
  await call(path, data, {user:1, status:404});
  await call(path, {...data,model:'unknown'}, {status:400});
  const created = await call(path, data, {status:202});
  assert.notEqual(created.thread_id, first.thread_id);
  assert.deepEqual(await call(path, data), created);
  const fork = await claim();
  assert.equal(fork.branch.scope, parent.native_scope);
  assert.equal(fork.branch.turns, 3);
  assert.equal(fork.branch.position, 1);
  assert.equal(fork.branch.verified_prefix,true);
  assert.equal(fork.branch.head, head.id);
  assert.equal(fork.native_files, 3);
  assert.deepEqual(fork.messages.map(m => m.content), ['练习', '答复', data.content]);
  const query = db.sql.prepare('SELECT object_key FROM workbench_files WHERE id=?');
  const shared = fork.messages.map(m => query.get(m.files[0].id).object_key);
  for (const [i, m] of fork.messages.entries()) {
    const old = source.messages[i].files[0].id, copy = m.files[0].id;
    assert.notEqual(old, copy);
    assert.deepEqual(query.get(old), query.get(copy));
  }
  assert.equal(db.sql.prepare('SELECT count(*) n FROM workbench_token_holds').get().n,1);
  await finish(fork);
  assert.equal((await call('status')).quota.used, 4 * 17);
  assert.equal((await call('threads/' + first.thread_id)).messages.at(-1).request_id, third.request_id);
  await remove('threads/' + first.thread_id);
  assert.equal(deleted.length, 2);
  assert.ok(deleted.every(key => !shared.includes(key)));
  assert.equal((await call('threads/' + created.thread_id)).messages.length,4);
  assert.equal(db.sql.prepare('SELECT count(*) n FROM workbench_files').get().n,3);
  await send(created.thread_id);
  const follow = await claim();
  assert.equal(follow.branch_chat, true);
  assert.equal(follow.branch, undefined);
  await finish(follow);
  await remove('files/' + fork.messages[2].files[0].id);
  assert.deepEqual(deleted.slice(2), shared.slice(2));
  await call('branches/' + created.request_id, {request_id:id()}, {status:409});
  await remove('threads/' + created.thread_id);
  assert.deepEqual(deleted.slice(2).sort(), shared.sort());
  assert.equal((await call('status')).quota.used, 5 * 17);
});

test('only native claims get opaque chat scopes and counts across paginated history', async t => {
  const { call, send, claim, finish, check } = await setup(t);
  const { thread_id } = await send('', '第一页');
  const legacy = (await call('worker/claim', { parallel: 8 })).job;
  assert.equal('native_scope' in legacy || 'native_files' in legacy, false);
  await finish(legacy, '第一版');
  for (let n = 0; n < 11; n++) {
    await send(thread_id);
    const job = await claim('true');
    assert.equal('native_scope' in job || 'native_files' in job, false);
    await finish(job);
  }
  await send(thread_id, '本轮');
  const job = await claim();
  assert.ok(job.next_cursor);
  assert.equal(job.messages.flatMap(m => m.files).length, 1);
  assert.equal(job.native_files, 3);
  assert.match(job.native_scope, /^[a-f0-9]{64}$/);
  assert.equal('user_id' in job, false);
  assert.deepEqual(await check([entry(job)]), { ok: true, keep: [] }); // still running
  await finish(job, '本轮成品');
  assert.deepEqual(await check([entry(job)]), { ok: true, keep: [] });
  assert.deepEqual(await check([entry(job, 4)]), { ok: true, keep: [job.id] });
  await send(thread_id, '新问题');
  const again = await claim();
  assert.equal(again.native_scope, job.native_scope);
  assert.equal(again.native_files, 5);
  assert.deepEqual(await check([entry(job, 4)]), { ok: true, keep: [job.id] });
  await finish(again);
  assert.doesNotMatch(JSON.stringify(await call('threads/' + thread_id)), /native_scope|native_files/);
});

test('native cleanup counts immutable history through each completed turn, not later uploads', async t => {
  const { send, claim, finish, check, remove } = await setup(t);
  await send('', '第一份');
  const a = await claim();
  await finish(a, '答案');
  await send(a.thread_id, '第二份');
  const b = await claim();
  await finish(b);
  const saved = [entry(a, 2), entry(b, 3)];
  assert.deepEqual(await check(saved), { ok: true, keep: [a.id, b.id] });
  await remove('files/' + b.messages.at(-1).files[0].id);
  assert.deepEqual(await check(saved), { ok: true, keep: [a.id] });
  await send(a.thread_id, '替补文件');
  const c = await claim();
  await finish(c);
  assert.deepEqual(await check([...saved, entry(c)]), { ok: true, keep: [a.id, c.id] });
  await remove('files/' + a.messages[0].files[0].id);
  assert.deepEqual(await check([...saved, entry(c)]), { ok: true, keep: [] });
  await send(a.thread_id);
  const d = await claim();
  await finish(d);
  assert.deepEqual(await check([entry(d)]), { ok: true, keep: [d.id] });
  await remove('threads/' + a.thread_id);
  assert.deepEqual(await check([entry(d)]), { ok: true, keep: [] });
});

test('native check requires worker auth, matches owner and chat, and excludes failed turns', async t => {
  const { send, claim, finish, check } = await setup(t);
  for (const owner of [0, 0, 1]) await send('', null, owner);
  const a = await claim(), b = await claim(), c = await claim();
  assert.equal(new Set([a, b, c].map(job => job.native_scope)).size, 3);
  // Fair dispatch switches teachers on the second claim, then returns to u0.
  for (const [job, owner] of [[a, 'u0'], [b, 'u1'], [c, 'u0']]) {
    assert.equal(job.native_scope, await sha256Hex(JSON.stringify(['workbench/native', owner, job.thread_id])));
  }
  await finish(a);
  await finish(b);
  await finish(c, null, 'failed');
  await check([entry(a)], { auth: false, status: 401 });
  assert.deepEqual(await check([entry(c), entry(b), entry(a)]), { ok: true, keep: [b.id, a.id] });
  assert.deepEqual(await check([{ ...entry(a), scope: b.native_scope },
    { ...entry(b), thread_id: a.thread_id }, { ...entry(c), job_id: id() }]), { ok: true, keep: [] });
});

test('native cleanup uses one D1 statement per bounded batch and rejects malformed entries', async t => {
  const { db, send, claim, finish, check } = await setup(t);
  await send();
  const job = await claim();
  await finish(job);
  const entries = [entry(job), ...Array.from({ length: 31 }, () => ({ ...entry(job), job_id: id() }))];
  const prepare = db.prepare.bind(db);
  let queries = 0;
  db.prepare = sql => { queries++; return prepare(sql); };
  assert.deepEqual(await check(entries), { ok: true, keep: [job.id] });
  assert.equal(queries, 1);
  for (const invalid of [null, {}, [null], [...entries, entry(job)], [entry(job), entry(job)],
    [entry(job, -1)], [entry(job, 1.5)], [entry(job, '0')], [{ ...entry(job), scope: 'wrong' }],
    [{ ...entry(job), job_id: 'unknown' }], [{ ...entry(job), thread_id: null }]]) {
    await check(invalid, { status: 400 });
  }
  assert.equal(queries, 1);
});

const ask = job => ({
  id: job.id, lease: job.lease, question_id: id(), blocking: true,
  questions: [{ title: '选择版式', options: ['横版', '竖版'] }, { title: '需要补充什么？', options: [] }]
});
const poll = req => 'threads/' + req.thread_id + '/progress?request_id=' + req.request_id;

test('a resumed turn transfers only the current input, a cold lease can recover the exact paged history', async t => {
  const size = data => Buffer.byteLength(JSON.stringify(data));
  async function run(manifest) {
    const {call,send,claim,finish,remove} = await setup(t);
    let thread = '', previous, last, original;
    const answers = [];
    for (let i=0;i<13;i++) {
      previous = await send(thread,i===1?'v1':null);
      thread = previous.thread_id;
      last = await claim();
      const content = '文'.repeat(12000)+i;
      answers.push(content);
      await call('worker/result',form({id:last.id,lease:last.lease,status:'completed',content,
        usage:JSON.stringify({tokens:17,complete:true,images:0})},i===4?'v2':null));
    }
    const path = 'threads/'+thread;
    original = await call(path);
    await send(thread,'本次原件');
    const {job} = await call('worker/claim',{native:true,parallel:8,manifest});
    if (!manifest) return size(job);
    assert.equal(job.native_prior,last.id);
    assert.equal(job.native_files,3);
    assert.deepEqual(job.native_manifest.map(m=>[m.number,m.role,m.files[0].id]),
      [[3,'user',original.messages[2].files[0].id],[10,'assistant',original.messages[9].files[0].id]]);
    assert.equal(job.messages.length,1);
    assert.equal(job.messages[0].files.length,1);
    const history = {id:job.id,lease:job.lease,cursor:job.next_cursor};
    await call('worker/history',{...history,lease:'B'.repeat(43)},{status:409});
    let cursor = history.cursor, replies = [], pages = 0;
    while (cursor) {
      const page = await call('worker/history',{...history,cursor});
      replies.unshift(...page.messages.filter(m=>m.role==='assistant').map(m=>m.content));
      cursor = page.next_cursor;
      pages++;
    }
    assert.equal(pages,2);
    assert.deepEqual(replies,answers);
    const tail = path+'?tail='+previous.request_id;
    await call(tail,null,{user:1,status:404});
    const full = await call(path), compact = await call(tail);
    assert.deepEqual([...original.messages,...compact.messages],full.messages);
    assert.equal(compact.reuse.length,13);
    assert.equal(compact.reuse[4].files,1);
    assert.equal((await call(path+'?tail='+id())).reuse,undefined);
    t.diagnostic('Thread page JSON bytes '+size(full)+' -> '+size(compact));
    assert.ok(size(compact)*100<size(full));
    await finish(job);
    await call('worker/history',history,{status:409});
    await remove('files/'+original.messages[9].files[0].id);
    assert.equal((await call(tail)).reuse[4].files,0);
    return size(job);
  }
  const before = await run(false), after = await run(true);
  t.diagnostic('Claim JSON bytes '+before+' -> '+after);
  assert.ok(after*100<before);
});

test('only the confirmed revision of this lease accepts an append, with full correction and usage preserved', async t => {
  const {call,send,claim,finish} = await setup(t);
  const req = await send(), job = await claim(), live = poll(req)+'&live=1';
  const post = (fields,status=200) => call('worker/live-progress',fields,{status});
  const ticket = {id:job.id,lease:job.lease,stage:'正在回答'};
  const activity = JSON.stringify({plan:[],steps:[],agents:[]});
  const first = {...ticket,revision:1,text:'文'.repeat(40000),activity};
  assert.equal((await post(first)).base,1);
  const delta = {...ticket,revision:2,base:1,text:'🙂新',usage:{tokens:17,complete:true,images:0}};
  assert.equal((await post(delta)).base,2);
  assert.equal((await post(delta)).resync,true);
  assert.equal((await post({...delta,revision:3})).resync,true);
  const second = await call(live);
  assert.equal(second.text,first.text+delta.text);
  assert.equal(second.units,1700);
  await post({...delta,base:2,revision:3,lease:'B'.repeat(43)},409);
  await post({...delta,base:2,revision:3,activity},400);
  assert.equal((await post({...delta,base:2,revision:3,text:'长'.repeat(30000)})).resync,true);
  await post({...first,revision:4,text:'更正'});
  assert.equal((await call(live)).text,'更正');
  await post({...first,revision:5,text:'长'.repeat(60001)});
  assert.equal((await post({...delta,base:5,revision:6})).resync,true);
  assert.equal((await call(live)).text.length,60001);
  await finish(job);
  await post({...delta,revision:7},409);
});
const answerPath = req => 'questions/' + req.request_id;
const answer = (q, answers = ['其他版式', '补充日期']) => ({ question_id: q.question_id, answers });
const visible = q => ({ id: q.question_id, questions: q.questions, blocking: q.blocking });
const waiting = { ok: true, answers: null };

test('rolling leases keep a blocking question and queued work across an hour and a quota reset', async t => {
  const start = Date.parse('2026-12-27T15:30:00Z');
  let now = start;
  t.mock.method(Date, 'now', () => now);
  const { db, call, send, claim, finish } = await setup(t);
  const req = await send(), job = await claim(), q = ask(job), queued = await send();
  const ticket = { id: job.id, lease: job.lease };
  assert.deepEqual(await call('worker/question', q), waiting);
  await call('worker/heartbeat', { ready: false, demo: false, metered: true, parallel: 4, max_parallel: 8 });
  assert.equal((await call('status')).online, false);
  const lease = db.sql.prepare('SELECT started_ms,lease_until FROM workbench_jobs WHERE id=?');
  for (let minute = 1; minute <= 61; minute++) {
    now += 60000;
    const usage = { tokens: Math.min(minute, 15), images: 0, complete: true };
    const renewal = await call('worker/renew', { ...ticket, usage });
    assert.equal(renewal.point_budget, 4000000000);
    const row = lease.get(job.id);
    assert.equal(row.started_ms, start);
    assert.equal(row.lease_until, now + 90000);
    if (minute === 29) assert.equal((await call('status')).quota.used, 15);
    if (minute === 30) assert.equal((await call('status')).quota.used, 0);
  }
  assert.equal((await call(poll(queued))).status, 'processing');
  assert.deepEqual((await call(poll(req))).question, visible(q));
  await call(answerPath(req), answer(q));
  assert.deepEqual(await call('worker/question', q), { ok: true, answers: answer(q).answers });
  await finish(job);
  await finish(job); // a lost acknowledgement must not double-charge the prior week
  await call('worker/renew', ticket, { status: 409 });
  assert.equal((await call(poll(req))).status, 'completed');
  await call('worker/heartbeat', { ready: true, demo: false, metered: true, points: true,
    catalog: [{id:'gpt-6.2-sol',name:'GPT-6.2 Sol',efforts:['medium'],default_effort:'medium',is_default:true}], parallel: 4, max_parallel: 8 });
  const next = await claim();
  assert.equal(next.thread_id, queued.thread_id);
  await finish(next);
  assert.equal(await claim(), null);
  assert.equal((await call('status')).quota.used, 0);
  assert.deepEqual(db.sql.prepare('SELECT used FROM workbench_token_weeks').all().map(r => r.used), [34]);
  assert.equal(db.sql.prepare('SELECT count(*) n FROM workbench_token_holds').get().n, 0);
});

test('questions survive repeated polls without text revisions, and only the first answer is accepted', async t => {
  const { db, call, send, claim, finish } = await setup(t);
  const req = await send(), job = await claim(), first = ask(job), second = { ...ask(job), blocking: false };
  const lease = () => db.sql.prepare('SELECT lease_until FROM workbench_jobs WHERE id=?').get(job.id).lease_until;
  const until = lease();
  assert.deepEqual(await call('worker/question', first), waiting);
  assert.deepEqual(await call(poll(req)), {
    request_id: req.request_id, status: 'processing', revision: 0, question: visible(first)
  });
  await call('worker/progress', { id: job.id, lease: job.lease, revision: 4, stage: '正在处理', text: '草稿' });
  assert.deepEqual(await call('worker/question', second), waiting);
  assert.deepEqual(await call(poll(req) + '&after=4'), {
    request_id: req.request_id, status: 'processing', revision: 4, question: visible(first)
  });
  assert.deepEqual(await call('worker/question', first), waiting);
  await call('worker/question', { ...first, blocking: false }, { status: 409 });
  await call('worker/question', { ...first, questions: first.questions.slice(0, 1) }, { status: 409 });
  assert.deepEqual(await call(answerPath(req), answer(first)), { ok: true });
  assert.deepEqual(await call(answerPath(req), answer(first)), { ok: true });
  await call(answerPath(req), answer(first, ['横版', '新回复']), { status: 409 });
  assert.deepEqual((await call(poll(req) + '&after=4')).question, visible(second));
  for (let i = 0; i < 2; i++) {
    assert.deepEqual(await call('worker/question', first), { ok: true, answers: answer(first).answers });
  }
  assert.equal(until, lease());
  for (const item of [first, second, first]) {
    assert.deepEqual(await call('worker/question', { ...item, questions: [] }), waiting);
    await call('worker/question', item, { status: 409 });
    await call(answerPath(req), answer(item), { status: 404 });
  }
  assert.deepEqual(await call(poll(req)), {
    request_id: req.request_id, status: 'processing', revision: 4, text: '草稿', stage: '正在处理'
  });
  assert.equal(db.sql.prepare('SELECT count(*) n FROM workbench_questions WHERE questions IS NOT NULL OR answers IS NOT NULL').get().n, 0);
  assert.doesNotMatch(JSON.stringify(await call('threads/' + req.thread_id)), /选择版式|补充日期/);
  await finish(job);
  assert.equal(db.sql.prepare('SELECT count(*) n FROM workbench_questions').get().n, 0);
});

test('a blocking question takes priority over a previous optional one and late polls cannot reopen either', async t => {
  const { call, send, claim } = await setup(t);
  const req = await send(), job = await claim(), optional = { ...ask(job), blocking: false }, required = ask(job);
  await call('worker/question', optional);
  assert.deepEqual((await call(poll(req))).question, visible(optional));
  await Promise.all([call('worker/question', required), call('worker/question', required)]);
  assert.deepEqual((await call(poll(req))).question, visible(required));
  await call('worker/question', { ...required, questions: [] });
  assert.deepEqual((await call(poll(req))).question, visible(optional));
  await call('worker/question', { ...optional, questions: [] });
  const delayed = ask(job);
  await call('worker/question', { ...delayed, questions: [] });
  for (const q of [optional, required, delayed]) await call('worker/question', q, { status: 409 });
  assert.equal('question' in await call(poll(req)), false);
});

test('worker questions and teacher answers stay private even with identical IDs in two accounts', async t => {
  const { call, send, claim } = await setup(t);
  const req = await send(), otherReq = await send('', null, 1);
  const a = await claim(), b = await claim();
  const q = ask(a), other = { ...ask(b), question_id: q.question_id, questions: [{ title: '班级？', options: [] }] };
  await call('worker/question', q, { auth: false, status: 401 });
  await call('worker/question', { ...q, lease: b.lease }, { status: 409 });
  await call('worker/question', { ...q, lease: 'invalid' }, { status: 409 });
  await call('worker/question', q);
  await call('worker/question', other);
  await call(poll(req), undefined, { user: 1, status: 404 });
  await call(answerPath(req), answer(q), { user: 1, status: 404 });
  await call(answerPath(otherReq), answer(other, ['二班']), { status: 404 });
  await call(answerPath(req), answer(q), { auth: true, status: 401 });
  await call(answerPath(req), answer(ask(a)), { status: 404 });
  await call(answerPath(otherReq), answer(other, ['二班']), { user: 1 });
  assert.deepEqual(await call('worker/question', q), waiting);
  assert.deepEqual(await call('worker/question', other), { ok: true, answers: ['二班'] });
  assert.equal('question' in await call(poll(otherReq), undefined, { user: 1 }), false);
  assert.deepEqual((await call(poll(req))).question, visible(q));
});

test('questions are revoked on expiry, lease replacement, result, deletion and account disablement', async t => {
  const { db, call, send, claim, finish, remove } = await setup(t);
  const count = () => db.sql.prepare('SELECT count(*) n FROM workbench_questions').get().n;
  for (const action of ['expired', 'replaced', 'completed', 'failed', 'attachment', 'thread', 'disabled']) {
    const req = await send('', '附件'), job = await claim(), q = ask(job);
    await call('worker/question', q);
    assert.equal(count(), 1);
    if (action === 'expired') {
      db.sql.prepare('UPDATE workbench_jobs SET lease_until=0 WHERE id=?').run(job.id);
      await call(answerPath(req), answer(q), { status: 404 });
      await call('worker/question', q, { status: 409 });
      assert.equal((await call(poll(req))).status, 'failed');
    } else if (action === 'replaced') {
      db.sql.prepare('UPDATE workbench_jobs SET lease_hash=? WHERE id=?').run('new-hash', job.id);
    } else if (action === 'thread') await remove('threads/' + req.thread_id);
    else if (action === 'attachment') await remove('files/' + job.messages.at(-1).files[0].id);
    else if (action === 'disabled') db.sql.exec("UPDATE users SET enabled=0 WHERE id='u0'");
    else await finish(job, null, action);
    assert.equal(count(), 0, action);
    await call('worker/question', q, { status: 409 });
    await call(answerPath(req), answer(q), { status: action === 'disabled' ? 401 : 404 });
  }
});

test('worker and teacher validate question shape, counts and sizes before any write', async t => {
  const { call, send, claim } = await setup(t);
  const req = await send(), job = await claim(), q = ask(job);
  const max = { title: '问'.repeat(1000), options: Array(10).fill('答'.repeat(500)) };
  for (const invalid of [null, 'bad', [null], [{}], Array(11).fill(max), [{ ...max, title: max.title + '多' }],
    [{ ...max, options: [...max.options, '多'] }], [{ ...max, options: ['答'.repeat(501)] }], [{ ...max, title: '  ' }],
    [{ ...max, options: [null] }], [{ ...max, options: [''] }], [{ ...max, isSecret: true }]]) {
    await call('worker/question', { ...q, questions: invalid }, { status: 400 });
  }
  for (const fields of [{ question_id: 'bad' }, { blocking: 1 }, { extra: 'sensitive' }]) {
    await call('worker/question', { ...q, ...fields }, { status: 400 });
  }
  assert.equal('question' in await call(poll(req)), false);
  await call('worker/question', q);
  for (const invalid of [null, [], 'bad', ['一'], [null, '二'], ['   ', '二'], ['一'.repeat(1001), '二'], Array(11).fill('一')]) {
    await call(answerPath(req), answer(q, invalid), { status: 400 });
  }
  await call(answerPath(req), { ...answer(q), extra: 'sensitive' }, { status: 400 });
  await call(answerPath(req), { ...answer(q), question_id: 'bad' }, { status: 400 });
  assert.deepEqual(await call('worker/question', q), waiting);
  await call('worker/question', { ...q, questions: [] });
  const full = { ...ask(job), questions: Array(10).fill(max) };
  await call('worker/question', full);
  const answers = Array(10).fill('字'.repeat(1000));
  await call(answerPath(req), answer(full, answers));
  assert.deepEqual(await call('worker/question', full), { ok: true, answers });
});

test('native question options preserve bounded descriptions and accept equivalent field orders', async t => {
  const { call, send, claim } = await setup(t);
  const req = await send(), job = await claim(), q = ask(job);
  const label = '横版', description = '适合投影';
  const group = options => ({ ...q, questions: [{ title: '版式？', options }] });
  for (const invalid of [{ label }, { label: '', description }, { label: '甲'.repeat(501), description },
    { label, description: null }, { label, description: '乙'.repeat(1001) }, { label, description, extra: true }]) {
    await call('worker/question', group([invalid]), { status: 400 });
  }
  const mixed = group(['竖版', { label, description }, { label: '自动', description: '' }]);
  await call('worker/question', mixed);
  assert.deepEqual((await call(poll(req))).question, visible(mixed));
  assert.deepEqual(await call('worker/question',
    group(['竖版', { description, label }, { description: '', label: '自动' }])), waiting);
  await call('worker/question', group(['竖版', { label, description: '换描述' }, { label: '自动', description: '' }]), { status: 409 });
  await call(answerPath(req), answer(q, [label]));
  assert.deepEqual(await call('worker/question', mixed), { ok: true, answers: [label] });
  const max = { label: '甲'.repeat(500), description: '乙'.repeat(1000) };
  const full = { ...ask(job), questions: Array(10).fill({ title: '问'.repeat(1000), options: Array(10).fill(max) }) };
  await call('worker/question', full);
  assert.deepEqual((await call(poll(req))).question, visible(full));
  await call('worker/question', { ...full, extra: 'x'.repeat(970000) }, { status: 413 });
});

test('0024 installs during an active lease without losing the previous draft', async t => {
  const { db, call, send, claim } = await setup(t, false);
  const req = await send(), job = await claim(), q = ask(job);
  await call('worker/progress', { id: job.id, lease: job.lease, revision: 5, stage: '正在处理', text: '正文' });
  await call('worker/question', q, { status: 503 });
  await call(answerPath(req), answer(q), { status: 404 });
  const old = await call(poll(req));
  assert.equal(old.text, '正文');
  db.sql.exec(readFileSync(new URL('../migrations/0024_workbench_questions.sql', import.meta.url), 'utf8'));
  await call('worker/question', q);
  assert.deepEqual(await call(poll(req)), { ...old, question: visible(q) });
  await call(answerPath(req), answer(q));
  assert.deepEqual(await call(poll(req)), old);
});

test('steer and interrupt require ownership, deduplicate, reject stale leases and preserve actual charges', async t => {
  const { call, send, claim, finish, db } = await setup(t);
  const queued = await send();
  const stop = {nonce:id(),kind:'stop'};
  const path = 'signals/' + queued.request_id;
  await call(path,stop,{user:1,status:404});
  assert.equal((await call(path,stop)).outcome,'accepted');
  assert.equal((await call(path,stop)).outcome,'accepted');
  assert.equal(await claim(),null);
  assert.equal(db.sql.prepare('SELECT count(*) n FROM workbench_token_holds').get().n,0);
  const req = await send();
  const job = await claim();
  const ticket = {id:job.id,lease:job.lease};
  const command = {kind:'steer',message:'更改为42',nonce:id()};
  const route = 'signals/' + req.request_id;
  await call(route, command);
  await call(route, command);
  await call(route, {...command,message:'不同'}, {status:404});
  await call('worker/signals',{...ticket,lease:'B'.repeat(43)},{status:409});
  assert.deepEqual((await call('worker/signals',ticket)).command,command);
  const ack = [{nonce:command.nonce,outcome:'accepted'}];
  assert.equal((await call('worker/signals',{...ticket,ack})).command,null);
  const poll = 'threads/'+req.thread_id+'/progress?request_id='+req.request_id+'&live=1';
  await call(poll,null,{user:1,status:404});
  const events = [
    {agent:0,title:'执行命令',kind:'commandExecution',state:'completed',at:76,
      command:'python run.py',output:'<script>42</script>\n',exitCode:0,durationMs:51},
    {agent:0,title:'查看图片',kind:'imageView',fileId:id(),state:'completed'},
    {agent:0,title:'',kind:'signal',nonce:command.nonce,state:'update'},
    {agent:0,title:'下午',kind:'answer',quote:'什么时候？',state:'completed'}
  ];
  const update = { ...ticket, stage:'正在处理',text:'',frame:'QUJD',revision:2,
    activity:JSON.stringify({steps:[{agent:1,title:'工具',state:'completed',private:'secret',kind:'commandExecution',
      command:'private',output:'secret'},...events.map(row => ({...row,arguments:'private',reasoning:'secret'}))],
      thinking:true,plan:[],agents:[]}),
    usage:{tokens:17,complete:true,images:0} };
  await call('worker/live-progress',update);
  await call('worker/live-progress',{...update,revision:1,frame:'QUJE'});
  const p = await call(poll);
  assert.equal(p.frame,'QUJD');
  assert.equal(p.units,1700);
  assert.equal(p.signals.length,1);
  assert.equal(p.signals[0].outcome,'accepted');
  assert.equal(p.activity.steps[0].agent,1);
  assert.equal(p.activity.thinking,true);
  assert.deepEqual(p.activity.steps.slice(1),events);
  assert.doesNotMatch(JSON.stringify(p),/secret|private/);
  await call(route,{kind:'steer',message:'太迟',nonce:id()});
  await finish(job);
  await finish(job);
  const last = (await call('threads/'+req.thread_id)).messages.at(-1);
  assert.deepEqual(last.receipt,{tokens:17,units:1700,incomplete:0});
  assert.deepEqual(last.signals.map(s=>s.outcome),['accepted','missed']);
  assert.doesNotMatch(JSON.stringify(last),/QUJD/);
  assert.equal((await call('status')).quota.used,17);
  await call('worker/signals',ticket,{status:409});
});

test('live cursors omit only unchanged prompts and settled commands, even without a new draft', async t => {
  const { call, send, claim, finish, db } = await setup(t);
  const req = await send(), path = poll(req) + '&live=1';
  assert.equal((await call(path)).queued, true);
  const job = await claim(), ticket = { id:job.id, lease:job.lease };
  const q = ask(job), first = { kind:'steer', message:'改为横版', nonce:id() };
  const route = 'signals/' + req.request_id;
  await call('worker/question', q);
  assert.deepEqual(await call(route, first), {outcome:'pending'});
  const initial = await call(path);
  assert.equal(initial.queued, false);
  assert.deepEqual(initial.question, visible(q));
  assert.deepEqual(initial.signals, [{ ...first, outcome:'pending' }]);
  const note = '核对第一份资料。\n  再处理第二份资料。\n'.repeat(20);
  const activity = { steps:[{agent:0,state:'update',title:note}], plan:[], agents:[] };
  await call('worker/live-progress', { ...ticket, stage:'正在处理', text:'', revision:1, activity:JSON.stringify(activity) });
  const asked = path + '&asked=' + q.question_id;
  const ack = [{nonce:first.nonce, outcome:'accepted'}];
  await call('worker/signals', { ...ticket, ack });
  await call('worker/signals', { ...ticket, ack });
  const next = await call(asked);
  assert.deepEqual(next.activity, activity);
  assert.deepEqual(next.question, { id:q.question_id, blocking:true });
  assert.deepEqual(next.signals, [{ ...first, outcome:'accepted' }]);
  const settled = asked + '&settled=' + first.nonce;
  assert.equal((await call(settled)).signals, undefined);
  await call(answerPath(req), answer(q));
  const second = { ...first, nonce:id() };
  await call(route, second);
  const changed = await call(settled);
  assert.equal(changed.question, undefined);
  assert.equal(changed.revision, next.revision);
  assert.deepEqual(changed.signals.map(s => s.nonce), [first.nonce, second.nonce]);
  await call(settled, null, {user:1,status:404});
  await finish(job);
  await finish(job);
  assert.deepEqual(await call(route, second), {outcome:'missed'});
  assert.deepEqual(await call(route, first), {outcome:'accepted'});
  assert.equal(db.sql.prepare('SELECT count(*) n FROM workbench_signals').get().n, 2);
  assert.equal((await call('status')).quota.used, 17);
});

test('project instructions and file versions stay with the teacher and follow a moved thread', async t => {
  const {call,send,claim,finish} = await setup(t);
  const {project} = await call('projects',{name:'资料'});
  const route = 'instructions/'+project.id;
  const library = 'library?project='+project.id;
  const req = await send('', '原文');
  await finish(await claim(), '结果');
  const path = 'threads/'+req.thread_id;
  await call(path,{project_id:project.id},{method:'PATCH'});
  await call(route,{instructions:'背景资料'},{method:'PATCH',user:1,status:404});
  await call(route,{instructions:'背景资料'},{method:'PATCH'});
  await call(library,null,{user:1,status:404});
  assert.equal((await call('library?thread='+req.thread_id,null,{user:1})).files.length,0);
  const page = await call(library);
  assert.equal(page.instructions,'背景资料');
  assert.deepEqual(page.files.map(f=>f.role),['assistant','user']);
  assert.doesNotMatch(JSON.stringify(page),/object_key|lease_hash/);
  await send(req.thread_id);
  const job = await claim();
  assert.equal(job.project_instructions,'背景资料');
  await finish(job);
  await call(path,{project_id:null},{method:'PATCH'});
  assert.equal((await call(library)).files.length,0);
  await send(req.thread_id);
  assert.equal((await claim()).project_instructions,undefined);
});

test('receipt order survives long activity, missing close, stopped turn, branch copy and deletion', async t => {
  const {db,call,send,claim,finish,remove} = await setup(t);
  const req = await send(), job = await claim(), ticket = {id:job.id,lease:job.lease};
  const q = ask(job), late = ask(job), unsent = ask(job);
  for (const row of [q,late,unsent]) {
    await call('worker/question',row);
    await call(answerPath(req), answer(row, [row===unsent?'UNSENT':'  原话\n保留', '答二']));
  }
  await call('worker/question',{...q,questions:[],sent_at:102});
  const ack=[];
  for(let n=0;n<13;n++) {
    const nonce=id();
    await call('signals/'+req.request_id,{nonce,kind:'steer',message:'追加'+n});
    ack.push({nonce,outcome:n===12?'missed':'accepted',sent_at:101+n*2});
  }
  const stop=id();
  await call('signals/'+req.request_id,{nonce:stop,kind:'stop'});
  ack.push({nonce:stop,outcome:'accepted'});
  const receipt = form({...ticket,status:'failed',content:'停止',ack:JSON.stringify(ack),
    answer_ack:JSON.stringify([{question_id:q.question_id,sent_at:102},{question_id:late.question_id,sent_at:108}]),
    usage:JSON.stringify({tokens:17,complete:true,images:0})});
  await call('worker/result',receipt);
  await call('worker/result',receipt);
  assert.deepEqual((await call('worker/native-check',{entries:[entry(job)],stopped:true})).keep,[job.id]);
  assert.equal(db.sql.prepare('SELECT count(*) AS n FROM workbench_questions').get().n,0);
  const second=await send(req.thread_id);
  const follow=await claim(), history=follow.messages[0].supplements;
  assert.deepEqual(history.map(e=>e.text),['追加0','  原话\n保留','答二','追加1','追加2','追加3','  原话\n保留','答二',
    '追加4','追加5','追加6','追加7','追加8','追加9','追加10','追加11']);
  assert.equal(history[1].question,'选择版式');
  await finish(follow);
  const copied=await call('branches/'+second.request_id,{request_id:id()},{status:202});
  const fork=await claim();
  assert.deepEqual(fork.messages[0].supplements,history);
  await finish(fork);
  for (const row of [req,copied]) await remove('threads/'+row.thread_id);
  assert.equal(db.sql.prepare('SELECT count(*) AS n FROM workbench_answer_receipts').get().n,0);
});

test('multi-part answers, scoped citations, single-file rejection and immutable branch history',async t=>{
  const {db,call,send,claim,remove,finish}=await setup(t);
  const req=await send('', 'source'), job=await claim();
  const file=job.messages[0].files[0];
  const path='in/000001.txt';
  const content='    '+'文'.repeat(59994)+'左🙂右'+'字'.repeat(246000)+'末尾\r\n:codex-file-citation{path="in/000001.txt" purpose="source"}\r\n  ';
  const data=form({id:job.id,lease:job.lease,status:'completed',content,partial:'1',
    sources:JSON.stringify({[path]:file.id,'in/000002.txt':id()}),
    usage:JSON.stringify({tokens:17,complete:true,images:0})},'output');
  data.append('files',new File(['bad'],'broken.mp4',{type:'video/mp4'}));
  for(let retry=0;retry<2;retry++) assert.equal((await call('worker/result',data)).delivered,1);
  const detail=async r=>(await call('threads/'+r.thread_id)).messages;
  const [input,output]=await detail(req);
  assert.ok(output.content===content);
  assert.deepEqual(output.sources,{[path]:input.files[0]});
  assert.equal(output.files.length,1);
  for(const term of ['左🙂右','末尾']) assert.equal((await call('threads?search='+encodeURIComponent(term))).threads.length,1);
  await call('threads/'+req.thread_id,null,{user:1,status:404});
  const second=await send(req.thread_id);
  const next=await claim();
  assert.ok(next.messages[1].content===content);
  await finish(next);
  const fork=await call('branches/'+second.request_id,{request_id:id()},{status:202});
  await finish(await claim());
  await remove('threads/'+req.thread_id);
  const [copy,reply]=await detail(fork);
  assert.ok(reply.content===content);
  assert.notEqual(copy.files[0].id,file.id);
  assert.equal(reply.sources[path].id,copy.files[0].id);
  await remove('files/'+copy.files[0].id);
  assert.equal((await detail(fork))[1].sources,undefined);
  await remove('threads/'+fork.thread_id);
  for (const table of ['workbench_reply_parts','workbench_sources']) {
    assert.equal(db.sql.prepare('SELECT count(*) AS n FROM '+table).get().n,0);
  }
});

test('a crash after sending another answer preserves both receipts without duplicates', async t => {
  const {db,call,send,claim,finish} = await setup(t);
  const req = await send(), job = await claim();
  const q = ask(job);
  await call('worker/question',q);
  await call(answerPath(req),answer(q,['甲','乙']));
  await call('worker/question',{...q,questions:[],sent_at:100});
  const signal = {kind:'steer',message:'追加',nonce:id()};
  await call('signals/'+req.request_id,signal);
  const ticket = {id:job.id,lease:job.lease};
  await call('worker/signals',{...ticket,ack:[{nonce:signal.nonce,outcome:'accepted',sent_at:101}]});
  const steps = [{agent:0,kind:'commentary',title:'文'.repeat(50000),state:'update'},
    ...['甲','乙','  甲\n'].map((title,i)=>({agent:0,kind:'answer',title,
      quote:q.questions[i%2].title,state:'completed',sentAt:i<2?100:102}))];
  await call('worker/live-progress',{...ticket,revision:1,text:'字'.repeat(60001),stage:'正在回答',
    activity:JSON.stringify({steps,plan:[],agents:[]})});
  db.sql.exec('UPDATE workbench_jobs SET lease_until=0');
  const last = (await call('threads/'+req.thread_id)).messages.at(-1);
  assert.equal(last.system_status,true);
  assert.deepEqual(last.activity.steps,steps);
  assert.equal(db.sql.prepare('SELECT count(*) n FROM workbench_event_parts WHERE part<0').get().n,0);
  await send(req.thread_id);
  const next = await claim();
  assert.deepEqual(next.messages[0].supplements.map(e=>e.text),['甲','乙','追加','  甲\n']);
  await finish(next);
});

test('large immutable events are reused only for the same lease and confirmed browser snapshot', async t => {
  const {call, db, send, claim, finish} = await setup(t);
  const req = await send(), job = await claim(), live = poll(req)+'&live=1';
  const ticket = {id:job.id,lease:job.lease,stage:'正在回答'};
  const view = {steps:[{agent:0,title:'命令',kind:'commandExecution',state:'completed',
    output:'多行输出\n'.repeat(28000)}],plan:[],agents:[]};
  const full = {...ticket, revision:1, text:'一', activity:JSON.stringify(view), frame:'QUJD'};
  const {snapshot} = await call('worker/live-progress',full);
  assert.ok(snapshot);
  const first = await call(live);
  assert.equal(first.snapshot,snapshot);
  assert.deepEqual(first.activity,view);
  const sql = [], prepare = db.prepare.bind(db);
  db.prepare = source => { sql.push(source); return prepare(source); };
  const compact = {...ticket,revision:2,text:'一二🙂',snapshot,usage:{tokens:17,complete:true,images:0}};
  assert.equal((await call('worker/live-progress',compact)).snapshot,snapshot);
  const known = live+'&after=1&snapshot='+snapshot;
  const delta = await call(known);
  assert.equal(delta.text,compact.text);
  assert.equal(delta.units,1700);
  assert.equal(delta.activity,undefined);
  assert.equal(delta.frame,undefined);
  assert.ok(!sql.some(s=>s.includes('workbench_event_parts') || s.includes('json_each')));
  const bytes = data => Buffer.byteLength(JSON.stringify(data));
  const legacy = await call(live+'&after=1');
  const { snapshot:ignored, ...fields } = compact;
  const expanded = {...fields, activity:full.activity, frame:full.frame};
  assert.deepEqual({...delta,activity:first.activity,frame:first.frame},legacy);
  assert.ok(bytes(legacy) > bytes(delta) * 100);
  t.diagnostic(`Same revision, JSON bytes: worker ${bytes(expanded)} -> ${bytes(compact)}, browser ${bytes(legacy)} -> ${bytes(delta)}`);
  for (const path of [live,live+'&snapshot='+snapshot,live+'&after=1&snapshot='+id()]) {
    const restored = await call(path);
    assert.deepEqual(restored.activity,view);
    assert.equal(restored.frame,full.frame);
  }
  await call(known,null,{user:1,status:404});
  await call('worker/live-progress',{...compact,lease:'B'.repeat(43),revision:3},{status:409});
  await call('worker/live-progress',{...compact,revision:3,frame:'QUJE'},{status:400});
  await call('worker/live-progress',{...compact,revision:3,activity:full.activity},{status:400});
  await call('worker/live-progress',{...compact,revision:3,text:'🙂'.repeat(30001)},{status:400});
  const replacement = await call('worker/live-progress',{...full,revision:3,frame:'QUJE'});
  assert.notEqual(replacement.snapshot,snapshot);
  assert.equal((await call('worker/live-progress',{...compact,revision:4})).resync,true);
  const next = await call(known);
  assert.equal(next.revision,3);
  assert.equal(next.frame,'QUJE');
  assert.deepEqual(next.activity,view);
  const long = '🙂'.repeat(30001);
  assert.equal((await call('worker/live-progress',{...full,revision:5,text:long})).snapshot,undefined);
  assert.equal((await call(known)).text,long);
  await finish(job);
  await call('worker/live-progress',{...compact,revision:6},{status:409});
  assert.equal((await call('status')).quota.used,17);
});

test('large event history, draft, receipt, signals and prior plans survive revisions and branches', async t => {
  const {call, db, send, claim, finish, remove} = await setup(t);
  const req = await send(), job = await claim();
  const path = 'threads/'+req.thread_id, live = poll(req)+'&live=1';
  const ticket = {id:job.id, lease:job.lease};
  const text = '    https://example.org/lesson\r\n'+'文'.repeat(60001)+'😀';
  const rows = Array.from({length:70}, (_,i) => ({agent:0,title:'核对 '+i+' Token',state:'completed'}));
  const view = {steps:[...rows, {agent:0,title:'命令',state:'completed',kind:'commandExecution',
    command:'python sample.py', output:'🎉'.repeat(310000)+'\nEND'},
    {agent:0,kind:'webSearch',title:'网络搜索',detail:'https://example.org/lesson',state:'completed'},
    {agent:0,kind:'planRevision',title:'',state:'update',rows}],
    plan:rows, agents:rows.map((r,i)=>({...r,agent:i+1}))};
  const signals = Array.from({length:21}, (_,i) => ({kind:'steer',message:'追加 '+i,nonce:id()}));
  for (const s of signals) await call('signals/'+req.request_id,s);
  const activity = JSON.stringify(view);
  const liveBody = {...ticket, revision:2, stage:'正在回答', text, activity};
  await call('worker/live-progress', liveBody);
  await call('worker/live-progress', {...liveBody,revision:1,text:'stale'});
  await call(live,null,{user:1,status:404});
  const update = await call(live);
  assert.equal(update.text,text);
  assert.deepEqual(update.activity,view);
  assert.deepEqual(update.signals.map(s=>s.message),signals.map(s=>s.message));
  const usage = JSON.stringify({tokens:100,complete:true,images:0});
  await call('worker/result',form({...ticket, status:'completed', content:text, activity, usage,
    ack:JSON.stringify(signals.map(({nonce},i)=>({nonce,outcome:i===4?'missed':'accepted',sent_at:100+i})))}));
  assert.equal(db.sql.prepare('SELECT COUNT(*) n FROM workbench_event_parts WHERE part<0').get().n,0);
  const result = (await call(path)).messages.at(-1);
  assert.deepEqual(result.activity,view);
  assert.equal(result.content,text);
  assert.equal(result.signals.length,21);
  const second = await send(req.thread_id);
  const next = await claim();
  assert.deepEqual(next.messages[0].supplements.map(v=>v.text), signals.filter((_,i)=>i!==4).map(s=>s.message));
  await finish(next);
  const fork = await call('branches/'+second.request_id,{request_id:id(),content:'编辑',model:'gpt-6.2-sol',effort:'medium'},{status:202});
  const forked = await claim();
  assert.deepEqual(forked.messages[0].supplements,next.messages[0].supplements);
  await finish(forked);
  await remove(path);
  const branch = (await call('threads/'+fork.thread_id)).messages[1];
  assert.deepEqual(branch.activity,view);
  assert.equal(branch.content,text);
  await remove('threads/'+fork.thread_id);
  assert.equal(db.sql.prepare('SELECT COUNT(*) n FROM workbench_event_parts').get().n,0);
});

test('file-only and structured question-only deliveries have no invented assistant prose', async t => {
  const {call, send, claim} = await setup(t);
  for (const onlyQuestion of [false,true]) {
    const req=await send(), job=await claim();
    const steps=onlyQuestion?[{kind:'question',state:'update',agent:0,title:'日期？',options:['周一','周二']}]:[];
    await call('worker/result', form({id:job.id,lease:job.lease,status:'completed',content:'',
      activity:JSON.stringify({steps,plan:[],agents:[]}),usage:JSON.stringify({tokens:10,complete:true,images:0})},
      onlyQuestion ? undefined : 'OK'));
    const last=(await call('threads/'+req.thread_id)).messages.at(-1);
    assert.equal(last.content,'');
    assert.deepEqual(last.activity.steps,steps);
    assert.equal(last.files.length,onlyQuestion?0:1);
  }
});
