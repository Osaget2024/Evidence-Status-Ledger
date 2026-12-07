"""Review Workbench: a server-rendered web UI on the Python standard library. No JavaScript.

`WebApp.handle(Request) -> Response` has no socket dependency, so the whole UI is testable
in-process; `serve()` wraps it in `http.server`.

Security notes: every dynamic value is HTML-escaped (documents are untrusted text), POSTs need
a per-session CSRF token, the cookie is HttpOnly + SameSite=Strict, the CSP forbids scripts and
the server binds to 127.0.0.1 by default.
"""
from __future__ import annotations

import email.policy
import hmac
import html
import json
import re
import sys
import traceback
from dataclasses import dataclass, field
from email.parser import BytesParser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .app import App
from .auth import AccessDenied, AuthError, Principal
from .chronology import ChronologyStale, ChronologyService
from .documents import IntakeError
from .factledger import LedgerError, StaleWriteError
from .models import REVIEWERS, STAFF_READ, UNREVIEWED

_CSS = (Path(__file__).parent / "static" / "app.css").read_bytes()
STATUS_FILTERS = ("Extracted", "Verified", "Conflicting", "Rejected", "Attorney conclusion", "Client allegation")


def h(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


@dataclass
class Request:
    method: str
    path: str
    query: Dict[str, str] = field(default_factory=dict)
    form: Dict[str, str] = field(default_factory=dict)
    files: Dict[str, Tuple[str, bytes]] = field(default_factory=dict)
    cookies: Dict[str, str] = field(default_factory=dict)
    form_multi: Dict[str, List[str]] = field(default_factory=dict)

    def getall(self, name: str) -> List[str]:
        if name in self.form_multi:
            return list(self.form_multi[name])
        return [self.form[name]] if name in self.form else []


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "text/html; charset=utf-8"
    headers: List[Tuple[str, str]] = field(default_factory=list)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


def redirect(location: str, cookie: Optional[str] = None) -> Response:
    r = Response(303, b"", headers=[("Location", location)])
    if cookie:
        r.headers.append(("Set-Cookie", cookie))
    return r


def parse_multipart(content_type: str, body: bytes) -> Tuple[Dict[str, str], Dict[str, Tuple[str, bytes]]]:
    msg = BytesParser(policy=email.policy.default).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    fields, files = {}, {}
    if not msg.is_multipart():
        return fields, files
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        fname = part.get_filename()
        if fname is not None:
            files[name] = (fname, payload)
        else:
            fields[name] = payload.decode("utf-8", "replace")
    return fields, files


def badge(status: str) -> str:
    slug = re.sub(r"[^a-z]+", "-", status.lower()).strip("-")
    return f'<span class="badge st-{slug}">{h(status)}</span>'


def fact_badges(f: dict) -> str:
    out = badge(f["status"])
    if f["status"] in UNREVIEWED:
        out += '<span class="nr">Not reviewed</span>'
    if f["needs_info"]:
        out += '<span class="nr ni">Needs info</span>'
    return out


def context_block(page_text: Optional[str], passage: str) -> str:
    if not page_text or page_text.find(passage) < 0:
        return f'<pre class="ctx"><mark>{h(passage)}</mark></pre>'
    i = page_text.find(passage)
    start, end = max(0, i - 500), min(len(page_text), i + len(passage) + 500)
    return ('<pre class="ctx">' + ("…" if start else "") + h(page_text[start:i]) + "<mark>" + h(passage)
            + "</mark>" + h(page_text[i + len(passage):end]) + ("…" if end < len(page_text) else "") + "</pre>")


class WebApp:
    def __init__(self, app: App):
        self.app = app
        self._flash: Dict[str, str] = {}
        self.routes = [
            ("GET", r"^/$", self.home), ("GET", r"^/healthz$", self.healthz),
            ("GET", r"^/static/app\.css$", self.css),
            ("GET", r"^/login$", self.login_page), ("POST", r"^/login$", self.login),
            ("POST", r"^/logout$", self.logout), ("GET", r"^/matters$", self.matters),
            ("GET", r"^/matters/([\w-]+)$", self.matter),
            ("POST", r"^/matters/([\w-]+)/upload$", self.upload),
            ("GET", r"^/matters/([\w-]+)/chronology$", self.chronology),
            ("GET", r"^/matters/([\w-]+)/audit$", self.audit_page),
            ("GET", r"^/matters/([\w-]+)/audit\.json$", self.audit_json),
            ("GET", r"^/matters/([\w-]+)/oversight$", self.oversight),
            ("GET", r"^/documents/([\w-]+)$", self.document),
            ("POST", r"^/documents/([\w-]+)/retry$", self.doc_retry),
            ("GET", r"^/facts/([\w-]+)$", self.fact),
            ("POST", r"^/facts/([\w-]+)/view$", self.fact_view),
            ("POST", r"^/facts/([\w-]+)/action$", self.fact_action),
            ("POST", r"^/facts/([\w-]+)/conclusion$", self.fact_conclusion),
            ("GET", r"^/conflicts/([\w-]+)$", self.conflict),
            ("POST", r"^/conflicts/([\w-]+)/resolve$", self.conflict_resolve),
            ("POST", r"^/gaps/([\w-]+)/close$", self.gap_close),
            ("POST", r"^/queue/([\w-]+)/handle$", self.queue_handle),
            ("POST", r"^/chronology/([\w-]+)/accept$", self.chronology_accept),
        ]

    # ------------------------------------------------------------------ dispatch --
    def handle(self, req: Request) -> Response:
        token = req.cookies.get("session")
        try:
            for method, pattern, fn in self.routes:
                m = re.match(pattern, req.path)
                if m and method == req.method:
                    p = self.app.auth.principal(token)
                    public = fn in (self.login_page, self.login, self.healthz, self.css)
                    if p is None and not public:
                        return redirect("/login")
                    if req.method == "POST" and fn != self.login:
                        if p is None or not hmac.compare_digest(req.form.get("csrf", ""), p.csrf):
                            return self.error_page(403, "Missing or invalid form token. Reload the page and retry.", p)
                    return fn(req, p, token, *m.groups())
            return self.error_page(404, "Page not found.", self.app.auth.principal(token))
        except AuthError:
            return redirect("/login")
        except AccessDenied as exc:
            return self.error_page(403, str(exc), self.app.auth.principal(token))
        except StaleWriteError as exc:
            return self.error_page(409, str(exc), self.app.auth.principal(token))
        except (LedgerError, IntakeError, ChronologyStale, ValueError) as exc:
            return self.error_page(400, str(exc), self.app.auth.principal(token))
        except Exception:  # noqa: BLE001 - never leak a stack trace to the browser
            traceback.print_exc(file=sys.stderr)
            return self.error_page(500, "Something went wrong. The error was logged on the server.", None)

    # ------------------------------------------------------------------- layout --
    def layout(self, title: str, body: str, p: Optional[Principal], token: Optional[str] = None,
               refresh: bool = False) -> Response:
        flash = self._flash.pop(token, None) if token else None
        nav = ""
        if p:
            nav = (f'<span class="brand">Evidence-Status Ledger</span><a href="/matters">Matters</a><span class="spacer"></span>'
                   f'<span>{h(p.display_name)} ({h(p.role)})</span>'
                   f'<form method="post" action="/logout"><input type="hidden" name="csrf" value="{h(p.csrf)}">'
                   f'<button class="secondary" type="submit">Sign out</button></form>')
        else:
            nav = '<span class="brand">Evidence-Status Ledger</span>'
        meta = '<meta http-equiv="refresh" content="3">' if refresh else ""
        page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{h(title)} - Evidence-Status Ledger</title>'
                f'<meta name="viewport" content="width=device-width, initial-scale=1">{meta}'
                f'<link rel="stylesheet" href="/static/app.css"></head><body><header class="top">{nav}</header><main>'
                + (f'<div class="flash">{h(flash)}</div>' if flash else "") + body + "</main></body></html>")
        return Response(200, page.encode())

    def error_page(self, status: int, message: str, p: Optional[Principal]) -> Response:
        r = self.layout(f"Error {status}", f'<h1>Error {status}</h1><div class="err">{h(message)}</div>'
                        '<p><a href="/matters">Back to matters</a></p>', p)
        r.status = status
        return r

    def say(self, token: Optional[str], msg: str) -> None:
        if token:
            self._flash[token] = msg

    @staticmethod
    def csrf(p: Principal) -> str:
        return f'<input type="hidden" name="csrf" value="{h(p.csrf)}">'

    # ---------------------------------------------------------------- simple routes --
    def healthz(self, req, p, token):
        return Response(200, b"ok", "text/plain")

    def css(self, req, p, token):
        return Response(200, _CSS, "text/css")

    def home(self, req, p, token):
        return redirect("/matters")

    def login_page(self, req, p, token, error: str = ""):
        body = ('<div class="card" style="max-width:380px;margin:40px auto"><h1>Sign in</h1>'
                '<p class="muted">Synthetic-data prototype. Credentials come from <code>python -m ledger seed-demo</code>.</p>'
                + (f'<div class="err">{h(error)}</div>' if error else "") +
                '<form method="post" action="/login"><label>User ID</label><input type="text" name="user_id" autofocus>'
                '<label>Password</label><input type="password" name="password"><p><button type="submit">Sign in</button></p></form></div>')
        return self.layout("Sign in", body, None)

    def login(self, req, p, token):
        new_token = self.app.auth.login(req.form.get("user_id", "").strip(), req.form.get("password", ""))
        if not new_token:
            r = self.login_page(req, None, None, "Sign-in failed.")
            r.status = 401
            return r
        cookie = f"session={new_token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={self.app.settings.session_hours * 3600}"
        return redirect("/matters", cookie)

    def logout(self, req, p, token):
        self.app.auth.logout(token)
        return redirect("/login", "session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")

    def matters(self, req, p, token):
        rows = "".join(f'<tr><td><a href="/matters/{h(m["matter_id"])}">{h(m["matter_id"])}</a></td><td>{h(m["title"])}</td></tr>'
                       for m in self.app.auth.matters_for(p)) or '<tr><td colspan="2">No matters are assigned to you.</td></tr>'
        return self.layout("Matters", f'<h1>Your matters</h1><table><tr><th>ID</th><th>Title</th></tr>{rows}</table>', p, token)

    # ------------------------------------------------------------ matter dashboard --
    def _matter_nav(self, matter_id: str, p: Principal) -> str:
        links = []
        if p.role in STAFF_READ:
            links.append(f'<a href="/matters/{h(matter_id)}">Dashboard</a>')
        if p.role in REVIEWERS:
            links.append(f'<a href="/matters/{h(matter_id)}/chronology">Chronology draft</a>')
        if p.role in ("compliance", "attorney"):
            links.append(f'<a href="/matters/{h(matter_id)}/audit">Audit log</a>')
            links.append(f'<a href="/matters/{h(matter_id)}/oversight">Oversight metrics</a>')
        return '<p class="noprint filters">' + " | ".join(links) + "</p>"

    def matter(self, req, p, token, matter_id):
        if p.role == "compliance":
            self.app.auth.require(token, matter_id=matter_id)
            return redirect(f"/matters/{matter_id}/audit")
        a = self.app
        a.auth.require(token, roles=STAFF_READ, matter_id=matter_id)
        row = a.db.one("SELECT title FROM matter WHERE matter_id = ?", (matter_id,))
        if not row:
            raise ValueError("unknown matter")
        status_filter = req.query.get("status")
        facts = a.ledger.facts_for_matter(token, matter_id)
        shown = [f for f in facts if not status_filter or f["status"] == status_filter]
        docs = a.store.for_matter(matter_id)
        busy = any(d["extraction_status"] in ("pending", "running") for d in docs)
        counts: Dict[str, int] = {}
        for f in facts:
            counts[f["status"]] = counts.get(f["status"], 0) + 1
        nfacts = {}
        for f in facts:
            nfacts[f["doc_id"]] = nfacts.get(f["doc_id"], 0) + 1

        body = f'<h1>{h(matter_id)} - {h(row["title"])}</h1>' + self._matter_nav(matter_id, p)
        body += ('<div class="card"><h3>Add a document</h3><form method="post" action="/matters/' + h(matter_id) +
                 '/upload" enctype="multipart/form-data">' + self.csrf(p) +
                 '<div class="grid3"><div><label>File (.txt, .md, .pdf, image)</label><input type="file" name="file" required></div>'
                 '<div><label>Source (e.g. provider portal, mail)</label><input type="text" name="source" value="upload"></div>'
                 '<div><label>Request note (optional)</label><input type="text" name="request_text" placeholder="what you want done"></div></div>'
                 '<p><button type="submit">Upload and extract</button> <span class="muted">Only synthetic or authorized data.</span></p></form></div>')

        # needs attention
        queue = a.queue.open_items(matter_id)
        conflicts = a.ledger.conflicts(token, matter_id)
        gaps = a.ledger.gaps(token, matter_id)
        needs = [f for f in facts if f["needs_info"] and f["status"] != "Rejected"]
        body += "<h2>Needs attention</h2>"
        if not (queue or conflicts or gaps or needs):
            body += '<p class="muted">Nothing is waiting.</p>'
        for c in conflicts:
            body += (f'<div class="card"><span class="badge st-conflicting">Conflict</span> {h(c["description"])} '
                     f'<a href="/conflicts/{h(c["flag_id"])}">Review and resolve</a></div>')
        for g in gaps:
            close = ""
            if p.role in REVIEWERS:
                close = (f'<form class="inline" method="post" action="/gaps/{h(g["flag_id"])}/close">{self.csrf(p)}'
                         '<input type="text" name="note" placeholder="why is this closed?" style="width:220px"> '
                         '<button class="secondary" type="submit">Close</button></form>')
            body += f'<div class="card"><span class="badge st-client-allegation">Missing record</span> {h(g["expected_item"])} {close}</div>'
        for f in needs:
            body += (f'<div class="card"><span class="nr ni">Needs info</span> <a href="/facts/{h(f["fact_id"])}">{h(f["field_type"])}: {h(f["value"])}</a>'
                     f' - {h(f["review_note"])}</div>')
        for q in queue:
            doc = f' (<a href="/documents/{h(q["doc_id"])}">{h(q["doc_id"])}</a>)' if q["doc_id"] else ""
            form = ""
            if p.role in REVIEWERS:
                opts = "".join(f'<option value="{o}">{o.replace("_", " ")}</option>' for o in ("handled_manually", "retry", "dismissed"))
                form = (f'<form class="inline" method="post" action="/queue/{h(q["queue_id"])}/handle">{self.csrf(p)}'
                        f'<select name="outcome" style="width:auto">{opts}</select> <input type="text" name="note" placeholder="note" style="width:180px"> '
                        '<button class="secondary" type="submit">Close item</button></form>')
            body += (f'<div class="card"><span class="badge st-conflicting">Human queue: {h(q["kind"].replace("_", " "))}</span>{doc} '
                     f'{h(q["reason"])} {form}</div>')

        body += "<h2>Documents</h2>"
        rows = "".join(
            f'<tr><td><a href="/documents/{h(d["doc_id"])}">{h(d["filename"])}</a></td><td>{h(d["file_type"])} v{h(d["version"])}</td>'
            f'<td>{h(d["source"])}</td><td>{h(d["received_at"][:19])}</td><td>{h(d["page_count"])}</td>'
            f'<td>{h(d["extraction_status"])}</td><td>{nfacts.get(d["doc_id"], 0)}</td></tr>' for d in docs)
        body += ('<table><tr><th>File</th><th>Type</th><th>Source</th><th>Received</th><th>Pages</th><th>Extraction</th><th>Facts</th></tr>'
                 + (rows or '<tr><td colspan="7">No documents yet.</td></tr>') + "</table>")

        body += "<h2>Facts</h2><p class=\"filters\"><a href=\"/matters/" + h(matter_id) + "\">All (" + str(len(facts)) + ")</a>"
        for s in STATUS_FILTERS:
            if counts.get(s):
                body += f'<a href="/matters/{h(matter_id)}?status={h(s)}">{h(s)} ({counts[s]})</a>'
        body += "</p>"
        frows = "".join(
            f'<tr><td>{h(f["field_type"])}</td><td><a href="/facts/{h(f["fact_id"])}">{h(f["value"])}</a></td>'
            f'<td class="muted">{h(f["event_provider"] or "")}<br>{h(f["event_date"] or "")}</td><td>{fact_badges(f)}</td>'
            f'<td><a href="/documents/{h(f["doc_id"])}">{h(f["doc_id"])}</a> p.{h(f["page"])}</td>'
            f'<td>{h(f["reviewer_id"] or "-")}</td></tr>' for f in shown)
        body += ('<table><tr><th>Field</th><th>Value</th><th>Event</th><th>Status</th><th>Source</th><th>Last reviewer</th></tr>'
                 + (frows or '<tr><td colspan="6">No facts yet.</td></tr>') + "</table>")
        return self.layout(matter_id, body, p, token, refresh=busy)

    def upload(self, req, p, token, matter_id):
        a = self.app
        if "file" not in req.files:
            raise ValueError("choose a file to upload")
        fname, data = req.files["file"]
        res = a.intake.register_document(token, matter_id, fname, data, req.form.get("source", "upload"),
                                         request_text=req.form.get("request_text", ""))
        if res.duplicate:
            self.say(token, f"{fname} was already uploaded to this matter as {res.doc_id}; no new record was created.")
        else:
            a.pipeline.submit(res.doc_id)
            self.say(token, f"{fname} registered as {res.doc_id}. Extraction is running; this page refreshes by itself.")
        return redirect(f"/matters/{matter_id}")

    # ----------------------------------------------------------------- documents --
    def _doc_for(self, token, doc_id):
        d = self.app.store.get(doc_id)
        if not d:
            raise ValueError("unknown document")
        self.app.auth.require(token, roles=STAFF_READ, matter_id=d["matter_id"])
        return d

    def document(self, req, p, token, doc_id):
        a = self.app
        d = self._doc_for(token, doc_id)
        facts = [f for f in a.ledger.facts_for_matter(token, d["matter_id"]) if f["doc_id"] == doc_id]
        body = (f'<h1>{h(d["filename"])}</h1><p class="muted">{h(d["doc_id"])} - {h(d["file_type"])} v{h(d["version"])} - '
                f'source: {h(d["source"])} - received {h(d["received_at"][:19])} - OCR confidence {d["ocr_confidence"]:.2f} - '
                f'extraction: <b>{h(d["extraction_status"])}</b></p>'
                f'<p class="noprint"><a href="/matters/{h(d["matter_id"])}">&larr; matter</a></p>')
        if d["extraction_status"] in ("failed", "escalated", "done") and p.role in REVIEWERS:
            body += (f'<form method="post" action="/documents/{h(doc_id)}/retry">{self.csrf(p)}'
                     '<button class="secondary" type="submit">Re-run extraction</button></form>')
        notes = a.store.notes(doc_id)
        if notes:
            body += "<h2>Not extracted / discarded</h2><table><tr><th>Kind</th><th>Field</th><th>Why</th></tr>" + "".join(
                f'<tr><td>{h(n["kind"])}</td><td>{h(n["field_type"] or "")}</td><td>{h(n["reason"])}</td></tr>' for n in notes) + "</table>"
        if facts:
            body += "<h2>Facts from this document</h2><table><tr><th>Field</th><th>Value</th><th>Status</th><th>Page</th></tr>" + "".join(
                f'<tr><td>{h(f["field_type"])}</td><td><a href="/facts/{h(f["fact_id"])}">{h(f["value"])}</a></td><td>{fact_badges(f)}</td><td>{h(f["page"])}</td></tr>'
                for f in facts) + "</table>"
        pages = a.store.pages(doc_id)
        body += "<h2>Document text</h2>" + ("".join(f'<h3>Page {i}</h3><pre class="page">{h(t)}</pre>' for i, t in enumerate(pages, 1))
                                            or '<p class="muted">No text could be read from this file.</p>')
        return self.layout(d["filename"], body, p, token, refresh=d["extraction_status"] in ("pending", "running"))

    def doc_retry(self, req, p, token, doc_id):
        d = self._doc_for(token, doc_id)
        self.app.auth.require(token, roles=REVIEWERS, matter_id=d["matter_id"])
        self.app.pipeline.submit(doc_id)
        self.say(token, "Extraction re-run requested.")
        return redirect(f"/documents/{doc_id}")

    # --------------------------------------------------------------------- facts --
    def _safe_next(self, nxt: str, default: str) -> str:
        return nxt if re.match(r"^/(facts|conflicts)/[\w-]+$", nxt or "") else default

    def fact(self, req, p, token, fact_id):
        a = self.app
        f = a.ledger.get_fact(token, fact_id)
        if not f:
            raise ValueError("unknown fact")
        viewed = a.ledger.has_viewed(token, fact_id) if p.role in REVIEWERS else False
        open_conflict = next((c for c in a.ledger.conflicts(token, f["matter_id"])
                              if any(x["fact_id"] == fact_id for x in c["facts"])), None)
        body = (f'<h1>{h(f["field_type"])}: {h(f["value"])}</h1><p>{fact_badges(f)}</p>'
                f'<p class="noprint"><a href="/matters/{h(f["matter_id"])}">&larr; matter</a></p>')
        body += ('<div class="card"><table><tr><th>Source document</th><td><a href="/documents/' + h(f["doc_id"]) + '">' + h(f["doc_id"]) +
                 f'</a>, page {h(f["page"])}</td></tr><tr><th>Event</th><td>{h(f["event_provider"] or "-")} / {h(f["event_date"] or "-")} / ref {h(f["event_ref"] or "-")}</td></tr>'
                 f'<tr><th>Version</th><td>{h(f["version"])}</td></tr><tr><th>Last reviewer</th><td>{h(f["reviewer_id"] or "-")} {h(f["reviewed_at"] or "")}</td></tr>'
                 f'<tr><th>Previous value</th><td>{h(f["previous_value"] or "-")}</td></tr>'
                 f'<tr><th>Produced by</th><td>{h(f["model_version"] or "human entry")} / {h(f["prompt_version"] or "-")}</td></tr>'
                 + (f'<tr><th>Note</th><td>{h(f["review_note"])}</td></tr>' if f["review_note"] else "") + "</table></div>")
        body += "<h2>Source passage</h2>"
        if viewed or p.role not in REVIEWERS:
            if p.role not in REVIEWERS:
                body += '<p class="muted">Read-only role: passage is shown without logging a review view.</p>'
            body += context_block(a.store.page(f["doc_id"], f["page"]), f["passage"])
        else:
            body += ('<div class="card"><p>The source passage is hidden until you open it. Opening it is logged, and it unlocks '
                     '<b>Verify</b> for this version of the fact.</p>'
                     f'<form method="post" action="/facts/{h(fact_id)}/view">{self.csrf(p)}<input type="hidden" name="next" value="/facts/{h(fact_id)}">'
                     '<button type="submit">Show source passage</button></form></div>')
        if p.role in REVIEWERS:
            body += '<h2>Review</h2><div class="card actions">'
            terminal = f["status"] in ("Rejected", "Attorney conclusion")
            if terminal:
                body += f'<p class="muted">This fact is {h(f["status"])} and cannot be changed.</p>'
            elif open_conflict:
                body += (f'<p>This fact is part of an unresolved conflict. <a href="/conflicts/{h(open_conflict["flag_id"])}">'
                         'Open the conflict to resolve it.</a> You can still reject it, correct it or request information.</p>')
            hidden = f'{self.csrf(p)}<input type="hidden" name="version" value="{h(f["version"])}">'
            if not terminal:
                if f["status"] in ("Extracted", "Conflicting") and not open_conflict:
                    dis = "" if viewed else " disabled"
                    hint = "" if viewed else '<span class="muted"> Open the source passage first.</span>'
                    body += (f'<form method="post" action="/facts/{h(fact_id)}/action">{hidden}<input type="hidden" name="action" value="verify">'
                             f'<label>Note (optional)</label><input type="text" name="note"><p><button type="submit"{dis}>Verify against the source</button>{hint}</p></form>')
                if f["status"] in ("Extracted", "Verified", "Conflicting"):
                    body += (f'<form method="post" action="/facts/{h(fact_id)}/action">{hidden}<input type="hidden" name="action" value="correct">'
                             '<label>Corrected value (must appear in the passage; the fact returns to Extracted until you verify it again)</label>'
                             '<input type="text" name="new_value"><label>Note</label><input type="text" name="note"><p><button class="secondary" type="submit">Correct</button></p></form>')
                body += (f'<form method="post" action="/facts/{h(fact_id)}/action">{hidden}<input type="hidden" name="action" value="needs_info">'
                         '<label>What information is needed?</label><input type="text" name="note"><p><button class="secondary" type="submit">Mark needs information</button></p></form>')
                body += (f'<form method="post" action="/facts/{h(fact_id)}/action">{hidden}<input type="hidden" name="action" value="reject">'
                         '<label>Reason (optional)</label><input type="text" name="note"><p><button class="danger" type="submit">Reject</button></p></form>')
            if p.role == "attorney" and f["status"] == "Verified":
                body += (f'<form method="post" action="/facts/{h(fact_id)}/conclusion">{hidden}<label>Attorney note</label><input type="text" name="note">'
                         '<p><button type="submit">Record as attorney conclusion</button></p></form>')
            body += "</div>"
        hist = a.audit.entries(target_id=fact_id)
        body += "<h2>Change history</h2><table><tr><th>When (UTC)</th><th>Who</th><th>What</th><th>Before</th><th>After</th></tr>" + "".join(
            f'<tr><td>{h(e["timestamp"][:19])}</td><td>{h(e["actor"])}</td><td>{h(e["action"])}</td>'
            f'<td class="muted">{h(e["before_value"] or "")}</td><td class="muted">{h(e["after_value"] or "")}</td></tr>' for e in hist) + "</table>"
        return self.layout("Fact " + fact_id, body, p, token)

    def fact_view(self, req, p, token, fact_id):
        self.app.ledger.record_passage_view(token, fact_id)
        return redirect(self._safe_next(req.form.get("next", ""), f"/facts/{fact_id}"))

    def fact_action(self, req, p, token, fact_id):
        try:
            version = int(req.form.get("version", ""))
        except ValueError:
            raise ValueError("missing fact version")
        action = req.form.get("action", "")
        self.app.ledger.review_action(token, fact_id, action, version, req.form.get("new_value"), req.form.get("note", ""))
        f = self.app.ledger.get_fact(token, fact_id)
        if action in ("correct", "reject"):
            self.app.detector.run(f["matter_id"])
        self.say(token, {"verify": "Fact verified.", "correct": "Fact corrected; it needs a new verify.",
                         "reject": "Fact rejected.", "needs_info": "Marked as needing information."}[action])
        return redirect(f"/facts/{fact_id}")

    def fact_conclusion(self, req, p, token, fact_id):
        self.app.ledger.record_attorney_conclusion(token, fact_id, int(req.form.get("version", "0")), req.form.get("note", ""))
        self.say(token, "Attorney conclusion recorded.")
        return redirect(f"/facts/{fact_id}")

    # ----------------------------------------------------------------- conflicts --
    def conflict(self, req, p, token, flag_id):
        a = self.app
        c = a.ledger.get_conflict(token, flag_id)
        if not c:
            raise ValueError("unknown conflict")
        body = (f'<h1>Conflict</h1><p>{h(c["description"])}</p><p class="noprint"><a href="/matters/{h(c["matter_id"])}">&larr; matter</a></p>')
        if c["resolved"]:
            body += f'<div class="flash">Resolved by {h(c["resolved_by"])} at {h(c["resolved_at"])}: {h(c["resolution_note"] or "")}</div>'
        can_act = p.role in REVIEWERS and not c["resolved"]
        if can_act:
            body += f'<form method="post" action="/conflicts/{h(flag_id)}/resolve">{self.csrf(p)}'
        body += '<p class="muted">Open each source passage, then keep the fact(s) that are right. Facts that agree may all be kept; the rest are rejected.</p><div class="grid2">'
        for f in c["facts"]:
            viewed = a.ledger.has_viewed(token, f["fact_id"]) if p.role in REVIEWERS else False
            body += f'<div class="card"><h3>{h(f["field_type"])}: {h(f["value"])}</h3><p>{fact_badges(f)} <a href="/facts/{h(f["fact_id"])}">{h(f["fact_id"])}</a></p>'
            body += f'<p class="muted">{h(f["doc_id"])}, page {h(f["page"])}</p>'
            if viewed or p.role not in REVIEWERS:
                body += context_block(a.store.page(f["doc_id"], f["page"]), f["passage"])
            elif can_act:
                body += ('<button class="secondary" type="submit" formaction="/facts/' + h(f["fact_id"]) + '/view" name="next" value="/conflicts/' + h(flag_id) +
                         '" formnovalidate>Show source passage</button>')
            if can_act and f["status"] != "Rejected":
                dis = "" if (viewed or f["status"] == "Verified") else " disabled"
                body += (f'<p><label style="display:inline"><input type="checkbox" name="keep" value="{h(f["fact_id"])}"{dis}> Keep this fact</label></p>'
                         f'<input type="hidden" name="v_{h(f["fact_id"])}" value="{h(f["version"])}">')
            body += "</div>"
        body += "</div>"
        if can_act:
            body += '<label>Note</label><input type="text" name="note"><p><button type="submit">Resolve conflict</button></p></form>'
        return self.layout("Conflict", body, p, token)

    def conflict_resolve(self, req, p, token, flag_id):
        keep = req.getall("keep")
        versions = {k[2:]: int(v) for k, v in req.form.items() if k.startswith("v_") and v.isdigit()}
        c = self.app.ledger.resolve_conflict(token, flag_id, keep, versions, req.form.get("note", ""))
        self.app.detector.run(c["matter_id"])
        self.say(token, "Conflict resolved.")
        return redirect(f"/matters/{c['matter_id']}")

    def gap_close(self, req, p, token, flag_id):
        gap = self.app.db.one("SELECT matter_id FROM gap_flag WHERE flag_id = ?", (flag_id,))
        self.app.ledger.close_gap(token, flag_id, req.form.get("note", ""))
        self.say(token, "Open item closed.")
        return redirect(f"/matters/{gap['matter_id']}")

    def queue_handle(self, req, p, token, queue_id):
        item = self.app.queue.handle(token, queue_id, req.form.get("outcome", ""), req.form.get("note", ""))
        if item["outcome"] == "retry" and item["doc_id"]:
            self.app.pipeline.submit(item["doc_id"])
        self.say(token, "Queue item closed.")
        return redirect(f"/matters/{item['matter_id']}")

    # ----------------------------------------------------- chronology / audit / metrics --
    def chronology(self, req, p, token, matter_id):
        a = self.app
        draft = a.chronology.generate(token, matter_id)
        if req.query.get("format") == "md":
            title = (a.db.one("SELECT title FROM matter WHERE matter_id = ?", (matter_id,)) or {}).get("title", "")
            return Response(200, ChronologyService.to_markdown(draft, f"{matter_id} {title}").encode(),
                            "text/markdown; charset=utf-8",
                            [("Content-Disposition", f'attachment; filename="chronology-{matter_id}.md"')])
        def row(e, review=False):
            tag = '<span class="nr">Not reviewed</span> ' if e["not_reviewed"] else ""
            who = "" if review else f'<br><span class="muted">reviewed by {h(e["reviewer_id"])}</span>'
            return (f'<tr><td>{h(e["entry_date"] or "undated")}</td><td>{tag}{h(e["description"])}{who}</td>'
                    f'<td>{h(e["doc_id"])} p.{h(e["page"])}<br><span class="muted">&ldquo;{h(e["passage"][:140])}&rdquo;</span></td>'
                    f'<td>{badge(e["status"])}</td></tr>')
        head = "<tr><th>Date</th><th>Entry</th><th>Source</th><th>Status</th></tr>"
        body = (f'<h1>Chronology draft - {h(matter_id)}</h1>' + self._matter_nav(matter_id, p) +
                f'<p class="muted">Generated {h(draft["generated_at"][:19])} UTC by {h(draft["generated_by"])}. Built from reviewed facts by template; no generated text.</p>'
                '<h2>Chronology (reviewed facts only)</h2><table class="chron">' + head +
                ("".join(row(e) for e in draft["main"]) or '<tr><td colspan="4">No facts have been verified yet.</td></tr>') + "</table>"
                '<h2>Needs review - NOT reviewed, do not rely on these</h2><table class="chron">' + head +
                ("".join(row(e, True) for e in draft["needs_review"]) or '<tr><td colspan="4">Nothing is waiting for review.</td></tr>') + "</table>")
        oi = draft["open_items"]
        items = ([f'Missing record: {g["expected_item"]}' for g in oi["gaps"]] + [f'Needs information: {e["description"]}' for e in oi["needs_info"]]
                 + [f'Human queue ({q["kind"]}): {q["reason"]}' for q in oi["queue"]])
        body += "<h2>Open items</h2>" + ("<ul>" + "".join(f"<li>{h(i)}</li>" for i in items) + "</ul>" if items else "<p>None.</p>")
        body += f'<p class="noprint"><a href="/matters/{h(matter_id)}/chronology?format=md">Download as Markdown</a> - use the browser print dialog for a letter-size copy.</p>'
        if p.role == "attorney":
            body += (f'<form method="post" action="/chronology/{h(draft["draft_id"])}/accept">{self.csrf(p)}'
                     '<button type="submit">Accept this draft for use</button> <span class="muted">Attorney acceptance is logged.</span></form>')
        return self.layout("Chronology", body, p, token)

    def chronology_accept(self, req, p, token, draft_id):
        d = self.app.chronology.accept(token, draft_id)
        self.say(token, f"Draft {draft_id} accepted by {d['accepted_by']}.")
        return redirect(f"/matters/{d['matter_id']}/chronology")

    def audit_page(self, req, p, token, matter_id):
        a = self.app
        a.auth.require(token, roles=("compliance", "attorney"), matter_id=matter_id)
        ok, bad = a.audit.verify_chain()
        entries = a.audit.entries(matter_id=matter_id)
        body = (f'<h1>Audit log - {h(matter_id)}</h1>' + self._matter_nav(matter_id, p) +
                f'<p>Hash chain: <b>{"intact" if ok else "BROKEN at entry " + str(bad)}</b> - {len(entries)} entries - '
                f'<a href="/matters/{h(matter_id)}/audit.json">export JSON</a></p>'
                "<table><tr><th>#</th><th>When (UTC)</th><th>Who</th><th>Action</th><th>Target</th><th>Detail</th></tr>" + "".join(
                    f'<tr><td>{e["entry_id"]}</td><td>{h(e["timestamp"][:19])}</td><td>{h(e["actor"])}</td><td>{h(e["action"])}</td>'
                    f'<td>{h(e["target_id"] or "")}</td><td class="muted">{h((e["detail"] or e["after_value"] or "")[:160])}</td></tr>'
                    for e in reversed(entries)) + "</table>")
        return self.layout("Audit log", body, p, token)

    def audit_json(self, req, p, token, matter_id):
        self.app.auth.require(token, roles=("compliance", "attorney"), matter_id=matter_id)
        data = json.dumps(self.app.audit.entries(matter_id=matter_id), indent=2)
        return Response(200, data.encode(), "application/json", [("Content-Disposition", f'attachment; filename="audit-{matter_id}.json"')])

    def oversight(self, req, p, token, matter_id):
        rows = self.app.oversight.report(token, matter_id)
        body = (f'<h1>Oversight quality - {h(matter_id)}</h1>' + self._matter_nav(matter_id, p) +
                '<p class="muted">Computed from the audit log (NFR-13). A pattern is a prompt for a conversation, not proof of a mistake.</p>'
                "<table><tr><th>Reviewer</th><th>Actions</th><th>Verified</th><th>Corrected</th><th>Rejected</th><th>Verification rate</th><th>Edit rate</th>"
                "<th>Median s to verify</th><th>Flag</th></tr>" + ("".join(
                    f'<tr><td>{h(r["reviewer"])}</td><td>{r["actions"]}</td><td>{r["verified"]}</td><td>{r["corrected"]}</td><td>{r["rejected"]}</td>'
                    f'<td>{r["verification_rate"]}</td><td>{r["edit_rate"]}</td><td>{h(r["median_seconds_to_verify"])}</td>'
                    f'<td>{"possible rubber-stamping" if r["possible_rubber_stamping"] else "-"}</td></tr>' for r in rows)
                    or '<tr><td colspan="9">No review actions yet.</td></tr>') + "</table>")
        return self.layout("Oversight", body, p, token)


# ---------------------------------------------------------------------- HTTP server --
SECURITY_HEADERS = [
    ("Content-Security-Policy", "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
]


def make_handler(web: WebApp, max_body: int):
    class Handler(BaseHTTPRequestHandler):
        server_version = "EvidenceLedger/1.0"

        def log_message(self, fmt, *args):  # one quiet line per request, no bodies, no cookies
            sys.stderr.write("%s %s\n" % (self.command, self.path.split("?")[0]))

        def _serve(self, method: str):
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            cookies = {k: m.value for k, m in SimpleCookie(self.headers.get("Cookie", "")).items()}
            form, files, multi = {}, {}, {}
            if method == "POST":
                length = int(self.headers.get("Content-Length") or 0)
                if length > max_body + 1_000_000:
                    return self._send(Response(413, b"upload too large", "text/plain"))
                raw = self.rfile.read(length)
                ctype = self.headers.get("Content-Type", "")
                if ctype.startswith("multipart/form-data"):
                    form, files = parse_multipart(ctype, raw)
                else:
                    multi = parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
                    form = {k: v[0] for k, v in multi.items()}
            req = Request(method, url.path, query, form, files, cookies, multi)
            self._send(web.handle(req))

        def _send(self, resp: Response):
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            for k, v in SECURITY_HEADERS + resp.headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(resp.body)

        def do_GET(self):
            self._serve("GET")

        def do_POST(self):
            self._serve("POST")

    return Handler


def serve(app: App, host: Optional[str] = None, port: Optional[int] = None) -> None:
    host, port = host or app.settings.host, port or app.settings.port
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("WARNING: binding to a non-loopback address. This prototype has no TLS and is for synthetic data only.",
              file=sys.stderr)
    web = WebApp(app)
    server = ThreadingHTTPServer((host, port), make_handler(web, app.settings.max_upload_bytes))
    print(f"Evidence-Status Ledger running at http://{host}:{port}/  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
