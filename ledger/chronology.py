"""Chronology Service (FR-08, NFR-04, NFR-05): a deterministic, template-built draft.

No generated text. The main timeline contains only human-reviewed facts (Verified or
Attorney conclusion). Everything else is listed in a separate, labelled "Needs review"
section so it is visible but never silently merged. Entries carry their source passage.
"""
from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import List, Optional

from .audit import AuditLog
from .auth import Auth
from .db import Database
from .factledger import FactLedger
from .models import MAIN_TIMELINE_STATUSES, REVIEWERS, UNREVIEWED
from .util import new_id, utcnow_iso

_LABEL = {"date": "Date of service", "provider": "Provider", "treatment": "Treatment", "diagnosis": "Diagnosis",
          "amount": "Billed charge", "follow_up": "Follow-up scheduled for"}
_ORDER = {"date": 0, "provider": 1, "diagnosis": 2, "treatment": 3, "amount": 4, "follow_up": 5}


class ChronologyStale(Exception):
    """The facts changed after this draft was generated."""


def describe(f: dict) -> str:
    value = f["value"]
    if f["field_type"] == "amount":
        value = f"${Decimal(value):,.2f}"
    text = f"{_LABEL[f['field_type']]}: {value}"
    if f["field_type"] not in ("provider",) and f["event_provider"]:
        text += f" ({f['event_provider']})"
    return text


def entry_date(f: dict) -> Optional[str]:
    return f["event_date"] or (f["value"] if f["field_type"] == "date" else None)


class ChronologyService:
    def __init__(self, db: Database, ledger: FactLedger, auth: Auth, audit: AuditLog):
        self.db, self.ledger, self.auth, self.audit = db, ledger, auth, audit

    @staticmethod
    def _entry(f: dict) -> dict:
        return {"fact_id": f["fact_id"], "entry_date": entry_date(f), "description": describe(f),
                "status": f["status"], "doc_id": f["doc_id"], "page": f["page"], "passage": f["passage"],
                "reviewer_id": f["reviewer_id"], "reviewed_at": f["reviewed_at"], "field_type": f["field_type"],
                "not_reviewed": f["status"] in UNREVIEWED, "needs_info": bool(f["needs_info"])}

    @staticmethod
    def _fingerprint(facts: List[dict]) -> str:
        key = ",".join(sorted(f"{f['fact_id']}:{f['version']}" for f in facts if f["status"] in MAIN_TIMELINE_STATUSES))
        return hashlib.sha256(key.encode()).hexdigest()

    def generate(self, token: str, matter_id: str) -> dict:
        p = self.auth.require(token, roles=REVIEWERS, matter_id=matter_id)
        facts = self.ledger.facts_for_matter(token, matter_id)
        sort = lambda f: (entry_date(f) or "9999-99-99", (f["event_provider"] or ""), _ORDER[f["field_type"]], f["fact_id"])
        main = [self._entry(f) for f in sorted((f for f in facts if f["status"] in MAIN_TIMELINE_STATUSES), key=sort)]
        review = [self._entry(f) for f in sorted((f for f in facts if f["status"] in UNREVIEWED), key=sort)]
        draft = {"draft_id": new_id("CH"), "matter_id": matter_id, "generated_at": utcnow_iso(),
                 "generated_by": p.user_id, "fingerprint": self._fingerprint(facts), "accepted_by": None,
                 "accepted_at": None, "main": main, "needs_review": review,
                 "open_items": {
                     "gaps": self.ledger.gaps(token, matter_id),
                     "needs_info": [self._entry(f) for f in facts if f["needs_info"] and f["status"] not in ("Rejected",)],
                     "queue": self.db.all("SELECT * FROM queue_item WHERE matter_id = ? AND status = 'open'", (matter_id,))}}
        with self.db.tx() as c:
            c.execute("INSERT INTO chronology_draft (draft_id, matter_id, generated_at, generated_by, fingerprint)"
                      " VALUES (?,?,?,?,?)", (draft["draft_id"], matter_id, draft["generated_at"], p.user_id,
                                              draft["fingerprint"]))
            for seq, (section, e) in enumerate([("main", e) for e in main] + [("review", e) for e in review]):
                c.execute("INSERT INTO chronology_entry (draft_id, seq, section, fact_id, entry_date, description, status,"
                          " doc_id, page, passage) VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (draft["draft_id"], seq, section, e["fact_id"], e["entry_date"], e["description"],
                           e["status"], e["doc_id"], e["page"], e["passage"]))
            self.audit.log(p.user_id, "chronology.generate", target_id=draft["draft_id"], matter_id=matter_id,
                           detail={"main": len(main), "needs_review": len(review)})
        return draft

    def accept(self, token: str, draft_id: str) -> dict:
        d = self.db.one("SELECT * FROM chronology_draft WHERE draft_id = ?", (draft_id,))
        if not d:
            raise ValueError("unknown draft")
        p = self.auth.require(token, roles=("attorney",), matter_id=d["matter_id"])
        facts = self.ledger.facts_for_matter(token, d["matter_id"])
        if self._fingerprint(facts) != d["fingerprint"]:
            raise ChronologyStale("facts changed after this draft was generated; regenerate it before accepting")
        with self.db.tx() as c:
            c.execute("UPDATE chronology_draft SET accepted_by=?, accepted_at=? WHERE draft_id=?",
                      (p.user_id, utcnow_iso(), draft_id))
            self.audit.log(p.user_id, "chronology.accept", target_id=draft_id, matter_id=d["matter_id"])
        return self.db.one("SELECT * FROM chronology_draft WHERE draft_id = ?", (draft_id,))

    @staticmethod
    def to_markdown(draft: dict, title: str = "") -> str:
        lines = [f"# Chronology draft {title}".rstrip(), "",
                 f"Generated {draft['generated_at']} by {draft['generated_by']}. "
                 + ("ACCEPTED by " + draft["accepted_by"] if draft.get("accepted_by") else "NOT yet accepted by an attorney."),
                 "", "## Chronology (reviewed facts only)", ""]
        if not draft["main"]:
            lines.append("_No facts have been verified yet._")
        for e in draft["main"]:
            lines.append(f"- **{e['entry_date'] or 'undated'}** - {e['description']} "
                         f"[{e['status']}; {e['doc_id']} p.{e['page']}]")
        lines += ["", "## Needs review (NOT reviewed - do not rely on these)", ""]
        if not draft["needs_review"]:
            lines.append("_Nothing waiting for review._")
        for e in draft["needs_review"]:
            lines.append(f"- {e['entry_date'] or 'undated'} - {e['description']} [Not reviewed: {e['status']}; "
                         f"{e['doc_id']} p.{e['page']}]")
        lines += ["", "## Open items", ""]
        oi = draft["open_items"]
        for g in oi["gaps"]:
            lines.append(f"- Missing record: {g['expected_item']}")
        for e in oi["needs_info"]:
            lines.append(f"- Needs information: {e['description']}")
        for q in oi["queue"]:
            lines.append(f"- Human queue ({q['kind']}): {q['reason']}")
        if not (oi["gaps"] or oi["needs_info"] or oi["queue"]):
            lines.append("_None._")
        return "\n".join(lines) + "\n"
