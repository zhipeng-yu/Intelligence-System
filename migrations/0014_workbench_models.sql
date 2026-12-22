-- NULL denotes a legacy worker that only sends model IDs. [] is an explicit
-- empty catalog and must never be treated as permission to use CLI defaults.
ALTER TABLE workbench_service ADD COLUMN catalog TEXT
  CHECK(catalog IS NULL OR (json_valid(catalog) AND json_type(catalog)='array'));
ALTER TABLE workbench_projects ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0,1));

-- Keep every existing job, seq, lease, file and deletion hook. Reasoning
-- levels are now supplied by Codex per model rather than a fixed enum.
ALTER TABLE workbench_jobs RENAME COLUMN effort TO old_effort;
ALTER TABLE workbench_jobs ADD COLUMN effort TEXT NOT NULL DEFAULT 'default'
  CHECK(length(effort) BETWEEN 1 AND 32 AND effort GLOB '[a-z]*' AND effort NOT GLOB '*[^a-z0-9_-]*');
UPDATE workbench_jobs SET effort=old_effort WHERE old_effort<>'default';
ALTER TABLE workbench_jobs DROP COLUMN old_effort;

-- A heartbeat can change the catalog while an attachment is being stored.
-- Verify the resolved pair again inside the same transaction as the files.
CREATE TRIGGER workbench_model_admission BEFORE INSERT ON workbench_jobs
WHEN (SELECT catalog FROM workbench_service WHERE singleton=1) IS NOT NULL BEGIN
  SELECT RAISE(ABORT,'model unavailable') WHERE NOT EXISTS(
    SELECT 1 FROM workbench_service s, json_each(s.catalog) m
    WHERE s.singleton=1 AND json_extract(m.value,'$.id')=NEW.model
      AND (json_extract(m.value,'$.default_effort')=NEW.effort OR
           NEW.effort IN (SELECT value FROM json_each(m.value,'$.efforts')))
  );
END;
