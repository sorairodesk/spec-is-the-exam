"""L6 画面の部品の入口（互換用の再公開）。

部品は画面ごとのファイルに分けた。ここは名前を 1 か所から取れるようにするだけで、中身を持たない。
- 共通：`format.py`（整形）、`components.py`（部品）、`layout.py`（ページの枠）、`strings.py`（文言）
- 画面：`pages/<画面>.py`（student_・prof_・submit_・booking_ の頭は U1 の持ち主、common_・無印は共通）
新しい画面の部品は `pages/` にファイルを足し、このファイルは編集しない（既存の名前を再公開するだけ）。
"""

from __future__ import annotations

from n1.api.render import Raw, escape as e, join_raw  # noqa: F401
from n1.web.components import *  # noqa: F401,F403
from n1.web.format import *  # noqa: F401,F403
from n1.web.layout import *  # noqa: F401,F403
from n1.web.pages.attempts import *  # noqa: F401,F403
from n1.web.pages.common_login import *  # noqa: F401,F403
from n1.web.pages.prof_grade import *  # noqa: F401,F403
from n1.web.pages.prof_home import *  # noqa: F401,F403
from n1.web.pages.prof_m9 import *  # noqa: F401,F403
from n1.web.pages.student_change import *  # noqa: F401,F403
from n1.web.pages.student_quiz import *  # noqa: F401,F403
from n1.web.pages.student_spec import *  # noqa: F401,F403
from n1.web.pages.submit_form import *  # noqa: F401,F403
