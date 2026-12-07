"""Audit Log: append-only, hash-chained record of every write and every denied attempt.

FR-09 / NFR-10. Append-only is enforced by database triggers; the hash chain makes any
tampering with the file detectable by `verify_chain()`.
"""
from __future__ import annotations

import hashlib
from typing import Any, List, Optional, Tuple

from .db import Database
from .util import dumps, utcnow_iso


def _s(value: Any) -> Optional[str]:
    if value is None:
        return None
    return value if isinstance(value, str) else dumps(value)


class AuditLog:
    def __init__(self, db: Database):
        self.db = db

    def log(self, actor: str, action: str, target_id: Optional[str] = None,
            matter_id: Optional[str] = None, before: Any = None, after: Any = None,
            detail: Any = None) -> int:
        with self.db.tx() as c:
            row = c.execute("SELECT entry_hash FROM audit_entry ORDER BY entry_id DESC LIMIT 1").fetchone()
            prev_hash = row[0] if row else "GENESIS"
            ts = utcnow_iso()
            fields = [ts, actor, action, matter_id, target_id, _s(before), _s(after), _s(detail)]
            entry_hash = hashlib.sha256((prev_hash + dumps(fields)).encode()).hexdigest()
            cur = c.execute(
                "INSERT INTO audit_entry (timestamp, actor, action, matter_id, target_id, before_value,"
                " after_value, detail, prev_hash, entry_hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (ts, actor, action, matter_id, target_id, fields[5], fields[6], fields[7], prev_hash, entry_hash),
            )
            return cur.lastrowid

    def entries(self, matter_id: Optional[str] = None, target_id: Optional[str] = None,
                action_prefix: Optional[str] = None) -> List[dict]:
        sql, params = "SELECT * FROM audit_entry WHERE 1=1", []
        if matter_id is not None:
            sql += " AND matter_id = ?"
            params.append(matter_id)
        if target_id is not None:
            sql += " AND target_id = ?"
            params.append(target_id)
        if action_prefix is not None:
            sql += " AND action LIKE ?"
            params.append(action_prefix + "%")
        return self.db.all(sql + " ORDER BY entry_id", params)

    def verify_chain(self) -> Tuple[bool, Optional[int]]:
        """(True, None) if intact, else (False, first_bad_entry_id)."""
        prev = "GENESIS"
        for e in self.db.all("SELECT * FROM audit_entry ORDER BY entry_id"):
            fields = [e["timestamp"], e["actor"], e["action"], e["matter_id"], e["target_id"],
                      e["before_value"], e["after_value"], e["detail"]]
            expect = hashlib.sha256((prev + dumps(fields)).encode()).hexdigest()
            if e["prev_hash"] != prev or e["entry_hash"] != expect:
                return False, e["entry_id"]
            prev = e["entry_hash"]
        return True, None
