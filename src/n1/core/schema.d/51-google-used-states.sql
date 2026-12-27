-- Google ログインで使った state のハッシュ（L1）。同じ state の再利用（cookie の送り直し）を拒むための記録。
-- state そのものは持たず、SHA-256 だけを持つ。追記のみ。
CREATE TABLE IF NOT EXISTS google_used_states (
  state_hash TEXT PRIMARY KEY CHECK (state_hash <> ''),
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
