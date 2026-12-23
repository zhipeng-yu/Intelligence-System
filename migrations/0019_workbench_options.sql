-- Keep preferences only for the life of an active request, separate from chat text.
ALTER TABLE workbench_jobs ADD COLUMN turn_options TEXT
  CHECK(turn_options IS NULL OR (length(turn_options) <= 160 AND json_valid(turn_options)));
CREATE TRIGGER workbench_clear_options AFTER UPDATE OF status ON workbench_jobs
WHEN NEW.status IN ('completed','failed') AND NEW.turn_options IS NOT NULL
BEGIN
  UPDATE workbench_jobs SET turn_options=NULL WHERE id=NEW.id;
END;
