"""Write-control tests: the security-critical core of the design (NFR-06, FR-13, FR-04, NFR-10).

Design report 8.3: status-transition enforcement must be proven against unauthenticated and
non-Workbench callers. These tests try every path we know to set Verified, Conflicting or
Attorney conclusion without the sanctioned actor.
"""
import sqlite3
import unittest

from ledger.auth import AccessDenied, AuthError
from ledger.factledger import CapabilityError, LedgerError, PassageNotViewed, SourceError, StaleWriteError, TransitionError
from ledger.models import CandidateFact
from tests.helpers import NOTE_A, AppCase, ingest, login


class WriteControlTests(AppCase):
    def setUp(self):
        self.app = self.make()
        self.L = self.app.ledger
        self.t = login(self.app, "para1")
        self.doc, _ = ingest(self.app, self.t, NOTE_A, "note.txt")
        self.fact = next(f for f in self.L.facts_for_matter(self.t, "M-1") if f["field_type"] == "diagnosis")

    # ---- NFR-06: nobody but an authenticated human reviewer can set Verified ----------
    def test_NFR06_unauthenticated_and_wrong_role_callers_cannot_verify(self):
        v = self.fact["version"]
        with self.assertRaises(AuthError):
            self.L.review_action(None, self.fact["fact_id"], "verify", v)
        with self.assertRaises(AuthError):
            self.L.review_action("forged-token", self.fact["fact_id"], "verify", v)
        for uid in ("intake1", "comp1"):
            with self.assertRaises(AccessDenied, msg=uid):
                self.L.review_action(login(self.app, uid), self.fact["fact_id"], "verify", v)
        self.assertEqual(self.L.get_fact(self.t, self.fact["fact_id"])["status"], "Extracted")

    def test_NFR06_internal_capabilities_cannot_be_forged_or_reissued(self):
        for bad in (None, "", "workbench", "detector", "0" * 32):
            with self.assertRaises(CapabilityError):
                self.L.commit_candidates(bad, self.doc, [], "m", "p")
            with self.assertRaises(CapabilityError):
                self.L.detector_flag_conflict(bad, "M-1", [self.fact["fact_id"]], "x")
        with self.assertRaises(CapabilityError):
            self.L.issue_capability("detector")
        self.assertTrue(any(e["action"] == "denied.capability" for e in self.app.audit.entries()))

    def test_NFR06_extraction_capability_cannot_write_conflicting_and_detector_cannot_insert(self):
        with self.assertRaises(CapabilityError):  # extraction secret used where the detector secret is required
            self.L.detector_flag_conflict(self.app.pipeline.cap, "M-1", [self.fact["fact_id"]], "x")
        with self.assertRaises(CapabilityError):
            self.L.commit_candidates(self.app.detector.cap, self.doc, [], "m", "p")

    def test_NFR06_ledger_rechecks_passages_even_for_the_extraction_capability(self):
        bogus = CandidateFact("diagnosis", "paralysis", 1, "Diagnosis: paralysis")
        with self.assertRaises(SourceError):
            self.L.commit_candidates(self.app.pipeline.cap, self.doc, [bogus], "m", "p")

    def test_NFR06_review_actions_cannot_set_conflicting_or_conclusions(self):
        for action in ("conflicting", "attorney_conclusion", "set_status"):
            with self.assertRaises(LedgerError):
                self.L.review_action(self.t, self.fact["fact_id"], action, self.fact["version"])

    def test_NFR06_attorney_conclusion_requires_an_attorney_and_a_verified_fact(self):
        fid, v = self.fact["fact_id"], self.fact["version"]
        att = login(self.app, "att1")
        with self.assertRaises(TransitionError):
            self.L.record_attorney_conclusion(att, fid, v)           # still Extracted
        self.L.record_passage_view(self.t, fid)
        verified = self.L.review_action(self.t, fid, "verify", v)
        with self.assertRaises(AccessDenied):
            self.L.record_attorney_conclusion(self.t, fid, verified["version"])   # a paralegal
        done = self.L.record_attorney_conclusion(att, fid, verified["version"], "relied on in demand")
        self.assertEqual((done["status"], done["reviewer_id"]), ("Attorney conclusion", "att1"))

    # ---- database-level defence in depth ------------------------------------------------
    def sql(self, statement, params=()):
        with self.app.db.tx() as c:
            c.execute(statement, params)

    def test_db_refuses_facts_inserted_as_verified(self):
        for status in ("Verified", "Conflicting", "Rejected", "Attorney conclusion"):
            with self.assertRaises(sqlite3.IntegrityError, msg=status):
                self.sql("INSERT INTO fact (fact_id, matter_id, doc_id, field_type, value, page, passage, status, created_at,"
                         " reviewer_id, reviewed_at) VALUES ('X1','M-1',?,'date','2026-01-01',1,'p',?,'now','para1','now')",
                         (self.doc, status))

    def test_db_refuses_verified_without_a_logged_passage_view(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE fact SET status='Verified', reviewer_id='para1', reviewed_at='now' WHERE fact_id=?",
                     (self.fact["fact_id"],))

    def test_db_refuses_verified_by_a_non_reviewer_even_with_a_view_row(self):
        self.sql("INSERT INTO passage_view (fact_id, fact_version, reviewer_id, viewed_at) VALUES (?,?,?,'now')",
                 (self.fact["fact_id"], self.fact["version"], "intake1"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE fact SET status='Verified', reviewer_id='intake1', reviewed_at='now' WHERE fact_id=?",
                     (self.fact["fact_id"],))

    def test_db_refuses_verified_without_reviewer_identity(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE fact SET status='Verified' WHERE fact_id=?", (self.fact["fact_id"],))

    def test_db_refuses_attorney_conclusion_by_a_paralegal(self):
        fid = self.fact["fact_id"]
        self.L.record_passage_view(self.t, fid)
        self.L.review_action(self.t, fid, "verify", 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE fact SET status='Attorney conclusion', reviewer_id='para1', reviewed_at='now' WHERE fact_id=?", (fid,))

    def test_NFR10_db_refuses_audit_edits_and_deletes_and_fact_deletes(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE audit_entry SET actor='someone-else' WHERE entry_id=1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("DELETE FROM audit_entry")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("DELETE FROM fact WHERE fact_id=?", (self.fact["fact_id"],))

    def test_NFR10_audit_hash_chain_detects_tampering(self):
        self.assertEqual(self.app.audit.verify_chain(), (True, None))
        self.app.db.conn.execute("DROP TRIGGER audit_no_update")     # an attacker with file access removes the guard...
        self.app.db.conn.execute("UPDATE audit_entry SET actor='forged' WHERE entry_id=3")
        ok, bad = self.app.audit.verify_chain()                       # ...but cannot hide the edit
        self.assertEqual((ok, bad), (False, 3))

    # ---- FR-13: Verify unlocks only after the passage was opened ---------------------------
    def test_FR13_verify_is_blocked_until_the_passage_is_viewed(self):
        fid, v = self.fact["fact_id"], self.fact["version"]
        for _ in range(3):
            with self.assertRaises(PassageNotViewed):
                self.L.review_action(self.t, fid, "verify", v)
        self.assertEqual(len([e for e in self.app.audit.entries() if e["action"] == "denied.verify_without_view"]), 3)
        self.L.record_passage_view(self.t, fid)
        self.assertEqual(self.L.review_action(self.t, fid, "verify", v)["status"], "Verified")

    def test_FR13_another_reviewers_view_does_not_unlock_verify(self):
        fid, v = self.fact["fact_id"], self.fact["version"]
        self.L.record_passage_view(login(self.app, "para2"), fid)
        with self.assertRaises(PassageNotViewed):
            self.L.review_action(self.t, fid, "verify", v)

    def test_FR13_a_new_version_needs_a_new_view(self):
        fid = self.fact["fact_id"]
        self.L.record_passage_view(self.t, fid)
        corrected = self.L.review_action(self.t, fid, "correct", 1, new_value="contusion")   # appears in the passage
        self.assertEqual(corrected["version"], 2)
        with self.assertRaises(PassageNotViewed):
            self.L.review_action(self.t, fid, "verify", 2)

    def test_FR13_flagging_needs_info_does_not_invalidate_the_view(self):
        fid = self.fact["fact_id"]
        self.L.record_passage_view(self.t, fid)
        self.L.review_action(self.t, fid, "needs_info", 1, note="ask provider for chart")
        self.assertEqual(self.L.review_action(self.t, fid, "verify", 1)["status"], "Verified")

    # ---- optimistic locking ------------------------------------------------------------
    def test_stale_write_is_rejected_and_logged(self):
        fid = self.fact["fact_id"]
        other = login(self.app, "para2")
        self.L.record_passage_view(self.t, fid)
        self.L.review_action(self.t, fid, "verify", 1)                       # version -> 2
        with self.assertRaises(StaleWriteError):
            self.L.review_action(other, fid, "reject", 1)
        self.assertTrue(any(e["action"] == "rejected.stale_write" and e["actor"] == "para2" for e in self.app.audit.entries()))
        self.assertEqual(self.L.get_fact(self.t, fid)["status"], "Verified")

    # ---- transitions -------------------------------------------------------------------
    def test_rejected_is_terminal(self):
        fid = self.fact["fact_id"]
        self.L.review_action(self.t, fid, "reject", 1, note="wrong record")
        for action in ("verify", "correct", "reject", "needs_info"):
            with self.assertRaises(LedgerError, msg=action):
                self.L.review_action(self.t, fid, action, 2, new_value="x", note="n")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE fact SET status='Extracted' WHERE fact_id=?", (fid,))

    def test_verified_fact_cannot_be_verified_twice(self):
        fid = self.fact["fact_id"]
        self.L.record_passage_view(self.t, fid)
        self.L.review_action(self.t, fid, "verify", 1)
        with self.assertRaises(TransitionError):
            self.L.review_action(self.t, fid, "verify", 2)

    def test_unknown_fact_and_action(self):
        with self.assertRaises(LedgerError):
            self.L.review_action(self.t, "F-nope", "verify", 1)
        with self.assertRaises(LedgerError):
            self.L.review_action(self.t, self.fact["fact_id"], "approve", 1)


if __name__ == "__main__":
    unittest.main()
