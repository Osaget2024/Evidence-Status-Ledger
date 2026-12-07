"""Review actions, statuses, history and oversight: FR-04, FR-05, FR-09, NFR-05, NFR-13."""
import json
import unittest

from ledger.factledger import LedgerError, SourceError, TransitionError
from tests.helpers import BILL_A, NOTE_A, AppCase, ingest, login


class ReviewFlowTests(AppCase):
    def setUp(self):
        self.app = self.make()
        self.L = self.app.ledger
        self.t = login(self.app, "para1")
        ingest(self.app, self.t, NOTE_A, "note.txt")
        ingest(self.app, self.t, BILL_A, "bill.txt")

    def facts(self, **kw):
        return [f for f in self.L.facts_for_matter(self.t, "M-1") if all(f[k] == v for k, v in kw.items())]

    def test_FR04_ai_output_always_starts_as_extracted(self):
        self.assertTrue(self.facts())
        self.assertEqual({f["status"] for f in self.facts()}, {"Extracted"})
        self.assertTrue(all(f["model_version"] and f["prompt_version"] for f in self.facts()))   # NFR-09 stamping

    def test_FR04_no_verified_fact_lacks_reviewer_and_timestamp(self):
        for f in self.facts(field_type="diagnosis"):
            self.L.record_passage_view(self.t, f["fact_id"])
            self.L.review_action(self.t, f["fact_id"], "verify", f["version"])
        verified = self.facts(status="Verified")
        self.assertEqual(len(verified), 2)
        self.assertTrue(all(f["reviewer_id"] == "para1" and f["reviewed_at"] for f in verified))

    def test_FR05_correct_keeps_previous_value_and_needs_a_fresh_verify(self):
        f = self.facts(field_type="amount")[0]
        with self.assertRaises(TransitionError):          # same value after normalisation is not a correction
            self.L.review_action(self.t, f["fact_id"], "correct", f["version"], new_value="1250")
        d = self.facts(field_type="diagnosis")[0]
        c = self.L.review_action(self.t, d["fact_id"], "correct", d["version"], new_value="contusion of left knee")
        self.assertEqual((c["status"], c["previous_value"], c["value"], c["version"]),
                         ("Extracted", "lumbar strain", "contusion of left knee", d["version"] + 1))

    def test_FR05_a_correction_must_be_supported_by_the_cited_passage(self):
        d = self.facts(field_type="diagnosis")[0]
        for bad in ("fractured skull", "", "   "):
            with self.assertRaises(SourceError):
                self.L.review_action(self.t, d["fact_id"], "correct", d["version"], new_value=bad)

    def test_FR05_correcting_a_verified_fact_returns_it_to_extracted(self):
        d = self.facts(field_type="diagnosis")[0]
        self.L.record_passage_view(self.t, d["fact_id"])
        v = self.L.review_action(self.t, d["fact_id"], "verify", d["version"])
        c = self.L.review_action(self.t, d["fact_id"], "correct", v["version"], new_value="contusion of left knee")
        self.assertEqual(c["status"], "Extracted")
        self.assertEqual(c["reviewer_id"], "para1")     # last reviewer stays visible (NFR-05)

    def test_FR05_reject_and_needs_info(self):
        a, b = self.facts(field_type="treatment")[:2]
        r = self.L.review_action(self.t, a["fact_id"], "reject", a["version"], note="wrong visit")
        self.assertEqual((r["status"], r["review_note"]), ("Rejected", "wrong visit"))
        with self.assertRaises(LedgerError):
            self.L.review_action(self.t, b["fact_id"], "needs_info", b["version"], note="")     # must say what is needed
        n = self.L.review_action(self.t, b["fact_id"], "needs_info", b["version"], note="need full chart")
        self.assertEqual((n["needs_info"], n["status"], n["version"]), (1, "Extracted", b["version"]))

    def test_FR09_change_chain_of_five_corrected_facts_is_reconstructable(self):
        swap = {"lumbar strain": "contusion of left knee", "contusion of left knee": "lumbar strain",
                "physical therapy 2x weekly": "ibuprofen 600 mg", "ibuprofen 600 mg": "physical therapy 2x weekly",
                "office visit and therapy evaluation": "office visit"}
        targets = [f for f in self.facts() if f["value"] in swap]
        self.assertEqual(len(targets), 5)
        for f in targets:
            self.L.review_action(self.t, f["fact_id"], "correct", f["version"], new_value=swap[f["value"]], note="per source")
        corrected = [f for f in self.facts() if f["previous_value"]]
        self.assertEqual(len(corrected), 5)
        for f in corrected:
            chain = self.app.audit.entries(target_id=f["fact_id"])
            self.assertEqual(chain[0]["action"], "fact.create")
            change = next(e for e in chain if e["action"] == "fact.correct")
            self.assertEqual(json.loads(change["before_value"])["value"], f["previous_value"])
            self.assertEqual(json.loads(change["after_value"])["value"], f["value"])
            self.assertEqual((change["actor"], change["matter_id"]), ("para1", "M-1"))

    def test_NFR05_unreviewed_statuses_are_identifiable(self):
        from ledger.models import UNREVIEWED
        for f in self.facts():
            self.assertIn(f["status"], UNREVIEWED)   # the UI labels exactly these 'Not reviewed'

    def test_attorney_conclusion_is_terminal(self):
        d = self.facts(field_type="diagnosis")[0]
        self.L.record_passage_view(self.t, d["fact_id"])
        v = self.L.review_action(self.t, d["fact_id"], "verify", d["version"])
        att = login(self.app, "att1")
        c = self.L.record_attorney_conclusion(att, d["fact_id"], v["version"], "supports demand")
        with self.assertRaises(TransitionError):
            self.L.review_action(att, d["fact_id"], "reject", c["version"])

    def test_NFR13_rubber_stamping_pattern_is_detected_from_the_audit_log(self):
        self.app.oversight.min_secs = 3600            # any verification faster than an hour is 'too quick'
        for f in self.facts()[:6]:
            self.L.record_passage_view(self.t, f["fact_id"])
            self.L.review_action(self.t, f["fact_id"], "verify", f["version"])
        row = next(r for r in self.app.oversight.report(login(self.app, "comp1"), "M-1") if r["reviewer"] == "para1")
        self.assertEqual((row["verified"], row["edit_rate"], row["verification_rate"]), (6, 0.0, 1.0))
        self.assertTrue(row["possible_rubber_stamping"])
        self.assertIsNotNone(row["median_seconds_to_verify"])

    def test_NFR13_metrics_are_restricted_to_oversight_roles(self):
        from ledger.auth import AccessDenied
        with self.assertRaises(AccessDenied):
            self.app.oversight.report(self.t, "M-1")


if __name__ == "__main__":
    unittest.main()
