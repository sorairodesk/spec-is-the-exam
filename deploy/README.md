# 配備（配備先サーバー）

標準ライブラリだけで動く WSGI アプリ（`n1-web`）と、契約 Run の実行器（`n1-runner`）を、ユーザー systemd で常駐させる。

## 置き場所

| 項目 | 場所 |
| --- | --- |
| データディレクトリ | `~/.local/state/n1`（unit の `StateDirectory=n1`。`n1.sqlite3`、証拠用 bare リポジトリ `evidence.git`、署名鍵 `secret.key`） |
| unit（web） | `~/.config/systemd/user/n1-web.service`（雛形は `deploy/n1-web.service`） |
| unit（契約 Run の実行器） | `~/.config/systemd/user/n1-runner.service`（雛形は `deploy/n1-runner.service`） |
| 実行器のソケット | `~/.local/state/n1/runner.sock`（web は環境変数 `N1_RUNNER_SOCKET` でこのパスを知る） |
| 待ち受け | `127.0.0.1:8765`（外へ出すときは前段のプロキシで TLS を終端し、`--secure-cookies` を付ける） |

データディレクトリは、systemd が起動の前に権限 0700 で作る（`StateDirectoryMode=0700`）。手で作る必要はない。

## 署名鍵

- `secret.key` は、ないときだけ初回起動時に作る。一時ファイルに 32 バイトの乱数を書き、権限 0600 にしてから、既存の鍵を上書きしない形（hard link）で置く。
- 起動時に、通常ファイルであること、権限が 0600 であること、所有者が実行ユーザーであること、32 バイト以上であることを確かめる。満たさなければ起動を止める（`SecretKeyError`）。
- 消すとすべてのセッションが無効になる。バックアップに含めるときは扱いに注意する。

## 手順

1. `mkdir -p ~/.config/systemd/user`
2. `cp deploy/n1-web.service deploy/n1-runner.service ~/.config/systemd/user/`（両方の `WorkingDirectory`・`PYTHONPATH`・`BindReadOnlyPaths` を checkout 先に合わせる）
3. `systemctl --user daemon-reload`
4. `systemctl --user enable --now n1-runner n1-web`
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

- web（`n1-web`）は学生コードを import も exec もしない。契約 Run を起こすと、提出コードをバイト列のまま、データディレクトリの Unix ソケット（`runner.sock`、権限 0600）で実行器（`n1-runner`）に渡す。実行器は 1 Run につき 1 つの破棄コンテナを rootless podman で起動し、その中のハーネスだけが学生コードを動かす。podman の引数（ネットワークなし、読み取り専用、マウントなし、資源の上限）は実行器が固定し、web から変えられるのはコード・台本・制限 ID・Image ID だけである。
- rootless podman は newuidmap とホストのユーザー名前空間を使うので、ファイルの隔離を付けた unit からは動かない。そのため podman を呼ぶ実行器と、HTTP を受ける web を別の unit に分け、web だけを制限付きで動かす。
- 公開デモは合成データだけを使い、訪問者ごとに別のコースを作る。ロールの切り替え（`/demo/switch`）は、ログイン中の利用者の合成コースの中だけでできる。

## デモの教材

合成コースの ExamVersion は、L0 の資産（`materials/MANIFEST-ASSETS.json`）を固定 commit `8b77f707a0dc82e7c8f9cc85e95dba76b54bcc75`（rubric v2 と記述の提案の再生データを含む）から git で読み、そのコースのデモ教授が通常の承認（資産の実体とハッシュの検証）で承認したものを使う。

- 教材は、既定では n1 パッケージのあるリポジトリ（`src/n1` の2つ上）の git から読む。別の場所なら `--materials-repo <path>`、別の commit なら `--materials-commit <sha>` を付ける（Config では `demo_materials_repo`・`demo_materials_commit`）。作業ツリーの変更は読まない。
- 固定 commit を読めない、または資産一覧を検証できないときは、`DemoMaterialsError` で起動を止める。checkout 先に固定 commit がなければ `git fetch` してから起動し直す。
- 検証した資産の SHA-256 は、同じプロセスの中で教材リポジトリと commit ごとに使い回す。ログインのたびの承認でも照合はするが、実体のハッシュは計算し直さない。
- デモの授業で選ぶ変更カードは `--demo-card {C2,C7}`（Config では `demo_card`、既定は C2）で決める。教材の固定 commit はカードごとに持ち（`src/n1/api/demo.py` の `DEMO_CARD_COMMITS`）、`--materials-commit` を付けるとそれより優先する。C2 は上の commit のまま、C7 は `bf04c33ee8ea790cdbdb90d803ea2673c49c3bd1` を使う。
- C7（延滞料の導入）は新しいデータフォルダで動かす。`--data` に、C2 で使っているフォルダとは別のフォルダを指定する（例: `python3 -m n1.api.serve --data ~/.local/state/n1-c7 --port 8766 --demo-card C7`）。既存の DB は表の CHECK が古く C7 を登録できないので、移行はせず、起動時にエラーで止まる。
- デモを止めるのは `--no-demo`（Config では `demo_enabled=False`）を付けたときだけである。このとき `/demo/login` と `/demo/switch` は 404 を返す。

## 契約 Run の実行方式

`serve.py` の既定は `--runner podman` で、学生コードを Podman の隔離コンテナで動かす。環境変数 `N1_RUNNER_SOCKET` があれば、podman をそのプロセスでは呼ばず、ソケットの先の実行器（`python3 -m n1.runner.remote --socket <path>`）に頼む。なければ同じプロセスから podman を呼ぶ（手で起動する場合）。Podman のない環境で画面の流れだけを確かめるときは `--runner fake` を付ける。fake の Run は結果に `"runner":"fake"` が入り、画面に偽の実行と表示される。Config（`runner_mode`）の既定はテスト用に `fake` なので、本番を Config から直接組むときは `podman` を明示する。

## 記述の答えの主張の確かめ

環境変数 `N1_CLAIM_CHECKS` で切り替える。未設定なら `replay`（`materials/grading/claim-checks/` の保存済みの結果を再生する）、`off` なら教授の画面に出さない。どちらでも AI は呼ばず、認証情報も要らない。それ以外の値では起動しない。
