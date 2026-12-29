-- A follow-up is a teacher-authored future turn. It has no lease, quota
-- hold or history entry until it becomes the only runnable turn of its chat.
ALTER TABLE workbench_service ADD COLUMN followup_count INTEGER NOT NULL DEFAULT 0;
CREATE TABLE workbench_followups (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL, thread_id TEXT NOT NULL, request_id TEXT NOT NULL,
  content TEXT NOT NULL, created_ms INTEGER NOT NULL, position INTEGER NOT NULL,
  model TEXT NOT NULL, effort TEXT NOT NULL, point_rate INTEGER NOT NULL,
  selected_files TEXT NOT NULL, turn_options TEXT, paused TEXT NOT NULL DEFAULT '',
  revision INTEGER NOT NULL DEFAULT 1,
  UNIQUE (user_id,request_id),
  FOREIGN KEY(thread_id,user_id) REFERENCES workbench_threads(id,user_id) ON DELETE CASCADE
) STRICT;
CREATE INDEX workbench_followup_order ON workbench_followups(thread_id,position);
CREATE TABLE workbench_followup_files (
  id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES workbench_followups(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK(role='user'), name TEXT NOT NULL, mime TEXT NOT NULL,
  size INTEGER NOT NULL CHECK(size BETWEEN 1 AND 5242880000), object_key TEXT NOT NULL
) STRICT;
CREATE INDEX workbench_followup_objects ON workbench_followup_files(object_key);
CREATE INDEX workbench_followup_by_job ON workbench_followup_files(job_id);
CREATE TRIGGER workbench_followup_admit BEFORE INSERT ON workbench_followups BEGIN
  SELECT RAISE(ABORT,'duplicate followup') WHERE
    EXISTS(SELECT 1 FROM workbench_jobs WHERE user_id=NEW.user_id AND request_id=NEW.request_id)
    OR EXISTS(SELECT 1 FROM workbench_deleted_requests WHERE user_id=NEW.user_id AND request_id=NEW.request_id);
END;
CREATE TRIGGER workbench_followup_add AFTER INSERT ON workbench_followups BEGIN
  UPDATE workbench_service SET followup_count=followup_count+1;
END;
CREATE TRIGGER workbench_followup_remove AFTER DELETE ON workbench_followups BEGIN
  UPDATE workbench_service SET followup_count=followup_count-1;
  INSERT OR IGNORE INTO workbench_deleted_requests(user_id,request_id,deleted_ms)
    SELECT OLD.user_id,OLD.request_id,unixepoch()*1000 WHERE NOT EXISTS(SELECT 1 FROM workbench_jobs WHERE id=OLD.id);
END;
CREATE TRIGGER workbench_followup_pause AFTER UPDATE OF status ON workbench_jobs
WHEN NEW.status='failed' BEGIN
  UPDATE workbench_followups SET paused='前一轮已停止或未完成',revision=revision+1 WHERE thread_id=NEW.thread_id;
END;
CREATE TRIGGER workbench_followup_staged BEFORE INSERT ON workbench_followup_files BEGIN
  SELECT RAISE(ABORT,'upload expired') WHERE NOT EXISTS(
    SELECT 1 FROM workbench_cleanup WHERE object_key=NEW.object_key AND staging=1 AND due_ms>unixepoch()*1000
  ) AND NOT EXISTS(
    SELECT 1 FROM workbench_files f JOIN workbench_jobs s ON s.id=f.job_id
      JOIN workbench_followups q ON q.user_id=s.user_id AND q.id=NEW.job_id
    WHERE f.object_key=NEW.object_key AND f.name=NEW.name AND f.size=NEW.size AND f.mime=NEW.mime
  );
END;
CREATE TRIGGER workbench_followup_attached AFTER INSERT ON workbench_followup_files BEGIN
  DELETE FROM workbench_cleanup WHERE object_key=NEW.object_key;
END;
CREATE TRIGGER workbench_followup_detached AFTER DELETE ON workbench_followup_files BEGIN
  INSERT OR REPLACE INTO workbench_cleanup(object_key,due_ms)
    SELECT OLD.object_key,0 WHERE NOT EXISTS(SELECT 1 FROM workbench_files WHERE object_key=OLD.object_key)
      AND NOT EXISTS(SELECT 1 FROM workbench_followup_files WHERE object_key=OLD.object_key);
END;
DROP TRIGGER workbench_detached;
CREATE TRIGGER workbench_detached AFTER DELETE ON workbench_files BEGIN
  UPDATE workbench_jobs SET input_removed=1 WHERE id=OLD.job_id AND OLD.role='user';
  INSERT OR REPLACE INTO workbench_cleanup(object_key,due_ms)
    SELECT OLD.object_key,0 WHERE NOT EXISTS(SELECT 1 FROM workbench_files WHERE object_key=OLD.object_key)
      AND NOT EXISTS(SELECT 1 FROM workbench_followup_files WHERE object_key=OLD.object_key);
END;
DROP TRIGGER workbench_staged;
CREATE TRIGGER workbench_staged BEFORE INSERT ON workbench_files BEGIN
  SELECT RAISE(ABORT,'upload expired') WHERE NOT EXISTS(
    SELECT 1 FROM workbench_cleanup WHERE object_key=NEW.object_key AND staging=1 AND due_ms>unixepoch()*1000
  ) AND NOT EXISTS(
    SELECT 1 FROM workbench_files f JOIN workbench_jobs s ON s.id=f.job_id
      JOIN workbench_jobs j ON j.user_id=s.user_id AND j.id=NEW.job_id
    WHERE f.object_key=NEW.object_key AND f.name=NEW.name AND f.size=NEW.size AND f.mime=NEW.mime
      AND ((f.role=NEW.role AND (s.seq=j.copied_from OR (j.branch_from=s.id AND f.role='user')))
           OR (NEW.role='user' AND j.status='queued' AND j.branch_from IS NULL AND j.copied_from IS NULL))
  ) AND NOT EXISTS(
    SELECT 1 FROM workbench_followup_files f JOIN workbench_followups q ON q.id=f.job_id
    JOIN workbench_jobs j ON j.id=q.id AND j.user_id=q.user_id AND j.thread_id=q.thread_id
    WHERE j.id=NEW.job_id AND NEW.role='user' AND f.id=NEW.id AND f.object_key=NEW.object_key
      AND f.name=NEW.name AND f.mime=NEW.mime AND f.size=NEW.size
  );
END;
DROP TRIGGER workbench_snapshot_heads;
CREATE TRIGGER workbench_snapshot_heads AFTER INSERT ON workbench_jobs
WHEN NEW.status='queued' AND NEW.selected_files IS NULL
  AND EXISTS(SELECT 1 FROM workbench_file_heads WHERE thread_id=NEW.thread_id) BEGIN
  UPDATE workbench_jobs SET selected_files=(
    SELECT json_group_array(file_id) FROM workbench_file_heads WHERE thread_id=NEW.thread_id
  ) WHERE id=NEW.id;
END;
CREATE TRIGGER workbench_followup_ordered BEFORE INSERT ON workbench_jobs
WHEN NEW.status='queued' BEGIN
  SELECT RAISE(ABORT,'pending followup') WHERE EXISTS(
    SELECT 1 FROM workbench_followups q WHERE q.user_id=NEW.user_id AND q.id<>NEW.id AND
      (q.request_id=NEW.request_id OR (q.thread_id=NEW.thread_id AND q.paused='' AND
        q.position<coalesce((SELECT position FROM workbench_followups WHERE id=NEW.id),9223372036854775807)))
  );
END;
CREATE TRIGGER workbench_followup_start AFTER INSERT ON workbench_jobs
WHEN NEW.status='queued' AND EXISTS(SELECT 1 FROM workbench_followups WHERE id=NEW.id) BEGIN
  INSERT INTO workbench_files(id,job_id,role,name,mime,size,object_key)
    SELECT id,job_id,role,name,mime,size,object_key FROM workbench_followup_files
    WHERE job_id=NEW.id ORDER BY rowid;
  DELETE FROM workbench_followups WHERE id=NEW.id;
END;
