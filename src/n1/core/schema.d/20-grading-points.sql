-- L5：試験ごとの配点と、記述の答え・教授の判定（interfaces §9.9）。
-- どの表も追記のみ。訂正は行を足し、最新の行（seq か rowid が最大）を今の値とする。

-- 試験ごとの配点。interfaces の列に seq を足した（追記のみの表で、保存のたびに行を足すため）。
CREATE TABLE IF NOT EXISTS exam_points (
  exam_version_id TEXT NOT NULL REFERENCES exam_versions(exam_version_id),
  seq INTEGER NOT NULL CHECK (seq >= 1),
  points_json TEXT NOT NULL,
  updated_by TEXT NOT NULL REFERENCES users(user_id),
  updated_at TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (exam_version_id, seq)
);

-- 学生の記述（stack_rationale）。P1 の凍結より前に書く。
CREATE TABLE IF NOT EXISTS written_answers (
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  item_id TEXT NOT NULL CHECK (item_id <> ''),
  body TEXT NOT NULL,
  body_sha256 TEXT NOT NULL,
  submitted_at TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS written_answers_attempt ON written_answers(attempt_id, item_id);

-- 教授の判定。提案（AI）は点にならず、この行だけが点になる。
CREATE TABLE IF NOT EXISTS written_decisions (
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  item_id TEXT NOT NULL CHECK (item_id <> ''),
  choice TEXT NOT NULL CHECK (choice IN ('right','partly','wrong')),
  actor_id TEXT NOT NULL REFERENCES users(user_id),
  decided_at TEXT NOT NULL,
  proposal_sha256 TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS written_decisions_attempt ON written_decisions(attempt_id, item_id);
