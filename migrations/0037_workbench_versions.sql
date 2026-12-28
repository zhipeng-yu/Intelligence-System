-- Snapshot explicit library selections in the same transaction that queues a turn.
-- A selection is metadata only. The active lease still determines file access.
ALTER TABLE workbench_jobs ADD COLUMN selected_files TEXT;
CREATE TRIGGER workbench_snapshot_heads AFTER INSERT ON workbench_jobs
WHEN NEW.status='queued' AND EXISTS(SELECT 1 FROM workbench_file_heads WHERE thread_id=NEW.thread_id) BEGIN
  UPDATE workbench_jobs SET selected_files=(
    SELECT json_group_array(file_id) FROM workbench_file_heads WHERE thread_id=NEW.thread_id
  ) WHERE id=NEW.id;
END;

-- Like a branch, a teacher can attach an immutable copy within the same account.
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
  );
END;
