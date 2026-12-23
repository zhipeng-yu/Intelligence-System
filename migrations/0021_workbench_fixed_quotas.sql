-- Weekly allocations are independent of the per-request hold. Keep the
-- per_poster column for the existing admission trigger and rolling upgrades.
DROP VIEW workbench_token_plans;
DROP VIEW workbench_token_scale;
CREATE VIEW workbench_token_scale AS
  SELECT 36400 AS per_poster, 2000000 AS low_tokens, 7000000 AS medium_tokens, 20000000 AS high_tokens;
CREATE VIEW workbench_token_plans AS
  SELECT u.id AS user_id, COALESCE(l.weekly_tokens,s.low_tokens) AS weekly_tokens, s.*
  FROM users u CROSS JOIN workbench_token_scale s LEFT JOIN workbench_token_limits l ON l.user_id=u.id;

-- 0020 stored numbers only. Migrate exact preset matches once, leaving
-- custom limits, pauses, weekly totals and pending reservations intact.
UPDATE workbench_token_limits
SET weekly_tokens=CASE weekly_tokens
  WHEN 1820000 THEN low_tokens
  WHEN 7280000 THEN medium_tokens
  WHEN 18200000 THEN high_tokens
END
FROM workbench_token_scale
WHERE weekly_tokens IN (1820000,7280000,18200000);
