"""Oversight quality metrics (NFR-13): detect rubber-stamping from the audit trail."""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from typing import List

from .audit import AuditLog
from .auth import Auth

_ACTIONS = ("fact.verify", "fact.correct", "fact.reject", "fact.needs_info")


class OversightMetrics:
    def __init__(self, auth: Auth, audit: AuditLog, min_verify_seconds: float = 3.0):
        self.auth, self.audit, self.min_secs = auth, audit, min_verify_seconds

    def report(self, token: str, matter_id: str) -> List[dict]:
        self.auth.require(token, roles=("compliance", "attorney"), matter_id=matter_id)
        by_user = defaultdict(lambda: {"verify": 0, "correct": 0, "reject": 0, "needs_info": 0, "secs": []})
        for e in self.audit.entries(matter_id=matter_id):
            if e["action"] not in _ACTIONS:
                continue
            row = by_user[e["actor"]]
            row[e["action"].split(".", 1)[1]] += 1
            if e["action"] == "fact.verify" and e["detail"]:
                try:
                    secs = json.loads(e["detail"]).get("seconds_since_view")
                except (ValueError, AttributeError):
                    secs = None
                if secs is not None:
                    row["secs"].append(secs)
        out = []
        for user, r in sorted(by_user.items()):
            total = r["verify"] + r["correct"] + r["reject"] + r["needs_info"]
            median = round(statistics.median(r["secs"]), 2) if r["secs"] else None
            out.append({"reviewer": user, "actions": total, "verified": r["verify"], "corrected": r["correct"],
                        "rejected": r["reject"], "needs_info": r["needs_info"],
                        "verification_rate": round(r["verify"] / total, 2) if total else 0.0,
                        "edit_rate": round(r["correct"] / total, 2) if total else 0.0,
                        "median_seconds_to_verify": median,
                        "possible_rubber_stamping": bool(r["verify"] >= 5 and r["correct"] == 0
                                                         and median is not None and median < self.min_secs)})
        return out
