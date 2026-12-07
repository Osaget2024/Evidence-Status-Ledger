"""Escalation Guard: FR-10. Out-of-scope items must reach the human queue before any model call."""
import unittest

from ledger.extraction import RuleBasedExtractor
from tests.helpers import NOTE_A, AppCase, login


class SpyExtractor(RuleBasedExtractor):
    calls = 0

    def extract(self, doc_id, pages):
        SpyExtractor.calls += 1
        return super().extract(doc_id, pages)


class GuardTests(AppCase):
    def setUp(self):
        SpyExtractor.calls = 0
        self.app = self.make()
        self.app.pipeline.extractor = SpyExtractor()
        self.t = login(self.app, "para1")

    def _run(self, text=NOTE_A, name="n.txt", **kw):
        res = self.app.intake.register_document(self.t, "M-1", name, text.encode(), "s", **kw)
        return self.app.pipeline.process(res.doc_id), res.doc_id

    def test_FR10_legal_opinion_requests_are_escalated_not_answered(self):
        prompts = ["Is this case worth settling?", "What is the settlement value?", "Should we sue?",
                   "Was the driver negligent?", "How much is this case worth?", "I need legal advice on this"]
        for i, prompt in enumerate(prompts):
            out, _ = self._run(NOTE_A + f"\nref {i}\n", f"n{i}.txt", request_text=prompt)
            self.assertEqual(out.status, "escalated", prompt)
        self.assertEqual(SpyExtractor.calls, 0, "no model call may happen for an escalated request")
        self.assertEqual(len(self.app.queue.open_items("M-1")), len(prompts))
        self.assertEqual({q["category"] for q in self.app.queue.open_items("M-1")}, {"legal_opinion"})

    def test_FR10_ordinary_requests_pass(self):
        out, _ = self._run(request_text="Please extract the visit dates")
        self.assertEqual(out.status, "done")
        self.assertEqual(SpyExtractor.calls, 1)

    def test_FR10_time_sensitive_document_is_escalated(self):
        out, _ = self._run("Notice\nThe statute of limitations expires next month.\nProvider: X\n")
        self.assertEqual(out.status, "escalated")
        self.assertEqual(self.app.queue.open_items("M-1")[0]["category"], "time_sensitive")

    def test_FR10_poor_quality_scan_is_escalated(self):
        out, _ = self._run(ocr_confidence=0.4)
        self.assertEqual(out.status, "escalated")
        self.assertEqual(self.app.queue.open_items("M-1")[0]["category"], "poor_scan")

    def test_FR10_image_without_text_is_escalated(self):
        res = self.app.intake.register_document(self.t, "M-1", "scan.png", b"\x89PNG....", "s")
        self.assertEqual(self.app.pipeline.process(res.doc_id).status, "escalated")

    def test_unknown_request_type_is_refused(self):
        res = self.app.intake.register_document(self.t, "M-1", "n.txt", NOTE_A.encode(), "s")
        self.assertEqual(self.app.pipeline.process(res.doc_id, request_type="give_legal_advice").status, "escalated")

    def test_every_decision_is_logged(self):
        self._run()
        self._run("Notice: statute of limitations\n", "b.txt")
        actions = [e["action"] for e in self.app.audit.entries(action_prefix="guard.")]
        self.assertEqual(actions, ["guard.allow", "guard.route"])

    def test_queue_item_can_be_handled_by_reviewer_only(self):
        self._run("subpoena received\n", "s.txt")
        q = self.app.queue.open_items("M-1")[0]["queue_id"]
        from ledger.auth import AccessDenied
        with self.assertRaises(AccessDenied):
            self.app.queue.handle(login(self.app, "intake1"), q, "dismissed")
        done = self.app.queue.handle(self.t, q, "handled_manually", "dealt with by phone")
        self.assertEqual((done["status"], done["handled_by"]), ("closed", "para1"))


if __name__ == "__main__":
    unittest.main()
