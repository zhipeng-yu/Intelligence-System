-- No row preserves the original account binding. An empty hash explicitly
-- revokes it, so a later request cannot reactivate the original management link.
CREATE TABLE IF NOT EXISTS site_admins (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  key_hash TEXT NOT NULL CHECK (length(key_hash) IN (0, 64)),
  updated_by TEXT NOT NULL,
  updated_at TEXT NOT NULL
) STRICT;
