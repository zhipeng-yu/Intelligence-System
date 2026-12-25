-- Keep the original reply column readable by older clients. A long reply
-- continues in ordered chunks so each D1 row fits the platform's row limit.
CREATE TABLE workbench_reply_parts (
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  part INTEGER NOT NULL,
  content TEXT NOT NULL,
  PRIMARY KEY(job_id,part)
) STRICT;

-- Branches have distinct download IDs for the same immutable object.
-- Resolve it only through the current thread's own surviving attachment.
CREATE TABLE workbench_sources (
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  path TEXT NOT NULL,
  object_key TEXT NOT NULL,
  PRIMARY KEY(job_id,path)
) STRICT;

ALTER TABLE workbench_signals ADD COLUMN sent_at INTEGER;

-- Preserve only answers sent to the official App Server. The pending
-- question table remains lease-scoped and is still cleared at finish.
CREATE TABLE workbench_answer_receipts (
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  question_id TEXT NOT NULL,
  sent_at INTEGER NOT NULL,
  questions TEXT NOT NULL,
  answers TEXT NOT NULL,
  PRIMARY KEY(job_id,question_id)
) STRICT;

CREATE TRIGGER workbench_copy_native_history AFTER INSERT ON workbench_jobs
WHEN NEW.copied_from IS NOT NULL
BEGIN
  INSERT INTO workbench_sources(job_id,path,object_key)
    SELECT NEW.id,x.path,x.object_key FROM workbench_sources x
    JOIN workbench_jobs j ON j.id=x.job_id WHERE j.seq=NEW.copied_from AND j.user_id=NEW.user_id;
  INSERT INTO workbench_reply_parts(job_id,part,content)
    SELECT NEW.id,p.part,p.content FROM workbench_reply_parts p
    JOIN workbench_jobs j ON j.id=p.job_id WHERE j.seq=NEW.copied_from AND j.user_id=NEW.user_id;
  INSERT INTO workbench_answer_receipts(job_id,question_id,sent_at,questions,answers)
    SELECT NEW.id,a.question_id,a.sent_at,a.questions,a.answers FROM workbench_answer_receipts a
    JOIN workbench_jobs j ON j.id=a.job_id WHERE j.seq=NEW.copied_from AND j.user_id=NEW.user_id;
END;

CREATE TRIGGER workbench_copy_signal_time AFTER INSERT ON workbench_signals
WHEN NEW.kind='steer' AND NEW.outcome='accepted'
BEGIN
  UPDATE workbench_signals SET sent_at=(
    SELECT s.sent_at FROM workbench_jobs j JOIN workbench_jobs o ON o.seq=j.copied_from AND o.user_id=j.user_id
    JOIN workbench_signals s ON s.job_id=o.id AND s.nonce=NEW.nonce WHERE j.id=NEW.job_id
  ) WHERE job_id=NEW.job_id AND nonce=NEW.nonce;
END;
