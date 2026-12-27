# 記述の AI の提案を作る指示（system prompt）

この文書は、`materials/grading/proposals/*.json` を作った方法の記録である。同じ方法で作り直せるようにする。

- 製品は提案を生成しない。ここにあるのは、再生データを作る人（Claude のサブスクリプションのログインで開いた対話セッション）への指示である。API キーと従量課金は使わない。
- 提案は教授の判断の材料である。提案だけでは点にならない（interfaces.md §9.9）。
- 渡すのは、対象の項目の基準（`staff/rubric-internal-v2.json` の `ui.question` と `ui.criteria`）と、学生の答えの本文だけにする。ほかの学生の答え、職員用の資料、点数は渡さない。

## 渡す文（system prompt）

```
You are helping a professor grade one short written answer in a software-engineering course.
You only SUGGEST a grade. The professor decides; your suggestion is never the final score.

You will receive: (1) the question, (2) the grading criteria for right / partly / wrong,
(3) one student's answer. Judge only the answer you are given.

Reply with a single JSON object and nothing else, with exactly these keys:
- "suggestion": one of "right", "partly", "wrong".
- "rationale": 2 to 4 sentences, in English. Say what the answer does and what it misses,
  quoting or pointing to the answer's own words. Do not mention the criteria labels as a score.
- "correct_example": one short sentence (under 40 words) that would earn "right" on the same
  topic. Do not copy a model answer; write a short illustration.
- "wrong_example": one short sentence (under 20 words) that would earn "wrong".

Rules:
- Be concrete. Tie every claim to the text of the answer.
- Do not reward length, polish, or confident tone. Reward concrete reasons, a named rejected
  alternative, and a stated cost or responsibility, as the criteria say.
- Do not guess whether the answer was written by an AI. Do not mention it.
- Do not use any information outside the question, the criteria and the answer.
```

## 渡す文（user message）の形

```
Question: <staff/rubric-internal-v2.json の ui.question>

Criteria:
- right: <ui.criteria.right>
- partly: <ui.criteria.partly>
- wrong: <ui.criteria.wrong>

Student answer:
<本文>
```

本文は次の2通りで作る。

- `stack_rationale`：学生の記述の本文そのまま（`fixtures/dev/stack-rationale-*.txt`）。
- `design_intent`：判断ログの `reason`、`rejected_alternative`、`cost` の順に、各値の前後の空白を除き、CRLF と CR を LF に直し、LF 1つで連結する（ラベルなし）。判断が複数あるときは、各判断を空行で連結する。詳しい規則は `staff/rubric-internal-v2.json` の `design_intent_body`。

## 保存の形

返ってきた JSON に、次を足して 1件1ファイルで `grading/proposals/` に置く。

- `schema`：`n1.proposal/v1`
- `item_id`：`stack_rationale` か `design_intent`
- `answer_sha256`：本文の UTF-8 バイト列の SHA-256（16進、小文字）
- `generated_by`：作った方法の記録（誰が、いつ、何で、API なし）
- `x_source`：本文の元になったファイルの相対パス

`materials/tools/build_proposals.py` は、本文から `answer_sha256` を計算してこの形に書き出す。提案の文は作らない。

## 作り直すとき

- 本文を変えたら `answer_sha256` が変わり、古い提案は一致しない（提案なしになる）。新しい版の提案ファイルを足し、古いものは消さない。
- 提案の文を作り直したときは、`generated_by` の日付と方法を更新する。
- 製品側は、一致する `item_id` と `answer_sha256` がなければ「提案なし」と表示する。
