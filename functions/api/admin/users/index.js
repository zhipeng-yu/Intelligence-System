import { hasAdminRole, json, normalizePhone, phoneHmac, withAdminUser } from '../../../_shared.js';
import { adminQuotas, setLimit, validLimit } from '../../workbench/_quota.js';

function noteValue(value) {
  if (typeof value !== 'string') return null;
  const note = value.trim();
  return note.length <= 100 ? note : null;
}

export const onRequestGet = withAdminUser(async ({ env, user }) => {
  const [data, { results }] = await Promise.all([
    adminQuotas(env.DB),
    env.DB.prepare('SELECT user_id, length(key_hash) > 0 AS active FROM site_admins').all()
  ]);
  const roles = new Map(results.map(row => [row.user_id, row.active]));
  await Promise.all(data.users.map(async item => {
    item.is_admin = await hasAdminRole(item.id, roles.get(item.id), env);
    item.is_self = item.id === user.id;
  }));
  return json(data);
});

export const onRequestPost = withAdminUser(async ({ request, env }) => {
  let body;
  try { body = await request.json(); } catch { return json({ error: '请求格式无效。' }, 400); }
  const phone = normalizePhone(body?.phone);
  const note = noteValue(body?.note ?? '');
  const limit = body?.weekly_tokens;
  if (limit !== undefined && !validLimit(limit)) return json({ error: '每周额度须为 0 至 10 亿之间的整数。' }, 400);
  if (!phone || note === null) return json({ error: '手机号或备注格式无效。' }, 400);
  const digest = await phoneHmac(phone, env.PHONE_PEPPER);
  if (!digest) return json({ error: '登录服务尚未配置完成。' }, 503);
  const timestamp = new Date().toISOString();
  const id = crypto.randomUUID();
  try {
    const create = env.DB.prepare(`
      INSERT INTO users (id, phone_hmac, phone_last4, note, enabled, created_at, updated_at)
      VALUES (?1, ?2, ?3, ?4, 1, ?5, ?5)
    `).bind(id, digest, phone.slice(-4), note, timestamp);
    if (limit === undefined) await create.run();
    else await env.DB.batch([create, setLimit(env.DB, id, limit)]);
  } catch (error) {
    if (/UNIQUE|constraint/i.test(String(error))) return json({ error: '该手机号已在白名单中。' }, 409);
    throw error;
  }
  return json({ user: { id, phone_last4: phone.slice(-4), note, enabled: 1, created_at: timestamp, updated_at: timestamp } }, 201);
});
