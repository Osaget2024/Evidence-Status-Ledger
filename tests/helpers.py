"""Shared test fixtures: an in-memory app with fast password hashing and synchronous extraction."""
from __future__ import annotations

import unittest

from ledger.app import build_app
from ledger.config import Settings

PW = "test-password-1"

NOTE_A = """Sample Orthopedics - Clinic Note
Patient: SAMPLE PATIENT A
Visit No: V-2001
Date of Service: 03/02/2026
Provider: Sample Orthopedics
Diagnosis: lumbar strain; contusion of left knee
Treatment: physical therapy 2x weekly; ibuprofen 600 mg
Follow-up: 03/30/2026
"""

BILL_A = """Sample Orthopedics - Billing Statement
Invoice: V-2001
Date of Service: 03/02/2026
Provider: Sample Orthopedics
Services: office visit and therapy evaluation
Total Charges: $1,250.00
"""

BILL_A_WRONG_AMOUNT = BILL_A.replace("$1,250.00", "$1,520.00")


def make_app(**overrides):
    s = Settings(db_path=":memory:", pbkdf2_iterations=1000, background_extraction=False,
                 gap_days=14, **overrides)
    app = build_app(s)
    for uid, role in [("para1", "paralegal"), ("para2", "paralegal"), ("att1", "attorney"),
                      ("intake1", "intake"), ("comp1", "compliance"), ("outsider", "paralegal")]:
        app.auth.create_user(uid, uid.title(), role, PW)
    app.auth.add_matter("M-1", "Synthetic matter one")
    app.auth.add_matter("M-2", "Synthetic matter two")
    for uid in ("para1", "para2", "att1", "intake1", "comp1"):
        app.auth.assign(uid, "M-1")
    app.auth.assign("outsider", "M-2")
    return app


def login(app, uid):
    token = app.auth.login(uid, PW)
    assert token, f"login failed for {uid}"
    return token


def upload(app, token, text, name, matter="M-1", request_text="", ocr=None, data=None):
    res = app.intake.register_document(token, matter, name, data if data is not None else text.encode(),
                                       "test", request_text=request_text, ocr_confidence=ocr)
    return res.doc_id


def ingest(app, token, text, name, **kw):
    doc_id = upload(app, token, text, name, **kw)
    return doc_id, app.pipeline.process(doc_id)


class AppCase(unittest.TestCase):
    """Base class: `self.make()` builds an app and closes its database after the test."""

    def make(self, **overrides):
        app = make_app(**overrides)
        self.addCleanup(app.db.close)
        return app
