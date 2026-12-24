import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { fixture } from './network-fixture.mjs';
import { onRequest } from '../functions/api/workbench/[[path]].js';

const id = () => crypto.randomUUID();
const textFile = (text, name = '练习.txt') => new File([text], name, { type: 'text/plain' });

function form(fields, files = []) {
  const payload = new FormData();
  for (const [key, value] of Object.entries(fields)) payload.set(key, value);
  for (const file of files) payload.append('files', file);
  return payload;
}

async function setup(t, start = true) {
  const { env, db } = await fixture(t, false, false);
  db.sql.exec(readFileSync(new URL('../migrations/0011_workbench.sql', import.meta.url), 'utf8'));
  db.sql.exec(readFileSync(new URL('../migrations/0012_workbench_uploads.sql', import.meta.url), 'utf8'));
  db.sql.exec(readFileSync(new URL('../migrations/0013_workbench_organization.sql', import.meta.url), 'utf8'));
  db.sql.exec(readFileSync(new URL('../migrations/0014_workbench_models.sql', import.meta.url), 'utf8'));
  const objects = new Map();
  env.WORKBENCH_DEMO = '1';
  env.WORKBENCH_WORKER_KEY = id();
  env.BUCKET = {
    async put(key, stream) { objects.set(key, await new Response(stream).arrayBuffer()); },
    async get(key) { return objects.has(key) ? { body: objects.get(key) } : null; },
    async delete(keys) { for (const key of [keys].flat()) objects.delete(key); }
  };
  async function request(path, { user = 0, data, worker = false, headers = {}, method } = {}) {
    const h = new Headers(headers);
    if (worker) h.set('X-Workbench-Key', env.WORKBENCH_WORKER_KEY);
    else if (user !== null) {
      h.set('Cookie', 'ledu_session=session-' + user);
      if (!h.has('X-Workbench-User')) h.set('X-Workbench-User', 'u' + user);
    }
    if (data && !(data instanceof FormData)) {
      h.set('Content-Type', 'application/json');
      data = JSON.stringify(data);
    }
    const req = new Request('http://127.0.0.1/api/workbench/' + path,
      { method: method || (data ? 'POST' : 'GET'), headers: h, body: data });
    const response = await onRequest({ request: req, env });
    assert.match(response.headers.get('Cache-Control'), /no-store/);
    return response;
  }
  async function call(path, options, expected = 200) {
    const r = await request(path, options);
    const body = await r.json();
    assert.equal(r.status, expected, path + ' ' + (body.error || r.status));
    return body;
  }
  const heartbeat = ready => call('worker/heartbeat', { worker: true, data: { ready, demo: true } });
  const submit = ({ user, content = '生成练习', files, thread_id = '', request_id = id(), expect = 202 } = {}) =>
    call('messages', { user, data: form({ request_id, content, thread_id }, files) }, expect);
  const claim = async () => (await call('worker/claim', { worker: true, data: {} })).job;
  const reply = (job, files, expect = 200, status = 'completed') => call('worker/result', {worker: true,
    data: form({id:job.id,lease:job.lease,status,content:status === 'failed' ? '无法读取' : '请下载'}, files)}, expect);
  const read = (job, file) => request('worker/files/' + file.id, { worker: true,
    headers: { 'X-Job-Id':job.id, 'X-Job-Lease':job.lease } });
  const count = table => db.sql.prepare('SELECT COUNT(*) AS n FROM workbench_' + table).get().n;
  if (start) await heartbeat(true);
  return { env, db, objects, request, call, submit, heartbeat, claim, reply, read, count };
}

test('workbench defaults offline, never authenticates worker via teacher or unrelated key', async t => {
  const { env, call, submit, count, heartbeat } = await setup(t, false);
  assert.equal((await call('status')).online, false);
  await call('threads', { user:null }, 401);
  await submit({expect:503});
  await call('worker/heartbeat', {data:{ready:true,demo:true},headers:{'X-Network-Worker-Key':env.NETWORK_WORKER_KEY}}, 401);
  await call('worker/heartbeat', {worker:true,data:{ready:true,demo:false}}, 403);
  await call('threads', {worker:true}, 401);
  await heartbeat(true);
  const available = await call('status');
  assert.equal(available.user_id, 'u0');
  assert.equal(available.demo, true);
  assert.ok(available.online && available.extensions.includes('pdf'));
  await call('threads', {headers:{'X-Workbench-User':'u1'}}, 403);
  await call('messages', {data:form({}),headers:{Origin:'https://test.invalid'}}, 403);
  await heartbeat(false);
  await submit({expect:503});
  assert.equal(count('jobs'), 0);
  delete env.WORKBENCH_DEMO;
  await call('worker/claim', {worker:true,data:{}}, 503);
  env.WORKBENCH_ENABLED='1';
  await call('worker/heartbeat', {worker:true,data:{ready:true,demo:false}}, 403);
  assert.equal((await call('status')).online,false);
});

test('Office print cache follows file ownership, renews leases and is cleaned up on source deletion', async t => {
  const {env, db, call, request, submit, claim, reply, heartbeat, objects, count} = await setup(t);
  db.sql.exec(readFileSync(new URL('../migrations/0030_workbench_office.sql', import.meta.url), 'utf8'));
  await submit({files:[textFile('synthetic source')]});
  const task = await claim();
  await reply(task);
  const file = task.messages[0].files[0].id;
  db.sql.prepare("UPDATE workbench_files SET name='测试.docx' WHERE id=?").run(file);
  const preview = 'files/'+file+'/preview', data = {};
  await call(preview, {data,user:1},404);
  await call(preview, {data,user:null},401);
  await call(preview, {data,headers:{'X-Workbench-User':'u1'}},403);
  assert.equal(count('previews'),0);
  for (let i=0;i<2;i++) assert.deepEqual(await call(preview,{data}),{status:'queued',pages:0});
  const claimPrint = async () => (await call('worker/office/claim',{data,worker:true})).job;
  await call('worker/office/claim',{data},401);
  assert.equal((await call('worker/heartbeat',{worker:true,data:{ready:true,demo:true,office:true}})).preview,true);
  const first = await claimPrint();
  assert.equal(first.id,file);
  assert.equal(await claimPrint(),null);
  db.sql.exec('UPDATE workbench_previews SET lease_until=0');
  const second = await claimPrint();
  const headers = {'X-Job-Id':file,'X-Job-Lease':second.lease};
  const options = {worker:true,headers};
  await call('worker/office/renew',{worker:true,data,headers:{...headers,'X-Job-Lease':first.lease}},409);
  await call('worker/office/renew',{...options,data});
  assert.equal(await (await request('worker/office/source',options)).text(),'synthetic source');
  const png = Uint8Array.of(137,80,78,71,13,10,26,10);
  for(let i=0;i<2;i++) {
    const saved = await onRequest({env,request:new Request('http://localhost/api/workbench/worker/office/page/1',
      {method:'PUT',headers:{...headers,'X-Workbench-Key':env.WORKBENCH_WORKER_KEY},body:png})});
    assert.equal(saved.status,200);
  }
  await call(preview+'/1',{},404);
  await call('worker/office/finish',{...options,data:{pages:2}},409);
  await call('worker/office/finish',{...options,data:{pages:1}});
  await call('worker/office/renew',{...options,data},409);
  await heartbeat(false);
  assert.deepEqual(await call(preview,{data}),{status:'completed',pages:1});
  assert.deepEqual(new Uint8Array(await (await request(preview+'/1')).arrayBuffer()),png);
  await call(preview+'/1',{user:1},404);
  await call(preview+'/1',{user:null},401);
  assert.equal(count('jobs'),1);
  await call('files/'+file,{method:'DELETE'});
  await call(preview+'/1',{},404);
  await heartbeat(true);
  assert.equal(count('preview_pages'),0);
  assert.equal(count('previews'),0);
  assert.equal(objects.size,0);
});

test('two teachers submit same name, private file links, isolated results and reusable conversation', async t => {
  const { call, request, submit, claim, reply, read, objects } = await setup(t);
  const a = await submit({files:[textFile('甲')]});
  const b = await submit({user:1,content:'',files:[textFile('乙')]});
  const first = await claim();
  assert.equal(first.thread_id, a.thread_id);
  const input = first.messages[0].files[0];
  assert.equal(await (await read(first,input)).text(), '甲');
  assert.deepEqual(Object.keys(input).sort(), ['id','mime','name','size']);
  assert.equal((await request('files/'+input.id,{user:1})).status,404);
  await call('threads/'+a.thread_id,{user:1},404);
  await call('threads/'+a.thread_id,{method:'DELETE',user:1},404);
  await call('files/'+input.id,{method:'DELETE',user:1},404);
  await call('requests/'+a.request_id,{user:1},404);
  await submit({thread_id:a.thread_id,user:1,expect:404});
  await submit({thread_id:a.thread_id,expect:409});
  assert.equal(await claim(),null);
  await reply(first,[textFile('甲一')]);
  const second = await claim();
  assert.equal(second.thread_id,b.thread_id);
  assert.equal((await read(second,input)).status,409);
  assert.equal((await read(first,input)).status,409);
  assert.equal(await (await read(second,second.messages[0].files[0])).text(),'乙');
  await reply(second,[textFile('乙一')]);
  await submit({thread_id:a.thread_id,content:'请重新排版'});
  const third = await claim();
  assert.deepEqual(third.messages.map(m=>m.role), ['user','assistant','user']);
  await reply(third,[textFile('甲二')]);
  const {messages,thread} = await call('threads/'+a.thread_id);
  assert.equal(thread.status,'completed');
  assert.equal(messages.length,4);
  const file1 = 'files/'+messages[1].files[0].id;
  const file2 = 'files/'+messages[3].files[0].id;
  assert.equal(await (await request(file1)).text(),'甲一');
  assert.equal(await (await request(file2)).text(),'甲二');
  await call(file2,{method:'DELETE'});
  await call(file2,{},404);
  assert.equal(await (await request(file1)).text(),'甲一');
  await call('threads/'+a.thread_id,{method:'DELETE'});
  assert.equal(objects.size,2);
  await call(file1,{},404);
  await submit({request_id:a.request_id,expect:410});
  assert.deepEqual((await call('threads')).threads,[]);
  assert.equal((await call('threads',{user:1})).threads.length,1);
});

test('retry after a lost receipt, overlapping claims and concurrent results commit exactly once', async t => {
  const {submit,call,claim,reply,count,objects} = await setup(t);
  const request_id=id();
  const send=()=>submit({request_id,files:[textFile('附件')]});
  const a=await send();
  assert.equal((await submit({request_id,expect:200})).thread_id,a.thread_id);
  assert.equal((await call('requests/'+request_id)).status,'processing');
  const claims=(await Promise.all([claim(),claim()])).filter(Boolean);
  assert.equal(claims.length,1);
  const job=claims[0];
  await Promise.all([reply(job,[textFile('结果 A')]),reply(job,[textFile('结果 B')])]);
  await reply(job,[textFile('结果 C')]);
  assert.equal(count('threads'),1);
  assert.equal(count('jobs'),1);
  assert.equal(count('files'),2);
  assert.equal(objects.size,2);
  assert.equal(count('cleanup'),0);
  assert.equal((await call('requests/'+request_id)).status,'completed');
});

test('expiry while uploading rejects task atomically and removes all staged objects', async t => {
  const {db,env,submit,count,objects,heartbeat} = await setup(t);
  const put=env.BUCKET.put;
  env.BUCKET.put=async (...args)=>{
    await put(...args);
    db.sql.exec('UPDATE workbench_service SET seen_ms=0');
  };
  await submit({files:[textFile('1')],expect:503});
  assert.equal(count('jobs')+count('threads')+objects.size,0);
  await heartbeat(true);
  env.BUCKET.put=async (...args)=>{
    await put(...args);
    db.sql.exec('UPDATE workbench_cleanup SET due_ms=0');
    await heartbeat(true);
  };
  await submit({files:[textFile('过期')],expect:503});
  assert.equal(count('jobs')+count('threads')+count('files')+objects.size,0);
  env.BUCKET.put=async (...args)=>{await put(...args); throw new Error('write uncertain');};
  env.BUCKET.delete=async ()=>{ throw new Error('temporarily unavailable'); };
  await submit({files:[textFile('2')],expect:503});
  assert.equal(count('cleanup'),1);
  assert.equal(count('files'),0);
  env.BUCKET.delete=async keys=>keys.forEach(key=>objects.delete(key));
  db.sql.exec('UPDATE workbench_cleanup SET due_ms=0');
  await heartbeat(true);
  assert.equal(objects.size+count('cleanup'),0);
});

test('offline deletion removes long histories, retries storage failures while still offline', async t => {
  const {submit,claim,reply,call,heartbeat,db,objects,env,count}=await setup(t);
  const files=Array.from({length:5},(_,i)=>textFile('第'+i+'份'));
  const first=await submit({files});
  for (let n=0;n<3;n++) {
    if (n) await submit({thread_id:first.thread_id,files});
    await reply(await claim(),files);
  }
  const second=await submit({files});
  await heartbeat(false);
  await call('threads/'+first.thread_id,{method:'DELETE'});
  assert.equal(objects.size,5);
  const remove=env.BUCKET.delete;
  env.BUCKET.delete=async ()=>{throw new Error('offline');};
  await call('threads/'+second.thread_id,{method:'DELETE'});
  assert.equal(count('files'),0);
  assert.equal(count('cleanup'),5);
  assert.ok(db.sql.prepare('SELECT min(due_ms) AS due FROM workbench_cleanup').get().due > Date.now());
  env.BUCKET.delete=remove;
  db.sql.exec('UPDATE workbench_cleanup SET due_ms=0');
  assert.equal((await call('status')).online,false);
  assert.equal(objects.size+count('cleanup'),0);
});

test('late results cannot restore deleted threads or removed inputs, even mid-transfer', async t => {
  const {env,objects,submit,claim,reply,call,count}=await setup(t);
  const a=await submit({files:[textFile('1')]});
  const job=await claim();
  await call('files/'+job.messages[0].files[0].id,{method:'DELETE'});
  await reply(job,[],409);
  assert.equal((await call('threads/'+a.thread_id)).thread.status,'failed');
  await submit({thread_id:a.thread_id});
  const processing=await claim();
  const put=env.BUCKET.put;
  env.BUCKET.put=async (...args)=>{
    await put(...args);
    await call('threads/'+a.thread_id,{method:'DELETE'});
  };
  await reply(processing,[textFile('迟到')],409);
  assert.equal(objects.size+count('jobs')+count('threads'),0);
});

test('lease timeout and disabled user terminate processing without re-execution', async t => {
  const {submit,claim,reply,call,db}=await setup(t);
  const task=await submit();
  const job=await claim();
  const ticket={id:job.id,lease:job.lease};
  await call('worker/renew',{worker:true,data:ticket});
  db.sql.exec('UPDATE workbench_jobs SET lease_until=0');
  await call('worker/renew',{worker:true,data:ticket},409);
  await reply(job,[],409);
  assert.equal(await claim(),null);
  assert.equal((await call('threads/'+task.thread_id)).thread.status,'failed');
  await submit({thread_id:task.thread_id});
  const second=await claim();
  db.sql.exec("UPDATE users SET enabled=0 WHERE id='u0'");
  await reply(second,[],409);
  await call('threads',{},401);
  assert.equal(db.sql.prepare("SELECT count(*) AS n FROM workbench_jobs WHERE status='failed'").get().n,2);
});

test('empty messages, excessive input and HTML preview are guarded', async t => {
  const {submit,request,claim,reply,call}=await setup(t);
  await submit({content:'',expect:400});
  await submit({content:'a'.repeat(20001),expect:400});
  await submit({files:[textFile('fake','fake.pdf')],expect:400});
  await submit({files:Array(6).fill(textFile('abc')),expect:400});
  const a=await submit({files:[new File(['<h1>test</h1>'],'test.html',{type:'text/html'})]});
  const job=await claim();
  const response=await request('files/'+job.messages[0].files[0].id+'?preview=1');
  assert.match(response.headers.get('Content-Disposition'),/^attachment/);
  assert.match(response.headers.get('Content-Security-Policy'),/sandbox/);
  await reply(job,[],200,'failed');
  assert.equal((await call('threads/'+a.thread_id)).messages[1].content,'无法读取');
});

test('restoring a library version keeps original receipts, scope and bytes, then follows the next delivery', async t => {
  const { db, call, request, submit, claim, reply, count, objects } = await setup(t);
  db.sql.exec(readFileSync(new URL('../migrations/0032_workbench_file_heads.sql',import.meta.url),'utf8'));
  const {thread_id} = await submit();
  await reply(await claim(),[textFile('v1')]);
  await submit({thread_id});
  await reply(await claim(),[textFile('v2')]);
  const second = await submit();
  await reply(await claim(),[textFile('other chat')]);
  const path = 'library?thread='+thread_id;
  const current = async () => (await call(path+'&current=1')).files.map(f=>f.id);
  const original = await call('threads/'+thread_id);
  const {files:[latest,first]} = await call(path);
  assert.deepEqual(await current(),[latest.id]);
  const restore = 'versions/'+first.id;
  await call(restore,{user:null,data:{}},401);
  await call(restore,{user:1},404);
  await call(restore,{user:1,data:{}},404);
  await call(restore,{headers:{'X-Workbench-User':'u1'},data:{}},403);
  assert.deepEqual((await call(path+'&current=1',{user:1})).files,[]);
  assert.deepEqual(await current(),[latest.id]);
  for (let i=0;i<2;i++) assert.equal((await call(restore,{data:{}})).current_id,first.id);
  assert.equal((await call('versions/'+latest.id)).current_id,first.id);
  assert.deepEqual(await current(),[first.id]);
  assert.deepEqual(await call('threads/'+thread_id),original);
  assert.equal(count('jobs'),3);
  assert.equal(objects.size,3);
  assert.equal(await (await request('files/'+first.id)).text(),'v1');
  assert.equal(await (await request('files/'+latest.id)).text(),'v2');
  await submit({thread_id:second.thread_id});
  await reply(await claim(),[textFile('other new')]);
  assert.deepEqual(await current(),[first.id]);
  await submit({thread_id});
  await reply(await claim(),[textFile('v3')]);
  const third = (await call(path)).files[0];
  assert.deepEqual(await current(),[third.id]);
  await call(restore,{data:{}});
  await call('files/'+first.id,{method:'DELETE'});
  assert.deepEqual(await current(),[third.id]);
  await call(restore,{data:{}},404);
  await call('versions/'+latest.id,{data:{}});
  await call('threads/'+thread_id,{method:'DELETE'});
  assert.equal(count('file_heads'),0);
});

test('all history is paged, context is bounded and replies preserve prior versions', async t => {
  const {submit,claim,reply,call}=await setup(t);
  const first=await submit();
  for(let n=0;n<31;n++){
    if(n) await submit({thread_id:first.thread_id,content:'调整 '+n});
    const job=await claim();
    assert.equal(job.messages.length,Math.min(n,11)*2+1);
    await reply(job,[]);
  }
  const latest=await call('threads/'+first.thread_id);
  assert.equal(latest.messages.length,60);
  const earlier=await call('threads/'+first.thread_id+'?cursor='+latest.next_cursor);
  assert.equal(earlier.messages.length,2);
  assert.equal(earlier.messages[0].request_id,first.request_id);
  assert.equal(earlier.next_cursor,null);
  for(let n=0;n<30;n++) await submit({content:'对话 '+n});
  const page=await call('threads');
  assert.equal(page.threads.length,30);
  assert.equal((await call('threads?cursor='+page.next_cursor)).threads[0].id,first.thread_id);
});

test('only an active lease can recover earlier context and files from its own conversation', async t => {
  const { submit, claim, reply, call, read } = await setup(t);
  await submit({user:1,files:[textFile('other')]});
  const other=await claim(), foreign=other.messages[0].files[0];
  await reply(other,[]);
  const thread=await submit({content:'第一轮',files:[textFile('original')]});
  const first=await claim(), original=first.messages[0].files[0];
  await reply(first,[]);
  let job;
  for (let i=1;i<=13;i++) {
    await submit({thread_id:thread.thread_id,content:'调整 '+i});
    job=await claim();
    if (i<13) await reply(job,[]);
  }
  assert.equal(job.messages.length,23);
  const page=(lease=job.lease, expected=200)=>call('worker/history', {worker:true,
    data:{id:job.id,lease,cursor:job.next_cursor,thread_id:other.thread_id}}, expected);
  await page(first.lease,409);
  const past=await page();
  assert.equal(past.messages.length,4);
  assert.equal(past.messages[0].content,'第一轮');
  assert.equal(past.next_cursor,null);
  assert.equal((await read(job,foreign)).status,409);
  assert.equal(await (await read(job,original)).text(),'original');
  await reply(job,[]);
  await page(job.lease,409);
  assert.equal((await read(job,original)).status,409);
});

test('navigation upgrade keeps existing replies read and archives only the owner’s chats without altering projects, files or receipts', async t => {
  const { db, call, submit, claim, reply } = await setup(t);
  const old = await submit({content:'历史聊天',files:[textFile('原文','资料清单.txt')]});
  await reply(await claim(),[]);
  const path = 'threads/' + old.thread_id;
  const { project } = await call('projects',{data:{name:'第一组'}});
  await call(path,{method:'PATCH',data:{project_id:project.id,pinned:true}});
  const pending = await submit({content:'后台聊天'});
  const job = await claim();
  db.sql.exec(readFileSync(new URL('../migrations/0029_workbench_navigation.sql',import.meta.url),'utf8'));
  const version = async () => (await call('status')).navigation_version;
  const initial = await version();
  assert.deepEqual((await call('threads')).unread,[]);
  const archive = {method:'PATCH',data:{archived:true}};
  await call(path,{...archive,user:1},404);
  await call(path,{...archive,data:{archived:1}},400);
  await call(path,archive);
  await call('threads/'+pending.thread_id,archive);
  assert.notEqual(await version(),initial);
  const page = await call('threads');
  for (const section of ['threads','processing','grouped','pinned']) assert.deepEqual(page[section],[]);
  const query = 'threads?archived=1&search=' + encodeURIComponent('清单');
  assert.deepEqual((await call(query,{user:1})).threads,[]);
  assert.equal((await call(query)).threads[0].id,old.thread_id);
  assert.equal((await call('threads?search=' + encodeURIComponent('历史'))).threads[0].archived,true);
  const before = await version();
  await reply(job,[]);
  assert.notEqual(await version(),before);
  assert.equal((await call('navigation')).unread,1);
  assert.equal((await call('navigation',{user:1})).unread,0);
  assert.equal((await call('threads')).unread[0].request_id,pending.request_id);
  const read = {method:'PATCH',data:{read:pending.request_id}};
  await call('navigation/'+pending.thread_id,{...read,user:1},404);
  await call('navigation/'+pending.thread_id,read);
  assert.equal((await call('navigation')).unread,0);
  await submit({thread_id:pending.thread_id,content:'继续处理'});
  await reply(await claim(),[],200,'failed');
  await call('navigation/'+pending.thread_id,read);
  assert.equal((await call('threads')).unread[0].status,'failed');
  await call(path,{method:'PATCH',data:{archived:false}});
  const restored = await call('threads');
  assert.equal(restored.grouped[0].project_id,project.id);
  assert.equal(restored.pinned[0].id,old.thread_id);
  assert.equal((await call(path)).messages[0].files[0].name,'资料清单.txt');
  assert.equal((await call('requests/'+old.request_id)).status,'completed');
});

test('reading markers are owner scoped and stale saves cannot rewind a newer device', async t => {
  const { db, call, submit, claim, reply } = await setup(t);
  const a = await submit(), b = await submit();
  await reply(await claim(),[]);
  await reply(await claim(),[]);
  db.sql.exec(readFileSync(new URL('../migrations/0029_workbench_navigation.sql',import.meta.url),'utf8'));
  const detail = async () => call('threads/'+a.thread_id);
  const marker = {message:(await detail()).messages[1].id,offset:239,height:1595};
  const save = (chat,position,revision,user=0,status=200) =>
    call('navigation/'+chat.thread_id,{method:'PATCH',user,data:{position,revision}},status);
  const version = (await call('status')).navigation_version;
  await save(a,marker,0,1,404);
  await save(b,marker,0,0,404);
  await save(a,{...marker,height:0},0,0,400);
  assert.deepEqual((await detail()).reading,{revision:0,position:null});
  assert.equal((await save(a,marker,0)).revision,1);
  assert.deepEqual((await detail()).reading,{revision:1,position:marker});
  assert.deepEqual(await save(a,{bottom:true},0,0,409),{conflict:true,revision:1,position:marker});
  await save(a,{bottom:true},1);
  assert.deepEqual((await detail()).reading,{revision:2,position:{bottom:true}});
  assert.equal((await call('status')).navigation_version,version);
  await call('threads/'+a.thread_id,{method:'DELETE'});
  await save(a,marker,2,0,404);
});

test('archived pages use independent cursors and restoring an older entry preserves its original turn', async t => {
  const { db, call, submit } = await setup(t);
  db.sql.exec(readFileSync(new URL('../migrations/0029_workbench_navigation.sql',import.meta.url),'utf8'));
  const chats = [];
  for (let i=0;i<31;i++) {
    const chat = await submit({content:'归档分页 '+i});
    chats.push(chat.thread_id);
    await call('threads/'+chat.thread_id,{method:'PATCH',data:{archived:true}});
  }
  const first = await call('threads?archived=1');
  assert.equal(first.threads.length,30);
  const last = await call('threads?archived=1&cursor='+first.next_cursor);
  assert.deepEqual([...first.threads,...last.threads].map(t=>t.id),[...chats].reverse());
  assert.equal(last.next_cursor,null);
  assert.deepEqual((await call('threads')).threads,[]);
  await call('threads/'+chats[0],{method:'PATCH',data:{archived:false}});
  assert.equal((await call('threads')).threads[0].request_id,last.threads[0].request_id);
  assert.equal((await call('threads?archived=1')).next_cursor,null);
  await call('threads?archived=1',{user:null},401);
  db.sql.prepare("DELETE FROM users WHERE id='u0'").run();
  assert.equal(db.sql.prepare('SELECT COUNT(*) AS n FROM workbench_navigation').get().n,0);
});

test('private projects, pinned history, search, moving and removing a project keep the original version', async t => {
  const {call,claim,reply,request,db}=await setup(t);
  const mine=await call('projects',{data:{name:'语文备课'}});
  const foreign=await call('projects',{user:1,data:{name:'语文备课'}});
  const project_id=mine.project.id;
  await call('projects',{data:{name:'语文备课'}},409);
  await call('projects',{data:{name:'  '}},400);
  await call('projects/'+project_id,{user:1,method:'DELETE'},404);
  await call('projects/'+project_id,{user:1,method:'PATCH',data:{name:'修改'}},404);
  await call('projects/'+project_id,{method:'PATCH',data:{name:'课前准备'}});
  const create=(p,status)=>call('messages',{data:form({project_id:p,request_id:id(),content:'测试课题'},[textFile('练习','素材.txt')])},status);
  await create(foreign.project.id,404);
  const a=await create(project_id,202);
  const job=await claim();
  await reply(job,[textFile('我的练习')]);
  const path='threads/'+a.thread_id;
  const edit=(data,status=200,user=0)=>call(path,{method:'PATCH',data,user},status);
  await edit({pinned:true,title:'改名'},404,1);
  await edit({project_id:foreign.project.id},404);
  await edit({pinned:2},400);
  await edit({title:'上一课',pinned:true});
  const list=await call('threads');
  assert.deepEqual(list.projects,[{id:project_id,name:'课前准备',pinned:false}]);
  assert.equal(list.pinned[0].title,'上一课');
  assert.equal(list.grouped[0].project_id,project_id);
  assert.deepEqual((await call('threads',{user:1})).pinned,[]);
  for(const term of ['测试课题','请下载','上一课','素材.txt']) {
    const url='threads?search='+encodeURIComponent(term);
    assert.equal((await call(url)).threads[0].id,a.thread_id);
    assert.equal((await call(url,{user:1})).threads.length,0);
  }
  assert.equal((await call('threads?search=%25')).threads.length,0);
  assert.throws(()=>db.sql.prepare('UPDATE workbench_threads SET project_id=?').run(foreign.project.id));
  await edit({project_id:null,pinned:false});
  assert.deepEqual((await call('threads')).grouped,[]);
  await edit({project_id,pinned:true});
  const file=(await call(path)).messages[1].files[0];
  await call('projects/'+project_id,{method:'DELETE'});
  const after=(await call(path)).thread;
  assert.equal(after.project_id,null);
  assert.equal(after.pinned,true);
  assert.equal(await (await request('files/'+file.id)).text(),'我的练习');
});

test('pinning a private project preserves conversations and their separate pins, unpin restores order', async t => {
  const { call, claim, reply } = await setup(t);
  const create = async name => (await call('projects', { data: { name } })).project;
  const first = await create('语文');
  const second = await create('数学');
  const projectPath = 'projects/' + first.id;
  const list = async () => (await call('threads')).projects;
  const edit = (data, status = 200, user = 0) => call(projectPath, { method: 'PATCH', data, user }, status);
  const a = await call('messages', { data: form({ project_id: first.id, request_id: id(), content: '备课' }) }, 202);
  await reply(await claim(), []);
  const thread = 'threads/' + a.thread_id;
  await call(thread, { method: 'PATCH', data: { pinned: true } });
  await edit({ pinned: true }, 404, 1);
  await edit({ pinned: 'true' }, 400);
  await edit({ pinned: 0 }, 400);
  await edit({ pinned: true, user_id: 'u1' }, 400);
  assert.deepEqual(await list(), [second, first]);
  const pinned = { ...first, pinned: true };
  assert.deepEqual((await edit({ pinned: true })).project, pinned);
  assert.deepEqual(await list(), [pinned, second]);
  const renamed = (await edit({ name: '阅读' })).project;
  assert.deepEqual(renamed, { ...pinned, name: '阅读' });
  assert.deepEqual((await call('threads', { user: 1 })).projects, []);
  await edit({ pinned: false });
  assert.deepEqual(await list(), [second, { ...renamed, pinned: false }]);
  assert.equal((await call(thread)).thread.pinned, true);
  await edit({ pinned: true });
  await call(projectPath, { method: 'DELETE' });
  const saved = await call(thread);
  assert.equal(saved.thread.project_id, null);
  assert.equal(saved.thread.pinned, true);
  assert.equal(saved.messages[0].content, '备课');
});

test('model options come from worker heartbeat, feedback is private and stays out of the next job', async t => {
  const {call,claim,reply,submit}=await setup(t);
  const heartbeat=(models,status)=>call('worker/heartbeat',{worker:true,data:{demo:true,ready:true,models}},status);
  await heartbeat(['--flag'],400);
  await heartbeat(['test-model','test-model'],400);
  await heartbeat(['test-model'],200);
  const status=await call('status');
  assert.deepEqual(status.models,['test-model']);
  assert.equal(status.max_bytes,5000*1024*1024);
  assert.equal(status.max_files,500);
  assert.equal(status.phone_last4,'1234');
  const post=(model,effort,status)=>call('messages',{data:form({request_id:id(),content:'整理',model,effort})},status);
  await post('unavailable','high',400);
  await post('test-model','invalid',400);
  const a=await post('test-model','xhigh',202);
  const job=await claim();
  assert.equal(job.model,'test-model');
  assert.equal(job.effort,'xhigh');
  const vote=(feedback,status=200,user=0)=>call('feedback/'+a.request_id,{user,method:'PATCH',data:{feedback}},status);
  await vote(1,404);
  await reply(job,[]);
  await vote(-1,404,1);
  await vote(2,400);
  for(const f of [1,-1,0,1]) {
    await vote(f);
    const message=(await call('threads/'+a.thread_id)).messages[1];
    assert.equal(message.feedback,f);
    assert.equal(message.effort,'xhigh');
  }
  await submit({thread_id:a.thread_id});
  const next=await claim();
  assert.equal(next.model,'default');
  assert.equal(next.effort,'default');
  assert.ok(!('feedback' in next.messages[1]));
});

const modelA = { id: 'model-a', name: '测试 A', efforts: ['low', 'ultra'], default_effort: 'ultra', is_default: true };
const modelB = { id: 'model-b', name: '测试 B', efforts: ['high'], default_effort: 'high', is_default: false };
const modelC = { id: 'model-c', name: '测试 C', efforts: [], default_effort: 'default', is_default: false };
const sync = (call, catalog, status = 200) =>
  call('worker/heartbeat', { worker: true, data: { demo: true, ready: true, catalog } }, status);

test('a catalog binds defaults at enqueue and preserves the selected model and level through refresh, retries and history', async t => {
  const { call, claim, reply, submit, count } = await setup(t, false);
  await sync(call, [modelB, modelA, modelC]);
  const status = await call('status');
  assert.deepEqual(status.catalog, [modelB, modelA, modelC]);
  assert.deepEqual(status.models, ['model-b', 'model-a', 'model-c']);
  const send = (model, effort, status) => call('messages',
    { data: form({ request_id: id(), content: '整理', model, effort }) }, status);
  await send('default', 'high', 400);
  await send('model-b', 'ultra', 400);
  await send('model-c', 'low', 400);
  await send('model-d', 'default', 400);
  await send('model-a', '', 400);
  const defaults = await submit();
  await send('model-b', 'default', 202);
  await send('model-c', 'default', 202);
  await send('default', 'low', 202);
  await sync(call, [{ ...modelA, is_default: false, default_effort: 'low' }, { ...modelB, is_default: true }, modelC]);
  await submit({ request_id: defaults.request_id, expect: 200 });
  assert.equal(count('jobs'), 4);
  for (const [model, effort] of [['model-a','ultra'], ['model-b','high'], ['model-c','default'], ['model-a','low']]) {
    const job = await claim();
    assert.deepEqual([job.model, job.effort], [model, effort]);
    await reply(job, []);
    const { messages } = await call('threads/' + job.thread_id);
    assert.deepEqual(messages.map(m => [m.model, m.effort]), [[model, effort], [model, effort]]);
  }
  await sync(call, [{ ...modelB, is_default: true }]);
  await send('model-a', 'low', 400);
  await submit();
  assert.equal((await claim()).model, 'model-b');
  assert.equal((await call('threads/' + defaults.thread_id)).messages[0].effort, 'ultra');
});

test('offline retains the last model list, an authoritative empty list disables submissions, and a later sync recovers', async t => {
  const { call, heartbeat, submit, count } = await setup(t);
  await sync(call, [modelA]);
  await heartbeat(false);
  const offline = await call('status');
  assert.equal(offline.online, false);
  assert.deepEqual(offline.catalog, [modelA]);
  await submit({ expect: 503 });
  await sync(call, []);
  const empty = await call('status');
  assert.equal(empty.online, false);
  assert.deepEqual(empty.catalog, []);
  assert.deepEqual(empty.models, []);
  await submit({ expect: 503 });
  assert.equal(count('jobs'), 0);
  await sync(call, [modelA]);
  await submit();
});

test('catalog sync rejects malformed or excessive entries atomically, larger JSON is limited to the heartbeat', async t => {
  const { call } = await setup(t);
  const large = Array.from({ length: 128 }, (_, i) => ({
    ...modelA, id: 'model-' + i, name: '📖'.repeat(100), is_default: i === 1,
    efforts: Array.from({ length: 16 }, (_, n) => 'level-' + n), default_effort: 'level-1'
  }));
  await sync(call, large);
  await call('worker/claim', { worker: true, data: { catalog: large } }, 413);
  await call('worker/heartbeat', { worker: true, data: { ready: true, demo: true, padding: 'x'.repeat(321 * 1024) } }, 413);
  for (const invalid of [
    null, {}, [null], ['model-a'], [modelB], [modelA, modelA], [modelA, { ...modelB, is_default: true }],
    [modelA, ...large], [{ ...modelA, id: '--flag' }], [{ ...modelA, id: 'default' }],
    [{ ...modelA, is_default: 1 }], [{ ...modelA, extra: 'discard' }], [{ ...modelA, name: 'a\nb' }],
    [{ ...modelA, name: 'a\u200bb' }], [{ ...modelA, name: ' trailing ' }],
    [{ ...modelA, name: '📖'.repeat(101) }], [{ ...modelA, default_effort: 'high' }],
    [{ ...modelA, efforts: [] }], [{ ...modelA, efforts: ['low','ultra','ultra'] }],
    [{ ...modelA, efforts: ['ultra','default'] }], [{ ...modelA, efforts: ['ultra','bad"'] }],
    [{ ...modelA, efforts: ['ultra','x'.repeat(33)] }], [{ ...modelA, efforts: ['ultra', ...large[0].efforts] }]
  ]) await sync(call, invalid, 400);
  assert.deepEqual((await call('status')).catalog, large);
});

test('removing a selected effort during upload aborts the entire turn without silently switching defaults', async t => {
  const { call, env, submit, objects, count } = await setup(t);
  await sync(call, [modelA]);
  const put = env.BUCKET.put;
  env.BUCKET.put = async (...args) => {
    await put(...args);
    await sync(call, [{ ...modelA, efforts: ['low'], default_effort: 'low' }]);
  };
  const rejected = await submit({ files: [textFile('附件')], expect: 400 });
  assert.match(rejected.error, /推理强度/);
  assert.equal(count('jobs') + count('threads') + count('files') + objects.size, 0);
});

test('migration to per-model reasoning levels keeps existing jobs, references and cleanup hooks', async t => {
  const { db } = await fixture(t, false, false);
  const migrate = name => db.sql.exec(readFileSync(new URL('../migrations/' + name + '.sql', import.meta.url), 'utf8'));
  for (const name of ['0011_workbench', '0012_workbench_uploads', '0013_workbench_organization']) migrate(name);
  db.sql.exec(`
    INSERT INTO workbench_service VALUES(1,1,1,unixepoch()*1000,'["model-a"]');
    INSERT INTO workbench_projects(id,user_id,name) VALUES('p','u0','项目');
    INSERT INTO workbench_threads(id,user_id,title,project_id) VALUES('t','u0','测试','p');
    INSERT INTO workbench_jobs(seq,id,thread_id,user_id,request_id,content,created_ms,updated_ms,status,model,effort)
      VALUES(42,'j','t','u0','r','旧任务',unixepoch()*1000,unixepoch()*1000,'queued','model-a','xhigh');
    INSERT INTO workbench_cleanup VALUES('object',unixepoch()*1000+60000,1);
    INSERT INTO workbench_files(id,job_id,role,name,mime,size,object_key)
      VALUES('f','j','user','a.txt','text/plain',12,'object');
  `);
  const original = db.sql.prepare('SELECT * FROM workbench_jobs').get();
  migrate('0014_workbench_models');
  assert.deepEqual(db.sql.prepare('SELECT * FROM workbench_jobs').get(), original);
  assert.equal(db.sql.prepare('SELECT catalog FROM workbench_service').get().catalog, null);
  assert.equal(db.sql.prepare('SELECT pinned FROM workbench_projects').get().pinned, 0);
  assert.deepEqual(db.sql.prepare('PRAGMA foreign_key_check').all(), []);
  assert.throws(() => db.sql.exec("UPDATE workbench_jobs SET effort='bad flag'"));
  db.sql.exec("DELETE FROM workbench_threads WHERE id='t'");
  assert.equal(db.sql.prepare('SELECT object_key FROM workbench_cleanup').get().object_key, 'object');
  assert.equal(db.sql.prepare('SELECT request_id FROM workbench_deleted_requests').get().request_id, 'r');
});
