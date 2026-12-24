-- Navigation belongs to the thread. No changes to messages, leases or model context.
ALTER TABLE workbench_threads ADD COLUMN archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1));
ALTER TABLE workbench_threads ADD COLUMN reading_position TEXT;
ALTER TABLE workbench_threads ADD COLUMN reading_revision INTEGER NOT NULL DEFAULT 0;
ALTER TABLE workbench_threads ADD COLUMN read_seq INTEGER NOT NULL DEFAULT 0;

-- Do not notify teachers about historical work when this migration is installed.
UPDATE workbench_threads SET read_seq=COALESCE((
  SELECT MAX(seq) FROM workbench_jobs
  WHERE thread_id=workbench_threads.id AND status IN ('completed','failed')
),0);
CREATE INDEX workbench_user_turn ON workbench_jobs(user_id,seq);

-- Small per-account change counter for open tabs. Scrolling does not invalidate
-- the conversation list or pull another device away from its current paragraph.
CREATE TABLE workbench_navigation (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL DEFAULT 0,
  seen INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE TRIGGER workbench_nav_read AFTER UPDATE OF read_seq ON workbench_threads
BEGIN
  INSERT INTO workbench_navigation(user_id,seen) VALUES(NEW.user_id,1)
    ON CONFLICT(user_id) DO UPDATE SET seen=seen+1;
END;
CREATE TRIGGER workbench_nav_edit AFTER UPDATE OF title,pinned,project_id,archived ON workbench_threads
WHEN EXISTS(SELECT 1 FROM users WHERE id=NEW.user_id)
BEGIN
  INSERT INTO workbench_navigation(user_id,revision) VALUES(NEW.user_id,1)
    ON CONFLICT(user_id) DO UPDATE SET revision=revision+1;
END;
CREATE TRIGGER workbench_nav_delete AFTER DELETE ON workbench_threads
WHEN EXISTS(SELECT 1 FROM users WHERE id=OLD.user_id)
BEGIN
  INSERT INTO workbench_navigation(user_id,revision) VALUES(OLD.user_id,1)
    ON CONFLICT(user_id) DO UPDATE SET revision=revision+1;
END;
CREATE TRIGGER workbench_nav_project_add AFTER INSERT ON workbench_projects
BEGIN
  INSERT INTO workbench_navigation(user_id,revision) VALUES(NEW.user_id,1)
    ON CONFLICT(user_id) DO UPDATE SET revision=revision+1;
END;
CREATE TRIGGER workbench_nav_project_edit AFTER UPDATE OF name,pinned ON workbench_projects
BEGIN
  INSERT INTO workbench_navigation(user_id,revision) VALUES(NEW.user_id,1)
    ON CONFLICT(user_id) DO UPDATE SET revision=revision+1;
END;
CREATE TRIGGER workbench_nav_project_delete AFTER DELETE ON workbench_projects
WHEN EXISTS(SELECT 1 FROM users WHERE id=OLD.user_id)
BEGIN
  INSERT INTO workbench_navigation(user_id,revision) VALUES(OLD.user_id,1)
    ON CONFLICT(user_id) DO UPDATE SET revision=revision+1;
END;
