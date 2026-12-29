import { hasAdminRole, json, randomToken, sha256Hex, withAdminUser } from '../../../_shared.js';
import { quota, setLimit, validLimit } from '../../workbench/_quota.js';

async function changeAdmin(env, actor, target, action) {
  if (actor.id === target.id) return json({ error: '请由另一位管理员更改你的管理权限。' }, 409);
  const active = await hasAdminRole(target.id, target.admin_hash, env);
  if ((action === 'grant') === active) return json({ error: '管理权限已变更，请刷新名单。' }, 409);
  if (!target.enabled && action !== 'revoke') return json({ error: '请先启用该账号。' }, 409);

  const key = action === 'revoke' ? '' : randomToken();
  // Compare both credentials in the write. In a simultaneous mutual revocation
  // the second actor no longer matches, leaving the first administrator active.
  const result = await env.DB.prepare(`
    INSERT INTO site_admins (user_id, key_hash, updated_by, updated_at)
    SELECT id, ?2, ?3, ?4 FROM users
    WHERE id = ?1 AND (enabled = 1 OR ?2 = '')
      AND (SELECT key_hash FROM site_admins WHERE user_id = ?1) IS ?5
      AND (SELECT key_hash FROM site_admins WHERE user_id = ?3) IS ?6
      AND EXISTS (SELECT 1 FROM users WHERE id = ?3 AND enabled = 1)
    ON CONFLICT(user_id) DO UPDATE SET key_hash = excluded.key_hash,
      updated_by = excluded.updated_by, updated_at = excluded.updated_at
  `).bind(target.id, key ? await sha256Hex(key) : '', actor.id, new Date().toISOString(),
    target.admin_hash ?? null, actor.admin_hash ?? null).run();
  if (!result.meta.changes) return json({ error: '账号或管理权限已变更，请刷新名单。' }, 409);
  return json({ is_admin: Boolean(key), ...(key && { admin_key: key }) });
}

export const onRequestPatch = withAdminUser(async ({ request, env, params, user }) => {
  let body;
  try { body = await request.json(); } catch { return json({ error: '请求格式无效。' }, 400); }
  const hasNote = Object.hasOwn(body || {}, 'note');
  const hasEnabled = Object.hasOwn(body || {}, 'enabled');
  const hasLimit = Object.hasOwn(body || {}, 'weekly_tokens');
  const hasAction = Object.hasOwn(body || {}, 'admin_action');
  if (hasAction && (Object.keys(body).length !== 1 || !['grant', 'reset', 'revoke'].includes(body.admin_action))) {
    return json({ error: '请单独操作管理员权限。' }, 400);
  }
  if (hasLimit && (Object.keys(body).length !== 1 || !validLimit(body.weekly_tokens))) {
    return json({ error: '请单独设置每周额度，填写 0 至 10 亿之间的整数。' }, 400);
  }
  const note = typeof body?.note === 'string' ? body.note.trim() : '';
  if ((!hasNote && !hasEnabled && !hasLimit && !hasAction) || (hasNote && note.length > 100)
      || (hasEnabled && typeof body.enabled !== 'boolean')) {
    return json({ error: '用户更新内容无效。' }, 400);
  }
  const target = await env.DB.prepare(`
    SELECT id, phone_last4, note, enabled, created_at,
      (SELECT key_hash FROM site_admins WHERE user_id = users.id) AS admin_hash
    FROM users WHERE id = ?1
  `).bind(params.id).first();
  if (!target) return json({ error: '用户不存在。' }, 404);
  if (hasAction) return changeAdmin(env, user, target, body.admin_action);
  const { admin_hash, ...current } = target;
  if (hasLimit) {
    const write = setLimit(env.DB, current.id, body.weekly_tokens);
    if (body.weekly_tokens === 0) {
      await env.DB.batch([write, env.DB.prepare(`UPDATE workbench_jobs SET status='failed',
        reply='管理员已暂停发送，本次任务未开始。',updated_ms=?2
        WHERE user_id=?1 AND status='queued'`).bind(current.id, Date.now())]);
    } else await write.run();
    return json({ user: { ...current, quota: await quota(env, current.id) } });
  }
  const enabled = hasEnabled ? Number(body.enabled) : current.enabled;
  if (!enabled && await hasAdminRole(current.id, admin_hash, env)) {
    return json({ error: '请先撤销管理员权限，再禁用账号。' }, 409);
  }
  const updatedAt = new Date().toISOString();
  const statements = [env.DB.prepare(`
    UPDATE users SET note = ?1, enabled = ?2, updated_at = ?3 WHERE id = ?4
      AND enabled = ?5 AND (SELECT key_hash FROM site_admins WHERE user_id = ?4) IS ?6
  `).bind(hasNote ? note : current.note, enabled, updatedAt, params.id, current.enabled, admin_hash ?? null)];
  if (!enabled) statements.push(env.DB.prepare(`DELETE FROM sessions WHERE user_id = ?1
    AND EXISTS (SELECT 1 FROM users WHERE id = ?1 AND enabled = 0)`).bind(params.id));
  const [write] = await env.DB.batch(statements);
  if (!write.meta.changes) return json({ error: '账号已变更，请刷新名单。' }, 409);
  return json({ user: {
    id: current.id,
    phone_last4: current.phone_last4,
    note: hasNote ? note : current.note,
    enabled,
    created_at: current.created_at,
    updated_at: updatedAt
  } });
});
