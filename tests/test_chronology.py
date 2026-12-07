"""Chronology Service: FR-08 (reviewed facts only), NFR-04 (sources), NFR-05 (labels), attorney acceptance."""
import unittest

from ledger.auth import AccessDenied
from ledger.chronology import ChronologyService, ChronologyStale
from tests.helpers import BILL_A, NOTE_A, AppCase, ingest, login


class ChronologyTests(AppCase):
    def setUp(self):
        self.app = self.make()
        self.L = self.app.ledger
        self.t = login(self.app, "para1")
        self.att = login(self.app, "att1")
        ingest(self.app, self.t, NOTE_A, "note.txt")
        ingest(self.app, self.t, BILL_A.replace("Invoice", "Statement No").replace("V-2001", "V-9999")
               .replace("03/02/2026", "05/05/2026"), "bill.txt")

    def verify(self, **match):
        f = next(x for x in self.L.facts_for_matter(self.t, "M-1") if all(x[k] == v for k, v in match.items()))
        self.L.record_passage_view(self.t, f["fact_id"])
        return self.L.review_action(self.t, f["fact_id"], "verify", f["version"])

    def test_FR08_with_zero_verified_facts_the_main_timeline_is_empty_not_fabricated(self):
        d = self.app.chronology.generate(self.t, "M-1")
        self.assertEqual(d["main"], [])
        self.assertGreater(len(d["needs_review"]), 0)
        self.assertIn("No facts have been verified yet", ChronologyService.to_markdown(d))

    def test_FR08_only_reviewed_facts_enter_the_main_timeline(self):
        self.verify(field_type="diagnosis", value="lumbar strain")
        self.verify(field_type="amount")
        d = self.app.chronology.generate(self.t, "M-1")
        self.assertEqual(len(d["main"]), 2)
        self.assertEqual({e["status"] for e in d["main"]}, {"Verified"})
        self.assertFalse(any(e["not_reviewed"] for e in d["main"]))
        review_ids = {e["fact_id"] for e in d["needs_review"]}
        self.assertFalse(review_ids & {e["fact_id"] for e in d["main"]})      # never merged

    def test_NFR04_every_entry_cites_document_page_and_passage(self):
        self.verify(field_type="diagnosis", value="lumbar strain")
        d = self.app.chronology.generate(self.t, "M-1")
        for e in d["main"] + d["needs_review"]:
            self.assertTrue(e["doc_id"] and e["page"] >= 1 and e["passage"])

    def test_NFR05_unreviewed_entries_carry_a_visible_label_in_every_output(self):
        d = self.app.chronology.generate(self.t, "M-1")
        self.assertTrue(all(e["not_reviewed"] for e in d["needs_review"]))
        md = ChronologyService.to_markdown(d)
        self.assertIn("NOT reviewed", md)
        self.assertEqual(md.count("Not reviewed:"), len(d["needs_review"]))

    def test_rejected_facts_never_appear(self):
        f = next(x for x in self.L.facts_for_matter(self.t, "M-1") if x["field_type"] == "diagnosis")
        self.L.review_action(self.t, f["fact_id"], "reject", f["version"])
        d = self.app.chronology.generate(self.t, "M-1")
        self.assertNotIn(f["fact_id"], [e["fact_id"] for e in d["main"] + d["needs_review"]])

    def test_entries_are_sorted_by_date_and_amounts_are_formatted(self):
        self.verify(field_type="amount")
        self.verify(field_type="date", value="2026-03-02")
        main = self.app.chronology.generate(self.t, "M-1")["main"]
        self.assertEqual([e["entry_date"] for e in main], ["2026-03-02", "2026-05-05"])
        self.assertIn("$1,250.00", main[1]["description"])

    def test_open_items_list_gaps_and_needs_info(self):
        f = next(x for x in self.L.facts_for_matter(self.t, "M-1") if x["field_type"] == "treatment")
        self.L.review_action(self.t, f["fact_id"], "needs_info", f["version"], note="request therapy notes")
        d = self.app.chronology.generate(self.t, "M-1")
        self.assertEqual(len(d["open_items"]["needs_info"]), 1)
        self.assertEqual(len(d["open_items"]["gaps"]), 1)
        self.assertIn("Missing record", ChronologyService.to_markdown(d))

    def test_only_an_attorney_can_accept_and_only_a_current_draft(self):
        self.verify(field_type="diagnosis", value="lumbar strain")
        d = self.app.chronology.generate(self.t, "M-1")
        with self.assertRaises(AccessDenied):
            self.app.chronology.accept(self.t, d["draft_id"])
        accepted = self.app.chronology.accept(self.att, d["draft_id"])
        self.assertEqual(accepted["accepted_by"], "att1")
        self.assertTrue(any(e["action"] == "chronology.accept" for e in self.app.audit.entries()))

    def test_accepting_a_stale_draft_is_refused(self):
        self.verify(field_type="diagnosis", value="lumbar strain")
        d = self.app.chronology.generate(self.t, "M-1")
        self.verify(field_type="amount")                      # facts change after the draft was made
        with self.assertRaises(ChronologyStale):
            self.app.chronology.accept(self.att, d["draft_id"])

    def test_intake_role_cannot_generate_a_chronology(self):
        with self.assertRaises(AccessDenied):
            self.app.chronology.generate(login(self.app, "intake1"), "M-1")


if __name__ == "__main__":
    unittest.main()
