-- Older assignments store a number, so match only the three previous tiers.
UPDATE workbench_token_limits SET weekly_tokens = weekly_tokens * 5
WHERE weekly_tokens IN (2000000, 7000000, 20000000);

-- Retain the submission week and cumulative usage of every active job.
-- No estimate is deducted when a teacher submits a request.
DROP TRIGGER workbench_token_reserve;
DROP TRIGGER workbench_token_claim;
ALTER TABLE workbench_token_holds DROP COLUMN amount;
-- Older Pages instances read max(amount,tokens) during rollout.
ALTER TABLE workbench_token_holds ADD COLUMN amount INTEGER NOT NULL DEFAULT 0 CHECK(amount=0);
DROP VIEW workbench_token_scale;
CREATE VIEW workbench_token_scale AS
  SELECT 10000000 AS low_tokens, 35000000 AS medium_tokens, 100000000 AS high_tokens;

CREATE TRIGGER workbench_token_track AFTER INSERT ON workbench_jobs
WHEN NEW.status='queued' BEGIN
  INSERT INTO workbench_token_holds(job_id,user_id,week)
    VALUES(NEW.id,NEW.user_id,(NEW.created_ms-316800000)/604800000);
  SELECT RAISE(ABORT,'weekly quota exhausted') WHERE NOT EXISTS (
    SELECT 1 FROM workbench_token_plans p
    LEFT JOIN workbench_token_weeks w ON w.user_id=p.user_id AND w.week=(NEW.created_ms-316800000)/604800000
    WHERE p.user_id=NEW.user_id AND p.weekly_tokens>COALESCE(w.used,0)+COALESCE((
      SELECT sum(tokens) FROM workbench_token_holds
      WHERE user_id=p.user_id AND week=(NEW.created_ms-316800000)/604800000
    ),0)
  );
END;

-- Recheck the same weekly balance before starting a queued job. Other chats
-- may have consumed the remaining tokens or the administrator may have paused it.
CREATE TRIGGER workbench_token_claim BEFORE UPDATE OF status ON workbench_jobs
WHEN OLD.status='queued' AND NEW.status='running' BEGIN
  UPDATE workbench_jobs SET status='failed',reply='本周额度不足，本次任务未开始。',updated_ms=NEW.started_ms
    WHERE id=OLD.id AND NOT EXISTS(
      SELECT 1 FROM workbench_token_holds h JOIN workbench_token_plans p ON p.user_id=h.user_id
      LEFT JOIN workbench_token_weeks w ON w.user_id=h.user_id AND w.week=h.week
      WHERE h.job_id=OLD.id AND p.weekly_tokens>COALESCE(w.used,0)+COALESCE((
        SELECT sum(r.tokens) FROM workbench_token_holds r
        WHERE r.user_id=h.user_id AND r.week=h.week
      ),0)
    );
  SELECT RAISE(IGNORE) WHERE NOT EXISTS(SELECT 1 FROM workbench_token_holds WHERE job_id=OLD.id);
  UPDATE workbench_token_holds SET incomplete=1 WHERE job_id=OLD.id;
END;
