# 配備（thinkpad-server）

標準ライブラリだけで動く WSGI アプリを、ユーザー systemd で常駐させる。Day 1 は雛形だけで、起動はしない。

## 置き場所

| 項目 | 場所 |
| --- | --- |
| データディレクトリ | `~/.local/state/n1`（unit の `StateDirectory=n1`。`n1.sqlite3`、証拠用 bare リポジトリ `evidence.git`、署名鍵 `secret.key`） |
| unit | `~/.config/systemd/user/n1-web.service`（雛形は `deploy/n1-web.service`） |
| 待ち受け | `127.0.0.1:8765`（外へ出すときは前段のプロキシで TLS を終端し、`--secure-cookies` を付ける） |

データディレクトリは、systemd が起動の前に権限 0700 で作る（`StateDirectoryMode=0700`）。手で作る必要はない。

## 署名鍵

- `secret.key` は、ないときだけ初回起動時に作る。一時ファイルに 32 バイトの乱数を書き、権限 0600 にしてから、既存の鍵を上書きしない形（hard link）で置く。
- 起動時に、通常ファイルであること、権限が 0600 であること、所有者が実行ユーザーであること、32 バイト以上であることを確かめる。満たさなければ起動を止める（`SecretKeyError`）。
- 消すとすべてのセッションが無効になる。バックアップに含めるときは扱いに注意する。

## 手順

1. `mkdir -p ~/.config/systemd/user`
2. `cp deploy/n1-web.service ~/.config/systemd/user/`（`WorkingDirectory` と `PYTHONPATH` を checkout 先に合わせる）
3. `systemctl --user daemon-reload`
4. `systemctl --user enable --now n1-web`
5. `curl http://127.0.0.1:8765/healthz` が `{"ok":true}` を返すこと
6. ログは `journalctl --user -u n1-web -f`

ログアウト後も動かすには、一度だけ `loginctl enable-linger ubuntu` が要る。

## 手で起動する場合

データディレクトリを先に 0700 で作ってから起動する。

1. `mkdir -m 700 -p ~/.local/state/n1`
2. `PYTHONPATH=src python3 -m n1.api.serve --data ~/.local/state/n1 --port 8765`

## テスト

`python3 tools/run_tests.py l1`（`src/` を `sys.path` に入れ、`tests/l1/` を unittest で discover する。失敗があれば終了コードは非 0）。

## 注意

- 学生コードの隔離実行（L2）はこの unit の外で、別の worker が行う。この unit は学生コードを import も exec もしない。
- 公開デモは合成データだけを使い、訪問者ごとに別のコースを作る。ロールの切り替え（`/demo/switch`）は、ログイン中の利用者の合成コースの中だけでできる。
