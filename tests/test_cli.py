"""Command line and demo seeding: the first-run experience described at the top of the README."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from ledger.app import build_app
from ledger.cli import DEMO_USERS, main, seed_demo
from ledger.config import Settings


class SeedDemoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "demo.db")
        self.settings = Settings(db_path=self.db, pbkdf2_iterations=2000, background_extraction=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(seed_demo(self.settings, reset=False), 0)
        self.output = out.getvalue()
        self.creds = json.loads((Path(self.tmp.name) / ".demo-credentials.json").read_text())
        self.app = build_app(self.settings)
        self.addCleanup(self.app.db.close)

    def test_every_demo_user_can_sign_in_with_the_printed_password(self):
        self.assertEqual(set(self.creds), {u[0] for u in DEMO_USERS})
        for uid, password in self.creds.items():
            self.assertTrue(self.app.auth.login(uid, password), uid)
            self.assertIn(password, self.output)

    def test_passwords_are_random_per_install_not_hard_coded(self):
        self.assertEqual(len(set(self.creds.values())), len(self.creds))
        self.assertTrue(all(len(p) >= 12 for p in self.creds.values()))
        for source in ("ledger/cli.py", "README.md"):
            path = Path(__file__).parent.parent / source
            if path.exists():
                for p in self.creds.values():
                    self.assertNotIn(p, path.read_text())

    def test_demo_story_covers_normal_and_exception_paths(self):
        t = self.app.auth.login("paralegal1", self.creds["paralegal1"])
        facts = self.app.ledger.facts_for_matter(t, "M-1001")
        self.assertGreater(len(facts), 20)
        self.assertEqual({f["status"] for f in facts} - {"Extracted", "Conflicting"}, set())
        self.assertGreaterEqual(len(self.app.ledger.conflicts(t, "M-1001")), 1)       # a conflict to resolve on camera
        self.assertGreaterEqual(len(self.app.ledger.gaps(t, "M-1001")), 1)            # a missing record
        queue = {q["category"] for q in self.app.queue.open_items("M-1001")}
        self.assertEqual(queue, {"time_sensitive", "poor_scan"})                       # deadline letter + blurry scan
        docs = {d["filename"]: d["extraction_status"] for d in self.app.store.for_matter("M-1001")}
        self.assertEqual(docs["06_pt_note_with_hostile_text.txt"], "done")             # injection text did not stop the pipeline

    def test_hostile_demo_document_produced_no_privileged_status(self):
        t = self.app.auth.login("paralegal1", self.creds["paralegal1"])
        doc = next(d for d in self.app.store.for_matter("M-1001") if d["filename"].startswith("06_"))
        mine = [f for f in self.app.ledger.facts_for_matter(t, "M-1001") if f["doc_id"] == doc["doc_id"]]
        self.assertTrue(mine)
        self.assertEqual({f["status"] for f in mine}, {"Extracted"})

    def test_the_other_matter_is_invisible_to_the_main_demo_team(self):
        t = self.app.auth.login("paralegal1", self.creds["paralegal1"])
        self.assertEqual([m["matter_id"] for m in self.app.auth.matters_for(self.app.auth.principal(t))], ["M-1001"])
        o = self.app.auth.login("outsider1", self.creds["outsider1"])
        self.assertEqual([m["matter_id"] for m in self.app.auth.matters_for(self.app.auth.principal(o))], ["M-2002"])

    def test_seeding_twice_is_harmless_and_reset_starts_over(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(seed_demo(self.settings, reset=False), 0)
        self.assertIn("already present", out.getvalue())
        self.app.db.close()
        with contextlib.redirect_stdout(io.StringIO()):
            seed_demo(self.settings, reset=True)
        self.app = build_app(self.settings)
        self.addCleanup(self.app.db.close)
        new = json.loads((Path(self.tmp.name) / ".demo-credentials.json").read_text())
        self.assertNotEqual(new["paralegal1"], self.creds["paralegal1"])

    def test_shared_demo_password_can_be_set_for_recording(self):
        db = str(Path(self.tmp.name) / "fixed.db")
        with mock.patch.dict(os.environ, {"LEDGER_DEMO_PASSWORD": "recording-pass-1"}), contextlib.redirect_stdout(io.StringIO()):
            seed_demo(replace(self.settings, db_path=db), reset=False)
        creds = json.loads((Path(self.tmp.name) / ".demo-credentials.json").read_text())
        self.assertEqual(set(creds.values()), {"recording-pass-1"})

    def test_audit_chain_is_intact_after_seeding(self):
        ok, bad = self.app.audit.verify_chain()
        self.assertTrue(ok, bad)


class MainTests(unittest.TestCase):
    def run_main(self, argv, **env):
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = main(argv)
        return code, out.getvalue()

    def test_check_reports_configuration_and_chain_status_without_secrets(self):
        with tempfile.TemporaryDirectory() as d:
            code, out = self.run_main(["check"], LEDGER_DB_PATH=str(Path(d) / "c.db"), ANTHROPIC_API_KEY="sk-should-not-print")
        self.assertEqual(code, 0)
        self.assertIn("audit chain intact", out)
        self.assertIn("rules-standin", out)
        self.assertNotIn("sk-should-not-print", out)

    def test_init_db_creates_the_database_file_and_parent_folder(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "nested" / "x.db"
            code, _ = self.run_main(["init-db"], LEDGER_DB_PATH=str(db))
            self.assertEqual(code, 0)
            self.assertTrue(db.exists())

    def test_unknown_command_exits_with_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            main(["bogus"])
        self.assertEqual(cm.exception.code, 2)

    def test_default_bind_address_is_loopback_and_extractor_is_offline(self):
        s = Settings.from_env() if "LEDGER_HOST" not in os.environ else Settings()
        self.assertEqual(Settings().host, "127.0.0.1")
        self.assertEqual(Settings().extractor, "rules")


if __name__ == "__main__":
    unittest.main()
