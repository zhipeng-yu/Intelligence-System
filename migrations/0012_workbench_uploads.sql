-- Change only the workbench size constraint. Preserve old links, order and
-- cleanup state while rebuilding the table (do not fire the deletion hook).
DROP TRIGGER workbench_staged;
DROP TRIGGER workbench_attached;
DROP TRIGGER workbench_detached;
CREATE TABLE workbench_files_new (
  id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK(role IN ('user','assistant')),
  name TEXT NOT NULL,
  mime TEXT NOT NULL,
  size INTEGER NOT NULL CHECK(size BETWEEN 1 AND 5242880000),
  object_key TEXT NOT NULL UNIQUE
) STRICT;
INSERT INTO workbench_files_new(rowid,id,job_id,role,name,mime,size,object_key)
  SELECT rowid,id,job_id,role,name,mime,size,object_key FROM workbench_files;
DROP TABLE workbench_files;
ALTER TABLE workbench_files_new RENAME TO workbench_files;
CREATE INDEX workbench_files_by_job ON workbench_files(job_id);

-- The cleanup row owns a short-lived upload until it is consumed or swept.
-- Null job_id means a teacher upload. A result belongs to one job only.
CREATE TABLE workbench_uploads (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  job_id TEXT,
  object_key TEXT NOT NULL UNIQUE REFERENCES workbench_cleanup(object_key) ON DELETE CASCADE,
  name TEXT NOT NULL,
  mime TEXT NOT NULL,
  size INTEGER NOT NULL CHECK(size BETWEEN 1 AND 5242880000),
  multipart_id TEXT,
  ready INTEGER NOT NULL DEFAULT 0 CHECK(ready IN (0,1)),
  CHECK(ready=0 OR multipart_id IS NULL)
) STRICT;
CREATE INDEX workbench_upload_job ON workbench_uploads(job_id);
CREATE TABLE workbench_upload_parts (
  upload_id TEXT NOT NULL REFERENCES workbench_uploads(id) ON DELETE CASCADE,
  part INTEGER NOT NULL CHECK(part BETWEEN 1 AND 625),
  digest TEXT NOT NULL,
  etag TEXT,
  text_state TEXT,
  PRIMARY KEY(upload_id,part)
) STRICT;

CREATE TRIGGER workbench_staged BEFORE INSERT ON workbench_files BEGIN
  SELECT RAISE(ABORT, 'upload expired') WHERE NOT EXISTS(
    SELECT 1 FROM workbench_cleanup WHERE object_key=NEW.object_key AND staging=1 AND due_ms>unixepoch()*1000
  );
END;
CREATE TRIGGER workbench_attached AFTER INSERT ON workbench_files BEGIN
  DELETE FROM workbench_cleanup WHERE object_key=NEW.object_key;
END;
CREATE TRIGGER workbench_detached AFTER DELETE ON workbench_files BEGIN
  INSERT OR REPLACE INTO workbench_cleanup(object_key,due_ms) VALUES (OLD.object_key,0);
END;
CREATE TRIGGER workbench_discard_result AFTER DELETE ON workbench_jobs BEGIN
  UPDATE workbench_cleanup SET staging=0,due_ms=0 WHERE object_key IN
    (SELECT object_key FROM workbench_uploads WHERE job_id=OLD.id);
END;
CREATE TRIGGER workbench_cancel_result AFTER UPDATE OF status ON workbench_jobs WHEN NEW.status='failed' BEGIN
  UPDATE workbench_cleanup SET staging=0,due_ms=0 WHERE object_key IN
    (SELECT object_key FROM workbench_uploads WHERE job_id=NEW.id);
END;
