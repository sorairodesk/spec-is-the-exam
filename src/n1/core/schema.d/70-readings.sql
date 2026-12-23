-- 教授の閲覧・読了・準備と口頭の分数（interfaces §9.16、設計 §6.2）。追記のみ。成績・分類・状態には使わない。
CREATE TABLE IF NOT EXISTS professor_views (
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  professor_id TEXT NOT NULL REFERENCES users(user_id),
  first_viewed_at_utc TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (attempt_id, professor_id)
);

CREATE TABLE IF NOT EXISTS professor_readings (
  reading_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  professor_id TEXT NOT NULL REFERENCES users(user_id),
  kind TEXT NOT NULL CHECK (kind IN ('read','prep','oral')),
  minutes INTEGER CHECK (minutes IS NULL OR (minutes >= 0 AND minutes <= 600)),
  recorded_at_utc TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  CHECK ((kind = 'read' AND minutes IS NULL) OR (kind <> 'read' AND minutes IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS idx_professor_readings_attempt ON professor_readings(attempt_id);
