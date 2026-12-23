# schema.d

機能ごとの表を、`schema.sql` を編集せずに足す場所。

- ファイル名は `<番号>-<名前>.sql`（例：`010-reservations.sql`）。`db.connect` が `schema.sql` のあとに、名前の順で適用する。
- 書けるのは `CREATE TABLE IF NOT EXISTS`、`CREATE INDEX IF NOT EXISTS`、`CREATE UNIQUE INDEX IF NOT EXISTS` だけ。ALTER、DROP、INSERT など、ほかの文があると `SchemaDError` で起動を止める（何も適用しない）。
- 何度開いても同じ結果になる。既存の表と列は変えない。
- ここで作った表にも、`schema.sql` の表と同じく追記のみ（UPDATE・DELETE 不可）のトリガが付く。

## 追記のみを外す

更新や削除が要る表には、同じファイルに `-- n1:mutable <表の名前>` の行を書く。その表にだけ UPDATE・DELETE を拒否するトリガを付けない。

```sql
-- n1:mutable booking_slots
CREATE TABLE IF NOT EXISTS booking_slots(...);
```

- 指せるのは `db.py` の `MUTABLE_ALLOWED`（`booking_slots`・`booking_reservations`）にある表で、同じファイルで作るものだけ。ほかの表を指すと `SchemaDError` で止める。許可の追加は L1 の変更（interfaces §9.14）。
- 表名は `schema.sql` の表と、ほかの `schema.d` のファイルの表とぶつかってはならない。`sqlite_` で始まる名前も使えない（`SchemaDError`）。
- SQL は文字列・引用符・コメントを区別して文に分け、全ファイルを検査してから 1 つの取引で適用する。
- 指定のない表は、これまでどおり追記のみ。
