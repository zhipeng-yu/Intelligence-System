-- Each turn has exactly one teacher message and at most one assistant reply.
-- A monotonically increasing turn number is also the history pagination key.
CREATE TABLE workbench_threads (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  UNIQUE (id, user_id)
) STRICT;
CREATE INDEX workbench_owner ON workbench_threads(user_id);

CREATE TABLE workbench_jobs (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  id TEXT NOT NULL UNIQUE,
  thread_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  request_id TEXT NOT NULL,
  content TEXT NOT NULL CHECK(length(content) <= 20000),
  created_ms INTEGER NOT NULL,
  updated_ms INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed')),
  started_ms INTEGER,
  lease_hash TEXT,
  lease_until INTEGER,
  reply TEXT CHECK(length(reply) <= 60000),
  result_id TEXT,
  FOREIGN KEY (thread_id, user_id) REFERENCES workbench_threads(id, user_id) ON DELETE CASCADE,
  UNIQUE (user_id, request_id),
  CHECK ((status IN ('completed','failed')) = (reply IS NOT NULL)),
  CHECK (status <> 'running' OR (lease_until IS NOT NULL AND lease_hash IS NOT NULL AND started_ms IS NOT NULL))
) STRICT;
CREATE INDEX workbench_history ON workbench_jobs(thread_id, seq DESC);
CREATE INDEX workbench_pending ON workbench_jobs(status, seq) WHERE status IN ('queued','running');
CREATE UNIQUE INDEX workbench_one_turn ON workbench_jobs(thread_id) WHERE status IN ('queued','running');
CREATE UNIQUE INDEX workbench_one_worker ON workbench_jobs(status) WHERE status='running';

CREATE TABLE workbench_files (
  id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL REFERENCES workbench_jobs(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK(role IN ('user','assistant')),
  name TEXT NOT NULL,
  mime TEXT NOT NULL,
  size INTEGER NOT NULL CHECK(size BETWEEN 1 AND 52428800),
  object_key TEXT NOT NULL UNIQUE
) STRICT;
CREATE INDEX workbench_files_by_job ON workbench_files(job_id);

CREATE TABLE workbench_service (
  singleton INTEGER PRIMARY KEY CHECK (singleton=1),
  ready INTEGER NOT NULL CHECK (ready IN (0,1)),
  demo INTEGER NOT NULL CHECK (demo IN (0,1)),
  seen_ms INTEGER NOT NULL
) STRICT;

-- Keep only opaque keys for unfinished uploads and deleted files until R2 confirms removal.
CREATE TABLE workbench_cleanup (
  object_key TEXT PRIMARY KEY,
  due_ms INTEGER NOT NULL,
  staging INTEGER NOT NULL DEFAULT 0 CHECK(staging IN (0,1))
) STRICT;
CREATE INDEX workbench_due ON workbench_cleanup(due_ms);

-- If an upload timed out and was swept before a delayed commit, fail the
-- whole turn instead of attaching a URL for an object that no longer exists.
CREATE TRIGGER workbench_staged BEFORE INSERT ON workbench_files BEGIN
  SELECT RAISE(ABORT, 'upload expired') WHERE NOT EXISTS(
    SELECT 1 FROM workbench_cleanup WHERE object_key=NEW.object_key AND staging=1 AND due_ms>unixepoch()*1000
  );
END;
CREATE TRIGGER workbench_attached AFTER INSERT ON workbench_files BEGIN
  DELETE FROM workbench_cleanup WHERE object_key=NEW.object_key;
END;
CREATE TRIGGER workbench_detached AFTER DELETE ON workbench_files BEGIN
  INSERT OR REPLACE INTO workbench_cleanup(object_key,due_ms) VALUES (OLD.object_key,0);
END;

-- A late retry of a deleted request must not reopen the conversation.
CREATE TABLE workbench_deleted_requests (
  user_id TEXT NOT NULL,
  request_id TEXT NOT NULL,
  deleted_ms INTEGER NOT NULL,
  PRIMARY KEY(user_id,request_id)
) STRICT;
CREATE INDEX workbench_deleted_at ON workbench_deleted_requests(deleted_ms);
CREATE TRIGGER workbench_forget AFTER DELETE ON workbench_jobs BEGIN
  INSERT OR REPLACE INTO workbench_deleted_requests(user_id,request_id,deleted_ms)
    VALUES (OLD.user_id,OLD.request_id,unixepoch()*1000);
END;
CREATE TRIGGER workbench_admission BEFORE INSERT ON workbench_jobs BEGIN
  SELECT RAISE(ABORT, 'workbench unavailable') WHERE
    NOT EXISTS(SELECT 1 FROM workbench_service WHERE ready=1 AND seen_ms>NEW.created_ms-20000)
    OR NOT EXISTS(SELECT 1 FROM users WHERE id=NEW.user_id AND enabled=1)
    OR EXISTS(SELECT 1 FROM workbench_deleted_requests WHERE user_id=NEW.user_id AND request_id=NEW.request_id);
END;
CREATE TRIGGER workbench_disabled AFTER UPDATE OF enabled ON users WHEN NEW.enabled=0 BEGIN
  UPDATE workbench_jobs SET status='failed', reply='任务已终止，请重新发送。',
    updated_ms=unixepoch()*1000, lease_hash=NULL, lease_until=NULL
    WHERE user_id=NEW.id AND status IN ('queued','running');
END;
