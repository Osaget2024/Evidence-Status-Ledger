"""Architecture conformance: the layered design (design report 4.4) says dependencies point only downward.

Adding a module to `ledger/` fails this test until it is given a layer on purpose.
"""
import ast
import unittest
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "ledger"

# 0 foundation, 1 independent services, 2 identity, 3 intake/guard/queue, 4 the Fact Ledger,
# 5 orchestration and read-side services, 6 composition root, 7 presentation, 8 entry points.
LAYER = {
    "util": 0, "models": 0, "config": 0, "normalize": 0, "db": 0, "__init__": 0,
    "audit": 1, "validator": 1, "extraction": 1,
    "auth": 2,
    "documents": 3, "queue": 3, "guard": 3,
    "factledger": 4,
    "detector": 5, "chronology": 5, "oversight": 5, "pipeline": 5,
    "app": 6,
    "web": 7, "evaluation": 7,
    "cli": 8, "__main__": 9,
}


def imports(path: Path):
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            if node.module:
                found.add(node.module.split(".")[0])
            else:
                found.update(a.name for a in node.names)
    return found


class LayeringTests(unittest.TestCase):
    def test_every_module_has_a_declared_layer(self):
        modules = {p.stem for p in PKG.glob("*.py")}
        self.assertEqual(modules - set(LAYER), set(), "give new modules a layer in tests/test_architecture.py")
        self.assertEqual(set(LAYER) - modules, set(), "remove deleted modules from the layer table")

    def test_dependencies_only_point_downward(self):
        bad = []
        for p in PKG.glob("*.py"):
            for dep in imports(p):
                if dep in LAYER and LAYER[dep] >= LAYER[p.stem] and dep != p.stem:
                    bad.append(f"{p.stem} (layer {LAYER[p.stem]}) imports {dep} (layer {LAYER[dep]})")
        self.assertEqual(bad, [])

    def test_NFR12_extraction_service_depends_on_nothing_but_text_normalisation(self):
        self.assertEqual(imports(PKG / "extraction.py") - {"normalize"}, set())

    def test_only_the_ledger_and_its_helpers_write_facts(self):
        """No module other than factledger.py contains SQL that writes to the fact table."""
        writers = []
        for p in PKG.glob("*.py"):
            text = p.read_text().lower()
            if any(s in text for s in ("insert into fact ", "update fact ", "delete from fact")):
                writers.append(p.stem)
        self.assertEqual(writers, ["factledger"])


if __name__ == "__main__":
    unittest.main()
