"""Review Workbench: in-process UI tests plus a real-socket round trip. FR-01..FR-13 through the UI, NFR-01, NFR-02, NFR-05, NFR-11."""
import http.client
import json
import re
import threading
import unittest
from http.server import ThreadingHTTPServer

from ledger.web import Request, WebApp, make_handler, parse_multipart, SECURITY_HEADERS
from tests.helpers import BILL_A, NOTE_A, PW, AppCase, ingest, login, make_app


class Client:
    """A tiny browser: keeps the session cookie, reads the CSRF token the way a user's form would carry it."""

    def __init__(self, web: WebApp):
        self.web, self.cookies = web, {}

    def get(self, path, **query):
        return self.web.handle(Request("GET", path, query, {}, {}, dict(self.cookies)))

    def post(self, path, form=None, files=None, csrf=True):
        form = dict(form or {})
        if csrf and "csrf" not in form:
            form["csrf"] = self.csrf()
        return self.web.handle(Request("POST", path, {}, form, files or {}, dict(self.cookies)))

    def login(self, uid, password=PW):
        r = self.post("/login", {"user_id": uid, "password": password}, csrf=False)
        for k, v in r.headers:
            if k == "Set-Cookie":
                self.cookies["session"] = v.split(";")[0].split("=", 1)[1]
        return r

    def csrf(self):
        return self.web.app.auth.principal(self.cookies.get("session")).csrf


class WebCase(AppCase):
    def setUp(self):
        self.app = self.make()
        self.web = WebApp(self.app)
        tok = login(self.app, "para1")
        self.doc, _ = ingest(self.app, tok, NOTE_A, "note.txt")
        ingest(self.app, tok, BILL_A, "bill.txt")
        self.tok = tok

    def client(self, uid="para1"):
        c = Client(self.web)
        self.assertEqual(c.login(uid).status, 303)
        return c

    def fact_id(self, ftype="diagnosis"):
        return next(f for f in self.app.ledger.facts_for_matter(self.tok, "M-1") if f["field_type"] == ftype)["fact_id"]


class AuthAndCsrfTests(WebCase):
    def test_NFR02_anonymous_users_are_sent_to_login(self):
        for path in ("/matters", "/matters/M-1", f"/documents/{self.doc}", f"/facts/{self.fact_id()}", "/matters/M-1/audit.json"):
            r = Client(self.web).get(path)
            self.assertEqual((r.status, dict(r.headers)["Location"]), (303, "/login"), path)

    def test_login_failure_gives_no_hint_which_part_was_wrong(self):
        a = Client(self.web).login("para1", "wrong")
        b = Client(self.web).login("nobody", PW)
        self.assertEqual((a.status, b.status), (401, 401))
        self.assertEqual(a.text, b.text)

    def test_session_cookie_is_httponly_and_samesite_strict(self):
        r = Client(self.web).login("para1")
        cookie = dict(r.headers)["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)

    def test_NFR06_post_without_a_csrf_token_is_refused_and_changes_nothing(self):
        c = self.client()
        f = self.app.ledger.get_fact(self.tok, self.fact_id())
        r = c.post(f"/facts/{f['fact_id']}/action", {"action": "reject", "version": f["version"]}, csrf=False)
        self.assertEqual(r.status, 403)
        r = c.post(f"/facts/{f['fact_id']}/action", {"action": "reject", "version": f["version"], "csrf": "forged"}, csrf=False)
        self.assertEqual(r.status, 403)
        self.assertEqual(self.app.ledger.get_fact(self.tok, f["fact_id"])["status"], "Extracted")

    def test_one_users_csrf_token_does_not_work_for_another_session(self):
        a, b = self.client("para1"), self.client("para2")
        fid = self.fact_id()
        f = self.app.ledger.get_fact(self.tok, fid)
        r = b.post(f"/facts/{fid}/action", {"action": "reject", "version": f["version"], "csrf": a.csrf()}, csrf=False)
        self.assertEqual(r.status, 403)

    def test_logout_ends_the_session(self):
        c = self.client()
        c.post("/logout")
        self.assertEqual(c.get("/matters").status, 303)

    def test_open_redirect_target_is_ignored(self):
        c = self.client()
        fid = self.fact_id()
        for evil in ("https://evil.example/", "//evil.example", "/matters", "javascript:alert(1)"):
            r = c.post(f"/facts/{fid}/view", {"next": evil})
            self.assertEqual(dict(r.headers)["Location"], f"/facts/{fid}", evil)

    def test_unknown_paths_are_404_without_a_stack_trace(self):
        r = self.client().get("/no/such/page")
        self.assertEqual(r.status, 404)
        self.assertNotIn("Traceback", r.text)


class RoleAndMatterGatingTests(WebCase):
    def test_NFR02_user_from_another_matter_is_denied_every_matter_scoped_page(self):
        c = self.client("outsider")
        self.assertNotIn("M-1", c.get("/matters").text)
        fid = self.fact_id()
        for path in ("/matters/M-1", "/matters/M-1/chronology", "/matters/M-1/audit", f"/documents/{self.doc}", f"/facts/{fid}"):
            r = c.get(path)
            self.assertEqual(r.status, 403, path)
            self.assertNotIn("lumbar", r.text)
        self.assertTrue(any(e["action"].startswith("denied.") for e in self.app.audit.entries()))

    def test_intake_role_has_no_chronology_or_review_buttons(self):
        c = self.client("intake1")
        self.assertEqual(c.get("/matters/M-1/chronology").status, 403)
        fid = self.fact_id()
        f = self.app.ledger.get_fact(self.tok, fid)
        self.assertEqual(c.post(f"/facts/{fid}/action", {"action": "reject", "version": f["version"]}).status, 403)
        page = c.get(f"/facts/{fid}").text
        self.assertNotIn('value="verify"', page)

    def test_compliance_sees_the_audit_log_but_not_document_text(self):
        c = self.client("comp1")
        self.assertEqual(c.get("/matters/M-1").status, 303)                      # goes to the audit page
        self.assertEqual(c.get("/matters/M-1/audit").status, 200)
        self.assertEqual(c.get(f"/documents/{self.doc}").status, 403)
        self.assertEqual(c.get(f"/facts/{self.fact_id()}").status, 403)

    def test_only_an_attorney_gets_the_attorney_conclusion_form(self):
        fid = self.fact_id()
        self.assertNotIn("/conclusion", self.client("para1").get(f"/facts/{fid}").text)

    def test_NFR10_audit_log_is_exportable_as_json_and_its_hash_chain_verifies(self):
        data = json.loads(self.client("comp1").get("/matters/M-1/audit.json").text)
        self.assertTrue(len(data) > 5)
        ok, bad = self.app.audit.verify_chain()
        self.assertTrue(ok, bad)


class RenderingSafetyTests(WebCase):
    HOSTILE = '<script>alert("x")</script><img src=x onerror=alert(1)>'

    def test_NFR11_hostile_document_text_is_escaped_everywhere_it_is_shown(self):
        text = (f"Sample Orthopedics - Note\nVisit No: V-7\nDate of Service: 04/01/2026\nProvider: Sample Orthopedics\n"
                f"Diagnosis: {self.HOSTILE}\n")
        doc, _ = ingest(self.app, self.tok, text, "x.txt")
        c = self.client()
        pages = [c.get(f"/documents/{doc}").text, c.get("/matters/M-1").text, c.get("/matters/M-1/chronology").text]
        for f in self.app.ledger.facts_for_matter(self.tok, "M-1"):
            if f["doc_id"] == doc:
                pages.append(c.get(f"/facts/{f['fact_id']}").text)
        for page in pages:
            self.assertNotIn("<script>", page)
            self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;", pages[0])

    def test_hostile_filename_and_request_note_are_escaped_or_sanitised(self):
        c = self.client()
        r = c.post("/matters/M-1/upload", {"source": '"><script>1</script>', "request_text": "<b>x</b>"},
                   {"file": ('<script>.txt', NOTE_A.replace("V-2001", "V-3").encode())})
        self.assertEqual(r.status, 303)
        page = c.get("/matters/M-1").text
        self.assertNotIn("<script>", page)

    def test_every_unreviewed_status_shows_the_not_reviewed_label(self):
        page = self.client().get(f"/facts/{self.fact_id()}").text
        self.assertIn("Not reviewed", page)
        self.assertIn("Extracted", page)
        dash = self.client().get("/matters/M-1").text
        self.assertGreaterEqual(dash.count("Not reviewed"), 5)


class ReviewThroughTheUiTests(WebCase):
    def test_FR03_every_fact_shows_its_source_passage_in_context_after_one_view_action(self):
        c = self.client()
        facts = self.app.ledger.facts_for_matter(self.tok, "M-1")
        self.assertGreaterEqual(len(facts), 11)
        for f in facts:
            before = c.get(f"/facts/{f['fact_id']}").text
            self.assertNotIn("<mark>", before)
            c.post(f"/facts/{f['fact_id']}/view")
            page = c.get(f"/facts/{f['fact_id']}").text
            import html as _h
            self.assertIn("<mark>" + _h.escape(f["passage"], quote=True) + "</mark>", page, f["fact_id"])

    def test_FR13_verify_is_refused_until_the_passage_was_viewed_then_succeeds(self):
        c = self.client()
        fid = self.fact_id()
        f = self.app.ledger.get_fact(self.tok, fid)
        refused = c.post(f"/facts/{fid}/action", {"action": "verify", "version": f["version"]})
        self.assertEqual(refused.status, 400)
        self.assertIn("passage", refused.text.lower())
        self.assertEqual(self.app.ledger.get_fact(self.tok, fid)["status"], "Extracted")
        c.post(f"/facts/{fid}/view")
        ok = c.post(f"/facts/{fid}/action", {"action": "verify", "version": f["version"]})
        self.assertEqual(ok.status, 303)
        self.assertEqual(self.app.ledger.get_fact(self.tok, fid)["status"], "Verified")

    def test_stale_form_returns_409_and_is_audited(self):
        a, b = self.client("para1"), self.client("para2")
        fid = self.fact_id()
        f = self.app.ledger.get_fact(self.tok, fid)
        a.post(f"/facts/{fid}/action", {"action": "needs_info", "note": "x", "version": f["version"]})
        a.post(f"/facts/{fid}/action", {"action": "correct", "new_value": "contusion of left knee", "version": f["version"]})
        stale = b.post(f"/facts/{fid}/action", {"action": "reject", "version": f["version"]})
        self.assertEqual(stale.status, 409)
        self.assertEqual(self.app.ledger.get_fact(self.tok, fid)["status"], "Extracted")
        self.assertTrue(any(e["action"] == "rejected.stale_write" for e in self.app.audit.entries()))

    def test_non_numeric_version_is_a_clean_400(self):
        c = self.client()
        r = c.post(f"/facts/{self.fact_id()}/action", {"action": "verify", "version": "abc"})
        self.assertEqual(r.status, 400)

    def test_upload_register_extract_and_duplicate_message(self):
        c = self.client()
        body = NOTE_A.replace("V-2001", "V-55").replace("03/02/2026", "06/01/2026").encode()
        r = c.post("/matters/M-1/upload", {"source": "client email"}, {"file": ("visit.txt", body)})
        self.assertEqual(dict(r.headers)["Location"], "/matters/M-1")
        self.assertIn("registered as", c.get("/matters/M-1").text)
        c.post("/matters/M-1/upload", {}, {"file": ("visit.txt", body)})
        self.assertIn("already uploaded", c.get("/matters/M-1").text)
        self.assertEqual(c.post("/matters/M-1/upload", {}, {}).status, 400)         # no file chosen

    def test_deadline_letter_goes_to_the_human_queue_and_is_not_extracted(self):
        c = self.client()
        letter = "Notice\nThe statute of limitations for this claim expires 07/15/2026.\n"
        c.post("/matters/M-1/upload", {}, {"file": ("letter.txt", letter.encode())})
        dashboard = c.get("/matters/M-1").text
        self.assertIn("Human queue", dashboard)
        self.assertIn("time-sensitive content", dashboard)
        letter_doc = next(d for d in self.app.store.for_matter("M-1") if d["filename"] == "letter.txt")
        self.assertEqual(letter_doc["extraction_status"], "escalated")
        self.assertFalse([f for f in self.app.ledger.facts_for_matter(self.tok, "M-1") if f["doc_id"] == letter_doc["doc_id"]])
        items = self.app.queue.open_items("M-1")
        self.assertEqual(len(items), 1)
        r = c.post(f"/queue/{items[0]['queue_id']}/handle", {"outcome": "handled_manually", "note": "calendared by attorney"})
        self.assertEqual(r.status, 303)
        self.assertEqual(self.app.queue.open_items("M-1"), [])

    def test_conflict_page_and_resolution_flow(self):
        tok = self.tok
        ingest(self.app, tok, BILL_A.replace("03/02/2026", "03/04/2026").replace("Invoice", "Statement No"), "bad.txt")
        c = self.client()
        flag = self.app.ledger.conflicts(tok, "M-1")[0]
        page = c.get(f"/conflicts/{flag['flag_id']}")
        self.assertEqual(page.status, 200)
        self.assertIn("Conflicting", page.text)
        keep = [f for f in flag["facts"] if f["value"] == "2026-03-02"]
        odd = [f for f in flag["facts"] if f["value"] == "2026-03-04"]
        self.assertEqual((len(keep), len(odd)), (2, 1))
        before_view = c.get(f"/conflicts/{flag['flag_id']}").text
        self.assertNotIn("<mark>", before_view)                  # passages stay hidden until asked for (FR-13)
        for f in keep:
            self.assertEqual(c.post(f"/facts/{f['fact_id']}/view", {"next": f"/conflicts/{flag['flag_id']}"}).status, 303)
        self.assertIn("<mark>", c.get(f"/conflicts/{flag['flag_id']}").text)
        form = {"note": "bill typo", "csrf": c.csrf()}
        form.update({f"v_{f['fact_id']}": str(f["version"]) for f in flag["facts"]})
        r = c.web.handle(Request("POST", f"/conflicts/{flag['flag_id']}/resolve", {}, form, {}, dict(c.cookies),
                                 {"keep": [f["fact_id"] for f in keep]}))
        self.assertEqual(r.status, 303)
        status = {f["fact_id"]: self.app.ledger.get_fact(tok, f["fact_id"])["status"] for f in flag["facts"]}
        self.assertEqual([status[f["fact_id"]] for f in keep], ["Verified", "Verified"])
        self.assertEqual(status[odd[0]["fact_id"]], "Rejected")
        self.assertIn("Resolved by", c.get(f"/conflicts/{flag['flag_id']}").text)


class ChronologyPageTests(WebCase):
    def test_chronology_page_markdown_export_and_attorney_only_accept(self):
        fid = self.fact_id()
        f = self.app.ledger.get_fact(self.tok, fid)
        self.app.ledger.record_passage_view(self.tok, fid)
        self.app.ledger.review_action(self.tok, fid, "verify", f["version"])
        c = self.client()
        page = c.get("/matters/M-1/chronology")
        self.assertEqual(page.status, 200)
        self.assertIn("Needs review", page.text)
        md = c.get("/matters/M-1/chronology", format="md")
        self.assertIn("text/markdown", md.content_type)
        self.assertIn("NOT reviewed", md.text)
        draft = self.app.chronology.generate(self.tok, "M-1")
        self.assertEqual(c.post(f"/chronology/{draft['draft_id']}/accept").status, 403)
        self.assertEqual(self.client("att1").post(f"/chronology/{draft['draft_id']}/accept").status, 303)


class RealSocketTests(unittest.TestCase):
    """Starts the actual http.server and talks to it with http.client, so headers and multipart parsing are real."""

    @classmethod
    def setUpClass(cls):
        cls.app = make_app()
        handler = make_handler(WebApp(cls.app), 5_000_000)
        handler.log_message = lambda self, fmt, *args: None          # keep test output readable
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(5)
        cls.app.db.close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def test_server_is_bound_to_loopback_and_healthy(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        status, _, body = self.request("GET", "/healthz")
        self.assertEqual((status, body), (200, b"ok"))

    def test_security_headers_are_on_every_response(self):
        for path in ("/healthz", "/login", "/matters", "/static/app.css", "/nope"):
            _, headers, _ = self.request("GET", path)
            for name, value in SECURITY_HEADERS:
                self.assertEqual(headers.get(name.lower()), value, f"{name} missing on {path}")
        self.assertIn("default-src 'none'", headers["content-security-policy"])
        self.assertNotIn("script-src", headers["content-security-policy"])      # scripts are simply not allowed

    def test_full_round_trip_login_multipart_upload_and_fact_page(self):
        status, headers, _ = self.request("POST", "/login", "user_id=para1&password=" + PW,
                                          {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        cookie = headers["set-cookie"].split(";")[0]
        csrf = self.app.auth.principal(cookie.split("=", 1)[1]).csrf
        boundary = "----t4010"
        parts = []
        for name, value in (("csrf", csrf), ("source", "socket test")):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n')
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="note.txt"\r\n'
                     f'Content-Type: text/plain\r\n\r\n{NOTE_A}\r\n--{boundary}--\r\n')
        body = "".join(parts).encode()
        status, headers, _ = self.request("POST", "/matters/M-1/upload", body, {
            "Cookie": cookie, "Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(len(body))})
        self.assertEqual((status, headers["location"]), (303, "/matters/M-1"))
        status, _, page = self.request("GET", "/matters/M-1", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn(b"lumbar strain", page)
        self.assertIn(b"Not reviewed", page)

    def test_NFR07_chronology_has_a_letter_size_print_stylesheet(self):
        _, headers, css = self.request("GET", "/static/app.css")
        self.assertIn("text/css", headers["content-type"])
        self.assertIn(b"@page", css)
        self.assertIn(b"letter", css)
        self.assertIn(b"@media print", css)

    def test_oversized_upload_is_rejected_before_it_is_read(self):
        status, _, _ = self.request("POST", "/matters/M-1/upload", b"x", {
            "Content-Type": "multipart/form-data; boundary=b", "Content-Length": str(50_000_000)})
        self.assertEqual(status, 413)


class MultipartParserTests(unittest.TestCase):
    def test_binary_file_bytes_survive_and_fields_are_split_from_files(self):
        raw = b"\x00\x01\xff\xfe binary \r\n tail"
        b = "XX"
        body = (b'--XX\r\nContent-Disposition: form-data; name="a"\r\n\r\nhello\r\n'
                b'--XX\r\nContent-Disposition: form-data; name="file"; filename="f.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'
                + raw + b"\r\n--XX--\r\n")
        fields, files = parse_multipart(f"multipart/form-data; boundary={b}", body)
        self.assertEqual(fields, {"a": "hello"})
        self.assertEqual(files["file"], ("f.bin", raw))


if __name__ == "__main__":
    unittest.main()
