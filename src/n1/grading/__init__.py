"""L5 採点・診断（設計 §3.1・§6・§6.1）。

- `score`：枠の算式（Fraction）、表示の half-up、Q4・Quiz・口頭の点。DB に触れない。
- `oral`：口頭の記録と三点照合。
- `quiz`：Q4 の人手点の取り込み（Q1–Q3 は L4 の機械採点を呼ぶ）。
- `grade`：教授の枠の入力、今の成績、ORAL_PENDING → READY → FINAL。
- M8・M9・RubricAmendment は Day 4。

入口の名前（ここでは再公開しない。起動時の副作用と循環を避けるため、使う側は次のモジュールから import する）：
`n1.grading.grade`（record_professor_inputs、current_grade、grade_view）、`n1.grading.oral`（record_oral、
oral_status）、`n1.grading.quiz`（Q4 の取り込み）、`n1.grading.score`（Score、Fraction の算式）。
層の位置：n1.specgate・n1.change・n1.runner・n1.mutation を使い、n1.web・n1.api から使われる。
"""
