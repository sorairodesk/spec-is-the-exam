-- 記述の答えの「主張の確かめ」（AI の判定）。追記のみ。点・Ready・Finalize には使わない。
CREATE TABLE IF NOT EXISTS claim_checks (
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  item_id TEXT NOT NULL,
  snapshot_id TEXT NOT NULL,
  code_sha TEXT,
  answer_sha256 TEXT NOT NULL,
  input_sha256 TEXT,
  mode TEXT NOT NULL CHECK (mode IN ('live','replay')),
  outcome TEXT NOT NULL CHECK (outcome IN ('ok','unavailable')),
  reason TEXT,
  model TEXT,
  generated_at_utc TEXT,
  actor_id TEXT NOT NULL REFERENCES users(user_id),
  checked_at TEXT NOT NULL,
  result_json TEXT NOT NULL,
  result_sha256 TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS idx_claim_checks_attempt_item ON claim_checks(attempt_id, item_id);

-- 教授がどの判定を見て決めたか。written_decisions の行とは attempt_id・item_id・decided_at で結ぶ。
CREATE TABLE IF NOT EXISTS written_decision_checks (
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  item_id TEXT NOT NULL,
  choice TEXT NOT NULL,
  actor_id TEXT NOT NULL REFERENCES users(user_id),
  decided_at TEXT NOT NULL,
  claim_check_sha256 TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS idx_written_decision_checks_attempt_item ON written_decision_checks(attempt_id, item_id);
