import { clearSessionCookie, getUserSession, json } from '../../_shared.js';
import { bad, missing, offline } from './_store.js';
import { teacher } from './_teacher.js';
import { worker } from './_worker.js';

export async function onRequest(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const prefix = '/api/workbench/';
  if (!url.pathname.startsWith(prefix)) return missing();
  const parts = url.pathname.slice(prefix.length).split('/');
  try {
    if (!env.DB || (env.WORKBENCH_DEMO === '1' && !['localhost','127.0.0.1','[::1]'].includes(url.hostname))) return offline();
    if (parts[0] === 'worker') return await worker(context, parts.slice(1));
    const user = await getUserSession(request, env);
    if (!user) return json({ error: '请先登录。' }, 401, { 'Set-Cookie': clearSessionCookie() });
    if (request.method !== 'GET' && request.headers.has('Origin') && request.headers.get('Origin') !== url.origin) {
      return bad('请从乐读网站操作。', 403);
    }
    return await teacher(context, user.id, parts);
  } catch (error) {
    if (error instanceof Response) return error;
    // Never include uploaded text, database bindings or credentials in logs.
    return bad('工作台暂时不可用，请稍后重试。', 503);
  }
}
