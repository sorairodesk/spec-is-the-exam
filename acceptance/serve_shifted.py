"""時計だけを進めて、候補のサーバーをそのまま起動する（L7）。

後続の M9 バッチの締切は 00:00 JST なので、日をまたがないと HTTP で作れない。このラッパーは n1 を読み込む前に
`datetime.datetime.now()` を N1_L7_SHIFT_HOURS 時間だけ進め、あとは `n1.api.serve.main()` に任せる。
製品のコードと DB は変えない。`time.time()` と SQLite の 'now' は進まない。使ったことは結果に残す。
"""

from __future__ import annotations

import datetime
import os
import sys

_REAL = datetime.datetime


def shifted(hours: int) -> type:
    delta = datetime.timedelta(hours=hours)

    class Kind(type(_REAL)):
        def __instancecheck__(cls, obj):  # 元の datetime も datetime と認める
            return isinstance(obj, _REAL)

    class Shifted(_REAL, metaclass=Kind):
        @classmethod
        def now(cls, tz=None):
            return _REAL.now(tz) + delta

    return Shifted


def main() -> None:
    hours = int(os.environ["N1_L7_SHIFT_HOURS"])
    if not 0 < hours <= 24 * 14:
        raise SystemExit("N1_L7_SHIFT_HOURS は 1〜336 にする")
    datetime.datetime = shifted(hours)
    sys.path.pop(0)  # acceptance/ を製品の import の対象にしない
    from n1.api.serve import main as serve
    print(f"N1_L7: datetime.now を {hours} 時間進めて起動", flush=True)
    serve()


if __name__ == "__main__":
    main()
