-- Questions and replies exist only for the running lease. A closed question
-- retains just its identifier so a delayed poll cannot open it again.
CREATE TABLE workbench_questions (
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  question_id TEXT NOT NULL,
  questions TEXT CHECK(questions IS NULL OR json_array_length(questions) BETWEEN 1 AND 10),
  blocking INTEGER NOT NULL CHECK(blocking IN (0,1)),
  answers TEXT CHECK(answers IS NULL OR (questions IS NOT NULL
    AND json_array_length(answers)=json_array_length(questions))),
  PRIMARY KEY(job_id,question_id)
) STRICT;

CREATE TRIGGER workbench_clear_questions AFTER UPDATE OF status,lease_hash ON workbench_jobs
WHEN OLD.status='running' AND (NEW.status<>'running' OR NEW.lease_hash IS NOT OLD.lease_hash)
BEGIN
  DELETE FROM workbench_questions WHERE job_id=OLD.id;
END;
