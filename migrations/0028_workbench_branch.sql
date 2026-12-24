-- Only the new question is queued and billed. Earlier rows are immutable
-- copies for website history, never model input or extra executions.
ALTER TABLE workbench_service ADD COLUMN branch_ms INTEGER;
ALTER TABLE workbench_jobs ADD COLUMN branch_from TEXT;
ALTER TABLE workbench_jobs ADD COLUMN copied_from INTEGER;
ALTER TABLE workbench_jobs ADD COLUMN input_removed INTEGER NOT NULL DEFAULT 0;
CREATE INDEX workbench_branch ON workbench_jobs(thread_id) WHERE branch_from IS NOT NULL;
CREATE INDEX workbench_copies ON workbench_jobs(thread_id,copied_from) WHERE copied_from IS NOT NULL;

-- A historical model may have left the catalog. Keep admission checks on
-- all new turns, including the replacement question.
DROP TRIGGER workbench_model_admission;
CREATE TRIGGER workbench_model_admission BEFORE INSERT ON workbench_jobs
WHEN NEW.copied_from IS NULL AND (SELECT catalog FROM workbench_service WHERE singleton=1) IS NOT NULL BEGIN
  SELECT RAISE(ABORT,'model unavailable') WHERE NOT EXISTS(
    SELECT 1 FROM workbench_service s, json_each(s.catalog) m
    WHERE s.singleton=1 AND json_extract(m.value,'$.id')=NEW.model
      AND (json_extract(m.value,'$.default_effort')=NEW.effort OR
           NEW.effort IN (SELECT value FROM json_each(m.value,'$.efforts')))
  );
END;

-- Each branch gets independent download ids. Share immutable R2 bytes
-- until the last authorized reference is deleted (including cascades).
DROP TRIGGER workbench_staged;
DROP TRIGGER workbench_attached;
DROP TRIGGER workbench_detached;
CREATE TABLE workbench_files_branch (
  id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK(role IN ('user','assistant')),
  name TEXT NOT NULL,
  mime TEXT NOT NULL,
  size INTEGER NOT NULL CHECK(size BETWEEN 1 AND 5242880000),
  object_key TEXT NOT NULL
) STRICT;
INSERT INTO workbench_files_branch(rowid,id,job_id,role,name,mime,size,object_key)
  SELECT rowid,id,job_id,role,name,mime,size,object_key FROM workbench_files;
DROP TABLE workbench_files;
ALTER TABLE workbench_files_branch RENAME TO workbench_files;
CREATE INDEX workbench_files_by_job ON workbench_files(job_id);
CREATE INDEX workbench_file_object ON workbench_files(object_key);
CREATE TRIGGER workbench_staged BEFORE INSERT ON workbench_files BEGIN
  SELECT RAISE(ABORT,'upload expired') WHERE NOT EXISTS(
    SELECT 1 FROM workbench_cleanup WHERE object_key=NEW.object_key AND staging=1 AND due_ms>unixepoch()*1000
  ) AND NOT EXISTS(
    SELECT 1 FROM workbench_files f JOIN workbench_jobs s ON s.id=f.job_id
      JOIN workbench_jobs j ON j.user_id=s.user_id AND j.id=NEW.job_id
    WHERE f.object_key=NEW.object_key AND f.role=NEW.role AND f.name=NEW.name AND f.size=NEW.size AND f.mime=NEW.mime
      AND (s.seq=j.copied_from OR (j.branch_from=s.id AND f.role='user'))
  );
END;
CREATE TRIGGER workbench_attached AFTER INSERT ON workbench_files BEGIN
  DELETE FROM workbench_cleanup WHERE object_key=NEW.object_key;
END;
CREATE TRIGGER workbench_detached AFTER DELETE ON workbench_files BEGIN
  UPDATE workbench_jobs SET input_removed=1 WHERE id=OLD.job_id AND OLD.role='user';
  INSERT OR REPLACE INTO workbench_cleanup(object_key,due_ms)
    SELECT OLD.object_key,0 WHERE NOT EXISTS(SELECT 1 FROM workbench_files WHERE object_key=OLD.object_key);
END;
