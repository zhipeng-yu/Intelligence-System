-- Viewed working images are activity previews, never attachments or model inputs.
CREATE TABLE workbench_viewed_images (
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  preview_id TEXT NOT NULL,
  object_key TEXT NOT NULL,
  size INTEGER NOT NULL CHECK(size>0),
  PRIMARY KEY(job_id,preview_id)
) STRICT;
CREATE INDEX workbench_viewed_lookup ON workbench_viewed_images(preview_id);
CREATE INDEX workbench_viewed_object ON workbench_viewed_images(object_key);

CREATE TRIGGER workbench_viewed_attached AFTER INSERT ON workbench_viewed_images BEGIN
  DELETE FROM workbench_cleanup WHERE object_key=NEW.object_key;
END;
CREATE TRIGGER workbench_copy_viewed_images AFTER INSERT ON workbench_jobs
WHEN NEW.copied_from IS NOT NULL BEGIN
  INSERT INTO workbench_viewed_images(job_id,preview_id,object_key,size)
    SELECT NEW.id,v.preview_id,v.object_key,v.size FROM workbench_viewed_images v
    JOIN workbench_jobs j ON j.id=v.job_id
    WHERE j.seq=NEW.copied_from AND j.user_id=NEW.user_id;
END;
CREATE TRIGGER workbench_viewed_detached AFTER DELETE ON workbench_viewed_images
WHEN NOT EXISTS(SELECT 1 FROM workbench_viewed_images WHERE object_key=OLD.object_key) BEGIN
  INSERT OR REPLACE INTO workbench_cleanup(object_key,due_ms) VALUES(OLD.object_key,0);
END;
