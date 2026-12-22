# schema.d

機能ごとの表を、`schema.sql` を編集せずに足す場所。

- ファイル名は `<番号>-<名前>.sql`（例：`010-reservations.sql`）。`db.connect` が `schema.sql` のあとに、名前の順で適用する。
- 書けるのは `CREATE TABLE IF NOT EXISTS`、`CREATE INDEX IF NOT EXISTS`、`CREATE UNIQUE INDEX IF NOT EXISTS` だけ。ALTER、DROP、INSERT など、ほかの文があると `SchemaDError` で起動を止める（何も適用しない）。
- 何度開いても同じ結果になる。既存の表と列は変えない。
- ここで作った表にも、`schema.sql` の表と同じく追記のみ（UPDATE・DELETE 不可）のトリガが付く。

## 追記のみを外す

更新や削除が要る表には、同じファイルに `-- n1:mutable <表の名前>` の行を書く。その表にだけ UPDATE・DELETE を拒否するトリガを付けない。

```sql
-- n1:mutable exam_points
CREATE TABLE IF NOT EXISTS exam_points(...);
```

- 指せるのは同じファイルで作る表だけ。`schema.sql` の表や、ほかのファイルの表を指すと `SchemaDError` で止める。
- 指定のない表は、これまでどおり追記のみ。
