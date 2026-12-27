# 層間インタフェース v1.2（Opus アセンブラ、2026-12-22 Day 1。v1.1 は §8、v1.2 は §9）

層の間で共有する形式を固定する。L1 は §1〜§6・§8 を `src/n1/contracts/` と `src/n1/core/schema.sql` にそのまま実装する。ほかの層はこの形式に従い、勝手に変えない。変更はアセンブラだけが行い、版を上げて `STATUS.md` のログに理由を書く。設計 v1.2.1 と食い違えば設計が優先する。

表記：`str` などは Python の型。日付は `datetime.date`、保存と JSON では `YYYY-MM-DD`。時刻は UTC の ISO 8601（`...Z`）で保存し、表示だけ JST にする。ID はすべて空でない文字列。

## 0. 版の識別子

| 名前 | 値（Day 1） | 持ち主 |
|---|---|---|
| `spec_schema` | `n1.spec/v1` | 本書 §2 |
| `case_schema` | `n1.case/v1` | 本書 §3 |
| `run_schema` | `n1.run/v1` | 本書 §4 |
| `ruleset_version` | `F-2026.12.22-1` | L0 が `materials/rules/ruleset.json` で定める |
| `dictionary_version` | `D-2026.12.22-1` | L0 が `materials/rules/ambiguity-dict.json` で定める |
| `answer_key_version` | `K-2026.12.22-1` | L0 |
| `manifest_schema` | `n1.manifest/v1` | 本書 §5 |

## 1. 正規 JSON（canonical JSON）

マニフェスト、証拠、ハッシュの対象はすべて次の規則で直列化してから SHA-256 をとる（設計 §3.1）。

- UTF-8、キーは Unicode コードポイント順に並べる、区切りは `,` と `:`（空白なし）、末尾に改行を付けない、文字列中の改行は LF。
- 数は整数か、有理数を `{"num": <int>, "den": <int>}`（既約、den>0）で表す。浮動小数点数を書かない（float は正規 JSON に入れると `ValueError`）。
- `None` は `null`。タプルは配列。`date` は `"YYYY-MM-DD"` の文字列。
- 実装は `n1.core.canonical.dumps(obj) -> bytes` と `n1.core.canonical.sha256(obj) -> str`（16進小文字64桁）。L0 の資産ハッシュも同じ関数の仕様で計算する（L0 は `src/` を読まないため、`materials/tools/canonical.py` に同じ規則の小さな実装を置いてよい。L7 が両者の一致を検収する）。

## 2. 仕様文書（学生の答案）`n1.spec/v1`

学生の仕様は1つの JSON 文書（`spec.json`）として保存する。画面は5欄のエディタで、構造化した部分（要件・AC・用語・対応表）は欄の中の表として入力させる。G1 の holdout と L0 の開発 fixture もこの形式で書く。

```json
{
  "schema": "n1.spec/v1",
  "fields": {
    "purpose": "目的の本文",
    "io": "公開 I/O の本文",
    "classes": "クラスと責務の本文",
    "acceptance": "受け入れ条件の前置きの本文（空でよい）",
    "tradeoffs": "トレードオフの本文"
  },
  "out_of_scope": ["作らない範囲の具体例（トレードオフ欄の一部。M11）"],
  "requirements": [
    {"id": "R3", "text": "...", "stability": "stable|volatile|unclassified", "ops": ["borrow", "due_date"]}
  ],
  "acceptance_criteria": [
    {
      "id": "A2",
      "requirements": ["R3"],
      "text": "WHEN 新規に貸し出す THE SYSTEM SHALL 期限を貸出日＋21日にする",
      "form": "ears|free",
      "op": "borrow|return_book|due_date|active_loans|init_library|null",
      "io_ref": "io 欄で定義した I/O の ID か null",
      "error_tag": "ZeroPeriod など例外名か null",
      "given": {"自由な構造化前提": "..."},
      "input": {"自由な構造化入力": "..."},
      "expected": {"自由な構造化期待": "..."}
    }
  ],
  "io_defs": [{"id": "IO-borrow", "op": "borrow", "types": "...", "range": "...", "boundary_examples": ["..."]}],
  "terms": [{"id": "T-loan", "name": "貸出", "aliases": ["Loan"]}],
  "classes_def": [{"id": "C-policy", "name": "LoanPolicy", "responsibility": "..."}],
  "trace": [{"requirement": "R3", "ac": "A2", "symbol": "library_submission.due_date", "test_id": "T_due_new"}],
  "tradeoff_items": [{"choice": "...", "alternatives": ["..."], "cost": "..."}],
  "revision": {"parent_spec_sha": null, "note": ""}
}
```

- 欄（`fields` の5キー）は増やさない（設計 §4）。`out_of_scope` と `tradeoff_items` はトレードオフ欄の中の表、`io_defs` は I/O 欄、`classes_def`・`terms` はクラスと責務の欄、`requirements`・`acceptance_criteria`・`trace` は受け入れ条件の欄の表として画面に出す。
- 位置：`{"path": "fields.purpose" | "requirements[R3].text" | "acceptance_criteria[A2].text" | ..., "start": int, "end": int}`。`start`/`end` は元の文字列（正規化前）のコードポイント位置。F06 は NFKC・LF で照合し、位置は元の文へ戻す。
- 文書の SHA は §1 の正規 JSON の SHA-256（`spec_sha`）。

## 3. 契約ケースの台本 `n1.case/v1`

F2P／P2P・G4・変異の YES/NO 入力は、すべてこの台本で書く。**台本（worker に渡す側）と期待値（監督側だけが持つ側）を別ファイルに分ける**（P2-2）。

台本（`materials/cases/<suite>/<case_id>.case.json`）：

```json
{
  "schema": "n1.case/v1",
  "case_id": "C2-F2P-01",
  "purpose": "F2P|P2P|G4|MUT_YES|MUT_NO|MUT_WITNESS",
  "card": "C2|C1|C6|null",
  "ac_ids": ["A2"],
  "steps": [
    {"call": "init_library", "args": {"copies": [{"copy_id": "B01", "period_days": null}], "borrowers": ["U1"], "initial_loans": []}, "bind": "S"},
    {"call": "borrow", "args": {"state": "$S", "copy_id": "B01", "borrower_id": "U1", "on": "2026-12-01"}, "bind": "L1"},
    {"call": "due_date", "args": {"state": "$S", "loan_id": "$L1.loan_id"}}
  ]
}
```

- `call` は §2.1 の5関数だけ。引数の `"YYYY-MM-DD"` は worker 内で `date` に、`copies` の要素は `CopySpec`、`initial_loans` の要素は `LoanRecord` に変換する（変換は台本の `args` の位置で決まり、推測しない）。
- `"$X"` は前の step の `bind` の値、`"$X.field"` はその属性。ID をハードコードしない（設計 §2.1）。
- 型の誤りを試す入力は `{"$raw": <JSON値>}` で包み、変換せずそのまま渡す（例：`{"$raw": "2026-12-01"}` を `on` に渡す）。

期待値（`materials/expected/cases/<suite>/<case_id>.expected.json`、worker に渡さない）：

```json
{
  "case_id": "C2-F2P-01",
  "answer_key_version": "K-2026.12.22-1",
  "steps": [
    {"kind": "state"},
    {"kind": "return", "value": {"type": "LoanRecord", "loan_id": "$new:L1", "copy_id": "B01", "borrower_id": "U1", "borrowed_on": "2026-12-01", "due_on": "2026-12-22"}},
    {"kind": "return", "value": "2026-12-22"}
  ]
}
```

- `kind`：`state`（`LibraryState` を返した。中身は見ない）、`return`（正規化した戻り値が一致）、`raise`（`"exception": "ZeroPeriod"`。型だけ比較し、メッセージは比較しない）。
- 戻り値の正規化：`LoanRecord`・`ReturnReceipt` は `{"type": ..., フィールド}`、`date` は文字列、タプルは配列。貸出 ID は `"$new:<bind>"`（この step で初めて出た新しい ID。既存の ID と衝突しないことも検査する）か `"$<bind>.loan_id"`（前に出た ID と同じ）で書く。
- 状態の観測（「登録0件」など）は、台本に `active_loans` の step を足して表す。

## 4. Run の構造化結果 `n1.run/v1`

L2 の監督が返し、`runs`・`run_cases` 表に保存する。学生コードの stdout/stderr は観測値として別に保存し、判定に使わない（設計 §3.2）。

```python
@dataclass(frozen=True)
class StepObservation:
    index: int
    kind: Literal["state", "return", "raise"]
    value: Any | None          # §3 の正規化済み JSON。raise のときは None
    exception: str | None      # 例外クラス名（library_contract の名前、それ以外は "OtherException:<名前>"）

@dataclass(frozen=True)
class CaseResult:
    case_id: str
    request_nonce: str         # 監督がケースごとに発行する一回限りの識別子
    outcome: Literal["completed", "case_timeout", "case_memory", "case_output_limit", "malformed", "missing"]
    steps: tuple[StepObservation, ...]
    stdout_ref: str | None     # 上限まで切った生出力の保存先（判定には使わない）
    stderr_ref: str | None
    wall_ms: int

@dataclass(frozen=True)
class RunResult:
    run_id: str
    schema: str                # "n1.run/v1"
    status: Literal["ok", "infra_error"]   # infra_error＝起動失敗・ホスト障害・監督の異常（P2-6）
    infra_reason: str | None
    image_digest: str
    limits_id: str
    cases: tuple[CaseResult, ...]
    started_at_utc: str
    ended_at_utc: str
    supervisor_log_ref: str
```

- ケースごとの資源超過・時間切れは `outcome` で表し、`status` は `ok` のままにする。`infra_error` は worker 全体の起動失敗・ホスト障害・監督の異常のときだけ（P2-6。12/23 22:00 に利用者が承認し、§5.1 に追記した）。
- `malformed`：構造化チャネルの形式違反・nonce 不一致・重複。`missing`：結果が来なかった。どちらも判定は「無効」（不合格でも合格でもない）。
- 比較（期待値との照合）は監督側の `n1.runner.compare(case_expected, case_result) -> CaseVerdict` で行う。`CaseVerdict = {"case_id", "verdict": "pass|fail|invalid", "diff": [...]}`。
- F2P/P2P の分類：`n1.runner.classify(p1: CaseVerdict, p2: CaseVerdict, purpose) -> str`。F2P は `achieved`（fail→pass）、`already_satisfied`（pass→pass）、`not_achieved`（→fail）。P2P は `kept`（pass→pass）、`new_regression`（pass→fail）、`inherited_defect`（fail→fail）、`fixed_existing`（fail→pass）。どちらかが `invalid` なら `undetermined`（設計 §5）。

## 5. マニフェスト `n1.manifest/v1`

```json
{
  "manifest_schema": "n1.manifest/v1",
  "entries": [
    {"item_id": "contract/library_contract.py", "version": "1", "immutable_ref": "git:<commit>:materials/library_contract.py", "sha256": "...", "visibility": "public|staff"}
  ],
  "rules": {"ruleset_version": "...", "dictionary_version": "...", "m8_format_rule_ids": ["F01", "..."], "m8_threshold_points": 30, "delta_flag_low": -30, "delta_note_high": 20},
  "m9": {"algorithm": "python-random.Random.sample", "python_version": "3.12", "min_k": 2, "rate": {"num": 1, "den": 20}, "order": "attempt_id_asc", "later_batch_rule": "P2-7 で確定"},
  "grading": {"p1": 40, "p2": 60, "rounding": "display_half_up_2"},
  "runner": {"image_digest": "...", "limits_id": "...", "scorer_commit": "..."}
}
```

- `manifest_sha256` は `entries`・`rules`・`m9`・`grading`・`runner` を含む本体の正規 JSON の SHA。承認メタデータ（`approved_by`・`approved_at_utc`）は外枠で、ハッシュに入れない（設計 §3.1）。
- `visibility: staff` の資産は、学生向けの API・HTML・生成プロンプトに出さない。低エントロピーの非公開鍵のハッシュも学生に渡さない。

## 6. DB スキーマ（SQLite）

L1 が `src/n1/core/schema.sql` に実装する。既存行の UPDATE は `attempts.state/revision` と現行ポインタだけ。それ以外は追記のみ（訂正は新しい行）。全表に `created_at_utc`。

| 表 | 主な列 |
|---|---|
| `users` | `user_id` PK, `display_name`, `role`（student/professor）, `auth_kind`（demo/google） |
| `courses` | `course_id` PK, `title`, `class_size_frozen` |
| `enrollments` | `course_id`, `user_id`, `role` |
| `exam_versions` | `exam_version_id` PK, `course_id`, `manifest_schema`, `manifest_sha256`, `manifest_json`, `approved_by`, `approved_at_utc`, `selected_card`（C2/C1/C6） |
| `attempts` | `attempt_id` PK, `course_id`, `exam_version_id`, `student_id`, `state`, `revision`, `deadline_utc`, `accommodation_json`（非公開） |
| `snapshots` | `snapshot_id` PK, `attempt_id`, `phase`（DRAFT0/P1/P2）, `spec_sha`, `code_sha`, `student_test_sha`, `parent_snapshot_id`, `git_ref` |
| `decisions` | `decision_id` PK, `attempt_id`, `phase`, `reason`, `requirement_refs`, `rejected_alternative`, `cost`, `server_time_utc` |
| `gate_runs` | `gate_run_id` PK, `attempt_id`, `snapshot_id`, `ruleset_version`, `dictionary_version`, `result_json`, `format_rate_num`, `format_rate_den` |
| `generation_artifacts` | `artifact_id` PK, `attempt_id`, `snapshot_id`, `provider`（replay/…）, `artifact_sha`, `is_replay`, `request_id` |
| `runs` | `run_id` PK, `exam_version_id`, `attempt_id`, `snapshot_id`, `contract_tests_sha`, `scorer_commit`, `image_digest`, `ruleset_version`, `dictionary_version`, `answer_key_version`, `fixture_id`, `limits_id`, `status`, `result_json` |
| `run_cases` | `run_id`, `case_id`, `outcome`, `verdict`, `observation_json` |
| `change_releases` | `change_release_id` PK, `exam_version_id`, `card`, `released_by`, `released_at_utc` |
| `change_views` | `attempt_id`, `change_release_id`, `first_viewed_at_utc`（初回だけ） |
| `predictions` | `prediction_id` PK, `attempt_id`, `change_release_id`, `change_set_json`, `keep_set_json`, `reasons_json`, `answer_key_version`, `submitted_at_utc` |
| `change_tickets` | `ticket_id` PK, `attempt_id`, `change_release_id`, `parent_p1_sha`, `variant`, `invariant`, `affected_json`, `options_json`（3案）, `recommendation`, `cost`, `student_decision` |
| `quizzes` | `quiz_id` PK, `attempt_id`, `p2_snapshot_id`, `slot`（1/2。YES/NO を学生に出さない）, `source`（student_revision/reference）, `fallback_reason`, `template_id`, `ac_id`, `problem_sha`, `original_run_id`, `mutant_run_id`, `key_ref`, `superseded_by` |
| `quiz_keys` | `quiz_id`, `answer_key_json`（staff のみ） |
| `quiz_answers` | `answer_id` PK, `quiz_id`, `q1`, `q2_json`, `q3_json`, `q4_text`, `submitted_at_utc` |
| `quiz_scores` | `quiz_id`, `answer_id`, `q1`, `q2`, `q3`（0/1）, `q4_mech`, `q4_effect`（0/0.5/1 か pending）, `scored_by` |
| `orals` | `oral_id` PK, `evidence_key_json`, `question_id`, `clause_id`, `question_variant_id`, `target_spec_sha`, `target_code_sha`, `target_student_test_sha`, `examiner_id`, `assessed_at_utc`, `score_num`, `score_den`, `note`, `mode` |
| `grades` | `grade_id` PK, `attempt_id`, `evidence_key_json`, `p1_run_id`, `p2_run_id`, `answer_key_version`, `amendment_id`, `components_json`（枠ごとの有理数）, `state`, `finalized_by`, `finalized_at_utc` |
| `rubric_amendments` | 設計 §3.1 の列すべて |
| `m8_results` | `attempt_id`, `grade_id`, `format_gap_json`, `delta_json`, `source`, `fallback_reason` |
| `m9_batches` | `batch_id` PK, `exam_version_id`, `cutoff_jst`, `seed_ref`, `population_json`, `selected_json` |
| `m9_classifications` | `attempt_id`, `batch_id`, `category`（flag/sample_pool/excluded）, `reason`, `ready_at_utc` |
| `m9_seeds` | `exam_version_id` PK, `seed`（初回締切後に一度だけ） |
| `audit_events` | `event_id` PK, `actor_id`, `action`, `target`, `payload_json`, `server_time_utc` |
| `idempotency` | `scope`（attempt_id）, `request_id`, `body_sha`, `response_json`（再送は同じ応答、本文違いは 409） |

`EvidenceKey`（設計 §6.1）：`(course_id, exam_version_id, manifest_sha, attempt_id, p1_snapshot_id, p2_snapshot_id, change_release_id)`。`n1.contracts.EvidenceKey` として frozen dataclass で持つ。

## 7. 内部 API（Python）

層の境界は次の関数だけを通す。引数・戻り値は `n1.contracts` の型。DB 接続は `n1.core.db.connect()` が返すものを渡す。

### L1 `n1.core`
- `canonical.dumps(obj) -> bytes`、`canonical.sha256(obj) -> str`
- `evidence.put_blob(data: bytes) -> str`、`evidence.put_tree(files: dict[str, bytes]) -> str`（tree SHA）、`evidence.commit(attempt_id, tree_sha, parent: str | None, message) -> str`、`evidence.read(ref, path) -> bytes`。index を使わない（`git hash-object -w`・`mktree`・`commit-tree`・`update-ref` で、ref は `refs/attempts/<attempt_id>/<phase>`）。
- `attempts.transition(conn, attempt_id, *, to_state, expected_revision, request_id, body_sha, actor_id, effects) -> Attempt`。`effects` は同じ取引で書く行の一覧。状態違反 `StateConflict`（409）、版競合 `RevisionConflict`（409）、本文違いの再送 `IdempotencyConflict`（409）、非所有 `Forbidden`（403）、入力不正 `InvalidRequest`（422）。
- 状態：`DRAFT, AUTHORING, FROZEN, CHANGE_OPEN, REVISING, PREDICTING, ORAL_PENDING, READY, FINAL`（設計 §3.2）。
- `manifest.build(entries, rules, m9, grading, runner) -> dict`、`manifest.verify(manifest, resolver) -> list[Problem]`、`manifest.approve(conn, exam_version_id, approver) -> ExamVersion`。

### L2 `n1.runner`
- `run_cases(*, code_files: dict[str, bytes], case_scripts: list[dict], limits_id: str, run_meta: RunMeta) -> RunResult`（worker 1つ＝Run 1つ、ケースごとに子プロセス）
- `compare(expected: dict, result: CaseResult) -> CaseVerdict`、`classify(p1, p2, purpose) -> str`
- `limits.get(limits_id) -> Limits`（Day 1 実測後に `L-2026.12.22-1` を固定）

### L3 `n1.specgate`・`n1.generation`
- `parse(spec_json: dict) -> SpecDoc`、`run_gate(spec: SpecDoc, *, phase, ruleset_version, dictionary_version) -> GateResult`
- `GateResult = {"rules": [{"rule_id", "status": "pass|missing|flag|na", "locations", "evidence", "suggestion"}], "ruleset_version", "dictionary_version", "format_rate": {"num","den"} | null}`。総合評点は返さない（M7）。
- `matrix(spec: SpecDoc, code_files, test_files, ledger) -> Matrix`（M3。セルは `linked|partial|missing_requirement|unspecified_implementation|unknown`）
- `GenerationProvider.generate(spec_json, *, attempt_id, phase, request_id) -> GenerationArtifact`。Day 1〜の既定は `ReplayProvider`（保存済み生成物を返し、`is_replay=True` を画面に出す）。生成の許可は AUTHORING／REVISING だけ（M2）。

### L4 `n1.change`・`n1.mutation`
- `release(conn, exam_version_id, actor) -> ChangeRelease`、`record_view(conn, attempt_id)`
- `score_prediction(selected_change, selected_keep, key_change, key_keep) -> (Fraction, Fraction)`（設計 §5 の Jaccard 式、各5点）
- `build_quiz_pair(p2_code_files, template, *, runner) -> QuizPair | FallbackDecision`（ペア単位で採用か参照へ切替。`fallback_reason ∈ {p2_contract_fail, ast_unmatched, witness_fail}`。worker の `infra_error` は理由にせず準備保留。学生の原版が YES/NO 入力でケース単位の時間・メモリ上限を超えたら `p2_contract_fail`＝12/23 22:00 の利用者の決定）
- AST 変換は4種：`boundary`（比較演算子・定数の境界）、`initial_value`（定数・既定値）、`order`（並べ替えの向き）、`exception`（例外の送出を成功に）（P2-4）。

### L5 `n1.grading`
- 枠の計算は `fractions.Fraction`。表示だけ小数第2位の half-up。
- `m8(evidence_key) -> M8Result`、`m9_classify(conn, exam_version_id, at_utc)`、`m9_draw(conn, batch_id)`、`amend(conn, amendment) -> RecalcPlan`

## 8. HTTP（L1 が土台、各層が自分のルーター）

**v1.1（2026-12-22 10:00 改訂）**：配備先サーバーに `uv`・`pip` がなく、venv の pip はヘッドレス実行の許可外だったため、外部依存を使わない。Python 3.12 の標準ライブラリだけで作る。

- サーバー：標準ライブラリの WSGI（`wsgiref`）。`n1.api.app.make_app(config) -> WSGI callable`。起動は `python3 -m n1.api.serve --data ~/n1-data --port 8765`（threading の WSGI サーバー）。テストは WSGI 関数を直接呼ぶ（`n1.api.testing.Client`）。
- ルーティング：L1 が `n1.api.router.Router`（`@router.get("/attempts/{attempt_id}")` の形、パス引数・JSON 本文・cookie を `Request` に入れ、`Response(status, json|html)` を返す）を作る。各層の `routes_*.py` は `router = Router()` を公開する。
- テンプレート：`string.Template` を包んだ小さなレンダラ `n1.web.render`（自動エスケープ付き）。重い SPA は使わない。
- セッションは `hmac` で署名した cookie。合成デモログインは `/demo/login?role=student|professor`（訪問者ごとに別の合成コース）。
- `src/n1/api/app.py` は `ROUTERS = ["n1.api.routes_spec", "n1.api.routes_change", "n1.api.routes_grading", "n1.api.routes_ui"]` を、存在するものだけ読み込む。
- テストは `unittest`。実行は `python3 tools/run_tests.py <層>`（L1 が作る。`src/` を `sys.path` に入れて `tests/<層>/` を discover する。例：`python3 /abs/path/tools/run_tests.py l1`）。`pyproject.toml` は依存なしのメタデータだけ、`uv.lock` は作らない。
- 状態を変える要求は `X-Request-Id`（冪等キー）と `If-Match: <revision>` を必須にする。応答コード：未認証 401、非所有 403、状態違反・版競合・本文違いの再送 409、入力不正 422（設計 §3.2）。
- 学生向けの応答に、未公開カード・期待値・鍵・他人の成績・YES/NO の区別を入れない。

## 9. v1.2 追認（2026-12-22 Day 1 終業、Day 2 から有効）

Day 1 に L0・L1 が、上の節の曖昧な点を最小の追加で埋めた。アセンブラは次のとおり追認する。上の節と食い違うときは本節を優先する。ここにない拡張は、Day 2 以降も足す前にアセンブラへ報告する。

### 9.1 L1（PR #3）
- DB は追記のみ。ただし例外を2つ認める。`exam_versions` の承認メタデータは未承認の行に一度だけ書ける。`quizzes.superseded_by` は NULL から一度だけ書ける。どちらもトリガーで強制する。
- `snapshots` に `UNIQUE(attempt_id, phase)`。
- `evidence.commit(..., phase=...)`：ref 名 `refs/attempts/<id>/<phase>` に使う。同じ tree・親での再送は同じ commit を返し、違う内容は拒否する。
- `manifest.register(...)` が未承認の行を作り、`manifest.approve(..., resolver=None)` が承認する。
- `attempts.transition(..., effects=[(sql, params), ...], response=None)`：`effects` は状態の更新と同じトランザクションで実行する。`response` は冪等の再送で同じ応答を返すために保存する。
- 正規 JSON の改行：文字列中の改行は JSON のエスケープ `\n` で表す。~~CRLF の自動変換はしない~~ → 直列化の前に CRLF・CR を LF へ直す（§9.2 の補足、11:4x 改訂）。
- ~~デモログインに任意の `course=<course_id>` を足す~~ **撤回（11:4x、自動レビュー PR #3 P0）**：未認証で既存コースの教授になれる。代わりに、デモのロール切替は同じセッションの中だけで認める。`/demo/switch?role=professor|student` は、ログイン済みのセッションが作った合成コースの中でだけロールを切り替える。ほかの訪問者のコースへ入る経路は作らない。
- エラー型に `NotFound`（404）と `Unauthenticated`（401）を足す。
- `rubric_amendments` の列は L1 が設計 §3.1 から決めたものを正とする（`src/n1/core/schema.sql`）。
- 自動レビューの修正（PR #3 head `a27ad67`）の追認：
  - `manifest.approve(..., resolver)` の `resolver` は**必須**（上の `resolver=None` を改める）。承認は、公開範囲・ref・ハッシュ方式・各資産の sha256・必須項目を確かめたうえで、`path:` を `git:<commit>:` に固定する。manifest の書き換えは、承認と同じ UPDATE の中でだけ認める（追記のみの3つ目の例外）。`manifest.GitResolver`・`pin_refs`・`REQUIRED_*` を公開 API に足す。
  - 証拠の書き込みは2段にする。`evidence.make_commit` が ref なしで commit を作り、DB の確定後に `publish_ref` が ref を張る。張れなかった ref は、再送と GET のときに `restore_refs` が DB の記録から張り直す。
  - 冪等の記録は `actor_id` と `operation` を持つ。`find_replay(..., *, actor_id, operation)`。実行者が違えば 403、操作か本文が違えば 409。
  - 遷移ごとに要る証拠は `attempts.EVIDENCE_REQUIREMENTS` を正とする（アセンブラが設計 §3.2 の表と照合した）。欠ければ 409 で、全体を元に戻す。L3〜L5 は自分の遷移の前に、この表の行（`snapshots`・`decisions`・`gate_runs`・`change_releases`・`predictions`・`quizzes`／`quiz_keys`・`quiz_answers`・`quiz_scores`・`orals`）を `effects` か先行の取引で書く。表に足りない証拠があれば、足す前にアセンブラへ報告する。
  - `/demo/login` は呼ぶたびに新しい合成コースを作る。`/demo/switch` はデモ利用者で所属が1つのときだけ使える（それ以外は 403、未ログインは 401）。
  - 鍵ファイルの不備は `SecretKeyError` で起動を止める。
- マニフェストの `item_id` は `materials/` からの相対パスにする（例：`public/library_contract.py`）。§5 の例 `contract/library_contract.py` は改める。

### 9.2 L0（PR #4、固定 commit `dd250d7`）
- p1_contract の台本は `purpose: "P2P"`、`card: null`。
- 表全体にかかる指摘の位置は `{"path": <表>, "start": 0, "end": 0}`。
- `on` が日付でなければ `InvalidDate`。`period_days` が負・bool・int でなければ `InvalidPeriod`（`init_library` で送出）。0 日は旧版・C1・C2 では有効で、C6 だけが `borrow` の時点で `ZeroPeriod` を送出する。
- 例外を送出した `borrow` の `bind` は、後続の手順から参照しない（参照すれば台本の不正 `malformed`）。
- 追加フィールド `x_mutant_steps`・`x_evidence`・`x_hash_basis`・`x_note` を認める。`x_` で始まるフィールドは、読み手が知らなければ無視してよい。
- 資産のハッシュ：G2 の `index.json` が記録する各期待値の sha256 は、ファイルを正準 JSON にしたもののハッシュである（アセンブラが 57件で確認）。**JSON 資産はすべて正準 JSON のハッシュに統一する**（§1 どおり）。浮動小数点数は `{"num","den"}` の有理数へ直す。JSON でない資産（`.py`・`.md`）はファイルのバイト列。方式は `MANIFEST-ASSETS.json` の各項目に `x_hash_basis`（`canonical_json`／`file_bytes`）で書く。
- 正準 JSON の改行（§1・§9.1 の補足）：文字列中の CRLF と CR は、直列化の**前に** LF へ直す。L1 の `n1.core.canonical` と L0 の `materials/tools/canonical.py` は同じ結果を返すこと。
- `immutable_ref` は Day 1 では `path:materials/...`。L1 が ExamVersion に取り込むとき `git:<commit>:materials/...` に置き換える。
- Q2 の射影の定義、Q3 の候補プール、F 規則の判定パラメータ（F02 の 4/5、F08 の文の規則など）は L0 の資産を正とする。
- 自動レビューの修正（固定 commit `97bfbab`、鍵 `K-2026.12.22-2`）の追認：
  - 学生とワーカーに渡す契約は `materials/public/library_contract.py`（`library-contract/2`、C6 の手がかりを除いた版）。L2・L5・L3 はこちらを使う。旧 `materials/library_contract.py` は固定版の記録として残し、新しくは参照しない。
  - 職員だけが読む資産は `materials/staff/` に置く（`rubric-internal.json` など）。マニフェストの `visibility: "staff"` と対応させ、学生向けの API・画面から返さない。
  - P1 契約点の分母は4操作の契約テスト ID（22件）。初期化 `P1-INIT-01..08` は分母に入れない（設計 §2.1・§6）。
  - G2 の判定は `materials/expected/g2/index.v2.json` を使う。`index.json`（固定版）は書き換えない。
  - 追加フィールド `x_visibility`・`x_supersedes`・`x_superseded`・`x_changes`・`x_q4_corrections` を認める。
  - 正準化での CRLF／CR の正規化は、文字列の値だけでなくオブジェクトのキーにも適用する。L1 も同じ扱いにする。

### 9.3 L2（PR #2）
- `src/n1/runner/_types.py` は仮置き。Day 2 に `n1.contracts` の型へ置き換える。
- Day 2 から、ハーネスは Run の終わりに `memory.events` の `oom_kill` と子の CPU 時間（rusage）を構造化チャネルへ出す。監督記録の `cause` はこれを根拠に書き、推定のときは `cause_basis: "inferred"` を付ける。
- 自動レビューの修正（PR #2 head `6682dfb`、上限 `L-2026.12.22-2`）の追認：
  - `compare(..., script=)` を足す。台本の初期貸出の ID と期待値に直書きされた ID を、`$new` の衝突の照合に使う。
  - ケースの進行はハーネスの親（PID 1）が持ち、学生プロセスは一回限りのトークンつきの往復に応答するだけにする。学生が定義した例外は `OtherException:<名前>` で、契約の例外の派生クラスも契約の例外として扱わない。
  - 予期しない非ゼロ終了は `infra_error`、構造化チャネルのスキーマ違反は `malformed`（§4・P2-6 の区別どおり）。

### 9.4 L4（PR #6、head `d259f2b`。12:5x 追認）
- `n1.change` の公開関数：`release(conn, exam_version_id, actor, *, expected_release_count=None, idempotency=None) -> ChangeRelease`、`record_view(conn, attempt_id) -> str`（初回閲覧の時刻。未公開は 409）、`card_for_attempt(conn, attempt_id) -> dict | None`、`submit_prediction(conn, attempt_id, *, change_set, keep_set, reasons, actor_id, request_id, expected_revision, none_change=False, none_keep=False) -> Attempt`、`require_prediction_fixed(conn, attempt_id)`。
- 「なし」は `none_change`／`none_keep` で明示する。空の集合を「なし」と見なさない（設計 §3.2）。理由は ID ごとでも枠全体（`change`・`keep`）でもよく、1つ以上必須。
- 学生向けのカードの項目は `card_id`・`title`・`variant`・`invariant`・`examples`（`input`・`before`・`after`）・`choice_ids`（提示順）・`choice_labels`（番号ごとの公開用の文。§9.25）・`prediction_fixed`。`options` は予測の確定後だけ。影響・維持の AC、適格の内訳は返さない。
- **Part 2 を開く層（L3 の生成・改訂、L4 の変異、L5）は、処理の前に `require_prediction_fixed` を呼ぶ。**
- 型 `ChangeRelease`・`QuizPair`・`FallbackDecision` は当面 L4 が定義する。Day 3 に `n1.contracts` へ移す（L1）。
- 束縛（カードと各 Attempt の P1）は専用の表を作らず、audit の `change.bind` に記録する。
- 公開の If-Match は公開の件数（0 か 1）。HTTP は `POST|GET /exam_versions/{id}/change_release`、`GET /attempts/{id}/change`、`POST|GET /attempts/{id}/prediction`。

### 9.5 L3（PR #7、head `d0e7cf9`）と L2 Day 2（PR #2、head `dd039f2`）。12/22 13:xx 追認
- L3 `n1.specgate`：`parse`、`run_gate`（phase は大小文字を区別しない。ExamVersion と L0 資産の版が違えば 422）、`save_spec(conn, attempt_id, spec_json, *, actor_id, request_id, expected_revision)`（状態と revision を変えない）、`latest_spec(conn, attempt_id) -> dict | None`、`freeze(conn, attempt_id, *, actor_id, request_id, expected_revision, ...) -> Attempt`（仕様・コード・テスト・証拠 Git は省略でき、省略時は保存済み仕様と再生した生成物から作る）。P1 snapshot の `git_ref` は実在する commit で、DB の確定後に `refs/attempts/<id>/P1` を張る。
- L3 `n1.generation`：`default_provider()`、`GenerationArtifact.is_replay`。再生データの形は `n1.replay/v1`（仕様の SHA が一致する件を先に、なければ `default`）。`code_sha`・`student_test_sha` は Git の tree SHA。型 `SpecDoc`・`GenerationArtifact` は当面 L3 が定義する（Day 3 に `n1.contracts` へ）。
- 生成・判断ログ・仕様の保存は、REVISING のとき §9.4 の `require_prediction_fixed` を通す。ゲートのプレビューは記録しない（`gate_runs` は凍結のときだけ）。
- UI からの生成も、L3 の公開関数 `n1.specgate.generate(conn, attempt_id, *, actor_id, request_id, spec_json=None, expected_revision=None, provider=None) -> GenerationArtifact`（PR #9、head `99fd256`）を通して `generation_artifacts` に記録し、ガードを通す。provider を直接呼ばない。HTTP の `POST /attempts/{id}/generate` もこの関数を通す。冪等の operation は `spec.generate`。
- L1 追補（PR #3、head `1d035ea`）：`/demo/login` のコースの ExamVersion は、L0 資産（既定はリポジトリの固定 commit `97bfbab`）を `manifest.approve(resolver=GitResolver)` で正規に承認した版。デモを止めるのは `Config.demo_enabled=False`／`serve.py --no-demo` のときだけ。公開名 `manifest.ref_path`（旧名 `_ref_path` も残す）、`build_from_assets`、`ASSET_LIST_REF`、`GitResolver.preload`・`sha256_of`、`demo.default_repo`、`DemoMaterialsError`。デモのマニフェストの `runner` は仮の値で、L2・L5 の確定後に差し替える。
- 本番の再生データの置き場所は未決。案は `materials/generation/replay/`（L0）。無い間、生成と省略形の `freeze` は 503。
- 仕様の一時保存は当面 audit の `spec.save` の payload に置く。表を足すかは Day 3 に L1 と決める。
- L2：`CaseVerdict`・`RunMeta` は当面 `n1.runner` に置く。`run_cases` は提出物の `library_contract.py` を公式の `materials/public/library_contract.py` で必ず上書きし、その sha256 を監督記録に残す。台本の配列は学生コードへ tuple で渡す（`$raw` は list のまま）。norm は dict を `{"type":"dict","items":[[k,v],...]}`、set・frozenset を `{"type":"set"|"frozenset","items":[...]}`、契約外の dataclass を `OtherType:<名前>` にする。学生プロセスの規約違反と上限外の終了は completed のまま全手順を `OtherException:ProtocolViolation`／`OtherException:ProcessExit`（fail）にし、`malformed`・`missing` は構造化チャネルの破損と監督の異常に限る。worker イメージは `localhost/n1-worker:d2b`（digest `sha256:395c3d55…f4c5`）。

### 9.6 契約実行をアプリの流れにつなぐ（12/22 12:4x 決定。Day 2 ゲートの検収で未接続が分かったため）
設計 §3.2 の AUTHORING → FROZEN は「形式 Run の版を確定」を求める。L2 の `run_suite` はアプリのどこからも呼ばれていなかった。次のように分担する。
- **L1**：`runs` に `purpose TEXT NOT NULL`（`p1_contract`・`p2_contract`・`f2p`・`p2p`・`mutation`）と `phase TEXT`（`P1`・`P2`・null）を足す。`Config.runner_mode ∈ {"podman","fake"}` を足す。dataclass の既定は `fake`（テスト用）、`serve.py` の既定は `podman`、`--runner fake` で切り替える。`EVIDENCE_REQUIREMENTS` の AUTHORING → FROZEN に「P1 snapshot の `runs` 行（`purpose='p1_contract'`、`status` は問わない）」を足す。この要件の commit は L3 の接続と同時に `integration` へ入れる。
- **L2**：`n1.runner.service.contract_run(conn, *, attempt_id, snapshot_id, purpose, runner=None) -> RunRecord`。承認済み ExamVersion のマニフェストから契約ケースと版（`contract_tests_sha`・`limits_id`・イメージ digest など）を取り、snapshot の code の tree を証拠 Git から読み、隔離実行して `runs`・`run_cases` に書く。同じ `(snapshot_id, purpose)` に `status='ok'` の行があればそれを返す（冪等）。直前が `infra_error` なら新しい Run を作り直す（同じ版・同じ入力）。コンテナの実行中は DB の書き込みトランザクションを持たない。`runner=None` なら `Config.runner_mode` に従う。`fake` は `src/n1/runner/fake.py` に置き、`result_json` に `"runner":"fake"` を必ず入れる（画面は再生と同じく偽物であることを表示する）。学生コードはホストで import/exec しない。
- **L3**：`freeze` は P1 snapshot と gate_run を書いたあと、遷移の前に `contract_run(purpose='p1_contract')` を呼ぶ。`infra_error` でも凍結は進め、P1 契約の点は準備保留として表示する（再試行の HTTP は Day 4 の L2 の障害の負例と一緒に決める）。
- **L4**：REVISING → PREDICTING の P2 の契約 Run とペア作成の Run は、同じ `contract_run`（`purpose='p2_contract'`・`mutation`）で記録する。
- **L6**：`runs.result_json` の `runner` が `fake` なら、画面で偽の実行であることを表示する。
- L1 の実装（PR #12）：値の一覧は `n1.contracts` の `RUN_PURPOSES`・`RUN_PHASES`・`RUNNER_MODES`。索引 `runs(snapshot_id, purpose)`。既存 DB の `runs` が空なら作り直して列を足し、行があれば `db.MigrationError` で止める。`serve.parse_args()`。証拠要件は `runs.attempt_id` が snapshot の Attempt と一致することも求めるので、`contract_run` は `attempt_id` を必ず書く。
- L2 の実装（PR #15）：`contract_run` は `RunRecord` を返し、`get_run`・`latest_run`・`configure(mode)`・`read_code_tree` も公開。`runner=None` の既定は `configure` で決まるので、L1 が起動時に `configure(config.runner_mode)` を呼ぶ。トランザクションの中から呼ぶと RuntimeError。`p2_contract` は選ばれたカードのスイート全件、`f2p`・`p2p` はそのうち F2P・P2P のケース。`contract_tests_sha` は契約・索引・各ケースの台本と期待値の sha256 から作る。
- **12/22 13:xx の決定**：
  - Run とマニフェストに記録するイメージは podman の Image ID（d2b は `sha256:349e1fdd…`）。§9.5 の manifest digest の記述はこれに置き換える。
  - `purpose='mutation'` は `contract_run(..., code_files=…)` で変異体のファイルを渡す（L2）。冪等のキーは `(snapshot_id, purpose, code_files のハッシュ)`。
  - REVISING → PREDICTING（P2 の凍結）は L3 の `freeze` の P2 版が持つ。P2 snapshot・gate_run・`p2_contract`（と F2P・P2P）の Run のあと、L4 の `prepare_quiz` を呼び、`quiz_effects` を遷移の effects に入れる。ペアがそろわなければ凍結 P2 のまま準備保留。
  - `quizzes`・`quiz_keys`・`quiz_answers` の書き込みと解答の受付は L4。L5 は Q1–Q3 を `n1.mutation.score_machine(conn, quiz_id, answer_id) -> {"q1","q2","q3"}` で受ける。
  - L1：`quizzes.problem_json`、`quiz_scores.seq`（追記で直す）。
  - L5：P1 契約・F2P・P2P の分母は、マニフェストの該当スイートの採点対象ケース数（p1_contract は前提を除く 22）。`infra_error` の Run は準備保留。fake の Run は Grade に fake と記録する。`grades.state ∈ {scoring, ready, final}`、口頭の mode ∈ `{in_person, remote, sync_written}`。
- 変更の公開は、FROZEN の Attempt が1件もなくても許す（設計 §3.2 は禁じておらず、DRAFT の Attempt は束縛されずカードも見えないことを検収で確かめた）。UI の公開（`routes_ui.py`）は HTTP の公開と同じく冪等と If-Match を通す（L6）。

### 9.7 Day 2〜3 の実装で増えた口の追認（12/22 15:xx、`integration` `5d4264b` 時点）
実装済みのものを追認する。名前は実装に合わせる。§7 の名前との食い違いは、L5 の洗い出しを待って直す。
- **L1**：`quizzes.problem_json TEXT NOT NULL`、`quiz_scores.seq`（PK は `(quiz_id, answer_id, seq)`。直すときは追記する）。デモのマニフェストの `m9.later_batch_rule = "later_bernoulli_initial_rate"`（P2-7 の決定）。
- **L2**（`n1.runner.service`）：
  - `contract_run(conn, *, attempt_id, snapshot_id, purpose, runner=None, code_files=None, store=None, materials_repo=None, code_role=None, case_ids=None) -> RunRecord`。
    - `case_ids` は mutation のときだけ使える。渡した case_id だけを索引の順に実行する。指定が索引の外、空、または mutation 以外の purpose なら、実行も記録もせずに断る。
    - 冪等のキーには、ケースの集合の SHA-256 も入る（`result_json.case_set_sha256`。全件なら null）。
    - 12/22 L2 PR #31。Day 4 の検収で、全件を実行すると Run 全体の上限を無関係なケースが使うと分かったため。
  - `mutation_runner(conn, *, attempt_id, snapshot_id, runner=None, store=None, materials_repo=None)` は `run_cases` と同じ呼び方の実行器を返す（L4 が使う。`code_role` は run_id の末尾 `-orig`・`-mut` から決める）。
  - `run_score(record) -> RunScore | None`、`contract_scores(conn, attempt_id) -> dict`。
  - `runs.result_json.scoring` が採点の件数を持つ（旧 `summary.p1_contract` を置き換える）。
  - 監督記録の置き場所は、`N1_DATA_DIR` を指定していればそれ、なければ DB のあるディレクトリの下。
  - `N1_RUNNER_SOCKET` を指定すると、`PodmanRunner` は Unix ソケット越しに別プロセスの実行器（`python3 -m n1.runner.remote --socket …`）へ頼む。プロトコルは `n1.runner-remote/v1`。web から渡すのはコード・台本・limits_id・RunMeta・契約・Image ID（64桁の16進）だけ。
  - fake の変異の Run は、期待値（`x_mutant_steps`）から決定的な観測値を返す。
- **L3**（`n1.specgate`）：
  - `freeze_p2(conn, attempt_id, *, actor_id, request_id, expected_revision, spec_json, code_files, test_files, store, …) -> (dict, replayed)`（クイズの準備が保留なら REVISING のまま返す。HTTP は 202）。画面からコードとテストを渡す口は、L3・L6 が作っている。
  - `p1_trace(conn, attempt_id, *, store=None, ledger=None) -> {"confirmed","required","pending","snapshot_id","items":[{r_id,ac_id,symbol,test_id,status}]}`。DB には書かない。分母は教員台帳の R→AC の組（今は9組すべてを必須として扱う）。
- **L4**（`n1.mutation`）：
  - `slot_order(template)`（v3 テンプレート）。
  - `student_quiz(conn, attempt_id) -> list[dict]`（鍵を含まない）。
  - `submit_answers(conn, attempt_id, body, …)`（解答の受付）。
  - `score_machine(conn, quiz_id, answer_id) -> {"q1","q2","q3"}`（値は 0／1 の int）。
- **L5**（`n1.grading`）：
  - P1-TRACE は `p1_trace` の confirmed/required×10。pending、required=0、証拠を読めないときは未判定。
  - `grades.p2_run_id` は F2P と P2P が同じ Run のときだけ入れる。個別の ID は `components_json.run_ids`。
  - `refresh_ready`・`refresh_ready_request`、`m9.run_batch`。
  - HTTP（教授のみ）：
    - `POST /attempts/{id}/grade/refresh_ready`（If-Match は Attempt の revision）
    - `POST /exam_versions/{id}/m9/batches`（本文は `{cutoff_jst}`、If-Match はバッチの数。2回目以降の締切は 00:00 JST だけ）
    - `GET /exam_versions/{id}/m9/batches`、`GET /m9/batches/{batch_id}`、`GET /attempts/{id}/m9`
- **L6**：教授の画面に、M9 バッチ（`POST /ui/exam_versions/{id}/m9/batches`）、成績の取り直し（`POST /ui/attempts/{id}/refresh_ready`）、P1-TRACE の内訳、P1 契約の準備保留を出す。
- **L5（`30320c2` で追加）**：`amend.plan`・`amend.amend`・`amend.recalc`、`m8.compute`・`m8.m8_result`、`m9.classification`、`m9.m9_draw`（保存済みの抽選の再生と照合だけ）。§7 の `m8(evidence_key)`・`m9_classify`・`amend(conn, amendment)` は、これらの名前に読み替える。

### 9.8 学生のプロジェクトの提出（12/22 16:xx 決定。数十ファイルの提出と GitHub からの提出）
学生が自分のコードとテストを、画面からプロジェクト単位で出せるようにする。提出の方法は3つで、どれも同じ検査を通して、同じ凍結（`code_files`・`test_files`）に渡す。
1. 貼り付け（既存。1ファイルの提出を変えない）
2. フォルダか ZIP のアップロード
3. GitHub の公開リポジトリの URL と、ブランチ・タグ・コミットのどれか

**取り込み（L3、`src/n1/specgate/intake.py`）**
- `Submission = {"code_files": {path: str}, "test_files": {path: str}, "source": dict, "skipped": [path]}`。path は `/` 区切りの相対パスで、`interfaces` §9.7 の freeze のパスの規則に従う。
- `from_entries(entries: list[tuple[str, bytes]], *, source=None) -> Submission`。フォルダのアップロードと ZIP の展開後の共通の入口。
  - 全員が同じ最上位のフォルダの下にあるときは、その1段を外す（GitHub の ZIP の `repo-sha/` もこれで外れる）。
  - `.py` だけを取る。ほかは `skipped` に入れて凍結しない。`__pycache__`、`.git`、隠しフォルダ（`.` で始まる要素）も skipped。
  - パスの要素が `tests` のフォルダの下にあるか、ファイル名が `test_*.py`・`*_test.py` ならテスト、それ以外はコード。
  - `library_submission.py` が最上位のコードにないときは拒否する。
  - UTF-8 でない、NUL を含む、絶対パス、`..`、空の要素は拒否する。
  - 上限：コード・テストそれぞれ 64 ファイル（`FILE_LIMIT`）、1ファイル 256 KiB、`.py` の合計 2 MiB。
- `from_zip(data: bytes) -> Submission`。ZIP 自体は 8 MiB まで。シンボリックリンク（外部属性で判定）、絶対パス、`..`、暗号化、展開後の合計 16 MiB 超え、エントリ 2,000 個超えを拒否する。圧縮率の高い爆弾は、展開しながら上限で止める。`source={"kind": "zip", "sha256": ZIP の sha256}`。
- `from_github(url: str, ref: str, *, fetch=None) -> Submission`。
  - URL は `https://github.com/<owner>/<repo>`（末尾の `/`・`.git` は許す）だけ。owner・repo は `[A-Za-z0-9_.-]`。
  - `ref` はブランチ・タグ・40桁の SHA。`https://api.github.com/repos/<owner>/<repo>/commits/<ref>` で SHA を決め、`https://codeload.github.com/<owner>/<repo>/zip/<SHA>` を取得して `from_zip` に通す。リダイレクトは github.com・api.github.com・codeload.github.com の中だけ（名前を変えたリポジトリでは commits API がリダイレクトを返すため、api.github.com を加えた。12/22 L3 の報告で追認）。トークンは送らず、受け取らない。
  - 非公開・存在しない・上限超え・時間切れ（合計 30 秒）は拒否する。
  - hook、submodule、LFS、中のスクリプトは動かさない（ZIP を読むだけなので動かない）。
  - `source={"kind": "github", "repo": "owner/repo", "ref": ref, "commit_sha": SHA, "zip_sha256": …}`。提出のあとに push されても、凍結した版は変わらない。
  - `fetch(url) -> (status, headers, body)` は差し替え口。テストはネットワークを使わない。
- 拒否は `IntakeError(reason)`。HTTP と画面では 422 にし、理由をそのまま見せる。
- 凍結に `source=None` を足し、渡されたら凍結版の commit に `submission_source.json`（正規 JSON）として残す。P1・P2 とも同じ。
- 提出のパスは、プロジェクトの最上位からの相対パスのまま凍結する。提出の `tests/test_x.py` は、凍結版では `tests/tests/test_x.py` に置かれる。証拠には学生のフォルダ構成をそのまま残したいので、これを正とする。
- 中身が同じで `source` だけが違う再送は、冪等として、すでにある凍結版を返す。新しい `source` は残らない。

**実行（L2）**
- `read_code_tree` はサブフォルダの `.py` も相対パスのまま渡す。
- worker 内の `_MemoryFinder` は、パッケージ（`pkg/__init__.py`）と、`__init__.py` のないフォルダ（名前空間パッケージ）を import できるようにする。`library_submission.py` からの相対でない import（`import helpers`、`from pkg import x`）が通ること。
- 1ファイルの提出の結果は変えない。

**対応表（L3、`trace_matrix`）**
- 公開の操作は、今までどおり `library_submission.py` の名前で決める。ただし `library_submission.py` が別のモジュールから import して公開した関数・クラスは、定義のあるファイルまでたどって数える。
- 同じ名前を複数のファイルで定義していても、`library_submission.py` の import で1つに決まれば ambiguous にしない。
- テストはサブフォルダを含む全部の `test_files` から探す。

**HTTP の本文（L1）**
- `Config.max_body_bytes` の既定を 12 MiB にする（ZIP 8 MiB の multipart と、URL エンコードの貼り付けが入る大きさ）。JSON の API の挙動は変えない。
- `Request.multipart() -> list[Part]`（`Part = name, filename, content_type, data: bytes`）を足す。標準ライブラリだけで書く（`cgi` は使わない）。同じ name の複数のファイル（`<input type=file multiple webkitdirectory>`）を順に返す。フォルダのアップロードのパスは filename に入る相対パスを使う。

**画面（L6）**
- P1 と P2 の提出画面に、貼り付けのほか、フォルダ（`webkitdirectory`）か ZIP のアップロードと、GitHub の URL・ref の欄を置く。同時に使えるのは1つ。
- 取り込みの結果（コードとテストのファイルの一覧、skipped、GitHub の SHA）を凍結の結果の画面に出す。
- 空の提出（どの方法も使わない）は受け付けない。学生には提出を必須にする。保存済みの生成物で補う動作は、デモ用と分かるボタンに分ける（12/23 22:00 利用者の決定。実装は次の回）。

### 9.9 配点の設定と、記述・スライドの人手の採点（12/22 17:xx 決定。利用者の 15:46 の承認による）

設計 v1.2.1 との違いと理由は `docs/plan/amendment-2026-12-22.md` に書く。既存の rubric の版、固定した期待値、封印、設計書の本文は変えない。

**rubric v2（L0）**
- `materials/staff/rubric-internal-v2.json` を新しく足し、`MANIFEST-ASSETS.json` に v2 の資産として加える。v1 の資産はそのまま残す。
- v2 の枠（合計 100、既定は P1 40・P2 60）：

| 枠 | part | 点 | 内訳（sub のキーと段階） | 項目 |
|---|---|---|---|---|
| P1-CONTRACT | p1 | 10 | `p1_contract`（合格数/22×10） | 動作 |
| P1-TRACE | p1 | 10 | `p1_trace` | 仕様書 |
| P1-JUDGMENT | p1 | 20 | `p1_judgment.stack_rationale` 0/5/10（技術の選定理由）、`p1_judgment.design_intent` 0/5/10（設計意図。今の判断ログ） | 記述 |
| P2-PREDICT | p2 | 10 | `p2_predict` | 変更対応 |
| P2-REVISION | p2 | 15 | `p2_revision.f2p` 5・`p2_revision.p2p` 5（動作）、`p2_revision.spec_revision` 0/2.5/5（仕様書） | 動作・仕様書 |
| P2-MUTATION | p2 | 10 | v1 と同じ | Quick check |
| P2-TURN-DECISION | p2 | 5 | `p2_turn_decision` 0/2.5/5 | 変更対応 |
| P2-PRESENTATION | p2 | 10 | `p2_presentation.craft` 0/2.5/5（工夫）、`p2_presentation.delivery` 0/2.5/5（見せ方） | Slides |
| P2-ORAL | p2 | 10 | `p2_oral.q1` 0/2.5/5、`p2_oral.q2` 0/2.5/5 | Oral |

- 7項目（`behavior` 20、`spec` 15、`written` 20、`change` 15、`quick_check` 10、`slides` 10、`oral` 10）と、各 sub がどの項目に入るかを v2 に書く。
- L1 は、デモの固定 commit を v2 を含む commit に進め、新しいデモのコースの ExamVersion が v2 を指すようにする。すでに承認した ExamVersion は v1 のまま。

**点の計算（L5）**
- `score.py` は、マニフェストが指す rubric の版（v1 か v2）から枠・段階・項目を読む。`SLOTS`・`PART_POINTS`、`m8.py` の `P1_POINTS`・`P2_POINTS` の固定値をやめる。v1 の試験の結果は今と同じになること（既存のテストと G2・G4 の期待値はそのまま通る）。
- 試験ごとの配点：表 `exam_points`（`src/n1/core/schema.d/` に L5 が置く。列は `exam_version_id` 主キー、`points_json`（7項目→0 以上の整数）、`updated_by`、`updated_at`）。行がなければ v2 の既定。
- 保存できるのは、合計がちょうど 100 で、その ExamVersion の attempt が1つも FROZEN 以降に進んでいないとき（これを「公開前」とする）。それ以外は 409／422。
- 項目の点 W を変えたら、その項目に入る sub の満点を「既定の満点 × W ÷ 項目の既定の点」にする（Fraction のまま）。P1・P2 の満点はその和として出し、M8 はその満点で割る。Grade の `components_json` に、使った `points_json` とその SHA-256 を残す。
- `check_grading` は、マニフェストの grading が rubric の既定の P1・P2 と一致することを確かめる（試験ごとの配点の和ではない）。

**記述の人手の採点（L5）**
- 学生の記述：表 `written_answers`（`attempt_id`、`item_id`（`stack_rationale` など）、`body`、`body_sha256`、`submitted_at`。`schema.d`、L5）。`stack_rationale` は学生の3画面目（Why …?）で P1 の凍結より前に書く。`design_intent` は今の判断ログ（M1）を使う。
- AI の提案は再生だけ：`materials/grading/proposals/*.json`（L0）。1件は `item_id`、`answer_sha256`（本文の UTF-8 の SHA-256）、`suggestion`（`right`／`partly`／`wrong`）、`rationale`、`correct_example`、`wrong_example`、`generated_by`（作った方法の記録）。一致する答えがなければ「提案なし」。製品は生成も API の呼び出しもしない。
- 主張の確かめ（2026-12-25 に追加）：答えの主張ごとの正誤と根拠の行を示す。口と保存の形は §9.26。
- 教授の判定：表 `written_decisions`（`attempt_id`、`item_id`、`choice`（`right`／`partly`／`wrong`）、`actor_id`、`decided_at`、`proposal_sha256`（決めた時点で、その答えに対応する保存済みの提案。画面には出していない。なければ NULL））。点は right＝満点、partly＝半分、wrong＝0。**提案だけでは点にならない**。教授の判定がない sub は Pending。
- スライド（`p2_presentation.*`）と口頭（`p2_oral.*`）は、教授が段階を選ぶ（今の口頭の記録と同じ）。AI の提案は出さない。
- READY・FINAL は、v2 では記述2つ・スライド2つ・口頭2問がそろうまで進めない（今の Pending の扱いと同じ）。

**スライドの PDF（L3）**
- `POST /attempts/{id}/slides`（multipart、欄 `slides`）。PDF だけ（先頭が `%PDF-`）、10 MiB まで。P2 の凍結と同じ締切で、P2 の凍結のあとは受け付けない（409）。
- 本文は証拠の Git に置き、`refs/attempts/<id>/SLIDES` で指す。応答に `sha256` と `size`。教授と本人は `GET /attempts/{id}/slides` で取れる。中身は読まず、変換も実行もしない。

**HTTP（L5）**
- `GET`／`PUT /exam-versions/{id}/points`（教授）、`POST /attempts/{id}/written/{item_id}`（学生、本文）、`POST /attempts/{id}/written/{item_id}/decision`（教授、`choice`）、`POST /attempts/{id}/presentation`（教授、`craft`・`delivery`）。
- 教授の1人分の画面のために、項目ごとの答え・提案・判定・点をまとめて返す `GET /attempts/{id}/review` を置く。

### 9.10 変更票（M1 の転換時の判断ログ）（12/22 21:xx 決定。設計 §2.2・§4 M1 の必須項目が未実装と分かったため）

表 `change_tickets` はあるが、書く処理がなく、P2 の凍結も変更票を確かめていなかった。設計は、転換時の判断1件を必須とし、変更票と兼用して同じ判断を二度入力させない、と決めている。

- 口（L4、`n1.change`）：`submit_ticket(conn, attempt_id, actor_id, body, …)` と `POST /attempts/{id}/change-ticket`。教授と本人は `GET /attempts/{id}/change-ticket` で読める。他人は 403。
- 書けるのは REVISING のあいだ、P2 の凍結の前だけ。それ以外は 409。1つの Attempt に1件で、確定したあとの別の内容は 409、同じ要求の再送は冪等。
- 本文：`variant`（変更点）、`invariant`（維持点）、`affected`（R/AC の ID の一覧。教員台帳にない ID は 422）、`options`（ちょうど3件。各 `title`・`cost`）、`recommendation`（選んだ案の番号）、`reason`（学生の決定と理由。R の ID を含む）、`cost`（選んだ案の代償）。空欄と「なし」は、M1 と同じ規則で 422。`parent_p1_sha` と `change_release_id` はサーバーが付ける。
- 同じ取引で `decisions` に `phase='P2'` の行も書く。`reason` と `cost` は変更票の値、`rejected_alternative` は選ばなかった2案の `title` をつなげた文。`traceability.md` と既存の表示は、この行を読む。
- P2 の凍結（REVISING → PREDICTING）には、変更票が要る。L3 の `freeze_p2` は、snapshot を作って Run を起こす前に確かめて 409 を返す。L1 の `EVIDENCE_REQUIREMENTS` にも足す。
- 学生の画面は、予測を確定したあとの段（5 Submit again）の前に、変更票の欄を出す。教授の1人分の画面は、転換判断（P2-TURN-DECISION）の行に変更票を出す。自動の採点はしない。
- カードの対応案3件（`title`・`cost`・`recommended`）は、変更票が確定したあとにだけ学生へ見せる（API と画面の両方）。前は予測の確定後に出していたが、変更票を書く前に答えの例が見えるため改めた（12/22 の再検収の指摘）。
- 変更票を求めるようになる前に P2 へ進んだ Attempt は、そのままにする（遡って要求しない）。対応案も今までどおり見せる。

### 9.11 教材の英語の表示（12/22 21:xx 決定）

画面は英語にするが、カード・問題文・口頭の問いの原文は日本語で、ハッシュで固定してある。原文、期待値、マニフェストは変えない。

- L0 が、表示だけに使う訳を `materials/display/en-student.json`（公開後に学生へ見せてよいもの）と `en-staff.json`（職員だけ）に置く。1件は `asset`（`materials/` からの相対パス）、`pointer`（JSON Pointer）、`source_sha256`（原文の文字列の UTF-8 の SHA-256）、`text`。
- L6 は、原文の SHA-256 で訳を引く。一致しなければ原文を出す。訳は採点に使わず、記録するのも原文の版のままにする。
- 学生の画面は `en-staff.json` を読まない。未公開のカードや問いの訳を、公開前の画面に出さない。

### 9.12 M8 の表示と source 別の参考集計（12/22 23:xx 決定。設計 §5.1・§6.2、附表の T2・T3・T4）

検収の実行器の試運転で、M8 は計算して保存しているが、教授の画面に出していないと分かった。M8 の算式・閾値・保存の形は変えない。

- L5：`review_view`（`GET /attempts/{id}/review`）の応答に `m8` を足す。中身は `m8.m8_result` の戻り値（READY の成績がなければ `null`）。
- L5：`m8.cohort_summary(conn, exam_version_id)` と `GET /exam-versions/{id}/m8-summary`（教授だけ。学生は 403）を足す。Attempt ごとに `m8_result` と同じ選び方の1行を使い、`source`（`student_revision`・`reference`）と指標（`format_gap`・`delta`）ごとに `n`（値を算出できた件数。N/A は数えない）と `median`（Fraction のまま計算。0件なら `null`）を返す。2つの source を混ぜた中央値と順位は返さない。
- L6：教授の1人分の画面に M8 の2指標を出す。`source=reference` なら、両方の値に `[reference]` と `fallback_reason` の説明を並べる（内部の値も残す）。学生の P2 の SHA と問題の元版の SHA も出す。N/A は N/A と理由を出し、0 と書かない。
- L6：教授の一覧に、source 別の参考中央値と有効母数を出す。点や順位には使わない。学生の画面には M8 を出さない。

### 9.13 時間切れのケースの再実行（12/22 23:xx の案。12/23 15:10 に利用者が承認。`integration` に入れる）

PC が混むと、正しい答案の1ケースが実時間の上限（3秒）に当たり、`case_timeout` として減点される。検収の実行器の試運転で、同じ答案の P2P が 5 から 4 に下がった原因だった。Run は `status=ok` なので、再送しても直らない。混雑すると CPU 時間も増えるため、CPU の量では無限ループと区別できない。

- L2：`run_cases` は、`case_timeout` になったケースだけを、新しい worker の別の Run で1回だけ再実行する。上限・イメージ・入力は同じ。
- 2回目の結果を採る。2回とも `case_timeout` なら、今までどおり不合格。2回目が `infra_error` なら、全体を `infra_error`（準備保留）にする。
- 両方の監督記録と、再実行したケースを残す。
- 上限の値、期待値、封印、イメージは変えない。無限ループの答案は2回とも時間切れになり、不合格のまま。
- 残る弱点：混雑が続けば2回とも当たる。たまに遅くなる答案には少し有利になる。
- P2-6（学生原版の上限超過を `p2_contract_fail` にする）は 12/23 22:00 に利用者が承認した。この再実行のあとの結果で判定する（#56 は取り込み済み）。逆の順だと、混雑による時間切れが参照ペアへの切り替えになる。

CPU 上限（12/23 15:10 利用者の決定。30秒のまま変えない）：混雑時に、P1 の30件が Run 全体の CPU 上限（30秒）を使い切り、正しい答案が `infra_error` になることがある（調査では5回中2回）。30件を2つの worker に分ける案も、CPU の枠が実質増えるので行わない。ほかの重い処理がない時間に検収し、`case_timeout` と `infra_error` の件数を記録する。

### 9.14 自動レビュー（#27〜#57）の採否と、直すときに決めたこと（12/23 09:xx 決定）

**採らない指摘**
- 「§9.9 が正本にない」「採点基準が設計 §6 と違う」（#33・#35・#37）：§9.9 と `amendment-2026-12-22.md` に書いてある。`integration` に `main` の文書が入っていなかったため見えなかった。`main` の文書を `integration` に取り込む。
- 「L6・L5 の書いてよいパスの外」（#35・#36・#38・#42〜#46・#51 ほか）：`layers.md` §1 を実際の割当に合わせて直した。#47 が L1 と L6 にまたがるのは、アセンブラが割り当てたもので追認する。
- #29 の標準ライブラリのサブモジュールの隠蔽：影響は出した本人の答案に限られ、直すと worker のイメージと digest が変わる。検収の前には直さず、P2 として残す。
- #42 の「P1 判断を別の画面にする」：設計 §6 と、利用者が承認した画面（1人分に全部の行を置く）が食い違う。判断を待つ。

**採る指摘で、口が変わるもの**
- `schema.d`（L1）：`schema.sql` の表名とほかの schema.d の表名の再定義を拒否する。SQL は文単位で検査し、全ファイルの検査が済んでから1つの取引で適用する。`n1:mutable` は `booking_slots`・`booking_reservations` と、すでに指定している L5 の表だけに許し、許可一覧を `db.py` に置く。
- 予約（L6）：予約の表は更新を認めるが、枠の作成・削除、リンクの変更、予約・変更・取消を、同じ取引で監査記録に残す。
- 凍結の `source`（L3）：HTTP の本文で渡された `source` は自己申告として `verified: false` を付け、サーバーが取り込んだもの（ZIP・フォルダ・GitHub）は `verified: true` にする。既存 commit と `source` が違う再送は、今までどおり既存の版を返し、応答の `source` も既存の版のものにする（§9.8 の冪等の決まりを保つ）。
- スライド（L3）：提出ごとに不変の ref（`refs/attempts/<id>/SLIDES-<n>`）を作り、最新は DB の記録の順（時刻ではなく単調増加の番号）で決める。GET は ref を書き換えない。
- 確定の条件（L5）：FINAL の可否は1つの関数で決め、`review_view` は `can_finalize` と `finalize_blockers`（理由のコードの一覧。M9 の未分類は `m9_unclassified`）を返す。画面はこれを使う。
- 改訂の再計算（L5）：RubricAmendment は承認時に、適用する鍵と対象の Attempt を固定する。先の改訂の再計算が終わるまで、後の改訂は再計算できない（409）。再計算 API と配点の PUT は §8 の `If-Match`・`X-Request-Id` に従う。`GET /attempts/{id}/prediction` も、成績と同じ適用済みの鍵で採点する。
- M8 の source 別集計（L5）：`attempts` を消し、指標ごとの `n` と `median` だけを返す（§9.12 のとおり）。
- 判断の検証（L4）：変更票の `reason` の R の ID は台帳と照合し、台帳にない ID は 422。L4 が使う検証は `core.decisions` の公開関数にする（元は specgate.decisions だったが、change から specgate への依存をなくすため core へ移した）。変更票の導入前に P2 を凍結した Attempt は、変更票なしで PREDICTING へ進める。
- P2 の仕様（L6）：`parent_spec_sha` は、凍結した P1 の `spec_sha` をサーバーが入れる。
- 時間切れの再実行（L2、#56）：再実行は別の `run_id` を持ち、初回との対応を記録する。イメージは初回の Image ID に固定する。検収では再実行を切れるようにし、初回の時間切れを必ず結果に出す。12/23 15:10 に承認された（§9.13）。

**実装を見て追認したこと（12/23）**
- 凍結の `source_verified` の既定は `True` で、サーバーの中から呼ぶ取り込み（ZIP・フォルダ・GitHub）用とする。HTTP の本文から `source` を受ける経路は、必ず `False` を渡す（今は `routes_spec.py` の1か所）。経路を足すときも同じにする。
- `GET /amendments/{id}` は `recalc_requests` と同じ値の `ETag` を返す。`POST /amendments/{id}/recalc` の `If-Match` にはこの値を使う。
- 対象の表ができる前に承認した改訂は、承認の応答に残る計画の対象を使う。行は書き足さない。
- 配点の PUT の再送は `Idempotent-Replay` を付けて、最初の応答を返す。

### 9.15 自動レビュー（#53・#56・#58〜#64 の新しい head）の採否（12/23 14:xx 決定）

指摘は、次の2件を除いてすべて採る。
- #59 の「`tests/l1/test_attempts.py` が落ちる」：L4 の修正と一緒に `integration` に入れた版では通るため、直すものはない。
- #61 の「`finalize_blockers` を画面に使う」：L5 と一緒に入れた版の画面は、すでに `finalize_blockers` で決めている。

**口や動作が変わるもの**
- 改訂と確定（L5）：その答案を対象とする未完了の改訂がある間は、FINAL にできない。`finalize_blockers` に `amendment_pending` を足し、L6 が文言を足す。READY は止めない。
- 改訂の再計算（L5）：要求 ID と版の確保を、成績や通知を書く前に済ませる。途中で止まった要求は、同じ要求 ID の再送で再開できる。
- 改訂の通知（L5）：`m5_old` と `m5_new` は、どちらも同じ配点を適用した点にする。
- 配点の PUT（L5）：冪等の判定には、正規化する前の本文を使う。
- 凍結の再送（L3）：応答の `source` は、既存の版に保存した値を返す。保存がなければ `null`、読み出しに失敗したら `null` に `source_unreadable: true` を付ける。再送は失敗にしない。
- スライド（L3）：並行の提出でも、各提出が自分の番号の ref を公開する。
- P1 対応の表（L3）：静的に決められない束縛は、対応ありと数えず不明にする。1ファイルの提出と、今あるパッケージの形の結果は変えない。
- 変更票の再送（L4）：最初の応答と同じ `decision_id` を返す。
- 予約の監査記録（L6）：Zoom の URL は書かず、リンクの有無と、変わったかどうかだけを残す。
- M9 の分類（L6）：`flag` と `sample_pool` だけを確定できる分類とする。

**検収の実行器（L7）**
- G1 の詳しい結果は、リポジトリの外の非公開の一時領域（0700）にだけ書く。公開する表は、件数と、匿名の番号で示した誤判定だけにする。
- JSON はリポジトリの中に書けない。版の照合は開封の前に済ませる。封印時の一覧との一致を、合格の必須条件にする。
- G6 の回答は、固定した教材と設計から作る。製品が返した鍵は回答に使わず、別に照合する。
- 附表 T7 は、隔離できないときにコードが動かないことと、契約点が保留されることを照合する。凍結の要求を受け付けたうえでのこの動作は、T7 に合うとみなす（12/23 15:10 利用者の決定）。照合の結果で合否を出し、「未評価」に固定しない。
- G1 の開封で、封印した holdout と開発用の例との重なりが見つかったら、重なった分を除き、その件数を公表する。陽性か陰性の数が足りなくなった規則は「未達」と書く（12/23 15:10 利用者の決定。開封の前に記録）。除く単位は仕様で、重なった文を含む仕様を丸ごと除く（12/23 22:00 利用者の決定。開封の前に記録）。

**統合のときに追認したこと**
- スライド（L3）：GET は既存の ref を書き換えない。DB にある提出の ref が欠けているときだけ、GET で補ってよい。
- 英語の表示（L6）：`src/n1/web/ja_en.py` は、ほかの層の日本語の文を表示の直前に英語にする表である。保存値と API の JSON は原文のままにする。ほかの層で利用者に見える文を足したら、この表にも足す。

### 9.16 M9 の閲覧・読了の記録と、D2・D3 の表示（2026-12-23 午後）

設計 §6.2 と §7 M9 の「実閲覧を記録し成績から分離」、「全Attempt数、各区分の人数、有効母数、ユニーク閲覧、読了、教員準備・口頭時間は別計測」が未実装だったため、次のとおり足す。

**保存（L5、`schema.d/70-readings.sql`、どちらも追記のみ）**
- `professor_views(attempt_id, professor_id, first_viewed_at_utc, created_at_utc, PRIMARY KEY(attempt_id, professor_id))`：初回だけ記録する。開き直しても行は増えない。
- `professor_readings(reading_id PRIMARY KEY, attempt_id, professor_id, kind, minutes, recorded_at_utc, created_at_utc)`：`kind` は `read`（読了）・`prep`（準備の分数）・`oral`（口頭の分数）。`minutes` は `read` では NULL、ほかは 0〜600 の整数。

**公開関数（L5、`src/n1/grading/readings.py`）**
- `record_view(conn, attempt_id, *, professor_id) -> str`：初回閲覧の時刻を返す。
- `record_reading(conn, attempt_id, *, kind, minutes=None, actor_id, request_id) -> dict`：そのコースの教授だけ。冪等は既存の `idempotency` を使い、同じ要求 ID で本文が違えば 409。`read` は、M9 で `flag` か `sample_pool` に分類したあとだけ受け付ける。1人の教授の `read` は1答案に1回だけ数える。分数は、教授・答案・種類ごとの最新の行を採る。
- `reading_state(conn, attempt_id) -> dict`、`reading_summary(conn, exam_version_id) -> dict`：後者は、全 Attempt 数、`flag`・`sample_pool`（抽選で選ばれた数も）・`excluded`・未分類の人数、ユニーク閲覧（1人以上の教授が開いた Attempt 数）、読了した Attempt 数、準備と口頭の分数の合計（記録した Attempt 数を添える）。
- 記録は Attempt の revision と状態を変えない。点、M8、M9 の分類と抽選、READY・FINAL の条件のどれにも使わない。FINAL のあとも記録できる。

**表示（L6、教授だけ。文は英語）**
- 1人分の画面：採点の状態で開いたときに `record_view` を呼ぶ。失敗しても画面は出す。`Mark as read` のボタン、準備と口頭の分数の欄、記録済みの内容を出す。点に使わないことを短く示す。
- 一覧：試験版ごとに `reading_summary` を出す。有効母数は既存の M8 の集計の欄を使う。
- D2：公開から初回閲覧までと、初回閲覧から改訂提出（P2 の snapshot）までを、別々の値で出す。延長は印で区別し、並べ替えや順位に使わない。欠けていれば N/A。
- D3：固定 P2P のうち P1 で合格した数を分母、そのうち P2 でも合格した数を分子にする。分母0か、Run が揃わなければ N/A。`machine.py` の既存の比較の結果を使う。
- 学生の画面と API には、どれも出さない。
- D1（変更量の予測と実績）は今回入れず、未実装として STATUS.md に残す。

**統合のときに追認したこと（#71）**
- 公開関数を2つ足した。`timing_view(conn, attempt_id) -> dict`（L5 `readings.py`。D2 の2つの秒数と、延長の有無）と、`d3_value(maintenance) -> dict | None`（L5 `machine.py`。D3 の分子と分母）。
- 「延長」の印は、配慮の記録（`accommodation_json`）が空でないか、締切が同じ試験版の最も早い締切より後のときに付ける。配慮の中身は画面に出さない。
- D3 は、P2P に判定できないケースが1つでもあれば N/A にする。
- `Mark as read` は、分類の前と対象外の答案では押せない形で出し、理由を添える。
- 記録の入口は画面の POST（`/ui/roster/{id}/reading`）だけで、JSON の API は作らない。
- rubric v1 の試験の1人分の画面では、閲覧は記録されるが、記録の欄は出ない。

### 9.17 P1 と P2 の比較に使う P1 側の Run（2026-12-23 午後）

設計 §5 は F2P・P2P を「凍結 P1／改訂 P2」の両方で動かして比べると決めている。製品は P2 の側しか動かしておらず、D3 が常に N/A になり、「達成／元から充足／新規回帰／引継ぎ欠陥／既存欠陥の修正」も出ていなかった。次のとおり足す。

**実行（L3、`freeze_p2`）**
- P2 の snapshot の契約実行（p2_contract・f2p・p2p）のあと、出題の準備の前に、P1 の snapshot に対して `contract_run` を purpose `p2_contract` で1回だけ呼ぶ。F2P と P2P の内訳はこの1本から読む（L5 の読み出しは対応済み）。取引の外で呼ぶ。
- この Run は診断だけに使う。infra_error でも、`contract_run` が例外を投げても、凍結・出題・遷移・点を止めない。例外はログに残す。Run がないか ok でなければ、比較は「未判定」、D3 は N/A になる。
- 再送では、既存の決まりどおり ok の Run を使い直す。導入前に P2 を凍結した答案には、遡って作らない。
- 凍結の応答の `contracts` には入れない（キーは今の3つのまま）。学生に返す JSON と学生の画面には、P1 側のこの Run の有無も結果も出さない。

**採点**
- 点、READY・FINAL の条件、`run_ids`、`fake_runner` は、今までどおり P1 の p1_contract と P2 の Run だけで決まる。

**表示（L6、教授だけ、英語）**
- 1人分の画面の D3 の欄に、F2P と P2P の結果名ごとの件数を足す。0件の区分は出さなくてよい。比較できないときは N/A と出す。
- 旧詳細画面の Run の一覧は、教授には P1 側の行も `phase` つきで出し、学生には出さない。

**検収の実行器（L7）**
- `p2_contract` の Run は P2 と P1 の両方の snapshot に付く。P2 の Run を数える・判定する照合は、purpose だけでなく P2 の snapshot でも絞る。P1 側の行は、P1 の凍結版・固定イメージで動いたことを別の照合で確かめる。基準は緩めない。
- G6 に、正しい答案で D3 が分数になることと、学生の応答に P1 側の Run が出ないことの照合を足す。

### 9.18 自動レビュー（#56・#65〜#74）の採否（2026-12-23 19:xx 決定）

指摘は、次の5件を除いてすべて採る。

**採らない指摘**
- #74 の P0 2件（G1 の重なりを除いて PASS にする、T7 を未評価に固定しない）：12/23 15:10 の利用者の決定（§9.15）どおりの動作。レビューの head に、決定を書いた文書が入っていなかった。
- #72 の「P1 側の `p2_contract` は正本にない」：§9.17 で決めた。実装は #73 で入れた。
- #71 の「FINAL のあとの読了・分数を拒否する」：§9.16 で「FINAL のあとも記録できる」と決めた。設計 §3.2 の「FINAL後は§3.1の追記だけ」は、再試行と訂正の決まりと読む。閲覧と読了の記録は点・状態・revision を変えない。
- #67 の「旧形式で保存した配点の要求との互換」：該当するのは、更新の前に保存した要求を更新の後に再送したときだけで、結果は 409 になり、二重の保存は起きない。旧形式の記録はデモのデータにしかないため、互換の判定は足さない。

「§9.16・§9.17 が head にない」（#71・#73）は、`main` の文書を `integration` に取り込んで解消する。

**口や動作が変わるもの**
- D2（L5・L6）：延長とは別に、障害の印を足す。`timing_view` は `disrupted`（真偽）を返す。その答案に `infra_error` の Run が1つでもあれば真にする。ただし、診断だけに使う P1 側の `p2_contract` の Run は数えない。画面では延長と並べて別の印で出す。学生には出さない。
- D3（L6）：F2P と P2P の片方だけ比較できないときは、その区分に N/A と出す。
- 読了の入力（L6）：`kind=read` に分数が付いていれば 422。桁数の多すぎる分数も 422。
- 時間切れの再実行（L2）：再実行の出力や監督記録を保存できなければ、初回の結果を残して `infra_error` にする。再実行を切っているときも同じ。検収に使うテストは、すべて `retry_timeouts=False` で呼ぶ。
- P1 対応の表（L3）：判定できない条件の片側だけで定義した名前は、不明にする。名前表の走査も探索量の上限に数える。この誤判定を期待値にしているテストは直してよい（L0 が固定した期待値ではない）。G2 と常駐デモの答案の結果は変えない。
- 凍結の要求の照合（L7、T7）：HTTP の応答に加えて、状態が `FROZEN` になったことも確かめる。

**検収の実行器に足す照合（L7）**
- 必須項目 M9 の閲覧・読了・分数の記録（§9.16）を G6 で照合する。記録されること、点と revision が変わらないこと、学生の POST が 403 になること、学生の応答に出ないことを確かめる。

**統合のときに追認したもの（12/23 夜、`integration` `6c10301`）**
- L2（#76）：`run_suite`・`run_pair` に引数 `retry_timeouts`（既定は `True`）を足し、`run_cases` にそのまま渡す。製品は既定のまま呼び、検収に使うテストだけが `False` を渡す。L4 の podman のテスト（`test_mutation_podman.py`、`test_mutation_day4.py`）は、まだ既定のまま呼んでいる。
- L3（#78）：条件の両側で別々の定義になる名前も不明にする（§9.15 の「静的に決められない束縛は不明」に沿う）。走査量の上限は 300,000。
- L7（#77）：G1 の台帳には、文を分ける記号の扱いが書かれていない。3通りの分け方のどれか1つで全体が一致することを求め、使った分け方を結果に出す。
- L6（#79）：例外文の英訳は、画面に出すときだけ `src/n1/web/ja_en_errors.py` で行う。保存値と API の JSON は原文のままにする。

### 9.19 自動レビュー（#75〜#79）の採否と、P2-6・空の提出の口（2026-12-23 22:xx 決定）

指摘は P1・P2 ともすべて採る。P0 は 0件。

**P2-6 の分類（L4。12/23 22:00 の利用者の決定）**
- 原版の契約実行で `original_not_completed` になる分類のうち、`case_timeout` と `case_memory` は `p2_contract_fail` として扱う。時間切れは、1回の再実行のあとの結果で判定する。
- `case_output_limit`・`malformed`・`missing`、`mutant_not_completed`（原版が witness の入力で完走しない場合を含む）、`slot_order_undefined` は、これまでどおり準備保留にする。
- 決められない分類が1つでも混ざるときの扱いも変えない。確かな不合格が1件でもあれば `p2_contract_fail` とする。
- 候補を順に試す動作、参照ペアで出題する条件、上限の値は変えない。

**空の提出（L3・L6。12/23 22:00 の利用者の決定）**
- `n1.specgate.freeze`・`freeze_p2`（UI 向けの形）に、キーワード引数 `use_stored_artifact: bool = False` を足す。
  - `False` で `code_files` か `test_files` が `None` なら `InvalidRequest`（422）。何も記録せず、状態も変えない。
  - `True` なら、これまでの補完（保存済みの生成物）を使う。`code_files`・`test_files`・`source` のどれかを一緒に渡したら 422。
- HTTP の `POST /attempts/{id}/freeze` は、もともと空を 422 にするので変えない。
- 画面では、提出フォームで方法を1つも使わなければ 422 にし、どれかを使うよう英語で伝える。
- 保存済みの生成物を使う操作は、提出フォームとは別の `<form>` に置く。隠し欄は `use_stored_artifact=1`、ボタンの文言には `Demo` と、保存済みの生成物を使うことを書く。送り先は同じ URL。P1 と P2 の両方に置く。
- `use_stored_artifact` の値が `1` のときだけ有効とし、ほかの方法と一緒に届いたら 422 にする。L3 には、有効なときだけこの引数を渡す。

**P1 対応の表（L3）**
- 静的に決められない束縛は不明にする、という §9.15・§9.18 の方針を続ける。G2 と常駐デモの答案の結果は変えない。

**統合のときに追認したもの（12/23 深夜、`integration` `dd439b3`）**
- L4（#82）：原版に確かな不合格がなく、`case_timeout`・`case_memory` と、決められない分類（`case_output_limit`・`malformed`・`missing`）が混ざるときは、準備保留にする。
- L4（#82）：参照ペアの原版が時間・メモリの上限を超えたとき、理由は `reference_pair_failed` のままで、`detail` は `reason: p2_contract_fail` になる。
- L3（#83）：ループの中の `with` の本体が `break`・`continue` で終わるときも、`with` の後ろの文を評価する（例外を抑える `with` では後ろへ進むため）。
- L7（#81）：学生向けの応答を前後で比べるときに除くのは、隠し欄の `request_id`（`ui-` と16進32桁）だけにする。
- L6（#84）：`github_ref` に既定値の `main` だけが入っているときは、方法を選んでいないとみなし、422 にする。

### 9.20 自動レビュー（#80〜#84）の採否（2026-12-24 09:xx 決定）

P0 は 0件、#80 は指摘なし。P1 の7件と P2 の2件はすべて採る。

- **L4（#82）**：原版・変異版のうち実行済みの Run に `infra_error` が1つでもあれば、契約の判定より先に準備保留にする。原版の上限超過を理由に、変異版の `infra_error` を見落とさない。
- **L3（#83）**：対応表の静的解析は、経路を1つずつ追う方針をやめ、次の規則にそろえる。名前の束縛には `origin` を含める。
  - ループの本体（中の `try`・`with`・`finally` も含む）で、入る前と違う束縛・削除が1度でも起きる名前は、本体の入口、`else` の入口、ループの後ろのどれでも不明にする。不明にした名前で条件の値や参照先が変わりうるため、変わる名前が増えなくなるまで本体を評価し直す。
  - `try` の本体で束縛が途中で変わる名前は、最後に元へ戻っていても、`except` と、例外が抜けて入る `finally` の入口では不明にする。
  - ループや `try` の後ろで、改めて無条件に束縛した名前は確定に戻る。
  - 評価の手数が上限を超えたら不明にする（今と同じ）。G2 と常駐デモの答案の結果は変えない。
  - 走査量のテスト（`ScanBoundTest`）は、CPU 時間ではなく評価の手数で合否を決める。
- **L6（#84）**：提出方法に関わる単一値の欄（`use_stored_artifact`、コード・テストの貼り付け、GitHub の URL と ref）が2つ以上届いたら 422 にする。空の値との重複も同じ。複数のファイルを受ける欄は対象にしない。例外文の英訳で、状態名などの置き換えは、ひな形で決めた差し込み位置だけに行い、パスは原文のまま出す。
- **L7（#81）**：変異の照合で、`if` と `elif` の違いも不一致にする。分数の欄は、祖先の要素による非表示・操作不能も編集不可とみなす。教授の初回の閲覧の直後にも、学生向けの応答が変わらないことを確かめる。
- **L2**：`tests/l2/test_retry.py` の `RetryFakeTest` が残す一時ディレクトリを片付ける（12/23 深夜の残りの点）。
- **統合時に認めた動作**（`f72e3e6`。上の指定より具体的に決まった点）：
  - L3：外側に `try` かループがあるときは、`raise` で終わる `except` の中も評価する。
  - L6：例外文で値を置き換えるのは、`_ROLES` に挙げた差し込み位置だけにする。
  - L7：閉じた `<details>` の中の欄と、無効な `fieldset` の最初の `legend` の中の欄は、編集可能として数える。

### 9.21 自動レビュー（#85・#86）の採否（2026-12-24 14:xx 決定）

P0 は 0件。P1 の4件と P2 の2件はすべて採る。

- **L3（#86）**：
  - 個別に追っていない構文で束縛される名前は、確定扱いにしない。対象は `with ... as`、タプル・リスト・star の代入、`:=`、`match` の捕捉、`for` の対象、拡張代入。どれも「不明な束縛」として記録し、ループや `try` の中では「変わる名前」に数える。
  - `with` は例外を握りつぶすことがある（`contextlib.suppress` など）。本体で束縛が変わる名前は、`with` の後ろで不明にする。
  - `finally` が必ず `break`・`continue`・`return` で抜けるときは、`try` の側の `break`・`continue` を取り消す。取り消した `break` を、外側のループの後ろや `else` の判定に使わない。
  - 迷うときは不明にする。後ろで改めて無条件に束縛した名前が確定に戻る規則、手数の上限、G2 と常駐デモの答案の結果は変えない。
- **L7（#85）**：分数の欄が見えるかの判定を、ブラウザの解釈に合わせる。
  - inline style は宣言ごとに読み、`!important`（大文字小文字と空白を問わない）と宣言の順から、`display`・`visibility`・`opacity` の有効な値を決める。
  - `textarea`・`title`・`script`・`style` など、中身を文字として扱う要素の中のタグは数えない。`template` の中も数えない。
  - 終了タグを省略できる要素（`p`・`li`・`dt`・`dd`・`option`・`tr`・`td`・`th` など）の暗黙の終了を扱う。
  - CSS のクラスや外部の CSS で隠した欄は、これまでどおり調べない。実ブラウザの確認（G6-RECORDING）で見る。

### 9.22 自動レビュー（#87〜#91）の採否（2026-12-24 19:xx 決定）

P0 と P2 は 0件、#87 は指摘なし。P1 の7件はすべて採る。

- **L3（#90、3件）**：個別の構文を1つずつ追う直し方をやめ、名前空間への書き込みを1つの規則にそろえる。
  - 対象の名前が決まる書き込みは、その名前を不明にする。決まらない書き込み（`globals()[key] = ...` など）は、すべての名前と `__all__` を不明にする。
  - 書き込みが式の中のどこにあっても、同じ規則を使う。`except` の型式と内包表記も含む。内包表記で除くのは、その中だけの変数に限る。
  - `except` の型式で起きた束縛は、一致せずに次の節や `finally` へ進む経路にも伝える。
  - 後ろで改めて無条件に束縛した名前は確定に戻る。この規則と、手数の上限、G2 と常駐デモの答案の結果は変えない。
- **L7（#89、2件）**：分数の欄の判定は、ブラウザの完全な再現を目指さない。判断できないときは「書き換えられる欄」に数えない。
  - `display` は、1語の値だけを有効とする。
  - 標準モードの DOCTYPE がない文書では、`table` の開始で `p` を閉じない。
- **L6（#88、1件）**：知らない例外文は原文のまま返す。内部名の置き換えは、ひな形で決めた差し込み位置だけで行う。
- **README（#91、1件）**：起動手順のデータの置き場所は、`mktemp -d` で作る専用のディレクトリにする。

### 9.23 自動レビュー（#92〜#95）の採否（2026-12-25 09:xx 決定）

P0 は 0件、#94（L6）は指摘なし。P1 5件のうち4件と、P2 1件を採る。

- **L3（#95、P1 2件・P2 1件）**：すべて採る。
  - `exec`・`eval` は、第2・第3引数のどちらかがモジュールの名前空間を指しうるなら、書き込みとして扱う。
  - クラス本体で `global` 宣言した名前は、`except ... as 名前` の束縛と削除も含めて不明にする。
  - クラス本体のローカルな `__all__` への代入では、モジュールの公開名を不明にしない。`global __all__` の宣言がある場合と、共有オブジェクトを変更する場合は、これまでどおり不明にする。
- **L7（#93、P1 2件）**：1件を採り、1件は採らない。
  - 採る：標準モードと言い切れない文書では、分数の欄を「書き換えられる欄」に1つも数えない。互換モードの解釈は再現しない。
  - 採らない：`display:none;display:block flow` を表示と数える件。§9.22 の「判断できないときは数えない」のとおりの動作で、誤っても合格にはならず FAIL の側に出る。製品の画面はこの書き方を使わない。
- **README（#92、P1 1件）**：採る。`mktemp -d` が成功したときだけ起動するよう、`&&` でつなぐ。

**検収の前の CPU の確認（L7 に追加）**：`acceptance/preflight.py` を足す。参照実装の P1 契約の Run を実 podman で続けて5本動かし、監督記録の `cgroup_cpu_usage_usec` の最小・中央・最大を出す。中央値が 15 秒を超えるか、`infra_error` か `case_timeout` が1件でもあれば、終了コードを 1 にする。上限 30 秒（12/23 15:10 の決定 (b)）と、ゲートの合否の条件は変えない。

**候補を固定したあとの扱い**：この回の修正を取り込み、確認に通った版を 12/26 の検収の候補として固定する。そのあとに付いた指摘は、採点・状態遷移・隔離・公平のどれかを現実の答案で誤らせるものだけを直す。作り込んだ入力でだけ起きるものは、残る点として STATUS.md に書く。

### 9.24 自動レビュー（#96〜#98）の採否（2026-12-25 14:xx 決定）

P0 は 0件、#97（README）は指摘なし。#96 の P1 1件・P2 1件と #98 の P1 2件・P2 1件は、どれも採らない。§9.23 の「候補を固定したあとの扱い」のとおり、現実の答案で採点・状態遷移・隔離・公平を誤らせるものではないためである。候補は取り直すが、この基準は変えない。

- **L3（#98）**：3件とも、残る点として記録する。
  - `exec("...", {}, **{"locals": globals()})` のように、`**` で渡した名前空間を見落とす。
  - クラス本体で `locals = globals` のように組み込み関数の名前を付け替えると、見落とす。
  - クラス本体の `__all__ += [...]` を、モジュールへの書き込みとみなす。誤っても「不明」の側に倒れる。
- **L7（#96）**：2件とも、残る点として記録する。
  - DOCTYPE のない文書で、分数の欄を「書き換えられる欄」に数えない。§9.23 で決めた動作である。レビューは §9.23 がないとしているが、§9.23 は `main` で先に書いたため、PR の head に入っていなかった。製品の画面のひな形には DOCTYPE がある。
  - `preflight.py` に `--max-median nan` を渡すと、中央値の比較が働かない。検収では既定の 15 秒を使い、この引数を渡さない。

### 9.25 影響予測の番号に公開用の文を添える（2026-12-26 09:xx 決定、`2e2c584`）

影響予測は教員の台帳の番号で採点する。学生の画面には番号しか出ず、Part 1 で違う番号を振った学生は、正しく理解していても点を失いえた。公平を現実の答案で誤らせるので、候補を固定したあとでも直した。

- 学生向けのカードに `choice_labels`（番号から英文への対応）を足す。`GET /attempts/{id}/change` の応答にも出る。
- 文は `src/n1/change/public_labels.py` に置く。どの変更カードでも同じ文で、正解の鍵は読まない。
- 台帳の項目名は、答えの手がかりになるもの（「標準期間は版で変わる」など）があるので、学生に出さない。
- 番号と台帳の項目名の両方が、文を書いたときと一致する番号にだけ文を出す。教材を替えたら、文も書き直す。
- 採点の式、鍵、台帳、送信の形式は変えていない。
- 残る点：予測を出したあとの一覧には、文を出していない。

同じ回の独立レビュー（`4bb94f7` から `1f98cb5` まで）が挙げた表示の3件は、点や状態に影響しないので直さない。

- 変更前後の仕様に同じ番号が2つあると、文は後のものだけが出る。
- 仕様の `ops` が `null` から空の一覧に変わっただけでも、変更として出る。
- 根拠の引用が一部だけ見つからないとき、教授の画面に「見つかった」と「見つからない」の表示が並ぶ。

### 9.26 記述の答えの主張の確かめ（2026-12-25 決定。`amendment-2026-12-25.md` の実装の口）

記述の2項目（`stack_rationale`・`design_intent`）の答えを主張に分け、凍結済みの P1 の提出コードに照らした正誤を教授に示す。今の版は保存済みの結果の再生だけで、製品は AI を呼ばない。

- **設定**：環境変数 `N1_CLAIM_CHECKS`（Config では `claim_checks`）。`replay` か `off`。未設定なら `replay`（Config の既定も同じ）。`live` はまだなく、指定すると起動を止める。
- **保存済みの結果（L0）**：`materials/grading/claim-checks/<input_sha256>.json`。`input_sha256` は AI に渡す入力全体の SHA-256 なので、答えかコードが1文字でも違えば一致しない。必須の欄は `schema`・`item_id`・`input_sha256`・`model`・`generated_at_utc`・`output`。作るのは `materials/tools/build_claim_checks.py` で、製品からは呼ばない。
- **判定**：主張ごとに `supported`・`contradicted`・`unverifiable`。根拠はファイル・行・引用で持つ。引用が凍結済みの提出の同じ場所の内容と一致しない根拠は捨て、根拠が残らない主張は `unverifiable` に落とす。答えの引用が答えの中にない主張と、引用が8文字未満の主張も同じに扱う。答えの中にない引用は、結果に残さず空にする。
- **答えの引用**：主張ごとに、学生の答えから一字一句そのまま写した引用を求める。引用は空白を詰めたあとに英数字を含み、答えの中に見つかるものだけを認める。空白だけの引用は空にし、見つからない主張は `unverifiable` にする。
- **保存（L5）**：表 `claim_checks`（追記のみ。答え・入力・結果の SHA-256、モデル、作った日時を持つ）と `written_decision_checks`（教授が決めたときに画面に出ていた判定の SHA-256）。どちらも点・Ready・Finalize の計算では読まない。
- **コードの読み出し（読むだけ）**：`claims.read_checked_code(conn, attempt_id, item_id, store)` が、`latest_check` と同じ一致（snapshot_id・code_sha・answer_sha256）のときだけ、根拠になった提出コード全体を `{パス: 本文}` で返す。何も書かず、読めなければ `None`。画面は `ClaimsSlot.read_code` で受け、`None` なら引用だけを出す。
- **HTTP（教授だけ）**：`POST /attempts/{id}/written/{item_id}/claim-check`。画面は `POST /ui/roster/{attempt_id}/claim-check/{item_id}`。`GET /attempts/{id}/review` に、最新の判定を足す。
- **教授の判定**：`POST /attempts/{id}/written/{item_id}/decision` の本文は `{"choice": …}` のままでよい。画面に判定が出ていたときだけ、任意の欄 `claim_check_sha256` を付ける。
- **判定なし**：`no_saved_result`・`input_too_large`・`bad_output`・`failed`・`timeout` のどれかを理由として残す。点には影響せず、教授は1人で決められる。

**候補を固定したあとの扱い**：この変更で検収の候補 `4bde863` を取り直す。新しい候補は `STATUS.md` に書き、そのあとの指摘の扱いは §9.23 と同じにする。
