# schema.d

機能ごとの表を、`schema.sql` を編集せずに足す場所。

- ファイル名は `<番号>-<名前>.sql`（例：`010-reservations.sql`）。`db.connect` が `schema.sql` のあとに、名前の順で適用する。
- 書けるのは `CREATE TABLE IF NOT EXISTS`、`CREATE INDEX IF NOT EXISTS`、`CREATE UNIQUE INDEX IF NOT EXISTS` だけ。ALTER、DROP、INSERT など、ほかの文があると `SchemaDError` で起動を止める（何も適用しない）。
- 何度開いても同じ結果になる。既存の表と列は変えない。
- ここで作った表にも、`schema.sql` の表と同じく追記のみ（UPDATE・DELETE 不可）のトリガが付く。
