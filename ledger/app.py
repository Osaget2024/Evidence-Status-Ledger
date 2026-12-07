"""Composition root: wires the components of the architecture together (Figure 1)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .audit import AuditLog
from .auth import Auth
from .chronology import ChronologyService
from .config import Settings
from .db import Database
from .detector import ConflictGapDetector
from .documents import DocumentStore, IntakeService
from .extraction import make_extractor
from .factledger import FactLedger
from .guard import EscalationGuard
from .oversight import OversightMetrics
from .pipeline import ExtractionPipeline
from .queue import HumanQueue
from .validator import SourceValidator


@dataclass
class App:
    settings: Settings
    db: Database
    audit: AuditLog
    auth: Auth
    store: DocumentStore
    intake: IntakeService
    queue: HumanQueue
    guard: EscalationGuard
    extractor: object
    validator: SourceValidator
    ledger: FactLedger
    detector: ConflictGapDetector
    pipeline: ExtractionPipeline
    chronology: ChronologyService
    oversight: OversightMetrics


def build_app(settings: Optional[Settings] = None, db: Optional[Database] = None, extractor=None) -> App:
    settings = settings or Settings.from_env()
    if db is None:
        if settings.db_path != ":memory:":
            Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
        db = Database(settings.db_path)
    audit = AuditLog(db)
    auth = Auth(db, audit, settings.pbkdf2_iterations, settings.session_hours)
    store = DocumentStore(db)
    intake = IntakeService(db, store, auth, audit, settings)
    queue = HumanQueue(db, audit, auth)
    guard = EscalationGuard(settings, audit)
    extractor = extractor or make_extractor(settings)
    validator = SourceValidator(store)
    ledger = FactLedger(db, audit, auth, store)
    # Capability secrets are handed out exactly once, here, to the only two internal writers.
    detector = ConflictGapDetector(ledger, ledger.issue_capability("detector"), settings.gap_days)
    pipeline = ExtractionPipeline(store, guard, queue, extractor, validator, ledger,
                                  ledger.issue_capability("extraction"), detector, audit,
                                  background=settings.background_extraction)
    return App(settings, db, audit, auth, store, intake, queue, guard, extractor, validator, ledger, detector,
               pipeline, ChronologyService(db, ledger, auth, audit),
               OversightMetrics(auth, audit, settings.min_verify_seconds))
