CREATE TABLE workbench_projects (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 80),
  UNIQUE (user_id, name COLLATE NOCASE)
) STRICT;
ALTER TABLE workbench_threads ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0,1));
ALTER TABLE workbench_threads ADD COLUMN project_id TEXT REFERENCES workbench_projects(id) ON DELETE SET NULL;
CREATE INDEX workbench_project_threads ON workbench_threads(project_id);
CREATE TRIGGER workbench_project_owner_insert BEFORE INSERT ON workbench_threads
WHEN NEW.project_id IS NOT NULL BEGIN
  SELECT RAISE(ABORT,'unknown project') WHERE NOT EXISTS (
    SELECT 1 FROM workbench_projects WHERE id=NEW.project_id AND user_id=NEW.user_id
  );
END;
CREATE TRIGGER workbench_project_owner_update BEFORE UPDATE OF project_id,user_id ON workbench_threads
WHEN NEW.project_id IS NOT NULL BEGIN
  SELECT RAISE(ABORT,'unknown project') WHERE NOT EXISTS (
    SELECT 1 FROM workbench_projects WHERE id=NEW.project_id AND user_id=NEW.user_id
  );
END;

ALTER TABLE workbench_jobs ADD COLUMN feedback INTEGER NOT NULL DEFAULT 0 CHECK(feedback IN (-1,0,1));
ALTER TABLE workbench_jobs ADD COLUMN model TEXT NOT NULL DEFAULT 'default';
ALTER TABLE workbench_jobs ADD COLUMN effort TEXT NOT NULL DEFAULT 'default'
  CHECK(effort IN ('default','low','medium','high','xhigh'));
ALTER TABLE workbench_service ADD COLUMN models TEXT NOT NULL DEFAULT '[]';
