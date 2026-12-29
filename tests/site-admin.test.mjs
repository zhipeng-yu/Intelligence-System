import assert from 'node:assert/strict';
import test from 'node:test';
import { fixture, migrateWorkbench } from './network-fixture.mjs';
import { randomToken, sha256Hex } from '../functions/_shared.js';
import { onRequestGet as list, onRequestPost as add } from '../functions/api/admin/users/index.js';
import { onRequestPatch as edit } from '../functions/api/admin/users/[id].js';
import { onRequestPost as login } from '../functions/api/auth/login.js';
import { onRequestGet as me } from '../functions/api/auth/me.js';
import { onRequestGet as profile } from '../functions/api/profile/index.js';
import { onRequestGet as documents, onRequestPost as upload } from '../functions/api/documents/index.js';
import { onRequestDelete as remove } from '../functions/api/documents/[id].js';
import { onRequestGet as network } from '../functions/api/network/accounts/index.js';
import { onRequestGet as diagnoses } from '../functions/api/diagnoses/index.js';
import { onRequestGet as grading } from '../functions/api/grading.js';
import { onRequest as workbench } from '../functions/api/workbench/[[path]].js';

async function setup(t) {
  const { db: { sql }, env } = await fixture(t);
  migrateWorkbench(sql);
  Object.assign(env, {
    ADMIN_KEY: randomToken(), PHONE_PEPPER: randomToken(), TURNSTILE_SECRET: randomToken(),
    TURNSTILE_FETCH: async () => Response.json({ success: true }),
    BUCKET: { async put() {}, async delete() {} }
  });
  const original = { cookie: 'session-0', key: env.ADMIN_KEY };
  async function request(handler, actor, { body, id, path = '', status = 200 } = {}) {
    const headers = new Headers({ 'CF-Connecting-IP': '192.0.2.1' });
    if (actor?.cookie) headers.set('Cookie', 'ledu_session=' + actor.cookie);
    if (actor?.key) headers.set('Authorization', 'Bearer ' + actor.key);
    if (actor?.id) headers.set('X-Workbench-User', actor.id);
    const method = handler === edit ? 'PATCH' : handler === remove ? 'DELETE' : body ? 'POST' : 'GET';
    if (body && !(body instanceof FormData)) {
      headers.set('Content-Type', 'application/json');
      body = JSON.stringify(body);
    }
    const request = new Request('https://example.test/api/workbench/' + path, { method, headers, body });
    const response = await handler({ request, env, params: { id } });
    assert.ok([status].flat().includes(response.status), method + ' ' + (id || path || handler.name) + ' ' + response.status);
    assert.equal(response.headers.get('Cache-Control'), 'no-store');
    const data = await response.json();
    assert.doesNotMatch(JSON.stringify(data), /admin_hash|key_hash|phone_hmac/);
    if (handler === login) data.cookie = response.headers.get('Set-Cookie').match(/^ledu_session=([^;]+)/)[1];
    return data;
  }
  const change = (actor, id, action, status) => request(edit, actor, { id, body: { admin_action: action }, status });
  const grant = async (actor, n) => ({ id: 'u' + n, cookie: 'session-' + n,
    key: (await change(actor, 'u' + n, 'grant')).admin_key });
  return { sql, original, request, change, grant };
}

test('a newly opened account logs in, exercises all modules, manages teachers and appoints an equal peer', async t => {
  const { sql, original, request, change, grant } = await setup(t);
  const phone = '13900000001';
  const { user: { id } } = await request(add, original, { body: { phone, note: '合成甲' }, status: 201 });
  const key = (await change(original, id, 'grant')).admin_key;
  assert.equal(sql.prepare('SELECT key_hash FROM site_admins WHERE user_id=?').get(id).key_hash, await sha256Hex(key));
  const { user, cookie } = await request(login, { key }, { body: { phone, turnstile_token: 'valid' } });
  assert.equal(user.can_access_modules, true);
  const peer = { id, key, cookie };
  assert.deepEqual((await request(me, peer)).user, user);
  await request(list, { key }, { status: 401 });
  await request(list, { cookie }, { status: 401 });
  await request(list, { cookie, key: original.key }, { status: 401 });
  await request(list, { cookie: original.cookie, key }, { status: 401 });
  await request(list, { cookie: 'session-6', key }, { status: 403 });
  for (const route of [profile, documents]) assert.equal((await request(route, peer)).is_admin, true);
  for (const route of [network, diagnoses, grading]) await request(route, peer);
  const body = new FormData();
  body.set('file', new File(['%PDF-1.4\n'], '合成.pdf', { type: 'application/pdf' }));
  const uploaded = await request(upload, peer, { body, status: 201 });
  await request(remove, peer, { id: uploaded.document.id });
  const teacher = (await request(add, peer, { body: { phone: '13900000002', note: '合成乙' }, status: 201 })).user;
  const adjusted = await request(edit, peer, { id: teacher.id, body: { weekly_tokens: 200000000 } });
  assert.equal(adjusted.user.quota.limit, 200000000);
  await request(edit, peer, { id: teacher.id, body: { enabled: false } });
  await change(peer, teacher.id, 'grant', 409);
  const third = await grant(peer, 2);
  const { users } = await request(list, third);
  assert.equal(users.filter(row => row.is_admin).length, 3);
  assert.deepEqual(users.filter(row => row.is_self).map(row => row.id), ['u2']);
  assert.ok(!JSON.stringify(users).includes(key));
  assert.equal(users.find(row => row.id === teacher.id).enabled, 0);
  await change(third, id, 'revoke');
  assert.equal((await request(me, peer)).user.can_access_modules, false);
  await request(list, peer, { status: 403 });
  assert.equal((await request(workbench, peer, { path: 'status' })).user_id, id);
});

test('rotation, revocation and re-grant apply to existing sessions including the original account', async t => {
  const { original, request, change, grant } = await setup(t);
  const peer = await grant(original, 1);
  await change(original, 'u1', 'grant', 409);
  await change(peer, 'u1', 'revoke', 409);
  await change(peer, 'u1', 'reset', 409);
  await request(edit, peer, { id: 'u0', body: { enabled: false }, status: 409 });
  await request(edit, peer, { id: 'u2', body: { admin_action: 'grant', note: '混合' }, status: 400 });
  await request(edit, peer, { id: 'u2', body: { is_admin: true }, status: 400 });
  const next = { ...peer, key: (await change(original, 'u1', 'reset')).admin_key };
  assert.notEqual(next.key, peer.key);
  await request(list, peer, { status: 401 });
  await request(list, next);
  await change(next, 'u0', 'revoke');
  assert.equal((await request(me, original)).user.can_access_modules, false);
  await request(profile, original, { status: 403 });
  await change(original, 'u2', 'grant', 403);
  const restored = await grant(next, 0);
  await request(list, original, { status: 401 });
  await request(list, restored);
  await change(restored, 'u1', 'revoke');
  await request(documents, next, { status: 403 });
  await request(list, next, { status: 403 });
});

test('two simultaneous revocations cannot leave the site without an administrator', async t => {
  const { original, grant, request, change } = await setup(t);
  const peer = await grant(original, 1);
  const revoke = (actor, id) => change(actor, id, 'revoke', [200, 403, 409]);
  const results = await Promise.all([revoke(original, 'u1'), revoke(peer, 'u0')]);
  assert.equal(results.filter(result => result.is_admin === false).length, 1);
  const surviving = results[0].error ? peer : original;
  assert.equal((await request(list, surviving)).users.filter(row => row.is_admin).length, 1);
});

test('site administrators cannot read another account’s workbench conversation or file', async t => {
  const { sql, original, request, grant } = await setup(t);
  const peer = await grant(original, 1);
  const thread = crypto.randomUUID(), file = crypto.randomUUID();
  sql.exec(`INSERT INTO workbench_service(singleton,ready,demo,seen_ms) VALUES(1,1,0,unixepoch()*1000);
    INSERT INTO workbench_threads(id,user_id,title) VALUES('${thread}','u2','合成');
    INSERT INTO workbench_jobs(id,user_id,thread_id,request_id,content,reply,created_ms,updated_ms,status)
    VALUES('sample','u2','${thread}','msg','练习','合成回复',100,101,'completed');
    INSERT INTO workbench_cleanup(object_key,due_ms,staging) VALUES('sample',unixepoch()*1000+60000,1);
    INSERT INTO workbench_files(id,job_id,role,name,mime,size,object_key)
    VALUES('${file}','sample','assistant','答复.txt','text/plain',10,'sample');`);
  await request(workbench, peer, { path: 'threads/' + thread, status: 404 });
  await request(workbench, peer, { path: 'files/' + file, status: 404 });
});
