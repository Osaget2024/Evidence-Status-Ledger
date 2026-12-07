"""Conflict and Gap Detector: FR-06, FR-07. Pure rule tests, then end-to-end resolution through the ledger."""
import json
import unittest
from datetime import date
from pathlib import Path

from ledger.detector import ConflictGapDetector as D
from ledger.factledger import LedgerError, PassageNotViewed, StaleWriteError, TransitionError
from tests.helpers import BILL_A, NOTE_A, BILL_A_WRONG_AMOUNT, AppCase, ingest, login


def fact(fid, doc, ftype, value, prov="Sample Orthopedics", ref="V-1", day="2026-03-02", status="Extracted", page=1):
    return {"fact_id": fid, "doc_id": doc, "field_type": ftype, "value": value, "event_provider": prov,
            "event_ref": ref, "event_date": day, "status": status, "page": page}


class ConflictRuleTests(unittest.TestCase):
    def test_same_ref_different_dates_conflict(self):
        sets = D.conflict_sets([fact("a", "d1", "date", "2026-03-02"), fact("b", "d2", "date", "2026-03-04", day="2026-03-04")])
        self.assertEqual(list(sets), [frozenset({"a", "b"})])

    def test_same_date_different_amounts_conflict_without_a_ref(self):
        sets = D.conflict_sets([fact("a", "d1", "amount", "1250.00", ref=None), fact("b", "d2", "amount", "1520.00", ref=None)])
        self.assertEqual(len(sets), 1)

    def test_equal_values_after_normalisation_do_not_conflict(self):
        self.assertEqual(D.conflict_sets([fact("a", "d1", "amount", "1250.00"), fact("b", "d2", "amount", "1250.00")]), {})

    def test_different_providers_do_not_conflict(self):
        self.assertEqual(D.conflict_sets([fact("a", "d1", "amount", "1.00"), fact("b", "d2", "amount", "2.00", prov="Other Clinic")]), {})

    def test_same_document_never_conflicts(self):
        self.assertEqual(D.conflict_sets([fact("a", "d1", "amount", "1.00"), fact("b", "d1", "amount", "2.00")]), {})

    def test_multi_valued_fields_are_not_conflicts(self):
        self.assertEqual(D.conflict_sets([fact("a", "d1", "diagnosis", "lumbar strain"), fact("b", "d2", "diagnosis", "knee contusion")]), {})

    def test_rejected_facts_and_missing_provider_are_ignored(self):
        self.assertEqual(D.conflict_sets([fact("a", "d1", "amount", "1.00"), fact("b", "d2", "amount", "2.00", status="Rejected")]), {})
        self.assertEqual(D.conflict_sets([fact("a", "d1", "amount", "1.00", prov=None), fact("b", "d2", "amount", "2.00", prov=None)]), {})

    def test_overlapping_groups_merge_into_one_flag(self):
        facts = [fact("a", "d1", "amount", "1.00"), fact("b", "d2", "amount", "2.00"), fact("c", "d3", "amount", "3.00", ref=None)]
        self.assertEqual(list(D.conflict_sets(facts)), [frozenset({"a", "b", "c"})])


class GapRuleTests(unittest.TestCase):
    def fu(self, **kw):
        return fact("f", "d1", "follow_up", "2026-03-30", **kw)

    def test_overdue_without_a_record_is_a_gap(self):
        [(f, match, overdue)] = D.gaps([self.fu()], date(2026, 6, 1), 14)
        self.assertEqual((match, overdue), (None, True))

    def test_not_yet_overdue_is_not_flagged(self):
        [(_, match, overdue)] = D.gaps([self.fu()], date(2026, 4, 10), 14)
        self.assertFalse(overdue)

    def test_matching_visit_in_another_document_closes_the_gap(self):
        visit = fact("v", "d2", "date", "2026-04-01", day="2026-04-01", ref="V-2")
        [(_, match, _)] = D.gaps([self.fu(), visit], date(2026, 6, 1), 14)
        self.assertEqual(match["fact_id"], "v")

    def test_visit_with_a_different_provider_does_not_count(self):
        visit = fact("v", "d2", "date", "2026-04-01", prov="Somewhere Else")
        [(_, match, _)] = D.gaps([self.fu(), visit], date(2026, 6, 1), 14)
        self.assertIsNone(match)

    def test_own_document_date_does_not_count(self):
        own = fact("o", "d1", "date", "2026-03-29")
        [(_, match, _)] = D.gaps([self.fu(), own], date(2026, 6, 1), 14)
        self.assertIsNone(match)


class SeededDataTests(AppCase):
    """FR-06 / FR-07 against the hand-labelled synthetic sets (also run by scripts/evaluate.py)."""

    def test_FR06_at_least_nine_of_ten_seeded_conflicts_are_flagged_with_no_false_flags(self):
        from ledger import evaluation
        r = evaluation.conflict_detection()
        self.assertGreaterEqual(r["found"], 9)
        self.assertEqual(r["found"], r["expected"])
        self.assertEqual(r["false_flags"], 0)

    def test_FR07_seeded_gaps_surface_in_the_open_items_list(self):
        from ledger import evaluation
        r = evaluation.gap_detection()
        self.assertEqual((r["found"], r["false_gaps"], r["control_gaps"]), (3, 0, 0))


class ResolutionTests(AppCase):
    def setUp(self):
        self.app = self.make()
        self.L = self.app.ledger
        self.t = login(self.app, "para1")
        self.d_note, _ = ingest(self.app, self.t, NOTE_A, "note.txt")
        self.d_bill, _ = ingest(self.app, self.t, BILL_A.replace("03/02/2026", "03/04/2026"), "bill.txt")   # date conflict
        self.d_ok, _ = ingest(self.app, self.t, BILL_A.replace("Invoice", "Statement No"), "bill2.txt")      # agrees with the note
        self.flag = self.L.conflicts(self.t, "M-1")[0]

    def versions(self):
        return {f["fact_id"]: f["version"] for f in self.flag["facts"]}

    def refresh(self):
        self.flag = self.L.get_conflict(self.t, self.flag["flag_id"])

    def by_doc(self, doc):
        return next(f for f in self.flag["facts"] if f["doc_id"] == doc)

    def test_FR06_conflicting_facts_are_marked_and_stay_out_of_the_main_timeline(self):
        self.assertEqual({f["status"] for f in self.flag["facts"]}, {"Conflicting"})
        self.assertEqual(self.flag["facts"][0]["field_type"], "date")
        self.assertEqual(len(self.flag["facts"]), 3)
        self.assertEqual(self.app.chronology.generate(self.t, "M-1")["main"], [])

    def test_FR06_both_sources_are_listed(self):
        self.assertIn(self.d_note, self.flag["description"])
        self.assertIn(self.d_bill, self.flag["description"])

    def test_a_conflicting_fact_cannot_be_verified_on_its_own(self):
        f = self.by_doc(self.d_note)
        self.L.record_passage_view(self.t, f["fact_id"])
        with self.assertRaises(TransitionError):
            self.L.review_action(self.t, f["fact_id"], "verify", f["version"])

    def test_resolution_requires_viewing_the_kept_passage(self):
        f = self.by_doc(self.d_note)
        with self.assertRaises(PassageNotViewed):
            self.L.resolve_conflict(self.t, self.flag["flag_id"], [f["fact_id"]], self.versions())

    def test_resolution_keeps_corroborating_facts_and_rejects_the_odd_one_out(self):
        keep = [self.by_doc(self.d_note), self.by_doc(self.d_ok)]
        for f in keep:
            self.L.record_passage_view(self.t, f["fact_id"])
        self.L.resolve_conflict(self.t, self.flag["flag_id"], [f["fact_id"] for f in keep], self.versions(), "bill had a typo")
        self.refresh()
        self.assertTrue(self.flag["resolved"])
        status = {f["doc_id"]: f["status"] for f in self.flag["facts"]}
        self.assertEqual(status, {self.d_note: "Verified", self.d_ok: "Verified", self.d_bill: "Rejected"})
        self.assertEqual(self.L.conflicts(self.t, "M-1"), [])
        resolve = [e for e in self.app.audit.entries() if e["action"] == "conflict.resolve"][0]
        self.assertIn(self.by_doc(self.d_bill)["fact_id"], resolve["before_value"])     # both versions are logged
        self.assertIn("kept", resolve["after_value"])

    def test_keeping_facts_that_disagree_is_refused(self):
        a, b = self.by_doc(self.d_note), self.by_doc(self.d_bill)
        for f in (a, b):
            self.L.record_passage_view(self.t, f["fact_id"])
        with self.assertRaises(TransitionError):
            self.L.resolve_conflict(self.t, self.flag["flag_id"], [a["fact_id"], b["fact_id"]], self.versions())

    def test_resolution_on_stale_versions_is_refused(self):
        f = self.by_doc(self.d_note)
        self.L.record_passage_view(self.t, f["fact_id"])
        with self.assertRaises(StaleWriteError):
            self.L.resolve_conflict(self.t, self.flag["flag_id"], [f["fact_id"]], {k: 99 for k in self.versions()})

    def test_rejecting_the_odd_fact_lets_the_detector_close_the_flag(self):
        odd = self.by_doc(self.d_bill)
        self.L.review_action(self.t, odd["fact_id"], "reject", odd["version"], note="bill typo")
        self.app.detector.run("M-1")
        self.assertEqual(self.L.conflicts(self.t, "M-1"), [])
        ok = self.by_doc(self.d_ok)
        self.L.record_passage_view(self.t, ok["fact_id"])
        fresh = self.L.get_fact(self.t, ok["fact_id"])
        self.assertEqual(self.L.review_action(self.t, ok["fact_id"], "verify", fresh["version"])["status"], "Verified")

    def test_a_later_document_can_turn_a_verified_fact_into_a_conflict(self):
        app = self.make()
        t = login(app, "para1")
        ingest(app, t, NOTE_A, "n.txt")
        f = next(x for x in app.ledger.facts_for_matter(t, "M-1") if x["field_type"] == "date")
        app.ledger.record_passage_view(t, f["fact_id"])
        app.ledger.review_action(t, f["fact_id"], "verify", f["version"])
        ingest(app, t, BILL_A.replace("03/02/2026", "03/09/2026"), "late.txt")
        self.assertEqual(app.ledger.get_fact(t, f["fact_id"])["status"], "Conflicting")
        self.assertEqual(app.chronology.generate(t, "M-1")["main"], [])

    def test_FR07_gap_closes_itself_when_the_missing_record_arrives(self):
        self.assertEqual(len(self.L.gaps(self.t, "M-1")), 1)          # follow-up 2026-03-30 has no later visit
        visit = NOTE_A.replace("V-2001", "V-2050").replace("03/02/2026", "04/01/2026").replace("Follow-up: 03/30/2026\n", "")
        ingest(self.app, self.t, visit, "visit.txt")
        self.assertEqual(self.L.gaps(self.t, "M-1"), [])
        self.assertEqual(len(self.L.gaps(self.t, "M-1", include_resolved=True)), 1)

    def test_FR07_gap_can_be_closed_by_a_reviewer_with_a_reason(self):
        gap = self.L.gaps(self.t, "M-1")[0]
        with self.assertRaises(LedgerError):
            self.L.close_gap(self.t, gap["flag_id"], "")
        self.L.close_gap(self.t, gap["flag_id"], "patient cancelled the follow-up")
        self.assertEqual(self.L.gaps(self.t, "M-1"), [])


if __name__ == "__main__":
    unittest.main()
