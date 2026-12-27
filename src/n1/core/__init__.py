"""L1 基盤（正規 JSON、DB、Git 証拠、状態機械、マニフェスト、判断ログの検証）。

最下層の1つ手前。n1.contracts だけを使い、ほかの部品は知らない。使う側は次のモジュールから import する
（ここでは再公開しない）：`n1.core.db`（open_db など）、`n1.core.attempts`（状態機械）、`n1.core.manifest`、
`n1.core.canonical`、`n1.core.evidence`、`n1.core.decisions`（M1 判断ログの検証。元は n1.specgate.decisions）。
"""
