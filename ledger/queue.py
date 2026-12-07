"""Attorney / Paralegal Queue: where the Guard and the pipeline send what a model must not handle."""
from __future__ import annotations

from typing import List, Optional

from .audit import AuditLog
from .auth import Auth
from .db import Database
from .models import REVIEWERS
from .util import new_id, utcnow_iso

OUTCOMES = ("retry", "handled_manually", "dismissed")


class HumanQueue:
    def __init__(self, db: Database, audit: AuditLog, auth: Auth):
        self.db, self.audit, self.auth = db, audit, auth

    def route(self, matter_id: str, doc_id: Optional[str], kind: str, reason: str,
              category: Optional[str] = None) -> str:
        queue_id = new_id("Q")
        with self.db.tx() as c:
            c.execute("INSERT INTO queue_item (queue_id, matter_id, doc_id, kind, category, reason, created_at)"
                      " VALUES (?,?,?,?,?,?,?)", (queue_id, matter_id, doc_id, kind, category, reason, utcnow_iso()))
            self.audit.log("system", "queue.route", target_id=queue_id, matter_id=matter_id,
                           detail={"doc_id": doc_id, "kind": kind, "category": category, "reason": reason})
        return queue_id

    def open_items(self, matter_id: str) -> List[dict]:
        return self.db.all("SELECT * FROM queue_item WHERE matter_id = ? AND status = 'open' ORDER BY created_at",
                           (matter_id,))

    def get(self, queue_id: str) -> Optional[dict]:
        return self.db.one("SELECT * FROM queue_item WHERE queue_id = ?", (queue_id,))

    def handle(self, token: str, queue_id: str, outcome: str, note: str = "") -> dict:
        item = self.get(queue_id)
        if not item:
            raise ValueError("unknown queue item")
        p = self.auth.require(token, roles=REVIEWERS, matter_id=item["matter_id"])
        if outcome not in OUTCOMES:
            raise ValueError("unknown outcome")
        with self.db.tx() as c:
            c.execute("UPDATE queue_item SET status='closed', handled_by=?, handled_at=?, outcome=? "
                      "WHERE queue_id=? AND status='open'", (p.user_id, utcnow_iso(), outcome, queue_id))
            self.audit.log(p.user_id, "queue.handle", target_id=queue_id, matter_id=item["matter_id"],
                           detail={"outcome": outcome, "note": note[:500]})
        return self.get(queue_id)
