"""Intake Service and Document Store: FR-01 (metadata), NFR-02 (access), duplicate handling."""
import unittest

from ledger.auth import AccessDenied, AuthError
from ledger.documents import IntakeError, split_pages
from tests.helpers import BILL_A, NOTE_A, AppCase, login


class IntakeTests(AppCase):
    def setUp(self):
        self.app = self.make()
        self.t = login(self.app, "para1")

    def test_FR01_registers_complete_metadata(self):
        res = self.app.intake.register_document(self.t, "M-1", "note.txt", NOTE_A.encode(), "provider portal")
        d = self.app.store.get(res.doc_id)
        for key in ("doc_id", "matter_id", "source", "received_at", "file_type", "version", "content_hash", "uploader_id"):
            self.assertTrue(d[key], key)
        self.assertEqual((d["matter_id"], d["file_type"], d["version"], d["uploader_id"]), ("M-1", "text", 1, "para1"))

    def test_FR01_duplicate_upload_links_to_existing_record(self):
        a = self.app.intake.register_document(self.t, "M-1", "note.txt", NOTE_A.encode(), "mail")
        b = self.app.intake.register_document(self.t, "M-1", "copy.txt", NOTE_A.encode(), "mail")
        self.assertTrue(b.duplicate)
        self.assertEqual(a.doc_id, b.doc_id)
        self.assertEqual(len(self.app.store.for_matter("M-1")), 1)

    def test_FR01_same_name_new_content_bumps_version(self):
        self.app.intake.register_document(self.t, "M-1", "note.txt", NOTE_A.encode(), "mail")
        v2 = self.app.intake.register_document(self.t, "M-1", "note.txt", (NOTE_A + "Addendum\n").encode(), "mail")
        self.assertEqual(self.app.store.get(v2.doc_id)["version"], 2)

    def test_refuses_bad_input(self):
        for args, why in [(("M-1", "x.exe", b"abc"), "type"), (("M-1", "x.txt", b""), "empty"),
                          (("M-1", "x.txt", b"a\x00b"), "binary")]:
            with self.assertRaises(IntakeError, msg=why):
                self.app.intake.register_document(self.t, args[0], args[1], args[2], "s")

    def test_unknown_matter_looks_like_no_access(self):
        with self.assertRaises(AccessDenied):  # does not reveal which matters exist
            self.app.intake.register_document(self.t, "M-9", "x.txt", b"abc", "s")

    def test_upload_size_limit(self):
        self.app.settings.max_upload_bytes = 10
        with self.assertRaises(IntakeError):
            self.app.intake.register_document(self.t, "M-1", "x.txt", b"x" * 11, "s")

    def test_filename_is_sanitised(self):
        res = self.app.intake.register_document(self.t, "M-1", "../../etc/passwd\x00.txt", b"Provider: X", "s")
        self.assertEqual(self.app.store.get(res.doc_id)["filename"], "passwd.txt")

    def test_pages_split_on_markers_and_form_feeds(self):
        self.assertEqual(split_pages("a\n--- Page 2 ---\nb"), ["a", "b"])
        self.assertEqual(split_pages("a\fb\fc"), ["a", "b", "c"])
        self.assertEqual(split_pages("only one page"), ["only one page"])

    def test_image_has_no_text_and_zero_ocr_confidence(self):
        res = self.app.intake.register_document(self.t, "M-1", "scan.png", b"\x89PNG....", "mail")
        d = self.app.store.get(res.doc_id)
        self.assertEqual((d["file_type"], d["ocr_confidence"], d["page_count"]), ("image", 0.0, 0))

    def test_NFR02_unassigned_user_is_denied_and_logged(self):
        outsider = login(self.app, "outsider")
        with self.assertRaises(AccessDenied):
            self.app.intake.register_document(outsider, "M-1", "x.txt", b"Provider: X", "s")
        self.assertTrue(any(e["action"] == "denied.cross_matter" and e["actor"] == "outsider"
                            for e in self.app.audit.entries()))

    def test_unauthenticated_upload_is_refused(self):
        with self.assertRaises(AuthError):
            self.app.intake.register_document("not-a-token", "M-1", "x.txt", BILL_A.encode(), "s")

    def test_compliance_cannot_upload(self):
        with self.assertRaises(AccessDenied):
            self.app.intake.register_document(login(self.app, "comp1"), "M-1", "x.txt", b"Provider: X", "s")


if __name__ == "__main__":
    unittest.main()
