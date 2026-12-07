"""Conflict and Gap Detector (FR-06, FR-07): rule-based, runs over facts already in the Ledger.

Conflict rule (Section 6.4, refined by implementation evidence - see docs/DESIGN_CHANGES.md):
  two facts conflict when they
    * belong to the same matter and field type (only single-valued types: `date`, `amount`),
    * come from DIFFERENT documents,
    * describe the same event: same provider AND (same bill/visit reference OR same date of service),
    * and differ after normalisation (dates to ISO, amounts to cents).

Gap rule: a `follow_up` fact for date D with no `date` fact from another document, for the same
provider, within N days of D, opens a gap once `as_of` is more than N days after D.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Dict, FrozenSet, List, Optional

from .factledger import FactLedger
from .normalize import norm_text, norm_value


class ConflictGapDetector:
    def __init__(self, ledger: FactLedger, capability: str, gap_days: int = 14):
        self.ledger, self.cap, self.gap_days = ledger, capability, gap_days

    # ---- pure rule functions (unit-testable without a database) -----------------
    @staticmethod
    def conflict_sets(facts: List[dict]) -> Dict[FrozenSet[str], str]:
        groups = defaultdict(list)
        for f in facts:
            if f["field_type"] not in ("date", "amount") or f["status"] == "Rejected":
                continue
            prov = norm_text(f["event_provider"] or "")
            if not prov:
                continue
            if f["event_ref"]:
                groups[(prov, "ref", norm_text(f["event_ref"]), f["field_type"])].append(f)
            if f["event_date"]:
                groups[(prov, "date", f["event_date"], f["field_type"])].append(f)
        found: List[tuple] = []
        for (prov, kind, anchor, ftype), members in groups.items():
            if len({m["doc_id"] for m in members}) < 2:
                continue
            if len({norm_value(ftype, m["value"]) for m in members}) < 2:
                continue
            found.append((set(m["fact_id"] for m in members), members, kind, anchor, ftype))
        merged: List[tuple] = []  # merge overlapping sets of the same field type
        for ids, members, kind, anchor, ftype in found:
            for m in merged:
                if m[4] == ftype and m[0] & ids:
                    m[0].update(ids)
                    m[1].extend(x for x in members if x not in m[1])
                    break
            else:
                merged.append((ids, list(members), kind, anchor, ftype))
        out: Dict[FrozenSet[str], str] = {}
        for ids, members, kind, anchor, ftype in merged:
            shown = "; ".join(f"{m['value']} ({m['doc_id']} p.{m['page']})" for m in sorted(members, key=lambda x: x["fact_id"]))
            shown_ref = next((m["event_ref"] for m in members if m["event_ref"] and norm_text(m["event_ref"]) == anchor), anchor)
            label = "bill/visit ref " + shown_ref if kind == "ref" else "date of service " + anchor
            out[frozenset(ids)] = f"{ftype} differs for {members[0]['event_provider']} ({label}): {shown}"
        return out

    @staticmethod
    def gaps(facts: List[dict], as_of: date, n_days: int) -> List[tuple]:
        """[(follow_up_fact, matching_date_fact_or_None, is_overdue)]"""
        live = [f for f in facts if f["status"] != "Rejected"]
        out = []
        for f in live:
            if f["field_type"] != "follow_up":
                continue
            try:
                due = date.fromisoformat(f["value"])
            except ValueError:
                continue
            prov = norm_text(f["event_provider"] or "")
            match = None
            for g in live:
                if g["field_type"] != "date" or g["doc_id"] == f["doc_id"]:
                    continue
                if prov and norm_text(g["event_provider"] or "") != prov:
                    continue
                try:
                    gd = date.fromisoformat(g["value"])
                except ValueError:
                    continue
                if abs((gd - due).days) <= n_days:
                    match = g
                    break
            out.append((f, match, as_of > due + timedelta(days=n_days)))
        return out

    # ---- run: idempotent, safe to call after every commit batch --------------------
    def run(self, matter_id: str, as_of: Optional[date] = None) -> dict:
        as_of = as_of or date.today()
        facts = self.ledger.detector_read(self.cap, matter_id)
        sets = self.conflict_sets(facts)
        for ids, description in sets.items():
            self.ledger.detector_flag_conflict(self.cap, matter_id, ids, description)
        for flag in self.ledger.detector_unresolved_conflicts(self.cap, matter_id):
            have = frozenset(flag["fact_ids"])
            if have not in sets and not any(have < s for s in sets):
                self.ledger.detector_resolve_flag(self.cap, flag["flag_id"], "no longer conflicting")

        opened = 0
        open_by_basis = {g["basis_fact_id"]: g for g in self.ledger.detector_unresolved_gaps(self.cap, matter_id)}
        for f, match, overdue in self.gaps(facts, as_of, self.gap_days):
            existing = open_by_basis.get(f["fact_id"])
            if match is not None:
                if existing:
                    self.ledger.detector_resolve_gap(self.cap, existing["flag_id"],
                                                     f"matching record found ({match['doc_id']})")
            elif overdue and not existing:
                who = f["event_provider"] or "the provider"
                item = f"Record of the follow-up visit with {who} scheduled around {f['value']}"
                if self.ledger.detector_open_gap(self.cap, matter_id, item, f["fact_id"]):
                    opened += 1
        return {"conflicts": len(sets), "gaps_opened": opened}
