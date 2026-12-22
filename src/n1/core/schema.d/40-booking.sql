-- 口頭試問の予約（L6 U1 予約）。日時は UTC（ISO 8601、末尾 Z）で持つ。
-- 枠のリンクの更新・枠の取り消しと、予約の変更（解除）があるため、2 つの表は追記のみを外す。
-- 採点の表には何も書かない。予約の有無や形式は点に影響しない。

-- n1:mutable booking_slots
CREATE TABLE IF NOT EXISTS booking_slots (
  slot_id TEXT PRIMARY KEY CHECK (slot_id <> ''),
  course_id TEXT NOT NULL REFERENCES courses(course_id),
  format TEXT NOT NULL CHECK (format IN ('presentation','interview')),
  starts_at_utc TEXT NOT NULL,
  ends_at_utc TEXT NOT NULL CHECK (ends_at_utc > starts_at_utc),
  zoom_url TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL REFERENCES users(user_id),
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS booking_slots_course ON booking_slots(course_id, starts_at_utc);

-- n1:mutable booking_reservations
CREATE TABLE IF NOT EXISTS booking_reservations (
  reservation_id TEXT PRIMARY KEY CHECK (reservation_id <> ''),
  slot_id TEXT NOT NULL REFERENCES booking_slots(slot_id),
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  student_id TEXT NOT NULL REFERENCES users(user_id),
  reserved_at_utc TEXT NOT NULL,
  released_at_utc TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
-- 二重予約を防ぐ本体。解除されていない予約は、1 枠に 1 件、1 Attempt に 1 件まで。
CREATE UNIQUE INDEX IF NOT EXISTS booking_reservations_one_per_slot
  ON booking_reservations(slot_id) WHERE released_at_utc IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS booking_reservations_one_per_attempt
  ON booking_reservations(attempt_id) WHERE released_at_utc IS NULL;
