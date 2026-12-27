"""src/README.md の Mermaid 図が、今のコードと合っているかを ast で確かめる。

- classDiagram の class が src/n1 に実在する
- `A <|-- B` の B が A を基底に持つ（継承の矢印は本物の継承だけ）
- `X ..> P : satisfies` の X が、Protocol P のメンバーを持ち、P を基底にしていない
- クラスの中に書いたメンバー名が、クラスの本体（メソッド・属性・dataclass の欄）に実在する
- stateDiagram の遷移が core/attempts.py の TRANSITIONS と一致する
- 部品の図の矢印が本物の import で、本物の import はどれも図の矢印をたどって届く
"""

import ast
import re
import unittest
from pathlib import Path

from test_layers import collect_edges

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "n1"
README = ROOT / "src" / "README.md"

CLASS_OPEN = re.compile(r"^\s*class\s+(\w+)\s*(\{)?\s*$")
INHERIT = re.compile(r"^\s*(\w+)\s*<\|--\s*(\w+)\s*$")
SATISFIES = re.compile(r"^\s*(\w+)\s*\.\.>\s*(\w+)\s*:\s*satisfies\s*$")
MEMBER = re.compile(r"^\s*[+\-#~]?(\w+)")
EDGE = re.compile(r"^\s*(\w+)\s*-->\s*(\w+)\s*:")


def mermaid_blocks(kind):
    text = README.read_text(encoding="utf-8")
    blocks = re.findall(r"```mermaid\n(.*?)```", text, re.S)
    return [b for b in blocks if b.lstrip().startswith(kind)]


def collect_classes():
    found = {}
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef):
                found.setdefault(node.name, []).append(node)
    return found


def base_names(node):
    names = []
    for base in node.bases:
        if isinstance(base, ast.Name):
            names.append(base.id)
        elif isinstance(base, ast.Attribute):
            names.append(base.attr)
        elif isinstance(base, ast.Subscript) and isinstance(base.value, ast.Name):
            names.append(base.value.id)
    return names


def member_names(node):
    names = set()
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(item.name)
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            names.add(item.target.id)
        elif isinstance(item, ast.Assign):
            names.update(t.id for t in item.targets if isinstance(t, ast.Name))
    # self.x = ... を __init__ などで代入する属性
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == "self" \
                and isinstance(sub.ctx, ast.Store):
            names.add(sub.attr)
    return names


def inherited_members(node, classes, seen=None):
    """基底クラスのメンバーも含める（N1Error の status・code など）。"""
    seen = seen or set()
    names = set(member_names(node))
    for base in base_names(node):
        if base in classes and base not in seen:
            seen.add(base)
            for parent in classes[base]:
                names |= inherited_members(parent, classes, seen)
    return names


def parse_class_diagram(block):
    declared = {}  # name -> [member names]
    inherits, satisfies = [], []
    current = None
    for line in block.splitlines()[1:]:
        if current is not None:
            if line.strip() == "}":
                current = None
                continue
            stripped = line.strip()
            if stripped.startswith("<<") or not stripped:
                continue
            m = MEMBER.match(stripped)
            if m:
                declared[current].append(m.group(1))
            continue
        m = CLASS_OPEN.match(line)
        if m:
            declared.setdefault(m.group(1), [])
            if m.group(2):
                current = m.group(1)
            continue
        m = INHERIT.match(line)
        if m:
            inherits.append((m.group(1), m.group(2)))
            continue
        m = SATISFIES.match(line)
        if m:
            satisfies.append((m.group(1), m.group(2)))
    return declared, inherits, satisfies


class SrcReadmeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.classes = collect_classes()
        cls.diagrams = [parse_class_diagram(b) for b in mermaid_blocks("classDiagram")]

    def test_there_are_class_diagrams(self):
        self.assertGreaterEqual(len(self.diagrams), 4)

    def test_every_class_exists(self):
        for declared, inherits, satisfies in self.diagrams:
            names = set(declared)
            for pair in inherits + satisfies:
                names.update(pair)
            for name in sorted(names):
                self.assertIn(name, self.classes, f"{name} は src/n1 にクラスとして無い")

    def test_every_listed_member_exists(self):
        for declared, _, _ in self.diagrams:
            for name, members in declared.items():
                actual = set()
                for node in self.classes[name]:
                    actual |= inherited_members(node, self.classes)
                for member in members:
                    self.assertIn(member, actual, f"{name}.{member} がコードに無い")

    def test_inheritance_arrows_are_real_inheritance(self):
        seen = 0
        for _, inherits, _ in self.diagrams:
            for parent, child in inherits:
                seen += 1
                self.assertTrue(
                    any(parent in base_names(node) for node in self.classes[child]),
                    f"{child} は {parent} を基底に持たない",
                )
        self.assertGreater(seen, 0)

    def test_satisfies_arrows_are_structural_only(self):
        seen = 0
        for _, _, satisfies in self.diagrams:
            for impl, proto in satisfies:
                seen += 1
                proto_nodes = self.classes[proto]
                self.assertTrue(any("Protocol" in base_names(n) for n in proto_nodes), f"{proto} は Protocol ではない")
                needed = set()
                for node in proto_nodes:
                    needed |= member_names(node)
                have = set()
                for node in self.classes[impl]:
                    have |= member_names(node)
                    self.assertNotIn(proto, base_names(node), f"{impl} は {proto} を継承している。継承の矢印で描くこと")
                self.assertLessEqual(needed, have, f"{impl} に {proto} のメンバーが足りない: {sorted(needed - have)}")
        self.assertGreater(seen, 0)

    def test_state_diagram_matches_transitions(self):
        blocks = mermaid_blocks("stateDiagram")
        self.assertEqual(len(blocks), 1)
        drawn = set()
        for line in blocks[0].splitlines()[1:]:
            m = EDGE.match(line)
            if m:
                drawn.add((m.group(1), m.group(2)))

        tree = ast.parse((SRC / "core" / "attempts.py").read_text(encoding="utf-8"))
        table = None
        for node in tree.body:
            if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "TRANSITIONS":
                table = node.value
        self.assertIsNotNone(table, "TRANSITIONS が見つからない")
        actual = set()
        for key, value in zip(table.keys, table.values):
            actual.add((key.attr, value.elts[0].attr))
        self.assertEqual(drawn, actual)

        enum = next(n for n in self.classes["AttemptState"])
        members = {t.id for item in enum.body if isinstance(item, ast.Assign) for t in item.targets}
        self.assertEqual({s for pair in drawn for s in pair}, members)

    def test_package_arrows_match_imports(self):
        drawn = set()
        for block in mermaid_blocks("flowchart"):
            drawn |= set(re.findall(r"^\s*(\w+)\s*-->\s*(\w+)\s*$", block, re.M))
        actual = set(collect_edges())
        self.assertTrue(drawn)
        self.assertEqual(drawn - actual, set(), "図にあるが import がない矢印です。src/README.md から消してください")

        def reachable(start):
            seen, todo = set(), [start]
            while todo:
                node = todo.pop()
                for a, b in drawn:
                    if a == node and b not in seen:
                        seen.add(b)
                        todo.append(b)
            return seen

        missing = {(a, b) for a, b in actual if b not in reachable(a)}
        self.assertEqual(missing, set(), "図からたどれない import です。src/README.md の図に矢印を足してください")


if __name__ == "__main__":
    unittest.main()
