-- Google ログインの登録（L1）。Google の `sub`（利用者の不変の識別子）を、アプリ側の利用者に結びつける。
-- 教授か学生かは users.role（アプリ側の登録）で決まり、Google の情報では決めない。
-- メールアドレスは持たない・照合に使わない。ここに行のない sub は授業に入れない。
-- 追記のみ（登録を取り消す操作は初版にない）。
CREATE TABLE IF NOT EXISTS google_identities (
  sub TEXT PRIMARY KEY CHECK (sub <> ''),
  user_id TEXT NOT NULL UNIQUE REFERENCES users(user_id),
  created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
