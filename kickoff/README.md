# thinkpad-server での開始準備（12/22 09:00 JST より前に1回だけ、約10分）

thinkpad-server 上の Claude Code（lab または個人の Claude にログイン済み）で動かします。API キーは使いません。
この準備はユーザー本人か、thinkpad-server 上の Claude が行います。Muse は関与しません。

## 1. リポジトリを置く
```bash
mkdir -p ~/work && cd ~/work
git clone https://github.com/sorairodesk/spec-is-the-exam.git
cd spec-is-the-exam
chmod +x kickoff/run-day.sh
claude --version        # ログイン済みか確認。未ログインなら `claude` を一度起動してログインする
gh auth status          # sorairodesk があるか確認。なければ本人が `gh auth login -h github.com`
export GH_TOKEN="$(gh auth token -h github.com -u sorairodesk)"   # この端末の中だけ sorairodesk を使う
git config --local credential.https://github.com.helper ''
git config --local --add credential.https://github.com.helper '!gh auth git-credential'
git config --local user.name sorairodesk
git config --local user.email "$(gh api user --jq '"\(.id)+\(.login)@users.noreply.github.com"')"
gh label create review:astra --color FBCA04 || true
```

## 2. 09:00 JST 自動起動のタイマーを入れる
```bash
mkdir -p ~/.config/systemd/user
cp kickoff/n1-opus.service kickoff/n1-opus.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now n1-opus.timer
loginctl enable-linger "$USER"       # ログアウト中も動かす
systemd-analyze calendar '*-12-22..27 09:00:00 Asia/Tokyo'   # 次の発火時刻を確認
systemctl --user list-timers n1-opus.timer
```
起動時刻：毎日 09:00（開始）。12/22〜26 は 14:00 と 19:00 にも起動し、前回の続きから進めます。前の実行が終わっていなければ、その回は飛ばします。

## 3. 動作確認（必須、タイマーと同じ環境で）
まずリポジトリで一度だけ `claude` を対話起動し、フォルダの信頼を承認して終了する（未承認だと `.claude/settings.json` の allow が効かないことがある）。
次に、systemd のユーザー環境で、Bash の実行・push・gh まで通ることを確かめる：
```bash
systemd-run --user --wait --pipe -p WorkingDirectory=$HOME/work/spec-is-the-exam \
  bash -lc 'export PATH="$HOME/.local/bin:$PATH"; unset ANTHROPIC_API_KEY; export GH_TOKEN="$(gh auth token -h github.com -u sorairodesk)";
  claude -p "次を順に実行して結果を1行ずつ返して: (1) git switch -c smoke/check (2) date > docs/reports/smoke.txt && git add -A && git commit -m smoke (3) git push -u origin smoke/check (4) gh pr list --limit 1。終わったら git switch main。" \
  --model opus --permission-mode acceptEdits'
git push origin --delete smoke/check; git branch -D smoke/check
```
拒否・未検出のコマンドがあれば、`.claude/settings.json` か PATH を直してから09:00を待つ。

**09:00 JST を過ぎてからタイマーを入れた場合**は自動では起動しない（Persistent=false）。`systemctl --user start n1-opus.service` で手動起動する。

## 4. 途中で人が入るとき
- ログ：`~/n1-logs/opus-*.log`、起動失敗は `~/n1-logs/errors.log`
- 対話で入る：リポジトリで `claude remote-control` を起動すると、Claude Code アプリから操作できます。
- 止める：`systemctl --user stop n1-opus.timer n1-opus.service`
- 手動で1回走らせる：`systemctl --user start n1-opus.service`
- レビューだけ走らせる：`kickoff/review-prs.sh`（ログは `~/n1-logs/review-*.log`）

## 連絡経路
| 誰 | どこで | 何をする |
|---|---|---|
| Opus（アセンブラ） | thinkpad-server、タイマー起動 | `docs/plan/` と `STATUS.md` を書き、Sonnet サブエージェントを層ごとに起動する |
| Sonnet（実装） | thinkpad-server、Opus のサブエージェント | `layer/*` ブランチに push し、PR に `review:astra` ラベルを付ける |
| 自動レビュー（実装レビュー） | thinkpad-server、各回の実行の最後に `kickoff/review-prs.sh` | `review:astra` の PR を、まだ見ていない head だけ codex CLI でレビューし、PR にコメントを1件付ける。codex が使えないときは、別の文脈の Opus に替える。秘密情報の検査に通らない出力は投稿しない。検査には `~/n1-logs/.review-deny-patterns`（公開しない語の正規表現、1行に1つ）が要る。承認・マージ・修正はしない |
| Duet（コーディネーター） | クラウド | GitHub で STATUS.md・PR を読み、マイルストーンごとにユーザーへ報告する |
