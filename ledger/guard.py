"""Escalation Guard (FR-10, NFR-06): one scope gate in front of any model call.

The model is never asked to refuse. Requests for legal opinion, poor-quality scans and
time-sensitive documents are routed to the human queue by static rules BEFORE any model
sees them.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import List, Optional

from .audit import AuditLog
from .config import Settings


@dataclass
class Decision:
    allow: bool
    category: Optional[str] = None  # legal_opinion | poor_scan | time_sensitive | request_type
    reason: Optional[str] = None


class EscalationGuard:
    def __init__(self, settings: Settings, audit: AuditLog, rules: Optional[dict] = None):
        self.audit = audit
        self.ocr_min = settings.ocr_min_confidence
        if rules is None:
            with open(settings.scope_rules_path, encoding="utf-8") as fh:
                rules = json.load(fh)
        self.allowed_types = set(rules["allowed_request_types"])
        self.legal = [re.compile(p, re.I) for p in rules["legal_opinion_patterns"]]
        self.timed = [re.compile(p, re.I) for p in rules["time_sensitive_patterns"]]

    def check_scope(self, doc: dict, pages: List[str], request_type: str = "extract_facts",
                    request_text: str = "") -> Decision:
        decision = self._decide(doc, pages, request_type, request_text)
        self.audit.log("guard", "guard.allow" if decision.allow else "guard.route", target_id=doc["doc_id"],
                       matter_id=doc["matter_id"], detail={"category": decision.category, "reason": decision.reason})
        return decision

    def _decide(self, doc: dict, pages: List[str], request_type: str, request_text: str) -> Decision:
        if request_type not in self.allowed_types:
            return Decision(False, "request_type", f"request type {request_type!r} is not permitted")
        for pat in self.legal:
            if pat.search(request_text or ""):
                return Decision(False, "legal_opinion", "request asks for a legal opinion or case valuation")
        text = "\n".join(pages)
        if not text.strip() or doc["ocr_confidence"] < self.ocr_min:
            return Decision(False, "poor_scan", "no reliable text (poor-quality scan or no text layer)")
        for pat in self.timed:
            m = pat.search(text)
            if m:
                return Decision(False, "time_sensitive", f"time-sensitive content: '{m.group(0)}'")
        return Decision(True)
