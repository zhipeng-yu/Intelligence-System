import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import test from 'node:test';
import { onRequest } from '../functions/api/workbench/[[path]].js';
import { attachments, statement, storeFiles } from '../functions/api/workbench/_store.js';
import { fixture } from './network-fixture.mjs';
import { previewBucket } from './workbench-preview-bucket.mjs';

const id = () => crypto.randomUUID();
const MiB = 1024 * 1024;
const migration = name => readFileSync(new URL('../migrations/' + name + '.sql', import.meta.url), 'utf8');
function form(fields) {
  const result = new FormData();
  for (const [key,value] of Object.entries(fields)) result.set(key, value);
  return result;
}

async function setup(t) {
  const { db, env } = await fixture(t, false, false);
  for (const name of ['0011_workbench', '0012_workbench_uploads', '0013_workbench_organization', '0014_workbench_models']) {
    db.sql.exec(migration(name));
  }
  env.WORKBENCH_DEMO = '1';
  env.WORKBENCH_WORKER_KEY = id();
  env.BUCKET = previewBucket({ async get() { return null; }, async delete() {} });
  async function request(path, data, user = 0, expected = 200, method = data === undefined ? 'GET' : 'POST') {
    const worker = typeof user === 'object';
    const headers = worker ? { 'X-Workbench-Key': env.WORKBENCH_WORKER_KEY,
      'X-Job-Id': user.id || '', 'X-Job-Lease': user.lease || '' }
      : { Cookie: 'ledu_session=session-' + user, 'X-Workbench-User': 'u' + user };
    if (method === 'PUT') headers['Content-Type'] = 'application/octet-stream';
    else if (data && !(data instanceof FormData)) {
      headers['Content-Type'] = 'application/json';
      data = JSON.stringify(data);
    }
    const req = new Request('http://127.0.0.1/api/workbench/' + (worker ? 'worker/' : '') + path,
      { method, body: data, headers });
    const response = await onRequest({ env, request: req });
    assert.equal(response.status, expected, method + ' ' + path + ' returned ' + response.status);
    return response.headers.get('Content-Type').startsWith('application/json') ? response.json() : response;
  }
  const beat = (ready = true) => request('heartbeat', { ready, demo: true }, {});
  const start = (size, name = '材料.txt', user = 0, expected) => request('uploads', { size, name }, user, expected);
  const send = (uid, index, data, user = 0, expected) =>
    request('uploads/' + uid + '?part=' + index, data, user, expected, 'PUT');
  const finish = (uid, user = 0, expected) => request('uploads/' + uid, {}, user, expected);
  const cancel = (uid, user = 0, expected) => request('uploads/' + uid, undefined, user, expected, 'DELETE');
  async function stage(data, user = 0, name = '材料.txt') {
    const bytes = Buffer.from(data);
    const { id } = await start(bytes.length, name, user);
    await send(id, 1, bytes, user);
    await finish(id, user);
    return id;
  }
  const submit = (ids, user = 0, expected = 202, request_id = id()) => request('messages',
    form({ upload_ids: JSON.stringify(ids), request_id }), user, expected);
  const count = table => db.sql.prepare('SELECT count(*) AS n FROM workbench_' + table).get().n;
  await beat();
  return { db, env, request, start, send, finish, cancel, stage, submit, beat, count };
}

test('resumption returns only confirmed part digests to the owner, never keys', async t => {
  const {start, send, request} = await setup(t);
  const {id} = await start(3);
  const body = Buffer.from('one');
  await send(id,1,body);
  await request('uploads/'+id,undefined,1,404);
  const result = await request('uploads/'+id);
  assert.deepEqual(result,{ok:true, ready:false, step:8*MiB, name:'材料.txt', size:3,
    parts:[{part:1,digest:createHash('sha256').update(body).digest('base64')}]});
});

test('upgrading a populated 0011 store preserves links, row order and deletion hooks', async t => {
  const { db } = await fixture(t, false, false);
  db.sql.exec(migration('0011_workbench'));
  db.sql.exec(`
    INSERT INTO workbench_service VALUES(1,1,1,unixepoch()*1000);
    INSERT INTO workbench_threads VALUES('t','u0','归档');
    INSERT INTO workbench_jobs(id,thread_id,user_id,request_id,content,created_ms,updated_ms,status)
      VALUES('j','t','u0','r','归档',unixepoch()*1000,unixepoch()*1000,'queued');
    INSERT INTO workbench_cleanup VALUES ('object1',unixepoch()*1000+60000,1),('object2',unixepoch()*1000+60000,1);
    INSERT INTO workbench_files(rowid,id,job_id,role,name,mime,size,object_key)
      VALUES (3,'f1','j','user','1.txt','text/plain',12,'object1'),(8,'f2','j','user','2.txt','text/plain',48,'object2');
  `);
  const old = db.sql.prepare('SELECT rowid,* FROM workbench_files ORDER BY rowid').all();
  db.sql.exec(migration('0012_workbench_uploads'));
  assert.deepEqual(db.sql.prepare('SELECT rowid,* FROM workbench_files ORDER BY rowid').all(), old);
  assert.equal(db.sql.prepare('SELECT count(*) AS n FROM workbench_cleanup').get().n, 0);
  db.sql.exec("DELETE FROM workbench_threads WHERE id='t'");
  assert.equal(db.sql.prepare('SELECT count(*) AS n FROM workbench_cleanup').get().n, 2);
  assert.deepEqual(db.sql.prepare('PRAGMA foreign_key_check').all(), []);
});

test('starting a teacher upload twice keeps one reservation, bound to its owner and metadata', async t => {
  const { request, count, send, finish, submit } = await setup(t);
  const input = { name: '讲义.txt', upload_id: id(), size: 2 };
  const start = () => request('uploads', input);
  const [first, second] = await Promise.all([start(), start()]);
  assert.equal(first.id, input.upload_id);
  assert.deepEqual(first, second);
  assert.deepEqual(await start(), first);
  await request('uploads', input, 1, 409);
  await request('uploads', { ...input, name: '另一份.txt' }, 0, 409);
  await request('uploads', { ...input, size: 3 }, 0, 409);
  await request('uploads', { ...input, upload_id: 'invalid' }, 0, 400);
  assert.equal(count('uploads'), 1);
  assert.equal(count('cleanup'), 1);
  await send(first.id, 1, Buffer.from('ok'));
  await finish(first.id);
  await submit([first.id]);
  await request('uploads', input, 0, 409);
  assert.equal(count('uploads'), 0);
});

test('workbench uploads are bound to one teacher or one active result, consumed once and deletable', async t => {
  const { request, submit, stage, send, finish, cancel, count } = await setup(t);
  const first = await stage('教师输入');
  const second = await stage('参考资料');
  await send(first, 1, Buffer.from('教师输入'), 1, 404);
  await finish(first, 1, 404);
  await cancel(first, 1, 404);
  await submit([first], 1, 410);
  await submit([first,first], 0, 400);
  await request('files/' + first, undefined, 0, 404);
  const message = await submit([second,first]);
  assert.equal(count('uploads') + count('upload_parts') + count('cleanup'), 0);
  await submit([first], 0, 410);
  await submit([second,first], 0, 200, message.request_id);
  await cancel(first, 0, 404);
  const { job } = await request('claim', {}, {});
  assert.deepEqual(job.messages[0].files.map(f => f.id), [second,first]);
  assert.equal(await (await request('files/' + first, undefined, job)).text(), '教师输入');
  const output = await stage('批注一', job);
  const other = await stage('批注二');
  await submit([output], 0, 410);
  await cancel(output, 0, 404);
  await finish(other, job, 404);
  await finish(output, { ...job, lease: '0'.repeat(43) }, 409);
  const answer = uid => form({ id: job.id, lease: job.lease, status: 'completed', content: '完成',
    upload_ids: JSON.stringify([uid]) });
  await request('result', answer(other), job, 410);
  await request('result', answer(output), job);
  await request('result', answer(output), job);
  await finish(output, job, 409);
  await request('files/' + output, undefined, 1, 404);
  assert.equal(await (await request('files/' + output)).text(), '批注一');
  await cancel(other);
  await request('threads/' + message.thread_id, undefined, 0, 200, 'DELETE');
  assert.equal(count('files') + count('uploads') + count('cleanup'), 0);
});

test('a lost combined PUT can be confirmed with identical bytes, bound to the original teacher or lease', async t => {
  const { request, start, submit, count } = await setup(t);
  const input = await start(3);
  assert.equal(input.inline_finish, true);
  const last = (file, data, owner, status) =>
    request('uploads/' + file.id + '?part=1&finish=1', data, owner, status, 'PUT');
  assert.equal((await last(input, 'abc', 0)).ready, true);
  await last(input, 'abc', 1, 404);
  await last(input, 'xyz', 0, 409);
  assert.equal((await last(input, 'abc', 0)).ready, true);
  await submit([input.id]);
  const { job } = await request('claim', {}, {});
  const output = await start(3, '返回.txt', job);
  assert.equal((await last(output, 'def', job)).ready, true);
  await last(output, 'def', { ...job, lease:'X'.repeat(43) }, 409);
  await last(output, 'def', 0, 404);
  assert.equal((await last(output, 'def', job)).ready, true);
  await request('result', form({ id:job.id, lease:job.lease, status:'completed', content:'完成',
    upload_ids:JSON.stringify([output.id]) }), {});
  assert.equal(count('files'), 2);
  assert.equal(count('uploads'), 0);
});

test('invalid bytes, offline admission, missing parts, out-of-order or mismatched retries and expiry', async t => {
  const { db, env, start, send, finish, beat, count, cancel, submit } = await setup(t);
  const { id, part_size } = await start(8 * MiB + 1);
  assert.equal(part_size, 8 * MiB);
  await start(5000 * MiB + 1, '太大.pdf', 0, 413);
  await start(1, '错误.exe', 0, 400);
  await submit([id], 0, 410);
  await send(id, 0, 'x', 0, 400);
  await send(id, 2, 'x', 0, 409);
  await send(id, 1, 'x', 0, 400);
  await finish(id, 0, 409);
  const data = Buffer.alloc(part_size, 32);
  data.set([0xe4,0xb8], data.length - 2);
  await send(id, 1, data);
  await send(id, 1, data);
  data[0] = 65;
  await send(id, 1, data, 0, 409);
  await send(id, 2, 'x', 0, 400);
  await send(id, 2, Uint8Array.of(0xad));
  const resume = env.BUCKET.resumeMultipartUpload;
  env.BUCKET.resumeMultipartUpload = (...args) => {
    const session = resume(...args);
    return { ...session, async complete(parts) { await session.complete(parts); throw new Error('lost response'); } };
  };
  await finish(id);
  await finish(id);
  env.BUCKET.resumeMultipartUpload = resume;
  for (const name of ['伪装.pdf', '伪装.png', '伪装.zip', '伪装.docx']) {
    const bad = await start(6, name);
    await send(bad.id, 1, 'unsafe');
    await finish(bad.id, 0, 400);
    await finish(bad.id, 0, 404);
  }
  const incomplete = await start(5000 * MiB, '整套.pdf');
  await beat(false);
  await start(2, '离线.txt', 0, 503);
  await cancel(id);
  assert.equal(count('uploads'), 1);
  db.sql.exec('UPDATE workbench_cleanup SET due_ms=0');
  await beat();
  await finish(incomplete.id, 0, 404);
  assert.equal(count('uploads') + count('upload_parts') + count('cleanup'), 0);
});

test('a late cancellation after metadata lookup rolls the entire turn back', async t => {
  const { db,env,stage,cancel,count } = await setup(t);
  const left = await stage('保留');
  const right = await stage('撤销');
  const files = await attachments(form({ upload_ids: JSON.stringify([left,right]) }), env, 'u0');
  await cancel(right);
  const thread = id(), job = id();
  await assert.rejects(storeFiles(env, files, job, 'user', () => [
    statement(db, "INSERT INTO workbench_threads(id,user_id,title) VALUES(?1,'u0','test')", thread),
    statement(db, `INSERT INTO workbench_jobs(id,thread_id,user_id,request_id,content,created_ms,updated_ms,status)
      VALUES(?1,?2,'u0',?3,'test',?4,?4,'queued')`, job, thread, id(), Date.now())
  ]));
  assert.equal(count('threads') + count('jobs') + count('files'), 0);
  assert.equal(count('uploads'), 1);
  await cancel(left);
});

test('500 distinct inputs preserve requested order in one transaction, 501 or 5000 MiB + 1 fail', async t => {
  const { db, request, stage, submit, count, beat } = await setup(t);
  const ids = [];
  for (let i = 0; i < 500; i++) {
    if (i % 100 === 99) await beat();
    ids.unshift(await stage('第' + i + '份'));
  }
  await submit([...ids,id()], 0, 400);
  db.sql.exec('UPDATE workbench_uploads SET size=10485760');
  db.sql.prepare('UPDATE workbench_uploads SET size=size+1 WHERE id=?').run(ids[0]);
  await submit(ids, 0, 413);
  assert.equal(count('files'), 0);
  db.sql.prepare('UPDATE workbench_uploads SET size=size-1 WHERE id=?').run(ids[0]);
  const { thread_id } = await submit(ids);
  const { messages } = await request('threads/' + thread_id);
  assert.deepEqual(messages[0].files.map(f => f.id), ids);
  assert.equal(count('uploads') + count('upload_parts') + count('cleanup'), 0);
  await request('threads/' + thread_id, undefined, 0, 200, 'DELETE');
  assert.equal(count('files') + count('cleanup'), 0);
});

test('real multi-part file above the legacy limit downloads by stream with identical bytes', async t => {
  const { request, start, send, finish, submit, beat } = await setup(t);
  const size = process.env.WORKBENCH_TEST_5000_MIB === '1' ? 5000 * MiB : 50 * MiB + 1;
  const { id, part_size } = await start(size, '大文件.pdf');
  const bytes = Buffer.alloc(part_size, 32);
  const source = createHash('sha256'), result = createHash('sha256');
  for (let i = 0; i < Math.ceil(size / part_size); i++) {
    const block = bytes.subarray(0, Math.min(part_size, size - i * part_size));
    if (i % 20 === 19) await beat();
    if (i === 0) block.write('%PDF-1.7\n');
    if (i === 1) block.fill(32);
    if (size - i * part_size <= part_size) block.write('%%EOF\n', block.length - 6);
    source.update(block);
    await send(id, i + 1, block);
  }
  await beat();
  await finish(id);
  const { thread_id } = await submit([id]);
  const response = await request('files/' + id);
  assert.equal(response.headers.get('content-length'), String(size));
  for await (const chunk of response.body) result.update(chunk);
  assert.equal(source.digest('hex'), result.digest('hex'));
  await request('threads/' + thread_id, undefined, 0, 200, 'DELETE');
});
