import { rates, SCALE } from './_pricing.js';
import { bad, one, statement } from './_store.js';
import { json } from '../../_shared.js';

const MONDAY = 316800000; // 1970-01-05 00:00 Beijing
const WEEK = 604800000;
const weekAt = now => Math.floor((now - MONDAY) / WEEK);

export const validLimit = n => Number.isSafeInteger(n) && n >= 0 && n <= 1000000000;
export const setLimit = (db, id, limit) => statement(db, `INSERT INTO workbench_token_limits(user_id,weekly_tokens)
  VALUES(?1,?2) ON CONFLICT(user_id) DO UPDATE SET weekly_tokens=excluded.weekly_tokens`, id, limit);

const spend = `COALESCE(w.point_units,0)+COALESCE((SELECT sum(h.point_units) FROM workbench_token_holds h
    WHERE h.user_id=p.user_id AND h.week=?1),0)`;
const totals = `SELECT p.*,w.*, ${spend} AS units`;
const plans = `FROM workbench_token_plans p LEFT JOIN workbench_token_weeks w
  ON w.user_id=p.user_id AND w.week=?1`;

function view(row, week) {
  const { weekly_tokens: base, units } = row;
  const temporary = Boolean(row.ultra && base === row.max_points);
  const limit = temporary ? row.ultra_points : base;
  const presets = { plus: row.plus_points, pro: row.pro_points, max: row.max_points ?? row.ultra_points };
  const next = temporary ? null : base === presets.plus ? 'Pro' : base === presets.pro ? 'Max'
    : base === presets.max ? 'Ultra' : null;
  const pending = row.due_ms != null;
  return { limit, used: units / SCALE, reserved: 0, remaining: Math.max(0, limit * SCALE - units) / SCALE,
    resets_at: new Date(MONDAY + (week + 1) * WEEK).toISOString(),
    incomplete: Boolean(row.incomplete), presets, temporary,
    upgrade: { next, pending, eligible: Boolean(next && !pending && units > limit * 80) } };
}

// Heartbeats normally process requests. A read can catch up during downtime.
async function applyDue(db, now) {
  await statement(db, 'UPDATE workbench_quota_requests SET processed_ms=?1 WHERE due_ms<=?1', now).run();
}

export async function requestUpgrade(env, userId, body) {
  if (Object.keys(body).length !== 1 || !validLimit(body.limit)) return bad('当前额度无效。');
  const now = Date.now();
  // The displayed limit fences stale clicks. Only current server receipts and
  // the signed-in account can qualify. Duplicate clicks keep the original due time.
  await statement(env.DB, `INSERT INTO workbench_quota_requests(user_id,from_points,due_ms)
    SELECT p.user_id,p.weekly_tokens,?4 ${plans}
    WHERE p.user_id=?2 AND p.weekly_tokens=?3 AND p.weekly_tokens IN (p.plus_points,p.pro_points,p.max_points)
      AND COALESCE(w.ultra,0)=0 AND ${spend} > p.weekly_tokens*80
    ON CONFLICT(user_id) DO NOTHING`, weekAt(now), userId, body.limit, now + 12 * 3600000).run();
  const current = await quota(env, userId);
  if (current.limit !== body.limit) return bad('额度已变更，请查看当前档位。', 409);
  if (!current.upgrade.pending) return bad(current.upgrade.next
    ? '本周已用额度超过 80% 后可申请升级。' : '当前档位暂不支持申请升级。', 409);
  return json({ quota: current });
}

export async function quota(env, userId) {
  const week = weekAt(Date.now());
  try {
    const read = () => one(env.DB, totals + ' ' + plans + ' WHERE p.user_id=?2', week, userId);
    let row = await read();
    if (row.due_ms != null && row.due_ms <= Date.now()) {
      await applyDue(env.DB, Date.now());
      row = await read();
    }
    return view(row, week);
  } catch (error) {
    // Old loopback databases predate metering. Production callers fail closed.
    if (/no such table: (main\.)?workbench_token_plans\b/i.test(String(error))) return null;
    throw error;
  }
}

export async function adminQuotas(db) {
  const week = weekAt(Date.now());
  const read = () => statement(db, totals + `,u.id,u.phone_last4,u.note,u.enabled,u.created_at,u.updated_at `
    + plans + ' JOIN users u ON u.id=p.user_id ORDER BY u.created_at,u.id', week).all();
  let { results } = await read();
  if (results.some(row => row.due_ms != null && row.due_ms <= Date.now())) {
    await applyDue(db, Date.now());
    ({ results } = await read());
  }
  const users = results.map(row => {
    const { id, phone_last4, note, enabled, created_at, updated_at } = row;
    return { id, phone_last4, note, enabled, created_at, updated_at, quota: view(row, week) };
  });
  return { users, presets: users[0]?.quota.presets };
}

export const exhausted = q => bad(q.limit === 0 ? '工作台发送权限已暂停，请联系管理员调整额度。'
  : '本周额度已用完，每周一北京时间 00:00 重置。', 429);

const maxTokens = Math.floor((Number.MAX_SAFE_INTEGER - 2e9 * SCALE) / 8 / Math.max(...Object.values(rates)));

// A snapshot is cumulative. A delayed renewal must never lower the previous
// count or make a partial receipt look complete. The lease is checked in SQL.
export function recordUsage(db, id, hash, now, current, usage, final) {
  const invalid = () => bad('任务用量无效。');
  // Bound even eight simultaneous receipts well below JS's exact integer limit.
  if (!usage || typeof usage !== 'object' || Object.keys(usage).length !== (usage.other_models === undefined ? 3 : 4) ||
      !Number.isSafeInteger(usage.tokens) || usage.tokens < 0 || usage.tokens > maxTokens ||
      !Number.isSafeInteger(usage.images) || usage.images < 0 || usage.images > 100000 ||
      typeof usage.complete !== 'boolean') throw invalid();
  let primary = usage.tokens, other = 0;
  if (usage.other_models !== undefined) {
    const counts = usage.other_models;
    if (!counts || typeof counts !== 'object' || Array.isArray(counts)) throw invalid();
    for (const [model, n] of Object.entries(counts)) {
      if (!Object.hasOwn(rates, model) || !Number.isSafeInteger(n) || n <= 0 || n > primary) throw invalid();
      primary -= n;
      other += n * rates[model];
    }
  }
  // Price the cumulative snapshot, never a rounded delta. The job owns its rate.
  return statement(db, `UPDATE workbench_token_holds SET tokens=max(tokens,?4), images=max(images,?5),
    point_units=max(point_units,?7*j.point_rate+?8),
    incomplete=CASE WHEN ?6 AND tokens<=?4 AND images<=?5 AND point_units<=?7*j.point_rate+?8 THEN 0 ELSE 1 END
    FROM (SELECT point_rate FROM workbench_jobs WHERE ${current}) j WHERE job_id=?1`,
    id, hash, now, usage.tokens, usage.images, Number(final && usage.complete), primary, other);
}

// Budget includes this job's already reported spend. The local meter compares it
// against the entire current turn, including any child threads.
export async function pointBudget(db, id, hash, current) {
  return one(db, `SELECT max(0,budget) AS point_budget FROM workbench_point_balances
    WHERE job_id=?1 AND EXISTS(SELECT 1 FROM workbench_jobs WHERE ${current})`, id, hash, Date.now());
}
