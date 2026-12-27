"""採点・変更・仕様の層が日本語で出す例外の文と、その英語。ja_en.error_text だけが使う（表示専用）。

- 左が原文のひな形、右が英語。{} は差し込まれる値で、左から順に右の {} に入る。
- 差し込まれた値はそのまま出す（パスや利用者の入力を書き換えない）。置き換えるのは _ROLES に挙げた位置の
  状態名・フェーズ名・決まった名詞・内部名だけ。内側の例外の文や指摘の並びが入るひな形
  （_MESSAGE_SLOTS・_LISTS）は、深さの上限つきで訳す。
- API の項目名（new_acceptance など）は、本文を組み立てる人が直すのに要るので残す。
"""

from __future__ import annotations

import re

from n1.web.format import state_label

_TABLE: dict[str, str] = {
    # ---- 共通
    "本文は JSON オブジェクト": "The request body must be a JSON object",
    "未知の項目: {}": "Unknown field: {}",
    "記録できない行: {}": "This line cannot be recorded: {}",
    # ---- grading: 配点・rubric
    "本文を正規 JSON にできない: {}": "The request body cannot be written as canonical JSON: {}",
    "保存した配点の項目が rubric と一致しない": "The saved point items do not match the rubric",
    "配点を変えられるのはコースの教授だけ": "Only the course professor can change the points",
    "公開後（FROZEN 以降の attempt がある）は配点を変えられない":
        "Points cannot be changed after the exam is released (a student has already submitted)",
    "配点の保存数が一致しない（現在 {}）":
        "The points were saved again since this page was opened (saved {} times now). Reload and try again",
    "この試験の rubric は v1 で、配点を変えられない": "This exam's rubric is version 1, so its points cannot be changed",
    "配点は項目 {} をそろえる": "Give points for every item: {}",
    "{} は 0 以上の整数": "{} must be a whole number, 0 or more",
    "配点の合計は 100（現在 {}）": "The points must add up to 100 (now {})",
    "rubric v2 の {} が数でない": "Rubric v2: {} is not a number",
    "rubric v2 の {} が整数か {num, den} でない": "Rubric v2: {} must be a whole number or {num, den}",
    "rubric v2 が JSON オブジェクトでない": "Rubric v2 is not a JSON object",
    "rubric v2 の items の要素が {id, default_points} でない": "Rubric v2: each item must be {id, default_points}",
    "rubric v2 に items（項目と既定の点）がない": "Rubric v2 has no items (names and default points)",
    "rubric v2 の slots の要素がオブジェクトでない": "Rubric v2: each slot must be an object",
    "rubric v2 の枠に slot_id・part（p1/p2）がない": "Rubric v2: a slot has no slot_id or part (p1/p2)",
    "rubric v2 の {} に未知の sub: {}": "Rubric v2: {} has an unknown sub-item: {}",
    "rubric v2 の {} の項目が items にない: {}": "Rubric v2: the item of {} is not listed: {}",
    "rubric v2 の sub のキーが重なっている": "Rubric v2 has duplicate sub-item keys",
    "rubric v2 の項目 {} の既定 {} と sub の和 {} が違う":
        "Rubric v2: item {} has default {} but its sub-items add up to {}",
    "rubric v2 の項目の既定の点の合計が 100 ではない": "Rubric v2: the default points do not add up to 100",
    "rubric v2 に v1 の sub がある: {}": "Rubric v2 contains version 1 sub-items: {}",
    "rubric v2 に足りない sub: {}": "Rubric v2 is missing sub-items: {}",
    "rubric v2 を読めない: {}": "Rubric v2 cannot be read: {}",
    # ---- grading: 記述
    "記述を書けるのは本人だけ": "Only the student can write this answer",
    "design_intent は判断ログから作る（書く欄はない）":
        "The design intent is taken from the decision log, so there is nothing to type",
    "item_id は {}": "item_id must be {}",
    "item_id は {} のどれか": "item_id must be one of {}",
    "本文は {body: 文字列}": "The request body must be {body: text}",
    "body は 1〜{} 文字": "The answer must be 1 to {} characters",
    "この試験の rubric（v1）に記述の採点はない": "This exam has no written answers",
    "記述を書けるのは P1 の凍結より前だけ（現在 {}）": "Written answers close when Part 1 is submitted (now: {})",
    "記述を書けるのは P1 の凍結より前だけ": "Written answers close when Part 1 is submitted",
    "判定できるのはコースの教授だけ": "Only the course professor can decide this",
    "本文は {choice: right|partly|wrong}": "The request body must be {choice: right|partly|wrong}",
    "{} では記述を判定しない": "Written answers are not decided while the attempt is {}",
    "この状態では記述を判定しない": "Written answers cannot be decided at this stage",
    "claim_check_sha256 は64桁の小文字16進": "claim_check_sha256 must be 64 lowercase hex characters",
    "見た AI の判定が今の判定と違う（画面を読み直す）":
        "The AI check you saw is not the current one. Reload the page and try again",
    # ---- grading: 主張の確かめ
    "主張を確かめられるのはコースの教授だけ": "Only the course professor can check claims",
    "本文は {} だけ": "The request body must be {}",
    "主張の確かめは止めてある": "Claim checking is turned off",
    "{} では主張を確かめない": "Claims cannot be checked while the attempt is {}",
    "答えがない": "There is no answer to check",
    "この状態では主張を確かめない": "Claims cannot be checked at this stage",
    "確かめている間に答えか P1 の snapshot が変わった":
        "The answer or the frozen code changed during the check. Reload and try again",
    # ---- grading: M9
    "cutoff_jst は文字列": "The cutoff must be text",
    "cutoff_jst を読めない: {}": "The cutoff cannot be read: {}",
    "cutoff_jst は +09:00 の時刻で書く": "Write the cutoff as a time with +09:00",
    "マニフェストの m9 の algorithm・order が実装と一致しない":
        "The exam's reading sample settings (algorithm, order) do not match this server",
    "マニフェストの m9.python_version が実行中の Python {} と一致しない":
        "The exam's reading sample was fixed for another Python version than {}",
    "マニフェストの m9.min_k が不正": "The exam's minimum reading sample size is invalid",
    "マニフェストの m9.rate が不正": "The exam's reading sample rate is invalid",
    "コースの開講時のクラス人数（class_size_frozen）が固定されていない":
        "The class size at the start of the course has not been fixed",
    "M9 のバッチが見つからない": "The reading sample run was not found",
    "M9 の seed がない": "The reading sample has no random seed",
    "保存した抽選結果を再生できない": "The saved reading sample cannot be reproduced",
    "マニフェストの m9.later_batch_rule が {} ではない（後続の抽選をしない）":
        "The exam's rule for later reading samples is not {}, so no further sample is drawn",
    # ---- grading: 成績・口頭・Quick check
    "P1 契約の分母が {} ではない": "The Part 1 contract test count is not {}",
    "本文は採点する項目のオブジェクト": "The request body must be an object of items to grade",
    "P1・P2 の snapshot がそろっていない": "The Part 1 and Part 2 submissions are not both there",
    "P2 の親が同じ Attempt の P1 ではない": "The Part 2 submission does not follow this attempt's Part 1 submission",
    "P2 の SHA がそろっていない": "The Part 2 submission is incomplete",
    "変更カードが公開されていない": "The change has not been released",
    "口頭バンクにカード {} がない": "There are no oral questions for change {}",
    "指定した追記がこの試験にない": "That key amendment is not part of this exam",
    "口頭を記録できるのはコースの教授だけ": "Only the course professor can record the oral exam",
    "question_id は q1 か q2": "question_id must be q1 or q2",
    "question_id は q1 か q2: {}": "question_id must be q1 or q2: {}",
    "mode は {} のどれか": "mode must be one of {}",
    "memo は {} 文字までの文字列": "The memo must be {} characters or fewer",
    "{} が必要": "{} is required",
    "口頭の対象が P2 snapshot と一致しない: {}": "The oral record does not match the Part 2 submission: {}",
    "条項 ID がカード {} の条項ではない": "The clause does not belong to change {}",
    "質問版 ID がカード {} の {} の版ではない": "The question version does not belong to change {}, question {}",
    "口頭を記録できるのは ORAL_PENDING の間だけ（現在 {}）":
        "The oral exam can be recorded only while the attempt is waiting for it (now: {})",
    "口頭の対象が決まらない: {}": "What the oral exam is about cannot be determined: {}",
    "EvidenceKey が今の版と違う": "The record is for an older version of the work",
    "{} が P2 snapshot と違う": "{} differs from the Part 2 submission",
    "条項 ID がカードの条項と違う": "The clause differs from the change's clause",
    "質問版 ID がカードの版にない": "The question version is not part of the change",
    "点がない": "There is no score",
    "Quiz が見つからない": "The Quick check was not found",
    "Q1–Q3 の機械採点（L4）が未接続": "Automatic scoring of Q1 to Q3 is not connected",
    "L4 の機械採点の {} が 0/1 ではない": "Automatic scoring returned a value other than 0 or 1 for {}",
    "Q4 を採点できるのはコースの教授だけ": "Only the course professor can score Q4",
    "本文は {answer_id?, q4_a, q4_b}": "The request body must be {answer_id?, q4_a, q4_b}",
    "Q4 を採点できるのは ORAL_PENDING の間だけ（現在 {}）":
        "Q4 can be scored only while the attempt is waiting for the oral exam (now: {})",
    "置き換えられた Quiz は採点しない": "A replaced Quick check is not scored",
    "Quiz が今の P2 snapshot に結び付いていない": "The Quick check is not for the current Part 2 submission",
    "Quiz の回答がない": "The Quick check has no answer",
    "answer_id が最新の回答ではない": "answer_id is not the latest answer",
    # ---- grading: 点の計算
    "{} は数ではない": "{} is not a number",
    "{} は {num, den} で表す": "{} must be written as {num, den}",
    "{} の num・den は整数で den は正": "{}: num and den must be whole numbers and den must be positive",
    "{} を有理数にできない: {}": "{} is not an exact number: {}",
    "{} を有理数にできない（float は使わない）": "{} is not an exact number (decimals are not accepted)",
    "{} は {} のどれか": "{} must be one of {}",
    "{} の件数は整数": "The count of {} must be a whole number",
    "{} の件数が範囲外（{}/{}）": "The count of {} is out of range ({}/{})",
    "Q4 の種類は YES か NO: {}": "The Q4 type must be YES or NO: {}",
    "{} の Q4 に未知の部分: {}": "{} has an unknown Q4 part: {}",
    "{} は 0 か 1": "{} must be 0 or 1",
    "{} の部分点は {} をそろえる": "Give every part score for {}: {}",
    "マニフェストに grading がない": "The exam has no grading settings",
    "マニフェストの grading.{} が枠の合計 {} と一致しない":
        "The exam's {} total does not match the sum of its items ({})",
    "マニフェストの grading.rounding が display_half_up_2 ではない": "The exam's rounding rule is not supported",
    "{} が満点 {} の範囲外": "{} is outside the range up to {}",
    # ---- grading: 鍵の追記
    "鍵の追記と再計算はコースの教授だけ": "Only the course professor can amend keys and recalculate",
    "new_acceptance.{} は ID の文字列の配列": "new_acceptance.{} must be a list of ID strings",
    "new_acceptance.{} に提示していない ID: {}": "new_acceptance.{} has an ID that was not offered: {}",
    "new_acceptance.{} に重複がある": "new_acceptance.{} has duplicates",
    "追記できる設問は {}（公開したカードの M5）だけ": "Only the impact question of the released change can be amended: {}",
    "new_acceptance は {change_keys, keep_keys}": "new_acceptance must be {change_keys, keep_keys}",
    "変更キーと維持キーの両方にある ID: {}": "ID listed as both changed and kept: {}",
    "今の鍵と同じ（追記する差分がない）": "The new key is the same as the current one",
    "reason（改訂理由）が要る": "A reason for the amendment is required",
    "reason が長すぎる（{} 字まで）": "The reason is too long (up to {} characters)",
    "plan_sha（確かめた計画の指紋）が要る": "Review the plan before approving it (plan_sha is missing)",
    "追記の数が一致しない（現在 {}）": "Another amendment was added (now {}). Reload and try again",
    "確かめた計画と今の計画が違う（対象・鍵が変わった）。計画を取り直す":
        "The plan changed since you reviewed it (answers or keys differ). Make the plan again",
    "確かめた計画と今の計画が違う（対象・状態が変わった）。計画を取り直す":
        "The plan changed since you reviewed it (answers or their stage differ). Make the plan again",
    "承認の途中で別の追記が入った": "Another amendment was added during approval",
    "RubricAmendment が見つからない": "The amendment was not found",
    "この追記までの鍵で計算できていない": "The grade has not been calculated with this amendment's key",
    "前版の成績の行がない": "There is no earlier grade to recalculate",
    "未判定の枠があるので確定点を書き換えない: {}": "The final score is not changed because some items are undecided: {}",
    "先の改訂 {} の再計算が終わっていない": "Finish recalculating the earlier amendment {} first",
    "再計算の途中で Attempt の状態が変わった": "The attempt changed stage during recalculation",
    "再計算の途中で成績が更新された（前版が最新ではない）": "The grade was updated during recalculation",
    "再計算の要求の数が一致しない（現在 {}）": "Another recalculation was requested (now {}). Reload and try again",
    # ---- change: 教材
    "マニフェストに資産がない: {}": "An exam file is not listed: {}",
    "資産の実体が読めない: {}": "An exam file cannot be read: {}",
    "資産を検証できない: {}: {}": "An exam file cannot be verified: {}: {}",
    "資産の SHA-256 が封印と一致しない: {}": "An exam file differs from the sealed copy: {}",
    "未知のカード: {}": "Unknown change: {}",
    "カード資産の card_id が一致しない: {}": "A change file has the wrong card_id: {}",
    "台帳の追補が元の台帳と合わない: {}": "The requirements list addendum does not match the original list: {}",
    "口頭バンクの追補が元のバンクと合わない: {}": "The oral question addendum does not match the original question bank: {}",
    "台帳の追補の形が違う: {}": "The requirements list addendum has the wrong format: {}",
    # ---- change: 影響予測
    "{} は ID の文字列の配列": "{} must be a list of ID strings",
    "{} に未知の ID: {}": "{} has an unknown ID: {}",
    "{} に重複がある": "{} has duplicates",
    "{} は真偽値": "{} must be true or false",
    "集合が空。「なし」なら {}: true を明示する": "Nothing is selected. If there is none, set {}: true",
    "{} と ID の指定が両立しない": "{} cannot be combined with selected IDs",
    "両方の集合に入っている ID: {}": "ID selected in both lists: {}",
    "reasons に理由を 1 つ以上書く": "Give at least one reason",
    "reasons に未知のキー: {}": "Unknown reason field: {}",
    "reasons.{} が空": "The reason for {} is empty",
    "reasons.{} が長すぎる（{} 字まで）": "The reason for {} is too long (up to {} characters)",
    "影響予測が確定するまで Part 2 は開けない": "Part 2 opens after you save your impact prediction",
    "影響予測を出せるのは本人だけ": "Only the student can submit the impact prediction",
    "影響予測を出せる状態ではない（{}）": "The impact prediction cannot be submitted now ({})",
    # ---- change: 公開
    "P1 の snapshot がない: {}": "There is no Part 1 submission: {}",
    "ExamVersion が承認されていない": "The exam version is not approved",
    "選ばれたカード {} が適格ではない": "The selected change {} is not eligible",
    "公開の版が一致しない（現在 {}）": "The release was updated (now {}). Reload and try again",
    "変更カードを公開できるのはこのコースの教授だけ": "Only this course's professor can release the change",
    "変更カードはまだ公開されていない": "The change has not been released yet",
    # ---- change: 変更票
    "{} が空": "{} is empty",
    "{} が長すぎる（{} 文字まで）": "{} is too long (up to {} characters)",
    "{} は中身のある内容を書く（「なし」は不可）": "{} needs real content (\"none\" is not accepted)",
    "足りない項目: {}": "Missing fields: {}",
    "affected は R/AC の ID の文字列の配列（1件以上）": "affected must list at least one requirement or criterion ID",
    "affected に重複がある": "affected has duplicates",
    "affected に台帳にない ID: {}": "affected has an ID that is not in the requirements: {}",
    "options はちょうど {} 件": "Give exactly {} options",
    "options[{}] は title と cost だけを持つオブジェクト": "Option {} must have only a title and a cost",
    "options の title が重複している": "Option titles must differ",
    "recommendation は 1〜{} の案の番号": "The recommendation must be an option number from 1 to {}",
    "reason に要件 ID（R1 など）の参照が要る": "The reason must mention a requirement ID (such as R1)",
    "reason が台帳にない要件を参照している: {}": "The reason mentions a requirement that does not exist: {}",
    "変更票を出せるのは本人だけ": "Only the student can submit the change ticket",
    "変更票を出せる状態ではない（{}）": "The change ticket cannot be submitted now ({})",
    "P2 は凍結済みなので変更票は出せない": "Part 2 is already submitted, so the change ticket is closed",
    "変更票は確定済み（別の内容には変えられない）": "The change ticket is final and cannot be changed",
    "変更カードの公開と束縛の記録がない": "There is no record of the change being released for this attempt",
    "変更票が見つからない": "The change ticket was not found",
    # ---- specgate: 判断ログ・形式の確認
    "判断ログを確定できない: {}": "The decision log cannot be saved: {}",
    "reason が仕様にない要件を参照している: {}": "The reason mentions a requirement that is not in your spec: {}",
    "rejected_alternative は捨てた具体案を書く（「なし」は不可）":
        "Describe the alternative you rejected (\"none\" is not accepted)",
    "未知のキー: {}": "Unknown field: {}",
    "phase は {}": "phase must be {}",
    "phase は {} のどれか": "phase must be one of {}",
    "ruleset_version が資産と違う: {} != {}": "The rule set version does not match the exam: {} != {}",
    "dictionary_version が資産と違う: {} != {}": "The dictionary version does not match the exam: {} != {}",
    # ---- specgate: スライド・提出の閲覧
    "スライドの PDF が空": "The slides PDF is empty",
    "スライドの PDF が大きすぎる（{} バイトまで）": "The slides PDF is too large (up to {} bytes)",
    "PDF ではない（先頭が %PDF- でない）": "This is not a PDF file",
    "スライドはまだ提出されていない": "Slides have not been submitted yet",
    "スライドの本文が証拠の Git にない": "The stored slides file is missing",
    "この状態ではスライドを提出できない（{}）": "Slides cannot be submitted now ({})",
    "P2 は凍結済みなので、スライドは提出できない": "Part 2 is already submitted, so slides are closed",
    "凍結した版がない": "Nothing has been submitted",
    "{} の凍結した版がない": "Nothing has been submitted for {}",
    "凍結した版を証拠の Git から読めない: {}": "The submitted version cannot be read: {}",
    "path は {} か {}… か {}…": "path must be {}, or start with {} or {}",
    "path が不正": "The path is invalid",
    "{} はこの版にない": "{} is not in this version",
    "ファイルが大きすぎる": "The file is too large",
    # ---- specgate: 提出物の受け付け
    "ファイルのパスが空": "A file path is empty",
    "ファイルのパスに NUL がある: {}": "A file path contains a NUL character: {}",
    "ファイルのパスにバックスラッシュがある（/ 区切りにする）: {}": "Use / instead of a backslash in file paths: {}",
    "絶対パスは使えない: {}": "Absolute paths are not allowed: {}",
    "パスに .. は使えない: {}": "\"..\" is not allowed in a path: {}",
    "パスに空の要素か . がある: {}": "A path has an empty part or \".\": {}",
    "{} に NUL がある（テキストのファイルではない）": "{} is not a text file (it contains a NUL character)",
    "{} が UTF-8 で読めない（{} バイト目）": "{} is not valid UTF-8 (byte {})",
    "最上位に justfile と Justfile の両方がある（どちらか1つにする）":
        "Keep only one of justfile and Justfile at the top level",
    "{} の中身がバイト列ではない": "The contents of {} cannot be read as a file",
    "同じパスが2回ある: {}": "The same path appears twice: {}",
    "ファイルが1つもない": "There are no files",
    "{} が大きすぎる（1ファイル {} KiB まで）": "{} is too large (up to {} KiB per file)",
    ".py の合計が大きすぎる（{} MiB まで）": "The .py files are too large in total (up to {} MiB)",
    "コードのファイルが多すぎる（{} 個。{} 個まで）": "Too many code files ({}; up to {})",
    "テストのファイルが多すぎる（{} 個。{} 個まで）": "Too many test files ({}; up to {})",
    "最上位に {} がない（採点の入口として必要）": "{} is required at the top level (grading starts from it)",
    "ZIP の中身がバイト列ではない": "The ZIP cannot be read as a file",
    "ZIP が大きすぎる（{} MiB まで）": "The ZIP is too large (up to {} MiB)",
    "ZIP として読めない": "This is not a readable ZIP file",
    "ZIP のエントリが多すぎる（{} 個まで）": "The ZIP has too many entries (up to {})",
    "ZIP のエントリ名に NUL がある": "A file name in the ZIP contains a NUL character",
    "この圧縮方式の ZIP は使えない（無圧縮か deflate だけ）: {}":
        "This ZIP compression is not supported (stored or deflate only): {}",
    "暗号化した ZIP は使えない": "Encrypted ZIP files are not accepted",
    "ZIP にシンボリックリンクがある: {}": "The ZIP contains a symbolic link: {}",
    "展開後の合計が大きすぎる（{} MiB まで）": "The unpacked files are too large (up to {} MiB)",
    "ZIP のエントリを読めない: {}": "A file in the ZIP cannot be read: {}",
    "GitHub の URL が文字列ではない": "The GitHub URL must be text",
    "URL は https://github.com/<owner>/<repo> の形だけを受け付ける":
        "Use a URL of the form https://github.com/<owner>/<repo>",
    "{} に使えない文字がある（英数字と _ . - だけ）": "{} has characters that are not allowed (letters, digits, _ . - only)",
    "ブランチ・タグ・コミットのどれかを指定する": "Give a branch, tag or commit",
    "ブランチ・タグ・コミットの名前に使えない文字がある": "The branch, tag or commit name has characters that are not allowed",
    "GitHub の外へのリダイレクトは受け付けない": "Redirects outside GitHub are not followed",
    "GitHub からの取得が時間切れ（合計 30 秒まで）": "Downloading from GitHub timed out (30 seconds in total)",
    "GitHub から{}を取得できない": "Could not get {} from GitHub",
    "GitHub から{}を取得できない（リダイレクト先がない）": "Could not get {} from GitHub (the redirect has no target)",
    "GitHub から{}を取得できない（HTTP {}）": "Could not get {} from GitHub (HTTP {})",
    "リポジトリか ref が見つからない（公開リポジトリだけを受け付ける）":
        "Repository or ref not found (only public repositories are accepted)",
    "リポジトリを読めない（公開リポジトリだけを受け付ける。アクセスの制限の可能性もある）":
        "The repository cannot be read (only public repositories are accepted; GitHub may also be limiting requests)",
    "{}が大きすぎる（{} MiB まで）": "{} is too large (up to {} MiB)",
    "リダイレクトが多すぎる": "Too many redirects",
    "GitHub の応答を読めない": "GitHub's reply could not be read",
    "GitHub の応答にコミットの SHA がない": "GitHub's reply has no commit ID",
    "指定したコミットと GitHub の応答のコミットが違う": "GitHub returned a different commit from the one you gave",
    "コミット": "the commit",
    # ---- specgate: 保存と提出
    "正規 JSON にできない値がある: {}": "A value cannot be written as canonical JSON: {}",
    "本人だけが操作できる": "Only the student can do this",
    "仕様を保存できるのは AUTHORING・REVISING だけ（今は {}）":
        "The spec can be saved only while you are writing or revising it (now: {})",
    "保存した仕様がない（先に仕様を保存する）": "Save your spec first",
    "{} はパス→本文の空でないオブジェクト": "{} must be a non-empty object from path to text",
    "{} はパス→本文のオブジェクト": "{} must be an object from path to text",
    # 上の 2 つに当てはまらない差し込みの形（同じ長さなので、表の順で上が先に当たる）
    "{} はパス→本文の{}オブジェクト": "{} must be an object from path to text {}",
    "{} のファイルが多すぎる（{} まで）": "{} has too many files (up to {})",
    "{} はパス→本文（文字列）": "{} must map each path to text",
    "source はオブジェクト": "source must be an object",
    "保存済みの生成物を使う指定と、code_files・test_files・source は同時に渡せない":
        "code_files, test_files and source cannot be sent together with the request to use the stored artifact",
    "code_files と test_files が必要（提出するファイルがない）":
        "code_files and test_files are required (there are no files to submit)",
    "source を正規 JSON にできない: {}": "source cannot be written as canonical JSON: {}",
    "{} を凍結できる状態ではない（{}）": "{} cannot be submitted now ({})",
    "途中で止まった凍結の {} snapshot があり、中身が違う（同じ仕様・コード・テストで凍結し直す）":
        "An interrupted {} submission has different contents. Submit the same spec, code and tests again",
    "{} snapshot に形式ゲートの記録がない": "The {} submission has no format check record",
    "P1 を凍結できる状態ではない（{}）": "Part 1 cannot be submitted now ({})",
    "要件・AC の ID が重複しているので凍結できない（F13）":
        "Submission is blocked because a requirement or criterion ID is used twice",
    "初稿の snapshot がない": "There is no first draft",
    "P1 の判断ログがない（先に判断を記録する）": "Record your Part 1 decision first",
    "ファイルのパスが不正: {}": "Invalid file path: {}",
    "P2 は凍結済み（出題の準備を待っている。同じ内容で凍結を再送する）":
        "Part 2 is already submitted and the questions are being prepared. Send the same submission again",
    "P2 を凍結できる状態ではない（{}）": "Part 2 cannot be submitted now ({})",
    "変更票を出してから P2 を凍結する（change-ticket）": "Submit the change ticket before Part 2",
    "P1 の snapshot がない": "There is no Part 1 submission",
    "P2 の凍結は REVISING でだけできる（今は {}）": "Part 2 can be submitted only while you are revising (now: {})",
}

_PHASES = {"P1": "Part 1", "P2": "Part 2"}
_STATES = ("DRAFT", "AUTHORING", "FROZEN", "CHANGE_OPEN", "REVISING", "PREDICTING", "ORAL_PENDING", "READY", "FINAL")
_SLOT = re.compile(r"(\{\})")  # {num, den} のような波かっこは差し込みではない
_MAX_DEPTH = 3  # 入れ子の文を訳す深さの上限
_NOUNS = {"コミット": "the commit"}  # 値として差し込まれる日本語の名詞
# 値を置き換える差し込み位置（ひな形 -> {位置: 種類}）。ここにない位置は原文のまま出す。
# state=状態名、phase=フェーズ名、noun=決まった名詞、name=採点の内部名（p2_turn_decision など）を項目名にする
_ROLES = {
    **{source: {0: "state"} for source in (
        "記述を書けるのは P1 の凍結より前だけ（現在 {}）", "{} では記述を判定しない", "{} では主張を確かめない",
        "口頭を記録できるのは ORAL_PENDING の間だけ（現在 {}）", "Q4 を採点できるのは ORAL_PENDING の間だけ（現在 {}）",
        "影響予測を出せる状態ではない（{}）", "変更票を出せる状態ではない（{}）",
        "仕様を保存できるのは AUTHORING・REVISING だけ（今は {}）", "P1 を凍結できる状態ではない（{}）",
        "P2 を凍結できる状態ではない（{}）", "P2 の凍結は REVISING でだけできる（今は {}）",
        "この状態ではスライドを提出できない（{}）")},
    "{} を凍結できる状態ではない（{}）": {0: "phase", 1: "state"},
    **{source: {0: "phase"} for source in (
        "途中で止まった凍結の {} snapshot があり、中身が違う（同じ仕様・コード・テストで凍結し直す）",
        "{} snapshot に形式ゲートの記録がない", "{} の凍結した版がない")},
    **{source: {0: "noun"} for source in (
        "GitHub から{}を取得できない", "GitHub から{}を取得できない（リダイレクト先がない）",
        "GitHub から{}を取得できない（HTTP {}）", "{}が大きすぎる（{} MiB まで）")},
    **{source: {0: "name"} for source in (
        "{} は数ではない", "{} は {num, den} で表す", "{} の num・den は整数で den は正", "{} を有理数にできない: {}",
        "{} を有理数にできない（float は使わない）", "{} は {} のどれか", "{} の件数は整数", "{} の件数が範囲外（{}/{}）",
        "{} は 0 か 1", "{} は 0 以上の整数", "{} が満点 {} の範囲外", "配点は項目 {} をそろえる",
        "rubric v2 の {} が数でない", "rubric v2 の {} が整数か {num, den} でない", "rubric v2 の {} の項目が items にない: {}",
        "rubric v2 に v1 の sub がある: {}", "rubric v2 に足りない sub: {}", "未判定の枠があるので確定点を書き換えない: {}")},
    "rubric v2 の {} に未知の sub: {}": {0: "name", 1: "name"},
}
# 値が内側の例外の文になるひな形と、その値の位置（0 始まり）。ここにない値は入力値として扱い、訳さない
_MESSAGE_SLOTS = {
    **{source: 0 for source in (
        "記録できない行: {}", "本文を正規 JSON にできない: {}", "cutoff_jst を読めない: {}", "rubric v2 を読めない: {}",
        "凍結した版を証拠の Git から読めない: {}", "正規 JSON にできない値がある: {}", "source を正規 JSON にできない: {}",
        "ファイルのパスが不正: {}", "口頭の対象が決まらない: {}")},
    "資産を検証できない: {}: {}": 1,
}
# 値が指摘の並びになるひな形と、原文の区切り・英語の区切り
_LISTS = {
    "判断ログを確定できない: {}": ("／", "; "),
    **{source: ("、", ", ") for source in (
        "reason が仕様にない要件を参照している: {}", "reason が台帳にない要件を参照している: {}",
        "口頭の対象が P2 snapshot と一致しない: {}", "未判定の枠があるので確定点を書き換えない: {}")},
}
assert set(_MESSAGE_SLOTS) | set(_LISTS) | set(_ROLES) <= set(_TABLE)  # ひな形の書き間違いを読み込み時に検出する


def _compile(template: str):
    parts = ["(.*?)" if part == "{}" else re.escape(part) for part in _SLOT.split(template)]
    return re.compile("".join(parts), re.S)


# 固定の部分が長いひな形から順に当てる（"{} が空" が "スライドの PDF が空" を取らないように）
_PATTERNS = tuple((_compile(source), source, target) for source, target in
                  sorted(_TABLE.items(), key=lambda item: -len(item[0].replace("{}", ""))))


def _inner(text: str, depth: int) -> str:
    """差し込まれた日本語の文を英語にする。深さの上限に達したか、表になければ原文のまま。"""
    if depth >= _MAX_DEPTH:
        return text
    shown = translate(text, depth + 1)
    return text if shown is None else shown


def internal_names(text: str) -> str:
    """文の中に残った内部名（p2_revision.spec_revision など）を、画面の項目名にする。"""
    from n1.web.pages.prof_reasons import SUB_LABELS
    from n1.web.strings import t

    for key in sorted(SUB_LABELS, key=len, reverse=True):
        if key in text:
            text = text.replace(key, t(SUB_LABELS[key]))
    return text


def _value(source: str, index: int, text: str, depth: int) -> str:
    """ひな形 source の index 番目に差し込まれた値。置き換えは _ROLES などで決めた位置だけ。"""
    role = _ROLES.get(source, {}).get(index)
    if role == "state":
        return state_label(text) if text in _STATES else text
    if role == "phase":
        return _PHASES.get(text, text)
    if role == "noun":
        return _NOUNS.get(text, text)
    if source in _LISTS:
        separator, joiner = _LISTS[source]
        text = joiner.join(_inner(part, depth) for part in text.split(separator))
    elif _MESSAGE_SLOTS.get(source) == index:
        return _inner(text, depth)
    return internal_names(text) if role == "name" else text


def translate(text: str, depth: int = 0):
    """表にある文なら英語、なければ None。"""
    for pattern, source, target in _PATTERNS:
        match = pattern.fullmatch(text)
        if match:
            pieces = _SLOT.split(target)
            values = enumerate(match.groups())
            return "".join(_value(source, *next(values), depth) if piece == "{}" else piece for piece in pieces)
    return None
