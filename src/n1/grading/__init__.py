"""L5 採点・診断（設計 §3.1・§6・§6.1）。

- `score`：枠の算式（Fraction）、表示の half-up、Q4・Quiz・口頭の点。DB に触れない。
- `oral`：口頭の記録と三点照合。
- `quiz`：Q4 の人手点の取り込み（Q1–Q3 は L4 の機械採点を呼ぶ）。
- `grade`：教授の枠の入力、今の成績、ORAL_PENDING → READY → FINAL。
- M8・M9・RubricAmendment は Day 4。
"""
