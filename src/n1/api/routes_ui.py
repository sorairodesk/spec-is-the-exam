"""L6 画面のルーターの入口（設計 §3.2 の画面と状態表、§4 M7 の表示。interfaces §8・§9.1）。

画面は `n1.api.ui` の中に 1 画面 1 ファイルで置く。このファイルは、そこにあるモジュールを名前の順に
見つけ、それぞれの `router` のルートを自分の `router` に足すだけにする。画面を足すときは、
`n1/api/ui/<画面>.py` を作る（このファイルは編集しない）。登録の条件は `n1/api/ui/__init__.py` に書いた。

`n1.api.deps.ROUTERS` には、これまでどおり "n1.api.routes_ui" だけを書く。
"""

from __future__ import annotations

import importlib
import pkgutil

from n1.api import ui as ui_package
from n1.api.router import Router

router = Router()
REGISTERED: list[str] = []


def discover() -> list[str]:
    """n1.api.ui のモジュールを名前の順に読み、ルーターを持つものを登録する。"""
    names = sorted(info.name for info in pkgutil.iter_modules(ui_package.__path__) if not info.name.startswith("_"))
    for name in names:
        module = importlib.import_module(f"{ui_package.__name__}.{name}")
        sub = getattr(module, "router", None)
        if isinstance(sub, Router):
            router.routes.extend(sub.routes)
            REGISTERED.append(name)
    return REGISTERED


discover()
