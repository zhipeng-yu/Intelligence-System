import { json, withAdminUser } from '../../../_shared.js';
import { quota, setLimit, validLimit } from '../../workbench/_quota.js';

export const onRequestPatch = withAdminUser(async ({ request, env, params }) => {
  let body;
  try { body = await request.json(); } catch { return json({ error: '请求格式无效。' }, 400); }
  const hasNote = Object.hasOwn(body || {}, 'note');
  const hasEnabled = Object.hasOwn(body || {}, 'enabled');
  const hasLimit = Object.hasOwn(body || {}, 'weekly_tokens');
  if (hasLimit && (Object.keys(body).length !== 1 || !validLimit(body.weekly_tokens))) {
    return json({ error: '请单独设置每周额度，填写 0 至 10 亿之间的整数。' }, 400);
  }
  const note = typeof body?.note === 'string' ? body.note.trim() : '';
  if ((!hasNote && !hasEnabled && !hasLimit) || (hasNote && note.length > 100)
      || (hasEnabled && typeof body.enabled !== 'boolean')) {
    return json({ error: '用户更新内容无效。' }, 400);
  }
  const current = await env.DB.prepare(`
    SELECT id, phone_last4, note, enabled, created_at
    FROM users WHERE id = ?1
  `).bind(params.id).first();
  if (!current) return json({ error: '用户不存在。' }, 404);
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
  const updatedAt = new Date().toISOString();
  const statements = [env.DB.prepare(`
    UPDATE users SET note = ?1, enabled = ?2, updated_at = ?3 WHERE id = ?4
  `).bind(hasNote ? note : current.note, enabled, updatedAt, params.id)];
  if (!enabled) statements.push(env.DB.prepare('DELETE FROM sessions WHERE user_id = ?1').bind(params.id));
  await env.DB.batch(statements);
  return json({ user: {
    id: current.id,
    phone_last4: current.phone_last4,
    note: hasNote ? note : current.note,
    enabled,
    created_at: current.created_at,
    updated_at: updatedAt
  } });
});
