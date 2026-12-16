-- The Tech Brief detector state (Cloudflare D1, free tier).
-- Apply with: npx wrangler d1 create techbrief-state
--             npx wrangler d1 execute techbrief-state --file=./schema.sql
-- (The Worker also creates these tables if missing on each tick.)

CREATE TABLE IF NOT EXISTS poll_state (
  source TEXT PRIMARY KEY,
  etag TEXT,
  last_modified TEXT,
  last_checked INTEGER,
  last_changed INTEGER,
  next_poll INTEGER,
  errors INTEGER DEFAULT 0,
  requests INTEGER DEFAULT 0,
  not_modified INTEGER DEFAULT 0,
  changes INTEGER DEFAULT 0,
  has_validators INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS dispatch_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  intended_at INTEGER,
  dispatched_at INTEGER,
  changed_count INTEGER,
  mode TEXT
);
