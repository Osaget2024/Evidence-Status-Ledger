"""Extraction pipeline: Guard -> Extraction Service -> Source Validator -> Fact Ledger -> Detector.

This is the Document Intelligence path of Figure 1. The model's output is untrusted at
every hop; only validated candidates reach the Ledger, and only as `Extracted`.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Optional

from .audit import AuditLog
from .documents import DocumentStore
from .factledger import FactLedger
from .guard import EscalationGuard
from .queue import HumanQueue
from .validator import SchemaError, SourceValidator, parse_model_output


@dataclass
class PipelineResult:
    status: str  # done | escalated | failed
    facts: int = 0
    rejected: int = 0
    abstained: int = 0
    queue_id: Optional[str] = None
    seconds: float = 0.0


class ExtractionPipeline:
    def __init__(self, store: DocumentStore, guard: EscalationGuard, queue: HumanQueue, extractor,
                 validator: SourceValidator, ledger: FactLedger, extraction_cap: str, detector,
                 audit: AuditLog, background: bool = True):
        self.store, self.guard, self.queue, self.extractor = store, guard, queue, extractor
        self.validator, self.ledger, self.cap, self.detector = validator, ledger, extraction_cap, detector
        self.audit = audit
        self._pool = ThreadPoolExecutor(max_workers=2) if background else None

    def submit(self, doc_id: str, request_type: str = "extract_facts") -> None:
        """Run extraction as a background job (NFR-08); the workbench polls the document status."""
        if self._pool is None:
            self.process(doc_id, request_type)
        else:
            self._pool.submit(self._safe, doc_id, request_type)

    def _safe(self, doc_id: str, request_type: str) -> None:
        try:
            self.process(doc_id, request_type)
        except Exception as exc:  # never lose a document silently
            self.store.set_status(doc_id, "failed")
            doc = self.store.get(doc_id)
            self.audit.log("pipeline", "pipeline.error", target_id=doc_id, matter_id=doc and doc["matter_id"],
                           detail=type(exc).__name__)

    def process(self, doc_id: str, request_type: str = "extract_facts") -> PipelineResult:
        t0 = time.monotonic()
        doc = self.store.get(doc_id)
        if doc is None:
            raise ValueError("unknown document")
        matter_id = doc["matter_id"]
        self.store.clear_notes(doc_id)
        self.store.set_status(doc_id, "running")
        pages = self.store.pages(doc_id)

        # 1. Scope gate: nothing out of scope ever reaches a model.
        decision = self.guard.check_scope(doc, pages, request_type, doc["request_text"])
        if not decision.allow:
            qid = self.queue.route(matter_id, doc_id, "out_of_scope", decision.reason or "", decision.category)
            self.store.set_status(doc_id, "escalated")
            return PipelineResult("escalated", queue_id=qid, seconds=time.monotonic() - t0)

        # 2. Extraction: whole-output failures are retried once, then the document is marked failed.
        raw, last_error = None, ""
        for attempt in (1, 2):
            try:
                raw = self.extractor.extract(doc_id, pages)
                candidates, schema_errors, abstentions = parse_model_output(raw)
                break
            except (SchemaError, Exception) as exc:  # noqa: BLE001 - any extractor failure is handled alike
                last_error = f"{type(exc).__name__}: {exc}"
                self.audit.log("pipeline", "extraction.attempt_failed", target_id=doc_id, matter_id=matter_id,
                               detail={"attempt": attempt, "error": last_error[:300]})
                raw = None
        if raw is None:
            qid = self.queue.route(matter_id, doc_id, "extraction_failed", last_error[:300])
            self.store.set_status(doc_id, "failed")
            return PipelineResult("failed", queue_id=qid, seconds=time.monotonic() - t0)

        for err in schema_errors:  # data-quality entries; these facts are discarded
            self.store.add_note(doc_id, "schema", "discarded: " + err[:200])
            self.audit.log("pipeline", "extraction.schema_reject", target_id=doc_id, matter_id=matter_id, detail=err[:300])

        # 3. Source validation: invented or unsupported evidence never reaches the ledger.
        outcome = self.validator.validate(doc_id, candidates)
        for cand, reason in outcome.rejected:
            self.store.add_note(doc_id, "rejected", reason, cand.field_type, cand.passage[:200])
            self.audit.log("validator", "validator.reject", target_id=doc_id, matter_id=matter_id,
                           detail={"field": cand.field_type, "reason": reason})
        for a in abstentions:
            self.store.add_note(doc_id, "abstained", a["reason"] or "not found", a["field_type"])

        # 4. Commit as Extracted, then compare across documents.
        if outcome.accepted:
            self.ledger.commit_candidates(self.cap, doc_id, outcome.accepted, self.extractor.model_version,
                                          self.extractor.prompt_version)
            self.detector.run(matter_id)
        self.store.set_status(doc_id, "done")
        secs = time.monotonic() - t0
        self.audit.log("pipeline", "pipeline.done", target_id=doc_id, matter_id=matter_id,
                       detail={"facts": len(outcome.accepted), "rejected": len(outcome.rejected),
                               "abstained": len(abstentions), "seconds": round(secs, 3)})
        return PipelineResult("done", len(outcome.accepted), len(outcome.rejected), len(abstentions),
                              seconds=secs)
