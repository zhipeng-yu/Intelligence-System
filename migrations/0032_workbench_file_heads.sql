-- Restoring a file changes the library's current revision only. Keep the
-- original conversation, worker context, object keys and receipts intact.
CREATE TABLE workbench_file_heads (
  thread_id TEXT NOT NULL REFERENCES workbench_threads(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  file_id TEXT NOT NULL UNIQUE REFERENCES workbench_files(id) ON DELETE CASCADE,
  PRIMARY KEY (thread_id, name)
) STRICT;

CREATE TRIGGER workbench_file_superseded AFTER INSERT ON workbench_files BEGIN
  DELETE FROM workbench_file_heads WHERE name=NEW.name AND
    thread_id=(SELECT thread_id FROM workbench_jobs WHERE id=NEW.job_id);
END;
