-- Large public projections and live drafts span D1 rows.
CREATE TABLE workbench_event_parts (
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  snapshot TEXT NOT NULL,
  part INTEGER NOT NULL,
  content TEXT NOT NULL,
  PRIMARY KEY(job_id,snapshot,part)
) STRICT;

CREATE TRIGGER workbench_replace_event_parts AFTER UPDATE OF activity ON workbench_jobs
WHEN OLD.activity LIKE '{"snapshot":%' AND OLD.activity IS NOT NEW.activity
BEGIN
  DELETE FROM workbench_event_parts WHERE job_id=NEW.id;
END;

-- Negative parts are live drafts. Never copy or keep them after lease loss.
CREATE TRIGGER workbench_clear_draft_parts AFTER DELETE ON workbench_progress
BEGIN
  DELETE FROM workbench_event_parts WHERE job_id=OLD.job_id AND part<0;
END;

CREATE TRIGGER workbench_copy_event_parts AFTER INSERT ON workbench_jobs
WHEN NEW.copied_from IS NOT NULL AND NEW.activity LIKE '{"snapshot":%'
BEGIN
  INSERT INTO workbench_event_parts(job_id,snapshot,part,content)
    SELECT NEW.id,x.snapshot,x.part,x.content FROM workbench_event_parts x
    JOIN workbench_jobs j ON j.id=x.job_id
    WHERE j.seq=NEW.copied_from AND j.user_id=NEW.user_id AND x.part>=0;
END;
