import assert from 'node:assert/strict';
import test from 'node:test';
import { fixture } from './network-fixture.mjs';

test('direct requests to restricted modules require the owner session even with a valid admin key', async t => {
  const { db, env } = await fixture(t);
  db.sql.exec("UPDATE users SET note='initial-admin' WHERE id='u1'");
  env.BUCKET = {};
  env.ADMIN_KEY = crypto.randomUUID();
  const routes = [
    'profile/index', 'profile/undo', 'documents/index', 'documents/[id]', 'documents/[id]/file',
    'documents/[id]/analyze', 'admin/users/index', 'admin/users/[id]', 'network/binding',
    'network/accounts/index', 'network/accounts/[id]', 'network/searches/index', 'network/searches/[id]',
    'diagnoses/index', 'diagnoses/[id]', 'diagnoses/[id]/images/[imageId]', 'grading'
  ];
  for (const route of routes) {
    const handlers = await import(`../functions/api/${route}.js`);
    const path = route.replace(/\/index$/, '').replace('[id]', 'example').replace('[imageId]', 'image');
    const endpoints = Object.entries(handlers).filter(([name]) => name.startsWith('onRequest'));
    assert.ok(endpoints.length, path);
    for (const [name, handler] of endpoints) {
      const method = name.slice('onRequest'.length).toUpperCase();
      for (const [status, withKey] of [[401, true], [403, false], [403, true]]) {
        const headers = withKey ? { Authorization: `Bearer ${env.ADMIN_KEY}` } : {};
        if (status === 403) headers.Cookie = 'ledu_session=session-1';
        const body = method === 'GET' ? undefined : JSON.stringify({ user_id: 'u0', can_access_modules: true });
        const request = new Request(`https://test.invalid/api/${path}`, { method, headers, body });
        const response = await handler({ env, request, params: { id: 'example', imageId: 'image' } });
        assert.equal(response.status, status, `${method} ${path}`);
        assert.equal(request.bodyUsed, false);
        if (status === 403) {
          assert.deepEqual(await response.json(), { error: '正在开发 敬请期待' });
          assert.equal(response.headers.has('Set-Cookie'), false);
        }
      }
    }
  }
});
