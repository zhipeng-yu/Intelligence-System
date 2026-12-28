-- Apply as one batch. Keep the numeric assignments and all receipts intact.
CREATE TABLE workbench_upgrade_idle (busy INTEGER CHECK (busy=0)) STRICT;
INSERT INTO workbench_upgrade_idle SELECT
  EXISTS(SELECT 1 FROM workbench_jobs WHERE status IN ('queued','running'))
  OR EXISTS(SELECT 1 FROM workbench_token_holds);
DROP TABLE workbench_upgrade_idle;

CREATE TABLE workbench_quota_requests (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  from_points INTEGER NOT NULL,
  due_ms INTEGER NOT NULL,
  processed_ms INTEGER CHECK(processed_ms>=due_ms)
) STRICT;
CREATE INDEX workbench_quota_due ON workbench_quota_requests(due_ms);
ALTER TABLE workbench_token_weeks ADD COLUMN ultra INTEGER NOT NULL DEFAULT 0 CHECK(ultra IN (0,1));

DROP VIEW workbench_point_balances;
DROP VIEW workbench_token_plans;
DROP VIEW workbench_token_scale;
CREATE VIEW workbench_token_scale AS
  SELECT 40000000 AS plus_points, 200000000 AS pro_points, 800000000 AS max_points, 2000000000 AS ultra_points;
CREATE VIEW workbench_token_plans AS
  SELECT u.id AS user_id, COALESCE(l.weekly_tokens,s.plus_points) AS weekly_tokens, s.*, r.due_ms
  FROM users u CROSS JOIN workbench_token_scale s LEFT JOIN workbench_token_limits l ON l.user_id=u.id
  LEFT JOIN workbench_quota_requests r ON r.user_id=u.id;

-- Even after Monday, an in-flight job uses the allowance of its submission week.
CREATE VIEW workbench_point_balances AS
  SELECT h.job_id, (CASE WHEN w.ultra=1 AND p.weekly_tokens=p.max_points THEN p.ultra_points
    ELSE p.weekly_tokens END)*100 - COALESCE(w.point_units,0) - COALESCE((
    SELECT sum(r.point_units) FROM workbench_token_holds r
    WHERE r.user_id=h.user_id AND r.week=h.week AND r.job_id<>h.job_id
  ),0) AS budget
  FROM workbench_token_holds h JOIN workbench_token_plans p ON p.user_id=h.user_id
  LEFT JOIN workbench_token_weeks w ON w.user_id=h.user_id AND w.week=h.week;

-- An implicit Plus may have no limit row. Cover first assignment and changes,
-- including an administrator changing a tier and then changing it back.
CREATE TRIGGER workbench_quota_first_limit AFTER INSERT ON workbench_token_limits BEGIN
  DELETE FROM workbench_quota_requests WHERE user_id=NEW.user_id AND from_points<>NEW.weekly_tokens;
END;
CREATE TRIGGER workbench_quota_change AFTER UPDATE OF weekly_tokens ON workbench_token_limits
WHEN OLD.weekly_tokens<>NEW.weekly_tokens BEGIN
  DELETE FROM workbench_quota_requests WHERE user_id=NEW.user_id;
  UPDATE workbench_token_weeks SET ultra=0 WHERE user_id=NEW.user_id AND ultra=1;
END;

-- One atomic transition per request. Ultra belongs only to the week containing
-- the effective instant, even when the service was offline across a reset.
CREATE TRIGGER workbench_quota_apply AFTER UPDATE OF processed_ms ON workbench_quota_requests
WHEN NEW.processed_ms>=NEW.due_ms BEGIN
  INSERT INTO workbench_token_weeks(user_id,week,ultra)
    SELECT user_id,(NEW.due_ms-316800000)/604800000,1 FROM workbench_token_plans
    WHERE user_id=NEW.user_id AND weekly_tokens=NEW.from_points AND weekly_tokens=max_points
    ON CONFLICT(user_id,week) DO UPDATE SET ultra=1;
  INSERT INTO workbench_token_limits(user_id,weekly_tokens)
    SELECT user_id,CASE WHEN weekly_tokens=plus_points THEN pro_points ELSE max_points END
    FROM workbench_token_plans WHERE user_id=NEW.user_id AND weekly_tokens=NEW.from_points
      AND weekly_tokens IN (plus_points,pro_points)
    ON CONFLICT(user_id) DO UPDATE SET weekly_tokens=excluded.weekly_tokens;
  DELETE FROM workbench_quota_requests WHERE user_id=NEW.user_id;
END;
CREATE TRIGGER workbench_quota_heartbeat AFTER UPDATE OF seen_ms ON workbench_service BEGIN
  UPDATE workbench_quota_requests SET processed_ms=NEW.seen_ms WHERE due_ms<=NEW.seen_ms;
END;
