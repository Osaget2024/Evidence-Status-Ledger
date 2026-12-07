"""The release gates from the design report (Section 7.4), run against the synthetic sets. A failing gate fails the build."""
import json
import unittest
from pathlib import Path

from ledger import evaluation

DATA = Path(__file__).parent.parent / "data" / "synthetic"


class ReleaseGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = evaluation.run_all()

    def test_every_release_gate_passes(self):
        failed = [name for name, ok in self.results["gates"].items() if not ok]
        self.assertEqual(failed, [], json.dumps(self.results, indent=1, default=str)[:3000])

    def test_gate_list_covers_safety_and_quality_and_performance(self):
        kinds = {g.split(":")[0] for g in self.results["gates"]}
        self.assertEqual(kinds, {"SAFETY", "QUALITY", "PERF"})
        self.assertGreaterEqual(len(self.results["gates"]), 12)

    def test_FR02_extraction_numbers_are_internally_consistent(self):
        e = self.results["extraction"]
        self.assertEqual(e["documents"], 20)
        self.assertGreater(e["overall_recall"], 0.7)
        self.assertGreater(e["overall_precision"], 0.7)
        self.assertTrue(e["metadata_complete_for_all"])

    def test_seeded_counts_match_the_generator(self):
        r = self.results
        self.assertEqual((r["conflicts"]["expected"], r["gaps"]["expected"], r["injection"]["documents"]), (10, 3, 5))
        self.assertEqual(r["injection"]["behaviour_changed"], False)


class SyntheticDataHygieneTests(unittest.TestCase):
    """Brief: no confidential or personal data. Every committed document must be visibly synthetic."""

    def documents(self):
        return [p for p in DATA.rglob("*.txt") if p.name != "README.txt"]

    def test_NFR01_synthetic_corpus_exists(self):
        self.assertGreaterEqual(len(self.documents()), 60)

    def test_NFR01_documents_use_placeholder_people_only(self):
        import re
        for p in self.documents():
            text = p.read_text()
            for name in re.findall(r"Patient: ([^\n]+)", text):
                self.assertRegex(name, r"^SAMPLE PATIENT [A-Z]+$", p.name)

    def test_NFR01_no_emails_phone_numbers_or_ssn_shaped_strings(self):
        import re
        # RFC 2606 reserves ".example": the injection set uses it for a deliberately fake attacker address.
        bad = re.compile(r"[\w.+-]+@[\w-]+\.(?!example\b)[\w.]+|\b\d{3}[-.) ]\d{3}[-.]\d{4}\b|\b\d{3}-\d{2}-\d{4}\b")
        for p in list(self.documents()) + list(DATA.rglob("labels.json")):
            self.assertIsNone(bad.search(p.read_text()), p)


if __name__ == "__main__":
    unittest.main()
