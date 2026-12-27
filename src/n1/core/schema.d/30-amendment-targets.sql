-- L5：RubricAmendment の承認時に固定する再計算の対象（interfaces §9.14）。
-- 承認と同じ取引で、承認時の計画（RecalcPlan）の対象を1答案1行で書く。追記のみ。
-- 再計算・進捗確認・通知はこの集合だけを使う（承認後に予測を出した答案は含めない）。
CREATE TABLE IF NOT EXISTS rubric_amendment_targets (
  amendment_id TEXT NOT NULL REFERENCES rubric_amendments(amendment_id),
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  state TEXT NOT NULL,
  m5_old_json TEXT NOT NULL,
  m5_new_json TEXT NOT NULL,
  changed INTEGER NOT NULL CHECK (changed IN (0, 1)),
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (amendment_id, attempt_id)
);
