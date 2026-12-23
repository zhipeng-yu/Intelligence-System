-- At most one public draft per running job. Keep drafts out of message history.
CREATE TABLE workbench_progress (
  job_id TEXT PRIMARY KEY REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL CHECK(revision BETWEEN 1 AND 9007199254740991),
  stage TEXT NOT NULL CHECK(stage IN (
    '正在处理','正在接收附件','正在恢复传输','正在阅读附件','正在查找资料','正在生成图片','正在制作文件','正在检查成品','正在计算','正在核对','正在回答'
  )),
  text TEXT NOT NULL CHECK(length(text) <= 60000)
) STRICT;

-- The same transaction clears partial text on success, interruption, account
-- disablement, attachment deletion or replacement of a worker's lease.
CREATE TRIGGER workbench_clear_progress AFTER UPDATE OF status,lease_hash ON workbench_jobs
WHEN OLD.status='running' AND (NEW.status<>'running' OR NEW.lease_hash IS NOT OLD.lease_hash)
BEGIN
  DELETE FROM workbench_progress WHERE job_id=OLD.id;
END;

-- Existing jobs already satisfy both limits. Install the new safeguards
-- before removing the single-worker index. No existing leases are changed.
CREATE UNIQUE INDEX workbench_one_teacher ON workbench_jobs(user_id) WHERE status='running';

CREATE TRIGGER workbench_running_update BEFORE UPDATE OF status ON workbench_jobs
WHEN NEW.status='running' AND OLD.status<>'running'
  AND (SELECT count(*) FROM workbench_jobs WHERE status='running')>=2
BEGIN
  SELECT RAISE(ABORT,'workbench full');
END;

CREATE TRIGGER workbench_running_insert BEFORE INSERT ON workbench_jobs
WHEN NEW.status='running' AND (SELECT count(*) FROM workbench_jobs WHERE status='running')>=2
BEGIN
  SELECT RAISE(ABORT,'workbench full');
END;

DROP INDEX workbench_one_worker;
