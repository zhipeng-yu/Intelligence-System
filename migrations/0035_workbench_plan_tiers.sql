-- Run as one batch. Abort if work arrived after the deployment check.
CREATE TABLE workbench_tiers_idle (busy INTEGER CHECK (busy = 0)) STRICT;
INSERT INTO workbench_tiers_idle SELECT
  EXISTS(SELECT 1 FROM workbench_jobs WHERE status IN ('queued','running'))
  OR EXISTS(SELECT 1 FROM workbench_token_holds);
DROP TABLE workbench_tiers_idle;

DROP VIEW workbench_token_plans;
DROP VIEW workbench_token_scale;
CREATE VIEW workbench_token_scale AS
  SELECT 40000000 AS plus_points, 200000000 AS pro_points, 800000000 AS ultra_points;
CREATE VIEW workbench_token_plans AS
  SELECT u.id AS user_id, COALESCE(l.weekly_tokens,s.plus_points) AS weekly_tokens, s.*
  FROM users u CROSS JOIN workbench_token_scale s LEFT JOIN workbench_token_limits l ON l.user_id=u.id;

-- Assignments store point amounts. Migrate exact legacy presets only.
UPDATE workbench_token_limits
SET weekly_tokens = CASE weekly_tokens
  WHEN 10000000 THEN plus_points
  WHEN 35000000 THEN plus_points
  WHEN 100000000 THEN pro_points
  WHEN 500000000 THEN ultra_points
END
FROM workbench_token_scale
WHERE weekly_tokens IN (10000000,35000000,100000000,500000000);
