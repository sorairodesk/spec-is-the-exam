-- interfaces.md §6。既存行の UPDATE は attempts の state/revision だけ（下の例外を除く）。
-- 追記のみの保護トリガは n1.core.db が全表に付ける。全表に created_at_utc。

CREATE TABLE IF NOT EXISTS users (
  user_id TEXT PRIMARY KEY CHECK (user_id <> ''),
  display_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('student','professor')),
  auth_kind TEXT NOT NULL CHECK (auth_kind IN ('demo','google')),
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS courses (
  course_id TEXT PRIMARY KEY CHECK (course_id <> ''),
  title TEXT NOT NULL,
  class_size_frozen INTEGER,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS enrollments (
  course_id TEXT NOT NULL REFERENCES courses(course_id),
  user_id TEXT NOT NULL REFERENCES users(user_id),
  role TEXT NOT NULL CHECK (role IN ('student','professor')),
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (course_id, user_id)
);

-- approved_by / approved_at_utc だけは未承認の行に一度だけ書ける（manifest.approve）。
CREATE TABLE IF NOT EXISTS exam_versions (
  exam_version_id TEXT PRIMARY KEY CHECK (exam_version_id <> ''),
  course_id TEXT NOT NULL REFERENCES courses(course_id),
  manifest_schema TEXT NOT NULL,
  manifest_sha256 TEXT NOT NULL,
  manifest_json TEXT NOT NULL,
  approved_by TEXT,
  approved_at_utc TEXT,
  selected_card TEXT NOT NULL CHECK (selected_card IN ('C2','C1','C6','C7')),
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS attempts (
  attempt_id TEXT PRIMARY KEY CHECK (attempt_id <> ''),
  course_id TEXT NOT NULL REFERENCES courses(course_id),
  exam_version_id TEXT NOT NULL REFERENCES exam_versions(exam_version_id),
  student_id TEXT NOT NULL REFERENCES users(user_id),
  state TEXT NOT NULL CHECK (state IN ('DRAFT','AUTHORING','FROZEN','CHANGE_OPEN','REVISING','PREDICTING','ORAL_PENDING','READY','FINAL')),
  revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
  deadline_utc TEXT,
  accommodation_json TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS snapshots (
  snapshot_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  phase TEXT NOT NULL CHECK (phase IN ('DRAFT0','P1','P2')),
  spec_sha TEXT,
  code_sha TEXT,
  student_test_sha TEXT,
  parent_snapshot_id TEXT REFERENCES snapshots(snapshot_id),
  git_ref TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  UNIQUE (attempt_id, phase)
);

CREATE TABLE IF NOT EXISTS decisions (
  decision_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  phase TEXT NOT NULL,
  reason TEXT,
  requirement_refs TEXT,
  rejected_alternative TEXT,
  cost TEXT,
  server_time_utc TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS gate_runs (
  gate_run_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  snapshot_id TEXT NOT NULL REFERENCES snapshots(snapshot_id),
  ruleset_version TEXT NOT NULL,
  dictionary_version TEXT NOT NULL,
  result_json TEXT NOT NULL,
  format_rate_num INTEGER,
  format_rate_den INTEGER,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS generation_artifacts (
  artifact_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  snapshot_id TEXT REFERENCES snapshots(snapshot_id),
  provider TEXT NOT NULL,
  artifact_sha TEXT NOT NULL,
  is_replay INTEGER NOT NULL CHECK (is_replay IN (0,1)),
  request_id TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  exam_version_id TEXT NOT NULL REFERENCES exam_versions(exam_version_id),
  attempt_id TEXT REFERENCES attempts(attempt_id),
  snapshot_id TEXT REFERENCES snapshots(snapshot_id),
  -- 何のための Run か（interfaces §9.6）。既存の DB には db.py の _migrate が足す
  purpose TEXT NOT NULL CHECK (purpose IN ('p1_contract','p2_contract','f2p','p2p','mutation')),
  phase TEXT CHECK (phase IS NULL OR phase IN ('P1','P2')),
  contract_tests_sha TEXT,
  scorer_commit TEXT,
  image_digest TEXT,
  ruleset_version TEXT,
  dictionary_version TEXT,
  answer_key_version TEXT,
  fixture_id TEXT,
  limits_id TEXT,
  status TEXT NOT NULL CHECK (status IN ('ok','infra_error')),
  result_json TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS runs_snapshot_purpose ON runs(snapshot_id, purpose);

CREATE TABLE IF NOT EXISTS run_cases (
  run_id TEXT NOT NULL REFERENCES runs(run_id),
  case_id TEXT NOT NULL,
  outcome TEXT NOT NULL,
  verdict TEXT,
  observation_json TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (run_id, case_id)
);

CREATE TABLE IF NOT EXISTS change_releases (
  change_release_id TEXT PRIMARY KEY,
  exam_version_id TEXT NOT NULL REFERENCES exam_versions(exam_version_id),
  card TEXT NOT NULL CHECK (card IN ('C2','C1','C6','C7')),
  released_by TEXT NOT NULL,
  released_at_utc TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS change_views (
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  change_release_id TEXT NOT NULL REFERENCES change_releases(change_release_id),
  first_viewed_at_utc TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (attempt_id, change_release_id)
);

CREATE TABLE IF NOT EXISTS predictions (
  prediction_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  change_release_id TEXT NOT NULL REFERENCES change_releases(change_release_id),
  change_set_json TEXT NOT NULL,
  keep_set_json TEXT NOT NULL,
  reasons_json TEXT,
  answer_key_version TEXT,
  submitted_at_utc TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS change_tickets (
  ticket_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  change_release_id TEXT NOT NULL REFERENCES change_releases(change_release_id),
  parent_p1_sha TEXT,
  variant TEXT,
  invariant TEXT,
  affected_json TEXT,
  options_json TEXT,
  recommendation TEXT,
  cost TEXT,
  student_decision TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- superseded_by だけは NULL から一度だけ書ける（再出題で旧 Quiz を置き換えるとき）。
CREATE TABLE IF NOT EXISTS quizzes (
  quiz_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  p2_snapshot_id TEXT REFERENCES snapshots(snapshot_id),
  slot INTEGER NOT NULL CHECK (slot IN (1,2)),
  source TEXT NOT NULL CHECK (source IN ('student_revision','reference')),
  fallback_reason TEXT,
  template_id TEXT,
  ac_id TEXT,
  problem_sha TEXT,
  -- 学生に見せる問題の本体（正準 JSON）。鍵は入れない（設計 §5。鍵は quiz_keys）。
  problem_json TEXT NOT NULL,
  original_run_id TEXT,
  mutant_run_id TEXT,
  key_ref TEXT,
  superseded_by TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS quiz_keys (
  quiz_id TEXT PRIMARY KEY REFERENCES quizzes(quiz_id),
  answer_key_json TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS quiz_answers (
  answer_id TEXT PRIMARY KEY,
  quiz_id TEXT NOT NULL REFERENCES quizzes(quiz_id),
  q1 TEXT,
  q2_json TEXT,
  q3_json TEXT,
  q4_text TEXT,
  submitted_at_utc TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- 点の訂正は seq を 1 つ進めた行の追記で行い、上書きしない。(quiz_id, answer_id) の最大の seq が現行。
CREATE TABLE IF NOT EXISTS quiz_scores (
  quiz_id TEXT NOT NULL REFERENCES quizzes(quiz_id),
  answer_id TEXT NOT NULL REFERENCES quiz_answers(answer_id),
  seq INTEGER NOT NULL CHECK (seq >= 1),
  q1 INTEGER CHECK (q1 IN (0,1)),
  q2 INTEGER CHECK (q2 IN (0,1)),
  q3 INTEGER CHECK (q3 IN (0,1)),
  q4_mech TEXT,
  q4_effect TEXT CHECK (q4_effect IN ('0','0.5','1','pending')),
  scored_by TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (quiz_id, answer_id, seq)
);

CREATE TABLE IF NOT EXISTS orals (
  oral_id TEXT PRIMARY KEY,
  evidence_key_json TEXT NOT NULL,
  question_id TEXT,
  clause_id TEXT,
  question_variant_id TEXT,
  target_spec_sha TEXT,
  target_code_sha TEXT,
  target_student_test_sha TEXT,
  examiner_id TEXT,
  assessed_at_utc TEXT,
  score_num INTEGER,
  score_den INTEGER,
  note TEXT,
  mode TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS grades (
  grade_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  evidence_key_json TEXT NOT NULL,
  p1_run_id TEXT,
  p2_run_id TEXT,
  answer_key_version TEXT,
  amendment_id TEXT,
  components_json TEXT NOT NULL,
  state TEXT NOT NULL,
  finalized_by TEXT,
  finalized_at_utc TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- 設計 §3.1: RubricAmendment(amendment_id, parent_key_version, item_id, old/new acceptance,
-- reason, approved_by, approved_at, sha256)
CREATE TABLE IF NOT EXISTS rubric_amendments (
  amendment_id TEXT PRIMARY KEY,
  exam_version_id TEXT REFERENCES exam_versions(exam_version_id),
  parent_key_version TEXT NOT NULL,
  item_id TEXT NOT NULL,
  old_acceptance_json TEXT NOT NULL,
  new_acceptance_json TEXT NOT NULL,
  reason TEXT NOT NULL,
  approved_by TEXT NOT NULL,
  approved_at_utc TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS m8_results (
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  grade_id TEXT NOT NULL REFERENCES grades(grade_id),
  format_gap_json TEXT,
  delta_json TEXT,
  source TEXT,
  fallback_reason TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (attempt_id, grade_id)
);

CREATE TABLE IF NOT EXISTS m9_batches (
  batch_id TEXT PRIMARY KEY,
  exam_version_id TEXT NOT NULL REFERENCES exam_versions(exam_version_id),
  cutoff_jst TEXT NOT NULL,
  seed_ref TEXT,
  population_json TEXT,
  selected_json TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS m9_classifications (
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  batch_id TEXT NOT NULL REFERENCES m9_batches(batch_id),
  category TEXT NOT NULL CHECK (category IN ('flag','sample_pool','excluded')),
  reason TEXT,
  ready_at_utc TEXT,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (attempt_id, batch_id)
);

CREATE TABLE IF NOT EXISTS m9_seeds (
  exam_version_id TEXT PRIMARY KEY REFERENCES exam_versions(exam_version_id),
  seed TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS audit_events (
  event_id TEXT PRIMARY KEY,
  actor_id TEXT,
  action TEXT NOT NULL,
  target TEXT,
  payload_json TEXT,
  server_time_utc TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS idempotency (
  scope TEXT NOT NULL,
  request_id TEXT NOT NULL CHECK (request_id <> ''),
  body_sha TEXT NOT NULL,
  response_json TEXT NOT NULL,
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (scope, request_id)
);

CREATE INDEX IF NOT EXISTS idx_attempts_course ON attempts(course_id);
CREATE INDEX IF NOT EXISTS idx_attempts_student ON attempts(student_id);
CREATE INDEX IF NOT EXISTS idx_snapshots_attempt ON snapshots(attempt_id);
CREATE INDEX IF NOT EXISTS idx_audit_target ON audit_events(target);

-- attempts: state と revision 以外の列の更新、および削除を拒否する。
CREATE TRIGGER IF NOT EXISTS attempts_no_delete BEFORE DELETE ON attempts
BEGIN
  SELECT RAISE(ABORT, 'attempts は削除できない');
END;

CREATE TRIGGER IF NOT EXISTS attempts_update_guard BEFORE UPDATE ON attempts
WHEN NEW.attempt_id IS NOT OLD.attempt_id
  OR NEW.course_id IS NOT OLD.course_id
  OR NEW.exam_version_id IS NOT OLD.exam_version_id
  OR NEW.student_id IS NOT OLD.student_id
  OR NEW.deadline_utc IS NOT OLD.deadline_utc
  OR NEW.accommodation_json IS NOT OLD.accommodation_json
  OR NEW.created_at_utc IS NOT OLD.created_at_utc
BEGIN
  SELECT RAISE(ABORT, 'attempts は state と revision だけ更新できる');
END;

-- exam_versions: 未承認の行に承認メタデータを一度だけ書ける。
-- 承認と同じ UPDATE に限り、manifest_json と manifest_sha256 を一度だけ書き換えられる
-- （path:materials/... の immutable_ref を git:<commit>:materials/... に固定するため。interfaces §9.2）。
-- 書き換えの中身（ref の固定だけであること）は manifest.approve が検証する。
CREATE TRIGGER IF NOT EXISTS exam_versions_no_delete BEFORE DELETE ON exam_versions
BEGIN
  SELECT RAISE(ABORT, 'exam_versions は削除できない');
END;

CREATE TRIGGER IF NOT EXISTS exam_versions_update_guard BEFORE UPDATE ON exam_versions
WHEN OLD.approved_by IS NOT NULL
  OR NEW.approved_by IS NULL
  OR NEW.approved_at_utc IS NULL
  OR NEW.exam_version_id IS NOT OLD.exam_version_id
  OR NEW.course_id IS NOT OLD.course_id
  OR NEW.manifest_schema IS NOT OLD.manifest_schema
  OR NEW.selected_card IS NOT OLD.selected_card
  OR NEW.created_at_utc IS NOT OLD.created_at_utc
BEGIN
  SELECT RAISE(ABORT, 'exam_versions は未承認の行の承認メタデータだけ一度書ける');
END;

-- quizzes: superseded_by だけ NULL から一度だけ書ける。
CREATE TRIGGER IF NOT EXISTS quizzes_no_delete BEFORE DELETE ON quizzes
BEGIN
  SELECT RAISE(ABORT, 'quizzes は削除できない');
END;

CREATE TRIGGER IF NOT EXISTS quizzes_update_guard BEFORE UPDATE ON quizzes
WHEN OLD.superseded_by IS NOT NULL
  OR NEW.superseded_by IS NULL
  OR NEW.quiz_id IS NOT OLD.quiz_id
  OR NEW.attempt_id IS NOT OLD.attempt_id
  OR NEW.p2_snapshot_id IS NOT OLD.p2_snapshot_id
  OR NEW.slot IS NOT OLD.slot
  OR NEW.source IS NOT OLD.source
  OR NEW.fallback_reason IS NOT OLD.fallback_reason
  OR NEW.template_id IS NOT OLD.template_id
  OR NEW.ac_id IS NOT OLD.ac_id
  OR NEW.problem_sha IS NOT OLD.problem_sha
  OR NEW.problem_json IS NOT OLD.problem_json
  OR NEW.original_run_id IS NOT OLD.original_run_id
  OR NEW.mutant_run_id IS NOT OLD.mutant_run_id
  OR NEW.key_ref IS NOT OLD.key_ref
  OR NEW.created_at_utc IS NOT OLD.created_at_utc
BEGIN
  SELECT RAISE(ABORT, 'quizzes は superseded_by だけ一度書ける');
END;
