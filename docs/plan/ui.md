# 画面の作り直しの計画 v1（Opus アセンブラ、2026-12-22）

利用者が 2026-12-22 15:46 JST に画面の実装の開始を承認した。本書は、その画面の形と進め方、並列で作業するときに書いてよいパスを決める。採点と配点の口は `interfaces.md` §9.9 に書く。設計 v1.2.1 と食い違う点は、`amendment-2026-12-22.md` に理由をつけて残す。

## 1. 枠組み

- Python 3.12 の標準ライブラリだけを使い、サーバー側で HTML を作る今の方式を続ける。FastAPI、React、外部の CSS フレームワークには替えない。
- 画面の文字は英語にする。文言は `src/n1/web/strings.py` に1か所で集める。あとで言語を替えられる形にする。
- 説明文は増やさない。1画面に1つのことだけを置く。

## 2. 段階

| 段階 | 担当 | 中身 | 終わりの条件 |
|---|---|---|---|
| U0 土台 | 1担当（L6-UI0） | 色と部品の CSS、ページの枠、部品、文言の置き場、画面ごとのファイル分け、`views.py`・`routes_ui.py` の分割 | 既存の全層のテストと、DRAFT から FINAL までの通しが通る。`integration` に入る |
| U1 並列 | 4担当（下の §5） | 学生の画面、教授の画面、提出、予約 | 各担当の受け入れ条件 |
| U2 | 学生の担当 | Quick check（学生の6画面目） | 最後に作る |

U0 と並行して、ファイルが重ならない範囲で次を進める：L1 の機能ごとの表の追加の仕組み（§6）、L5 の配点の設定（`interfaces.md` §9.9）、L0 の新しい rubric の版。

## 3. 見た目

ProjectDeck の値と作りに合わせる。元は 同プロジェクトの `tokens.css`、`style/010-base.css`、`style/020-parts.css`。読むだけにし、要る行だけを写す。

- ボタン：塗りの面（`--surface-control`）、角丸 6px、縁は透明。hover で `--surface-hover` にして縁を出す。スマホでは高さ 44px 以上。
- 進むボタン：アクセントの薄い塗り、1px のアクセントの縁、太字。このボタンだけに使う。押せないときは薄くする。
- 選んだ選択肢：アクセントの縁、太字、先頭に ✓。
- 内容は角丸 8px のカードに入れ、行の間は細い線で区切る。入力欄は沈んだ背景に細い縁。
- 表：行全体を押せるようにし、hover で色を変え、右端に `>` を置く。要確認の行は、左に赤い帯と、小さな `Check` の印。
- 文字：本文 15px、見出し 19〜24px。変更の数字（例：14→21）だけ 72px。
- 明暗の両方に対応する（`prefers-color-scheme`）。
- 学生の画面の上に、段階を示す細い線を8本置く。今の段階まで色を付ける。

## 4. 画面

### 学生（8段階）

| # | 名前 | 中身 | 担当（U1） |
|---|---|---|---|
| 1 | Submit your repo | 締切と、GitHub のリポジトリの URL の欄（フォルダ・ZIP も選べる） | 提出 |
| 2 | It runs | Branch `main`、`just setup`、`just run` の結果。確かめていない項目は成功と表示しない（「Not checked」） | 提出 |
| 3 | Why this stack? | 技術の選定理由を書く欄 | 学生 |
| 4 | The rule changes | 変更を1つ見せる。数字の変化を大きく | 学生 |
| 5 | Submit again | `main` と、発表用スライドの PDF。締切を出す | 提出 |
| 6 | Quick check | 自分のコードを1行変えたら何が出力されるかを答える | 学生（U2、最後） |
| 7 | Pick a time | 口頭試問の空き枠から1つ選ぶ | 予約 |
| 8 | 当日 | Show your work 5 min、Questions 5 min、Join Zoom | 予約 |

3 の見出しは、学生が選んだ技術の名前を入れられる形にする（例：Why Flask?）。

### 教授

| 名前 | 中身 | 担当（U1） |
|---|---|---|
| 一覧 | 1人1行の表。列は No.、Name、ID、Before、After、Total と要確認の印。見出しで並べ替え、行を押すと1人分へ。右上に Schedule と Points | 教授 |
| 1人分 | 上に学生名、変更前・後・合計（未決は Pending の印だけ）、決めていない項目の数と場所へのリンク。主役は記述の回答で、答えの主張を GitHub のインラインレビューのように行番号つきのコードに重ねて見せる（根拠の行に色、その下に主張・判定・理由。根拠のない主張は別の枠）。コードが読めないときは引用だけを出す。学生の答えの引用は表示のときにも答えと照合し、答えにない引用は出さない。判定は保存済みの結果の再生と表示し、Right／Partly／Wrong のボタンは同じ画面に置く。診断・読み取りの記録・項目ごとの点の表は `<details>` に入れる。教授が全部を選ぶまで Finalize は押せない | 教授 |
| Schedule | 予約の一覧（旧名の Oral exams は使わない） | 予約 |
| Points | 7項目の配点を変える。公開前で合計が100のときだけ保存できる | 教授 |

氏名と ID は、デモでは合成データを使う。点数や合否は、採点の結果だけを出す。

## 5. U1 の書いてよいパス（排他）

U0 が作る共通のファイル（`src/n1/web/strings.py`、`components.py`、`layout.py`、`static/`）は、U1 では足すだけにする。既存の行を書き換える必要があれば、アセンブラに報告する。文言は各担当が自分の接頭辞（`student_`・`prof_`・`submit_`・`booking_`）の鍵だけを足す。

| 担当 | 書いてよいパス |
|---|---|
| 学生 | `src/n1/web/pages/student_*.py`、`src/n1/api/ui/student_*.py`、`tests/l6/student/` |
| 教授 | `src/n1/web/pages/prof_*.py`、`src/n1/api/ui/prof_*.py`、`tests/l6/prof/` |
| 提出 | `src/n1/web/pages/submit_*.py`、`src/n1/api/ui/submit_*.py`、`tests/l6/submit/` |
| 予約 | `src/n1/web/pages/booking_*.py`、`src/n1/api/ui/booking_*.py`、`src/n1/booking/`、`src/n1/core/schema.d/*booking*.sql`、`tests/l6/booking/` |

U0（integration `53d79b0`）で決まった形：

- 画面の表示は `src/n1/web/pages/<接頭辞>_<名前>.py`、URL は `src/n1/api/ui/<接頭辞>_<名前>.py` に置く。`api/ui/` のファイルは、モジュールに `router = Router()` を置けば `routes_ui.py` が自動で登録する。`_` で始まるファイルは補助で、登録しない。
- 文言は `strings.py` の `t(key)`。鍵は接頭辞つきにする。
- 共通（U1 では足すだけ、書き換えはアセンブラに報告）：`strings.py`、`components.py`、`layout.py`、`format.py`、`static/tokens.css`、`static/app.css`、`templates/base.html`。
- U1 のどの担当も書かない（変更が要ればアセンブラに報告）：`views.py`（互換の再エクスポート）、`routes_ui.py`、`pages/attempts.py`・`pages/common_*.py`、`api/ui/home.py`・`attempt_detail.py`・`common_*.py`・`_common.py`・`_detail.py`、`deps.py`。
- 既存の `student_spec`・`student_change`・`student_quiz`・`submit_form`・`submit_freeze`・`prof_home`・`prof_grade`・`prof_m9`・`prof_release`・`prof_grading` は、それぞれの接頭辞の担当が書き換えてよい。
- 教授の一覧の右上の Schedule のリンク先は予約の担当が作る（`/ui/schedule`）。リンクは教授の担当が置く。
- U0 の追補（#38、integration `6233a02`）：文言は `strings.py` に足さず、担当ごとの `src/n1/web/strings_<接頭辞>.py`（`EN` の辞書。鍵は接頭辞つき）に置く。CSS は `app.css` に足さず、`src/n1/web/static/parts/<接頭辞>.css` に置く。どちらもファイルを足すだけで取り込まれ、各担当の書いてよいパスに含める。

## 6. 機能ごとの表（L1）

既存の `src/n1/core/schema.sql` は変えない。機能ごとの表は `src/n1/core/schema.d/<番号>-<名前>.sql` に置き、DB を開くときに名前の順で適用する。中身は `CREATE TABLE IF NOT EXISTS` と `CREATE INDEX IF NOT EXISTS` だけにする。既存の表の列は変えない。schema.d の表にも追記だけのトリガが既定で付く。同じファイルで作る表に限り、`-- n1:mutable <表名>` の行で外せる（#34）。

## 7. まだ作らないもの

- Zoom の API による会議の自動作成、録画と録音の保存。
- `just setup` → `just run` で学生のアプリを起動して HTTP で採点するしくみ。まず成り立つかを調べて STATUS.md に書く（`library_submission.py` の採点は残す）。
