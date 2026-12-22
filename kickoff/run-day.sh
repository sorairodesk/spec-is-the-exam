#!/usr/bin/env bash
# thinkpad-server で systemd ユーザータイマーから起動される。Opus アセンブラを headless で1回走らせる。
# 同時に2つは走らない（flock）。ログは ~/n1-logs/ に残す。
set -euo pipefail

# systemd ユーザーサービスの PATH には ~/.local/bin などが入らないことがある
export PATH="$HOME/.local/bin:$HOME/bin:/usr/local/bin:$PATH"

REPO="${N1_REPO:-$HOME/work/spec-is-the-exam}"
LOGDIR="$HOME/n1-logs"
mkdir -p "$LOGDIR"
STAMP="$(TZ=Asia/Tokyo date +%Y%m%d-%H%M)"
LOG="$LOGDIR/opus-$STAMP.log"

# 期間外（2026-12-22〜12-27 JST 以外）は何もしない
TODAY="$(TZ=Asia/Tokyo date +%F)"
if [[ "$TODAY" < "2026-12-22" || "$TODAY" > "2026-12-27" ]]; then
  echo "outside window: $TODAY" >>"$LOGDIR/skipped.log"; exit 0
fi

exec 9>"$LOGDIR/.lock"
if ! flock -n 9; then
  echo "$STAMP previous run still active, skip" >>"$LOGDIR/skipped.log"; exit 0
fi

for c in claude gh git; do
  if ! command -v "$c" >/dev/null 2>&1; then
    echo "$STAMP missing command: $c (PATH=$PATH)" | tee -a "$LOGDIR/errors.log" >&2; exit 1
  fi
done

# このPCには複数のGitHubアカウントがありうるので、この実行の中だけ sorairodesk を使う（全体の切替はしない）
if ! GH_TOKEN="$(gh auth token -h github.com -u sorairodesk 2>/dev/null)" || [[ -z "$GH_TOKEN" ]]; then
  echo "$STAMP gh is not logged in as sorairodesk" | tee -a "$LOGDIR/errors.log" >&2; exit 1
fi
export GH_TOKEN

cd "$REPO"
if ! git pull --rebase --quiet >>"$LOG" 2>&1; then
  echo "$STAMP git pull failed (see $LOG); continuing on local HEAD $(git rev-parse --short HEAD)" | tee -a "$LOGDIR/errors.log" >>"$LOG"
fi

# レビューのスクリプトは、アセンブラが動く前の版（pull した main の版）を写して使う。
# アセンブラが作業ツリーで書き換えた版を、そのまま実行しないため。
REVIEW_SNAP="$LOGDIR/.review-prs.snapshot.sh"
rm -f "$REVIEW_SNAP"
[[ -f kickoff/review-prs.sh ]] && git show HEAD:kickoff/review-prs.sh >"$REVIEW_SNAP" 2>/dev/null || rm -f "$REVIEW_SNAP"

# API キーを渡さない（サブスクリプションのログインで動かす。API クレジットは枯渇）
unset ANTHROPIC_API_KEY

# 本体の応答が終わっても、裏で動く担当が終わるまで待つ（既定は10分で打ち切り。上限は systemd の12時間）
export CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0

claude -p "$(cat kickoff/opus-assembler-prompt.md)

現在時刻（JST）：$(TZ=Asia/Tokyo date '+%F %H:%M')。前回の続きから進めること。" \
  --model opus \
  --permission-mode acceptEdits \
  --output-format stream-json --verbose \
  >>"$LOG" 2>&1 && opus_rc=0 || opus_rc=$?

# 実装レビュー（review:astra の PR を codex、使えなければ Opus で）。同じロックの中で走らせる。
# レビューが失敗しても、この回の結果（Opus の終了コード）は変えない。
if [[ -s "$REVIEW_SNAP" ]]; then
  bash "$REVIEW_SNAP" >>"$LOG" 2>&1 \
    || echo "$STAMP review-prs.sh failed (see $LOGDIR/review-*.log)" >>"$LOGDIR/errors.log"
fi
exit "$opus_rc"
