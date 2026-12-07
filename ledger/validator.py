"""Source Validator (FR-11, FR-12, NFR-04, NFR-11).

The model's output is untrusted. Two deterministic steps stand between it and the ledger:

1. `parse_model_output` - strict schema check. Unknown keys (for example an injected
   "status": "Verified") make the fact invalid.
2. `SourceValidator.validate` - every cited passage must exist on the cited page of the
   STORED document, and must actually contain the claimed value.

The same `check_candidate` function is called again inside the Fact Ledger, so a buggy
caller cannot skip validation.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

from .models import FIELD_TYPES, CandidateFact
from .normalize import canonical_value, find_dates, norm_text, norm_ws, supports


class SchemaError(Exception):
    """The model output as a whole is not usable (not an object, no 'facts' list...)."""


_REQUIRED = {"field_type", "value", "page", "passage"}
_OPTIONAL = {"event_provider", "event_date", "event_ref"}


def parse_model_output(raw: Any) -> Tuple[List[CandidateFact], List[str], List[dict]]:
    """Return (candidates, per-fact schema errors, abstentions)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("facts"), list):
        raise SchemaError("output must be an object with a 'facts' list")
    cands: List[CandidateFact] = []
    errors: List[str] = []
    for i, item in enumerate(raw["facts"]):
        problem = _fact_problem(item)
        if problem:
            errors.append(f"fact #{i}: {problem}")
            continue
        cands.append(CandidateFact(
            field_type=item["field_type"], value=item["value"], page=item["page"], passage=item["passage"],
            event_provider=item.get("event_provider"), event_date=item.get("event_date"),
            event_ref=item.get("event_ref")))
    abstentions = []
    for a in raw.get("abstentions") or []:
        if isinstance(a, dict) and a.get("field_type") in FIELD_TYPES:
            abstentions.append({"field_type": a["field_type"], "reason": str(a.get("reason", ""))[:200]})
    return cands, errors, abstentions


def _fact_problem(item: Any) -> Optional[str]:
    if not isinstance(item, dict):
        return "not an object"
    extra = set(item) - _REQUIRED - _OPTIONAL
    if extra:
        return f"unexpected field(s) {sorted(extra)}"
    missing = _REQUIRED - set(item)
    if missing:
        return f"missing field(s) {sorted(missing)}"
    if item["field_type"] not in FIELD_TYPES:
        return "unknown field_type"
    if not isinstance(item["value"], str) or not item["value"].strip() or len(item["value"]) > 500:
        return "invalid value"
    if isinstance(item["page"], bool) or not isinstance(item["page"], int) or item["page"] < 1:
        return "invalid page"
    if not isinstance(item["passage"], str) or not item["passage"].strip() or len(item["passage"]) > 2000:
        return "missing or invalid passage"
    for key in _OPTIONAL:
        if item.get(key) is not None and (not isinstance(item[key], str) or len(item[key]) > 200):
            return f"invalid {key}"
    return None


def check_candidate(pages: List[str], cand: CandidateFact, doc_text_norm: Optional[str] = None) -> Optional[str]:
    """None if the candidate is supported by the stored text, else the reason it is not."""
    if cand.field_type not in FIELD_TYPES:
        return "unknown field type"
    if not (1 <= cand.page <= len(pages)):
        return f"page {cand.page} does not exist in the document"
    passage = norm_ws(cand.passage)
    if len(passage) < 3:
        return "passage too short"
    if passage not in norm_ws(pages[cand.page - 1]):
        return "cited passage not found on the cited page"
    if canonical_value(cand.field_type, cand.value) is None:
        return "value is not a valid " + cand.field_type
    if not supports(cand.field_type, cand.value, cand.passage):
        return "cited passage does not contain the value"
    whole = doc_text_norm if doc_text_norm is not None else norm_text("\n".join(pages))
    if cand.event_date is not None:
        if cand.event_date not in find_dates("\n".join(pages)):
            return "event date is not in the document"
    if cand.event_provider is not None and norm_text(cand.event_provider) not in whole:
        return "event provider is not in the document"
    if cand.event_ref is not None and norm_text(cand.event_ref) not in whole:
        return "event reference is not in the document"
    return None


@dataclass
class ValidationOutcome:
    accepted: List[CandidateFact] = field(default_factory=list)
    rejected: List[Tuple[CandidateFact, str]] = field(default_factory=list)


class SourceValidator:
    def __init__(self, store):
        self.store = store

    def validate(self, doc_id: str, candidates: List[CandidateFact]) -> ValidationOutcome:
        pages = self.store.pages(doc_id)
        whole = norm_text("\n".join(pages))
        out, seen = ValidationOutcome(), set()
        for cand in candidates:
            reason = check_candidate(pages, cand, whole)
            if reason:
                out.rejected.append((cand, reason))
                continue
            canon = dataclasses.replace(cand, value=canonical_value(cand.field_type, cand.value))
            key = (canon.field_type, canon.value, canon.page, canon.event_ref, canon.event_date)
            if key in seen:
                continue
            seen.add(key)
            out.accepted.append(canon)
        return out
