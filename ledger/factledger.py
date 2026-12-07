"""Fact Ledger: the single source of truth for facts, status, source reference and version.

Every write rule from Section 6.4 of the revised design report lives here:

* AI output can only ever enter as `Extracted`, and only with a passage that exists in the
  stored document (re-checked here even though the Source Validator already checked it).
* `Verified` needs an authenticated paralegal/attorney, the *current* version, and a logged
  passage view (FR-13).
* `Conflicting` can only be written by the Conflict and Gap Detector (capability token).
* `Attorney conclusion` can only be written by an attorney, on a Verified fact.
* Stale writes are rejected (optimistic locking on `version`) and logged.
* Every change, and every refused attempt, is written to the audit log.

Human callers pass a session *token*, which is re-validated against the database on every
call. Non-human callers (extraction path, detector) pass a capability secret issued once at
start-up by `issue_capability`.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Dict, Iterable, List, Optional

from .audit import AuditLog
from .auth import Auth
from .db import Database
from .documents import DocumentStore
from .models import REVIEWERS, STAFF_READ, CandidateFact
from .normalize import canonical_value, norm_value, supports
from .util import new_id, parse_iso, utcnow_iso
from .validator import check_candidate


class LedgerError(Exception):
    audit_action = "denied.ledger"


class StaleWriteError(LedgerError):
    audit_action = "rejected.stale_write"


class TransitionError(LedgerError):
    audit_action = "rejected.transition"


class SourceError(LedgerError):
    audit_action = "rejected.source"


class PassageNotViewed(LedgerError):
    audit_action = "denied.verify_without_view"


class CapabilityError(LedgerError):
    audit_action = "denied.capability"


def _snap(f: dict) -> dict:
    return {"status": f["status"], "value": f["value"], "version": f["version"]}


class FactLedger:
    def __init__(self, db: Database, audit: AuditLog, auth: Auth, store: DocumentStore):
        self.db, self.audit, self.auth, self.store = db, audit, auth, store
        self._caps: Dict[str, str] = {}

    # ---- capabilities for non-human writers ------------------------------------
    def issue_capability(self, name: str) -> str:
        """Hand out the secret for one internal writer ('extraction' or 'detector'), once."""
        if name not in ("extraction", "detector"):
            raise ValueError("unknown capability")
        if name in self._caps.values():
            raise CapabilityError(f"capability {name!r} was already issued")
        secret = secrets.token_hex(16)
        self._caps[secret] = name
        return secret

    def _need(self, secret: Optional[str], name: str) -> None:
        if self._caps.get(secret or "") != name:
            self.audit.log("unknown", "denied.capability", detail={"needed": name})
            raise CapabilityError(f"caller is not allowed to perform {name} writes")

    # ---- row helpers ------------------------------------------------------------
    def _row(self, fact_id: str) -> Optional[dict]:
        return self.db.one("SELECT * FROM fact WHERE fact_id = ?", (fact_id,))

    def _update(self, c, f: dict, cols: dict, bump: bool = True) -> None:
        sets = ", ".join(f"{k} = ?" for k in cols)
        if bump:
            sets += ", version = version + 1"
        cur = c.execute(f"UPDATE fact SET {sets} WHERE fact_id = ? AND version = ?",
                        [*cols.values(), f["fact_id"], f["version"]])
        if cur.rowcount != 1:
            raise StaleWriteError("fact changed while you were working; refresh and try again")

    def _guarded(self, actor: str, fact: dict, fn):
        try:
            with self.db.tx() as c:
                return fn(c)
        except LedgerError as e:
            self.audit.log(actor, e.audit_action, target_id=fact["fact_id"], matter_id=fact["matter_id"],
                           detail=str(e))
            raise
        except sqlite3.IntegrityError as e:
            self.audit.log(actor, "denied.database_rule", target_id=fact["fact_id"], matter_id=fact["matter_id"],
                           detail=str(e))
            raise LedgerError(str(e)) from e

    def _viewed(self, fact_id: str, version: int, user_id: str) -> Optional[dict]:
        return self.db.one(
            "SELECT * FROM passage_view WHERE fact_id = ? AND fact_version = ? AND reviewer_id = ? "
            "ORDER BY view_id DESC LIMIT 1", (fact_id, version, user_id))

    # ---- extraction path --------------------------------------------------------
    def commit_candidates(self, cap: str, doc_id: str, candidates: Iterable[CandidateFact],
                          model_version: str, prompt_version: str) -> List[str]:
        """Insert validated candidates as `Extracted`. Nothing else can enter by this path."""
        self._need(cap, "extraction")
        doc = self.store.get(doc_id)
        if not doc:
            raise LedgerError("unknown document")
        pages = self.store.pages(doc_id)
        cands = list(candidates)
        for cand in cands:  # re-check: the ledger never trusts its caller
            reason = check_candidate(pages, cand)
            if reason:
                self.audit.log("extraction", "rejected.source", matter_id=doc["matter_id"], target_id=doc_id,
                               detail={"reason": reason, "field": cand.field_type})
                raise SourceError(reason)
        ids = []
        with self.db.tx() as c:
            for cand in cands:
                fid = new_id("F")
                canon = canonical_value(cand.field_type, cand.value)
                c.execute(
                    "INSERT INTO fact (fact_id, matter_id, doc_id, field_type, value, page, passage, status, version,"
                    " model_version, prompt_version, created_at, event_provider, event_date, event_ref)"
                    " VALUES (?,?,?,?,?,?,?,'Extracted',1,?,?,?,?,?,?)",
                    (fid, doc["matter_id"], doc_id, cand.field_type, canon, cand.page, cand.passage.strip(),
                     model_version[:100], prompt_version[:100], utcnow_iso(), cand.event_provider,
                     cand.event_date, cand.event_ref))
                self.audit.log("extraction", "fact.create", target_id=fid, matter_id=doc["matter_id"],
                               after={"status": "Extracted", "field": cand.field_type, "value": canon,
                                      "doc": doc_id, "page": cand.page},
                               detail={"model": model_version, "prompt": prompt_version})
                ids.append(fid)
        return ids

    def add_client_allegation(self, token: str, matter_id: str, doc_id: str, field_type: str, value: str,
                              page: int, passage: str) -> str:
        """A human records what a client said (e.g. from an intake note). Not an AI path."""
        p = self.auth.require(token, roles=STAFF_READ, matter_id=matter_id)
        doc = self.store.get(doc_id)
        if not doc or doc["matter_id"] != matter_id:
            raise LedgerError("unknown document for this matter")
        cand = CandidateFact(field_type, value, page, passage)
        reason = check_candidate(self.store.pages(doc_id), cand)
        if reason:
            raise SourceError(reason)
        fid = new_id("F")
        with self.db.tx() as c:
            c.execute("INSERT INTO fact (fact_id, matter_id, doc_id, field_type, value, page, passage, status,"
                      " version, created_at, reviewer_id, reviewed_at) VALUES (?,?,?,?,?,?,?,'Client allegation',1,?,?,?)",
                      (fid, matter_id, doc_id, field_type, canonical_value(field_type, value), page,
                       passage.strip(), utcnow_iso(), p.user_id, utcnow_iso()))
            self.audit.log(p.user_id, "fact.create", target_id=fid, matter_id=matter_id,
                           after={"status": "Client allegation", "field": field_type})
        return fid

    # ---- reads (human) ----------------------------------------------------------
    def facts_for_matter(self, token: str, matter_id: str, statuses: Optional[Iterable[str]] = None) -> List[dict]:
        self.auth.require(token, roles=STAFF_READ, matter_id=matter_id)
        sql, params = "SELECT * FROM fact WHERE matter_id = ?", [matter_id]
        if statuses:
            statuses = list(statuses)
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params += statuses
        return self.db.all(sql + " ORDER BY created_at, fact_id", params)

    def get_fact(self, token: str, fact_id: str) -> Optional[dict]:
        f = self._row(fact_id)
        if not f:
            return None
        self.auth.require(token, roles=STAFF_READ, matter_id=f["matter_id"])
        return f

    def has_viewed(self, token: str, fact_id: str) -> bool:
        f = self.get_fact(token, fact_id)
        p = self.auth.principal(token)
        return bool(f and p and self._viewed(fact_id, f["version"], p.user_id))

    def conflicts(self, token: str, matter_id: str, include_resolved: bool = False) -> List[dict]:
        self.auth.require(token, roles=STAFF_READ, matter_id=matter_id)
        flags = self.db.all("SELECT * FROM conflict_flag WHERE matter_id = ?" +
                            ("" if include_resolved else " AND resolved = 0") + " ORDER BY created_at", (matter_id,))
        for fl in flags:
            fl["facts"] = self.db.all(
                "SELECT f.* FROM fact f JOIN conflict_flag_fact x ON x.fact_id = f.fact_id WHERE x.flag_id = ?"
                " ORDER BY f.created_at, f.fact_id", (fl["flag_id"],))
        return flags

    def get_conflict(self, token: str, flag_id: str) -> Optional[dict]:
        row = self.db.one("SELECT matter_id FROM conflict_flag WHERE flag_id = ?", (flag_id,))
        if not row:
            return None
        for fl in self.conflicts(token, row["matter_id"], include_resolved=True):
            if fl["flag_id"] == flag_id:
                return fl
        return None

    def gaps(self, token: str, matter_id: str, include_resolved: bool = False) -> List[dict]:
        self.auth.require(token, roles=STAFF_READ, matter_id=matter_id)
        return self.db.all("SELECT * FROM gap_flag WHERE matter_id = ?" +
                           ("" if include_resolved else " AND resolved = 0") + " ORDER BY created_at", (matter_id,))

    # ---- human review path (Workbench) -------------------------------------------
    def record_passage_view(self, token: str, fact_id: str) -> dict:
        """FR-13: opening the source passage is logged and unlocks Verify for this version."""
        f = self._row(fact_id)
        if not f:
            raise LedgerError("unknown fact")
        p = self.auth.require(token, roles=REVIEWERS, matter_id=f["matter_id"])
        with self.db.tx() as c:
            c.execute("INSERT INTO passage_view (fact_id, fact_version, reviewer_id, viewed_at) VALUES (?,?,?,?)",
                      (fact_id, f["version"], p.user_id, utcnow_iso()))
            self.audit.log(p.user_id, "passage.view", target_id=fact_id, matter_id=f["matter_id"],
                           detail={"version": f["version"]})
        return f

    def review_action(self, token: str, fact_id: str, action: str, version: int,
                      new_value: Optional[str] = None, note: str = "") -> dict:
        f0 = self._row(fact_id)
        if not f0:
            raise LedgerError("unknown fact")
        if action not in ("verify", "correct", "reject", "needs_info"):
            raise LedgerError(f"unknown action {action!r}")
        p = self.auth.require(token, roles=REVIEWERS, matter_id=f0["matter_id"])
        note = (note or "").strip()[:1000]

        def run(c):
            f = self._row(fact_id)
            if f["version"] != version:
                raise StaleWriteError(f"you acted on version {version}, but the fact is now version {f['version']}")
            now, before = utcnow_iso(), _snap(f)
            if action == "verify":
                if f["status"] not in ("Extracted", "Conflicting"):
                    raise TransitionError(f"a {f['status']} fact cannot be verified")
                if self._in_open_conflict(f["fact_id"]):
                    raise TransitionError("this fact is part of an unresolved conflict; use Resolve conflict")
                view = self._viewed(fact_id, f["version"], p.user_id)
                if not view:
                    raise PassageNotViewed("open the source passage before verifying")
                secs = (parse_iso(now) - parse_iso(view["viewed_at"])).total_seconds()
                self._update(c, f, {"status": "Verified", "reviewer_id": p.user_id, "reviewed_at": now,
                                    "needs_info": 0, "review_note": note or None})
                detail = {"seconds_since_view": round(secs, 2), "note": note}
            elif action == "correct":
                if f["status"] not in ("Extracted", "Verified", "Conflicting"):
                    raise TransitionError(f"a {f['status']} fact cannot be corrected")
                canon = canonical_value(f["field_type"], new_value or "")
                if canon is None:
                    raise SourceError(f"'{new_value}' is not a valid {f['field_type']} value")
                if not supports(f["field_type"], canon, f["passage"]):
                    raise SourceError("a correction must be supported by the cited passage")
                if norm_value(f["field_type"], canon) == norm_value(f["field_type"], f["value"]):
                    raise TransitionError("the corrected value is the same as the current value")
                cols = {"value": canon, "previous_value": f["value"], "status": "Extracted",
                        "reviewer_id": p.user_id, "reviewed_at": now, "review_note": note or None}
                if f["field_type"] == "date" and f["event_date"] == f["value"]:
                    cols["event_date"] = canon
                self._update(c, f, cols)
                detail = {"note": note}
            elif action == "reject":
                if f["status"] not in ("Extracted", "Verified", "Conflicting", "Client allegation"):
                    raise TransitionError(f"a {f['status']} fact cannot be rejected")
                self._update(c, f, {"status": "Rejected", "reviewer_id": p.user_id, "reviewed_at": now,
                                    "review_note": note or None})
                detail = {"note": note}
            else:  # needs_info
                if f["status"] in ("Rejected", "Attorney conclusion"):
                    raise TransitionError(f"a {f['status']} fact cannot be flagged")
                if not note:
                    raise LedgerError("say what information is needed")
                self._update(c, f, {"needs_info": 1, "review_note": note}, bump=False)
                detail = {"note": note}
            after = self._row(fact_id)
            self.audit.log(p.user_id, f"fact.{action}", target_id=fact_id, matter_id=f["matter_id"],
                           before=before, after=_snap(after), detail=detail)
            return after

        return self._guarded(p.user_id, f0, run)

    def _in_open_conflict(self, fact_id: str) -> bool:
        rows = self.db.all(
            "SELECT f.status FROM conflict_flag_fact x JOIN conflict_flag cf ON cf.flag_id = x.flag_id "
            "JOIN conflict_flag_fact y ON y.flag_id = x.flag_id AND y.fact_id <> x.fact_id "
            "JOIN fact f ON f.fact_id = y.fact_id WHERE x.fact_id = ? AND cf.resolved = 0", (fact_id,))
        return any(r["status"] != "Rejected" for r in rows)

    def record_attorney_conclusion(self, token: str, fact_id: str, version: int, note: str = "") -> dict:
        f0 = self._row(fact_id)
        if not f0:
            raise LedgerError("unknown fact")
        p = self.auth.require(token, roles=("attorney",), matter_id=f0["matter_id"])

        def run(c):
            f = self._row(fact_id)
            if f["version"] != version:
                raise StaleWriteError("fact changed while you were working; refresh and try again")
            if f["status"] != "Verified":
                raise TransitionError("only a Verified fact can become an Attorney conclusion")
            before = _snap(f)
            self._update(c, f, {"status": "Attorney conclusion", "reviewer_id": p.user_id,
                                "reviewed_at": utcnow_iso(), "review_note": (note or "").strip()[:1000] or None})
            after = self._row(fact_id)
            self.audit.log(p.user_id, "fact.attorney_conclusion", target_id=fact_id, matter_id=f["matter_id"],
                           before=before, after=_snap(after), detail={"note": note})
            return after

        return self._guarded(p.user_id, f0, run)

    def resolve_conflict(self, token: str, flag_id: str, keep_fact_ids: Iterable[str], versions: Dict[str, int],
                         note: str = "") -> dict:
        """Keep the facts the reviewer chose (Verified), reject the rest, close the flag.

        Facts that agree with each other may all be kept (corroboration); kept facts must share
        one normalised value, each needs a logged passage view, and every version must be current.
        Both sides of the conflict and the choice are written to the audit log.
        """
        flag = self.db.one("SELECT * FROM conflict_flag WHERE flag_id = ?", (flag_id,))
        if not flag or flag["resolved"]:
            raise LedgerError("unknown or already resolved conflict")
        p = self.auth.require(token, roles=REVIEWERS, matter_id=flag["matter_id"])
        fids = [r["fact_id"] for r in self.db.all("SELECT fact_id FROM conflict_flag_fact WHERE flag_id = ?", (flag_id,))]
        keep = list(dict.fromkeys(keep_fact_ids))
        if not keep or any(k not in fids for k in keep):
            raise LedgerError("choose at least one fact from this conflict to keep")
        anchor = self._row(keep[0])

        def run(c):
            facts = {fid: self._row(fid) for fid in fids}
            for fid, f in facts.items():
                if f["status"] != "Rejected" and versions.get(fid) != f["version"]:
                    raise StaleWriteError("a conflicting fact changed; refresh and try again")
            kept = [facts[k] for k in keep]
            if any(f["status"] == "Rejected" for f in kept):
                raise TransitionError("a rejected fact cannot be kept")
            if len({norm_value(f["field_type"], f["value"]) for f in kept}) > 1:
                raise TransitionError("the facts you keep disagree with each other; keep only one value")
            for f in kept:
                if f["status"] != "Verified" and not self._viewed(f["fact_id"], f["version"], p.user_id):
                    raise PassageNotViewed(f"open the source passage of {f['fact_id']} before keeping it")
            snapshot = {fid: _snap(f) for fid, f in facts.items()}
            now = utcnow_iso()
            for fid, f in facts.items():
                if fid in keep or f["status"] == "Rejected":
                    continue
                self._update(c, f, {"status": "Rejected", "reviewer_id": p.user_id, "reviewed_at": now,
                                    "review_note": f"rejected in resolution of {flag_id}"})
                self.audit.log(p.user_id, "fact.reject", target_id=fid, matter_id=flag["matter_id"],
                               before=_snap(f), after={"status": "Rejected"}, detail={"conflict": flag_id})
            for f in kept:
                if f["status"] != "Verified":
                    self._update(c, f, {"status": "Verified", "reviewer_id": p.user_id, "reviewed_at": now,
                                        "needs_info": 0, "review_note": (note or "").strip()[:1000] or None})
                    self.audit.log(p.user_id, "fact.verify", target_id=f["fact_id"], matter_id=flag["matter_id"],
                                   before=_snap(f), after={"status": "Verified"}, detail={"conflict": flag_id})
            c.execute("UPDATE conflict_flag SET resolved=1, resolved_by=?, resolved_at=?, resolution_note=? "
                      "WHERE flag_id=?", (p.user_id, now, (note or "")[:1000], flag_id))
            self.audit.log(p.user_id, "conflict.resolve", target_id=flag_id, matter_id=flag["matter_id"],
                           before=snapshot, after={"kept": keep}, detail={"note": note})
            return self.db.one("SELECT * FROM conflict_flag WHERE flag_id = ?", (flag_id,))

        return self._guarded(p.user_id, anchor, run)

    def close_gap(self, token: str, flag_id: str, note: str) -> None:
        gap = self.db.one("SELECT * FROM gap_flag WHERE flag_id = ?", (flag_id,))
        if not gap or gap["resolved"]:
            raise LedgerError("unknown or already closed open item")
        p = self.auth.require(token, roles=REVIEWERS, matter_id=gap["matter_id"])
        if not (note or "").strip():
            raise LedgerError("explain why this open item is closed")
        with self.db.tx() as c:
            c.execute("UPDATE gap_flag SET resolved=1, resolved_by=?, resolved_at=?, resolution_note=? WHERE flag_id=?",
                      (p.user_id, utcnow_iso(), note.strip()[:1000], flag_id))
            self.audit.log(p.user_id, "gap.close", target_id=flag_id, matter_id=gap["matter_id"],
                           detail={"note": note.strip()[:1000]})

    # ---- Conflict and Gap Detector path --------------------------------------------
    def detector_read(self, cap: str, matter_id: str) -> List[dict]:
        self._need(cap, "detector")
        return self.db.all("SELECT * FROM fact WHERE matter_id = ? AND status <> 'Rejected' "
                           "ORDER BY created_at, fact_id", (matter_id,))

    def detector_unresolved_conflicts(self, cap: str, matter_id: str) -> List[dict]:
        self._need(cap, "detector")
        flags = self.db.all("SELECT * FROM conflict_flag WHERE matter_id = ? AND resolved = 0", (matter_id,))
        for fl in flags:
            fl["fact_ids"] = [r["fact_id"] for r in self.db.all(
                "SELECT fact_id FROM conflict_flag_fact WHERE flag_id = ?", (fl["flag_id"],))]
        return flags

    def detector_flag_conflict(self, cap: str, matter_id: str, fact_ids: Iterable[str], description: str) -> str:
        """Create (idempotently) a conflict flag and set the facts to Conflicting. Detector only."""
        self._need(cap, "detector")
        wanted = frozenset(fact_ids)
        with self.db.tx() as c:
            for fl in self.detector_unresolved_conflicts(cap, matter_id):
                have = frozenset(fl["fact_ids"])
                if have == wanted:
                    return fl["flag_id"]
                if have < wanted:
                    self._close_conflict(c, fl["flag_id"], "detector", "superseded by a larger conflict")
            flag_id = new_id("C")
            c.execute("INSERT INTO conflict_flag (flag_id, matter_id, description, created_at) VALUES (?,?,?,?)",
                      (flag_id, matter_id, description[:1000], utcnow_iso()))
            for fid in sorted(wanted):
                c.execute("INSERT INTO conflict_flag_fact (flag_id, fact_id) VALUES (?,?)", (flag_id, fid))
                f = self._row(fid)
                if f and f["status"] in ("Extracted", "Verified", "Client allegation"):
                    self._update(c, f, {"status": "Conflicting"})
                    self.audit.log("detector", "fact.conflicting", target_id=fid, matter_id=matter_id,
                                   before=_snap(f), after={"status": "Conflicting"}, detail={"flag": flag_id})
            self.audit.log("detector", "conflict.flag", target_id=flag_id, matter_id=matter_id,
                           after=sorted(wanted), detail=description[:300])
            return flag_id

    def _close_conflict(self, c, flag_id: str, who: str, note: str) -> None:
        c.execute("UPDATE conflict_flag SET resolved=1, resolved_by=?, resolved_at=?, resolution_note=? WHERE flag_id=?",
                  (who, utcnow_iso(), note, flag_id))
        row = c.execute("SELECT matter_id FROM conflict_flag WHERE flag_id = ?", (flag_id,)).fetchone()
        self.audit.log(who, "conflict.close", target_id=flag_id, matter_id=row[0] if row else None, detail=note)

    def detector_resolve_flag(self, cap: str, flag_id: str, note: str) -> None:
        self._need(cap, "detector")
        with self.db.tx() as c:
            self._close_conflict(c, flag_id, "detector", note)

    def detector_unresolved_gaps(self, cap: str, matter_id: str) -> List[dict]:
        self._need(cap, "detector")
        return self.db.all("SELECT * FROM gap_flag WHERE matter_id = ? AND resolved = 0", (matter_id,))

    def detector_open_gap(self, cap: str, matter_id: str, expected_item: str, basis_fact_id: str) -> Optional[str]:
        self._need(cap, "detector")
        with self.db.tx() as c:
            if c.execute("SELECT 1 FROM gap_flag WHERE basis_fact_id = ? AND resolved = 0", (basis_fact_id,)).fetchone():
                return None
            flag_id = new_id("G")
            c.execute("INSERT INTO gap_flag (flag_id, matter_id, expected_item, basis_fact_id, created_at)"
                      " VALUES (?,?,?,?,?)", (flag_id, matter_id, expected_item[:500], basis_fact_id, utcnow_iso()))
            self.audit.log("detector", "gap.open", target_id=flag_id, matter_id=matter_id,
                           detail={"basis": basis_fact_id, "expected": expected_item[:200]})
            return flag_id

    def detector_resolve_gap(self, cap: str, flag_id: str, note: str) -> None:
        self._need(cap, "detector")
        with self.db.tx() as c:
            c.execute("UPDATE gap_flag SET resolved=1, resolved_by='detector', resolved_at=?, resolution_note=? "
                      "WHERE flag_id=?", (utcnow_iso(), note, flag_id))
            row = c.execute("SELECT matter_id FROM gap_flag WHERE flag_id = ?", (flag_id,)).fetchone()
            self.audit.log("detector", "gap.close", target_id=flag_id, matter_id=row[0] if row else None, detail=note)
