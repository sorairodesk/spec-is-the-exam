# 隔離実行の報告（L2、Day 2 後半）

Day 1 と Day 2 前半の記録は `isolation-poc-2026-12-22.md` にある。この報告は、L0 の実際の契約ケースを隔離 worker で走らせた結果と、そのために変えた点をまとめる。上限は `L-2026.12.22-2` のまま変えていない。

## 判定の要約

| 対象 | 元版→変更版 | 期待値との一致 |
| --- | --- | --- |
| p1_contract | p1 の参照実装 | 採点 22/22、前提検証 8/8 |
| c2 | p1→c2 | F2P 3/3、P2P 5/5 |
| c1 | p1→c1 | F2P 3/3、P2P 5/5 |
| c6 | p1→c6 | F2P 2/2、P2P 5/5 |

- 不一致は 0 件である。期待値（`materials/expected/`）は変えていない。期待値は worker に渡さず、監督側（`n1.runner.suite.score`）で比べる。
- 参照実装（`materials/reference/*/library_submission.py`）はホストでバイト列として読むだけで、import・exec はしていない。
- `python3 tools/run_tests.py l2` は 60 件すべて成功（114 秒、実 podman）。`python3 tools/run_tests.py l1` は 102 件すべて成功。終了後の `podman ps -a` は空だった。

## worker イメージ

- タグは `localhost/n1-worker:d2b`。
- Image ID は `349e1fddc8a2eedac2b00922c8a13aaa1a21ce8829f59f03fcb39c904de1631e`、manifest の digest は `sha256:395c3d55c8551a738ee04d5dce121a88096095517c6d964f5072a308ea56f4c5`。
- `runner/.containerignore` で `__pycache__` と `*.pyc` を除き、COPY の後にも消している。イメージの中の `/opt/harness` は `main.py` と `student_host.py` だけであることを `find` で確かめた。

## 変えた点

### 型と契約

- `src/n1/runner/_types.py` を消し、`n1.contracts` の `CaseResult`・`RunResult`・`StepObservation` を使う。
- `n1.contracts` に無い `CaseVerdict`（照合の結果）と `RunMeta`（Run の識別子）は `n1.runner` に置いた。
- `run_cases` は、提出物に `library_contract.py` があっても `materials/public/library_contract.py` で必ず上書きする。監督記録の note に `contract=library_contract.py sha256=<hex>` を残し、学生の写しを置き換えたときは `(submitted copy replaced)` を付ける。いまの公式の契約の sha256 は `a22fb4df8607d1bbcedf952cf3b27782aeac05ec2f03e154c49cc59d168a1826`。

### 値の受け渡し

- 台本の配列は tuple で学生コードへ渡す。参照実装の `init_library` は tuple を要求し、list を渡すと `InvalidInput` になって後の手順が解決できなかったためである（interfaces §1「タプルは配列」の逆変換）。`$raw` で渡す値は list のまま。
- 戻り値の dict は `{"type":"dict","items":[[k,v],...]}` とし、中身まで比べる。以前は `{"type":"dict"}` に潰れていた。
- set・frozenset は `{"type":"set"|"frozenset","items":[...]}` とする。
- 契約のクラスそのものでない dataclass（同じ名前の別クラスを含む）は `OtherType:<名前>` とし、契約の型としては通さない。

### 学生プロセスの異常（P2-4 の前倒し）

学生プロセスが応答のパイプを壊したり、途中で終了したりすると、これまでは malformed や missing になり、undetermined として扱われていた。学生が自分のケースを判定不能にできる経路になるため、次のように変えた。

- 規約違反（JSON でない応答、トークンの不一致、余分な応答など）は、ケースを completed とし、全手順を `raise "OtherException:ProtocolViolation"` にする。
- 資源の上限に当たらない終了は、全手順を `raise "OtherException:ProcessExit"` にする。
- 資源の上限に当たった終了は、これまでどおり resource_exceeded にする。
- malformed と missing が残るのは、ハーネス親の構造化チャネル（fd 3）が壊れたときと監督の段の異常だけになった。台本の誤り（ScriptError）は malformed のまま。

## 残る課題

- Run 全体の CPU 上限（30 秒）を学生が使い切ると、Run が infra_error（準備保留）になる。ケースの上限ちょうどまで回るケースを10件ほど並べると起こせる。P2-6 の「ケース単位の超過は fail」と食い違うので、limits の見直しが要る。
- 契約はいまリポジトリの `materials/public/library_contract.py` を直接渡している。将来は承認済み manifest が指す契約を渡すべきである。
- 変異（mutation）の実行は L5 の範囲で、まだ走らせていない。
- p1_contract を各カードの変更後の参照実装で走らせる確認はしていない。
