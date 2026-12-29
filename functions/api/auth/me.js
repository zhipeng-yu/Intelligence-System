import { getUserSession, json, sessionUser, withDatabase } from '../../_shared.js';

export const onRequestGet = withDatabase(async ({ request, env }) => {
  const user = await getUserSession(request, env, { modules: true });
  return json({
    authenticated: Boolean(user),
    user: await sessionUser(user, env),
    turnstile_site_key: typeof env.TURNSTILE_SITE_KEY === 'string' ? env.TURNSTILE_SITE_KEY : ''
  });
});
