-- Install both guards before retiring the four-chat limit. Existing turns,
-- leases, files, progress and the one-pending-turn index stay in place.
CREATE TRIGGER workbench_eight_update BEFORE UPDATE OF status ON workbench_jobs
WHEN NEW.status='running' AND OLD.status<>'running'
  AND (SELECT count(*) FROM workbench_jobs WHERE status='running')>=8
BEGIN
  SELECT RAISE(ABORT,'workbench full');
END;

CREATE TRIGGER workbench_eight_insert BEFORE INSERT ON workbench_jobs
WHEN NEW.status='running' AND (SELECT count(*) FROM workbench_jobs WHERE status='running')>=8
BEGIN
  SELECT RAISE(ABORT,'workbench full');
END;

DROP TRIGGER workbench_four_update;
DROP TRIGGER workbench_four_insert;

-- Widen the singleton's CHECK without changing the last negotiated capacity.
ALTER TABLE workbench_service RENAME COLUMN parallel TO previous_parallel;
ALTER TABLE workbench_service ADD COLUMN parallel INTEGER NOT NULL DEFAULT 2 CHECK(parallel IN (1,2,4,8));
UPDATE workbench_service SET parallel=previous_parallel;
ALTER TABLE workbench_service DROP COLUMN previous_parallel;
