-- On-demand print layouts are derived from immutable file versions.
CREATE TABLE workbench_previews (
  file_id TEXT PRIMARY KEY REFERENCES workbench_files(id) ON DELETE CASCADE,
  status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed')),
  updated_ms INTEGER NOT NULL,
  lease_hash TEXT,
  lease_until INTEGER,
  pages INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX workbench_preview_queue ON workbench_previews(status,updated_ms)
  WHERE status IN ('queued','running');

CREATE TABLE workbench_preview_pages (
  file_id TEXT NOT NULL REFERENCES workbench_previews(file_id) ON DELETE CASCADE,
  page INTEGER NOT NULL CHECK(page>0),
  object_key TEXT NOT NULL UNIQUE,
  size INTEGER NOT NULL CHECK(size>0),
  PRIMARY KEY (file_id,page)
) STRICT;
CREATE TRIGGER workbench_preview_detached AFTER DELETE ON workbench_preview_pages BEGIN
  INSERT OR REPLACE INTO workbench_cleanup(object_key,due_ms) VALUES(OLD.object_key,0);
END;
CREATE TRIGGER workbench_preview_attached AFTER INSERT ON workbench_preview_pages BEGIN
  DELETE FROM workbench_cleanup WHERE object_key=NEW.object_key;
END;
