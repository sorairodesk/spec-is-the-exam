"""層ごとのテストを unittest で実行する。

使い方: python3 tools/run_tests.py <層>   例: l1
src/ を sys.path に入れ、tests/<層>/ を discover する。失敗があれば終了コードは非0。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    if len(argv) != 2 or "/" in argv[1] or argv[1].startswith("."):
        print("usage: run_tests.py <layer>  (例: l1)", file=sys.stderr)
        return 2
    start = ROOT / "tests" / argv[1]
    if not start.is_dir():
        print(f"tests directory not found: {start}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(start))
    suite = unittest.defaultTestLoader.discover(str(start), pattern="test_*.py", top_level_dir=str(start))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun == 0:
        print("no tests discovered", file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
