-- Cut over only while idle. A concurrent admission must abort this migration.
CREATE TABLE workbench_points_idle (busy INTEGER CHECK(busy=0)) STRICT;
INSERT INTO workbench_points_idle SELECT count(*) FROM workbench_jobs WHERE status IN ('queued','running');
DROP TABLE workbench_points_idle;
UPDATE workbench_service SET ready=0;

-- Keep the original token counts. All old receipts were billed at 1X.
-- weekly_tokens is the existing integer allowance, now denominated in points.
ALTER TABLE workbench_jobs ADD COLUMN point_rate INTEGER CHECK(point_rate>0);
UPDATE workbench_jobs SET point_rate=100;
ALTER TABLE workbench_token_holds ADD COLUMN point_units INTEGER NOT NULL DEFAULT 0 CHECK(point_units>=0);
ALTER TABLE workbench_token_weeks ADD COLUMN point_units INTEGER NOT NULL DEFAULT 0 CHECK(point_units>=0);
UPDATE workbench_token_weeks SET point_units=used*100;

DROP TRIGGER workbench_token_track;
DROP TRIGGER workbench_token_claim;
DROP TRIGGER workbench_token_settle;

-- Integer hundredths throughout, including pending receipts from other leases.
CREATE VIEW workbench_point_balances AS
  SELECT h.job_id, p.weekly_tokens*100 - COALESCE(w.point_units,0) - COALESCE((
    SELECT sum(r.point_units) FROM workbench_token_holds r
    WHERE r.user_id=h.user_id AND r.week=h.week AND r.job_id<>h.job_id
  ),0) AS budget
  FROM workbench_token_holds h JOIN workbench_token_plans p ON p.user_id=h.user_id
  LEFT JOIN workbench_token_weeks w ON w.user_id=h.user_id AND w.week=h.week;

CREATE TRIGGER workbench_token_track AFTER INSERT ON workbench_jobs
WHEN NEW.status='queued' BEGIN
  INSERT INTO workbench_token_holds(job_id,user_id,week)
    VALUES(NEW.id,NEW.user_id,(NEW.created_ms-316800000)/604800000);
  SELECT RAISE(ABORT,'weekly quota exhausted') WHERE NOT EXISTS (
    SELECT 1 FROM workbench_point_balances WHERE job_id=NEW.id AND budget>0
  );
  SELECT RAISE(ABORT,'missing model rate') WHERE NEW.point_rate IS NULL;
END;

CREATE TRIGGER workbench_token_claim BEFORE UPDATE OF status ON workbench_jobs
WHEN OLD.status='queued' AND NEW.status='running' BEGIN
  UPDATE workbench_jobs SET status='failed',reply='本周额度不足，本次任务未开始。',updated_ms=NEW.started_ms
    WHERE id=OLD.id AND NOT EXISTS (
      SELECT 1 FROM workbench_point_balances WHERE job_id=OLD.id AND budget>0
    );
  SELECT RAISE(IGNORE) WHERE NOT EXISTS(SELECT 1 FROM workbench_token_holds WHERE job_id=OLD.id);
  UPDATE workbench_token_holds SET incomplete=1 WHERE job_id=OLD.id;
END;

-- Both normal completion and cascade deletion remove the hold exactly once.
CREATE TRIGGER workbench_token_settle AFTER DELETE ON workbench_token_holds
WHEN OLD.tokens>0 OR OLD.incomplete=1 OR OLD.images>0 BEGIN
  INSERT INTO workbench_token_weeks(user_id,week,used,point_units,images,incomplete)
    VALUES(OLD.user_id,OLD.week,OLD.tokens,OLD.point_units,OLD.images,OLD.incomplete)
    ON CONFLICT(user_id,week) DO UPDATE SET used=used+excluded.used,
      point_units=point_units+excluded.point_units,images=images+excluded.images,
      incomplete=max(incomplete,excluded.incomplete);
END;
