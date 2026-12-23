-- L5：改訂の再計算の要求の確保（interfaces §9.15）。
-- 成績・通知を書く前に、要求 ID と版（seq）をこの表へ1行で確保する。追記のみ。
-- 同じ (amendment_id, seq) を2つの要求が取ることはできない（並行した別の要求は書き込めず 409）。
-- 確保したあとに止まった要求は、同じ要求 ID の再送で続きから再開する（答案ごとの冪等は idempotency の行）。
CREATE TABLE IF NOT EXISTS recalc_claims (
  amendment_id TEXT NOT NULL REFERENCES rubric_amendments(amendment_id),
  request_id TEXT NOT NULL CHECK (request_id <> ''),
  seq INTEGER NOT NULL CHECK (seq >= 1),
  body_sha TEXT NOT NULL,
  actor_id TEXT NOT NULL REFERENCES users(user_id),
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  PRIMARY KEY (amendment_id, request_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS recalc_claims_seq ON recalc_claims(amendment_id, seq);
