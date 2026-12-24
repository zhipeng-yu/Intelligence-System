-- Preserve the last public tool summary and actual settled amounts. Drafts
-- and opt-in browser frames still disappear with the leased progress row.
ALTER TABLE workbench_projects ADD COLUMN instructions TEXT NOT NULL DEFAULT '';
ALTER TABLE workbench_jobs ADD COLUMN activity TEXT;
ALTER TABLE workbench_jobs ADD COLUMN receipt TEXT;
ALTER TABLE workbench_progress ADD COLUMN frame TEXT;

CREATE TABLE workbench_signals (
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  nonce TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('steer','stop')),
  message TEXT NOT NULL,
  outcome TEXT NOT NULL DEFAULT 'pending' CHECK(outcome IN ('pending','accepted','missed')),
  PRIMARY KEY(job_id,nonce)
) STRICT;
CREATE INDEX workbench_pending_signals ON workbench_signals(job_id) WHERE outcome='pending';

CREATE TRIGGER workbench_live_receipt BEFORE UPDATE OF status ON workbench_jobs
WHEN OLD.status IN ('queued','running') AND NEW.status IN ('completed','failed')
BEGIN
  UPDATE workbench_jobs SET receipt=(
    SELECT json_object('tokens',tokens,'units',point_units,'incomplete',incomplete)
    FROM workbench_token_holds WHERE job_id=OLD.id
  ) WHERE id=OLD.id;
  UPDATE workbench_signals SET outcome='missed' WHERE job_id=OLD.id AND outcome='pending';
END;
