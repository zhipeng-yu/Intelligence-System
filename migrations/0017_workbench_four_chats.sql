-- Keep both old guards until their replacements are installed. No running
-- lease, pending turn, progress record or attachment is changed.
CREATE TRIGGER workbench_four_update BEFORE UPDATE OF status ON workbench_jobs
WHEN NEW.status='running' AND OLD.status<>'running'
  AND (SELECT count(*) FROM workbench_jobs WHERE status='running')>=4
BEGIN
  SELECT RAISE(ABORT,'workbench full');
END;

CREATE TRIGGER workbench_four_insert BEFORE INSERT ON workbench_jobs
WHEN NEW.status='running' AND (SELECT count(*) FROM workbench_jobs WHERE status='running')>=4
BEGIN
  SELECT RAISE(ABORT,'workbench full');
END;

DROP TRIGGER workbench_running_update;
DROP TRIGGER workbench_running_insert;

-- The last ready worker advertises its capacity. Workers predating this
-- migration can still claim at most two chats, even after the schema upgrade.
ALTER TABLE workbench_service ADD COLUMN parallel INTEGER NOT NULL DEFAULT 2 CHECK(parallel IN (1,2,4));
