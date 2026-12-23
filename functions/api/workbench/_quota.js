import { bad, one, statement } from './_store.js';

const MONDAY = 316800000; // 1970-01-05 00:00 Beijing
const WEEK = 604800000;
const weekAt = now => Math.floor((now - MONDAY) / WEEK);

export const validLimit = n => Number.isSafeInteger(n) && n >= 0 && n <= 1000000000;
export const setLimit = (db, id, limit) => statement(db, `INSERT INTO workbench_token_limits(user_id,weekly_tokens)
  VALUES(?1,?2) ON CONFLICT(user_id) DO UPDATE SET weekly_tokens=excluded.weekly_tokens`, id, limit);

// 0020 has only per_poster. Select the plan's available fields so the same
// code can serve requests on either side of the 0021 migration.
const totals = `SELECT p.*,COALESCE(w.used,0) AS used,COALESCE(w.incomplete,0) AS incomplete,
  COALESCE((SELECT sum(max(h.amount,h.tokens)) FROM workbench_token_holds h
    WHERE h.user_id=p.user_id AND h.week=?1),0) AS reserved`;
const plans = `FROM workbench_token_plans p LEFT JOIN workbench_token_weeks w
  ON w.user_id=p.user_id AND w.week=?1`;

function view(row, week) {
  const { weekly_tokens: limit, used, reserved, per_poster: unit } = row;
  const presets = row.low_tokens === undefined
    ? { low: unit * 50, medium: unit * 200, high: unit * 500 }
    : { low: row.low_tokens, medium: row.medium_tokens, high: row.high_tokens };
  return { limit, used, reserved, remaining: Math.max(0, limit - used - reserved),
    resets_at: new Date(MONDAY + (week + 1) * WEEK).toISOString(),
    incomplete: Boolean(row.incomplete), presets };
}

export async function quota(env, userId) {
  const week = weekAt(Date.now());
  try {
    return view(await one(env.DB, totals + ' ' + plans + ' WHERE p.user_id=?2', week, userId), week);
  } catch (error) {
    // Old loopback databases predate metering. Production callers fail closed.
    if (/no such table: (main\.)?workbench_token_plans\b/i.test(String(error))) return null;
    throw error;
  }
}

export async function adminQuotas(db) {
  const week = weekAt(Date.now());
  const { results } = await statement(db, totals + `,u.id,u.phone_last4,u.note,u.enabled,u.created_at,u.updated_at `
    + plans + ' JOIN users u ON u.id=p.user_id ORDER BY u.created_at,u.id', week).all();
  const users = results.map(row => {
    const { id, phone_last4, note, enabled, created_at, updated_at } = row;
    return { id, phone_last4, note, enabled, created_at, updated_at, quota: view(row, week) };
  });
  return { users, presets: users[0]?.quota.presets };
}

export const exhausted = q => bad(q.limit === 0 ? '工作台发送权限已暂停，请联系管理员调整额度。'
  : q.used >= q.limit ? '本周额度已用完，每周一北京时间 00:00 重置。'
  : '剩余额度已为当前任务预留，请等任务结束后再发送。', 429);

// A snapshot is cumulative. A delayed renewal must never lower the previous
// count or make a partial receipt look complete. The lease is checked in SQL.
export function recordUsage(db, id, hash, now, current, usage, final) {
  if (!usage || typeof usage !== 'object' || Object.keys(usage).length !== 3 ||
      !Number.isSafeInteger(usage.tokens) || usage.tokens < 0 || usage.tokens > 1000000000 ||
      !Number.isSafeInteger(usage.images) || usage.images < 0 || usage.images > 100000 ||
      typeof usage.complete !== 'boolean') throw bad('任务用量无效。');
  return statement(db, `UPDATE workbench_token_holds SET tokens=max(tokens,?4), images=max(images,?5),
    incomplete=CASE WHEN ?6 AND tokens<=?4 AND images<=?5 THEN 0 ELSE 1 END
    WHERE job_id=?1 AND EXISTS(SELECT 1 FROM workbench_jobs WHERE ${current})`,
    id, hash, now, usage.tokens, usage.images, Number(final && usage.complete));
}
