-- One unit is the rounded mean of the three isolated Sol poster jobs.
-- No historic usage is inferred. Keep completed totals separate from chats.
-- Cut over with an idle queue. Require a fresh heartbeat after migration.
UPDATE workbench_service SET ready=0;
CREATE VIEW workbench_token_scale AS SELECT 36400 AS per_poster;
CREATE TABLE workbench_token_limits (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  weekly_tokens INTEGER NOT NULL CHECK (weekly_tokens BETWEEN 0 AND 1000000000)
) STRICT;
CREATE VIEW workbench_token_plans AS
  SELECT u.id AS user_id, COALESCE(l.weekly_tokens,50*s.per_poster) AS weekly_tokens, s.per_poster
  FROM users u CROSS JOIN workbench_token_scale s LEFT JOIN workbench_token_limits l ON l.user_id=u.id;

CREATE TABLE workbench_token_weeks (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  week INTEGER NOT NULL,
  used INTEGER NOT NULL DEFAULT 0 CHECK(used>=0),
  images INTEGER NOT NULL DEFAULT 0 CHECK(images>=0),
  incomplete INTEGER NOT NULL DEFAULT 0 CHECK(incomplete IN (0,1)),
  PRIMARY KEY(user_id,week)
) STRICT;

-- Temporary holds have the same lifetime as pending jobs. The most recent
-- worker snapshot still counts if a running job expires or is deleted.
CREATE TABLE workbench_token_holds (
  job_id TEXT PRIMARY KEY REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  week INTEGER NOT NULL,
  amount INTEGER NOT NULL CHECK(amount>0),
  tokens INTEGER NOT NULL DEFAULT 0 CHECK(tokens>=0),
  images INTEGER NOT NULL DEFAULT 0 CHECK(images>=0),
  incomplete INTEGER NOT NULL DEFAULT 0 CHECK(incomplete IN (0,1))
) STRICT;
CREATE INDEX workbench_token_pending ON workbench_token_holds(user_id,week);

-- 1970-01-05 00:00 Asia/Shanghai. A job always belongs to its submission week.
CREATE TRIGGER workbench_token_reserve AFTER INSERT ON workbench_jobs
WHEN NEW.status='queued' BEGIN
  INSERT INTO workbench_token_holds(job_id,user_id,week,amount)
    SELECT NEW.id,p.user_id,(NEW.created_ms-316800000)/604800000,
      CASE WHEN p.weekly_tokens<=COALESCE(w.used,0)+COALESCE(h.held,0)
        THEN RAISE(ABORT,'weekly quota exhausted')
        ELSE min(p.per_poster,p.weekly_tokens-COALESCE(w.used,0)-COALESCE(h.held,0)) END
    FROM workbench_token_plans p
    LEFT JOIN workbench_token_weeks w ON w.user_id=p.user_id AND w.week=(NEW.created_ms-316800000)/604800000
    CROSS JOIN (SELECT sum(max(amount,tokens)) AS held FROM workbench_token_holds
      WHERE user_id=NEW.user_id AND week=(NEW.created_ms-316800000)/604800000) h
    WHERE p.user_id=NEW.user_id;
END;

-- An earlier task may have used more than its hold, or the administrator
-- may have lowered the limit. Never start another turn after exhaustion.
CREATE TRIGGER workbench_token_claim BEFORE UPDATE OF status ON workbench_jobs
WHEN OLD.status='queued' AND NEW.status='running' BEGIN
  UPDATE workbench_jobs SET status='failed',reply='本周额度不足，本次任务未开始。',updated_ms=NEW.started_ms
    WHERE id=OLD.id AND NOT EXISTS(
      SELECT 1 FROM workbench_token_holds h JOIN workbench_token_plans p ON p.user_id=h.user_id
      LEFT JOIN workbench_token_weeks w ON w.user_id=h.user_id AND w.week=h.week
      WHERE h.job_id=OLD.id AND p.weekly_tokens>=h.amount+COALESCE(w.used,0)+COALESCE((
        SELECT sum(max(r.amount,r.tokens)) FROM workbench_token_holds r
        JOIN workbench_jobs j ON j.id=r.job_id
        WHERE r.user_id=h.user_id AND r.week=h.week AND j.status='running'
      ),0)
    );
  SELECT RAISE(IGNORE) WHERE NOT EXISTS(SELECT 1 FROM workbench_token_holds WHERE job_id=OLD.id);
  UPDATE workbench_token_holds SET incomplete=1 WHERE job_id=OLD.id;
END;

CREATE TRIGGER workbench_token_finish AFTER UPDATE OF status ON workbench_jobs
WHEN OLD.status IN ('queued','running') AND NEW.status IN ('failed','completed') BEGIN
  DELETE FROM workbench_token_holds WHERE job_id=NEW.id;
END;
CREATE TRIGGER workbench_token_settle AFTER DELETE ON workbench_token_holds
WHEN OLD.tokens>0 OR OLD.incomplete=1 OR OLD.images>0 BEGIN
  INSERT INTO workbench_token_weeks(user_id,week,used,images,incomplete)
    VALUES(OLD.user_id,OLD.week,OLD.tokens,OLD.images,OLD.incomplete)
    ON CONFLICT(user_id,week) DO UPDATE SET used=used+excluded.used,images=images+excluded.images,
      incomplete=max(incomplete,excluded.incomplete);
END;
