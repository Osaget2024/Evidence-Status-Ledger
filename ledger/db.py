"""SQLite storage with the design's write rules enforced *in the database*.

The triggers below are defence in depth for NFR-06 / FR-13 / NFR-10: even code that
bypasses the Python Fact Ledger cannot (a) insert a fact as Verified, (b) move a fact to
Verified without a logged passage view by a paralegal or attorney, (c) record an attorney
conclusion for a non-attorney, (d) edit or delete audit rows, or (e) delete facts.
They are not a substitute for separate database roles in production (see README, limits).
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS user (
  user_id TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('intake','paralegal','attorney','compliance')),
  pw_salt BLOB NOT NULL,
  pw_hash BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS matter (
  matter_id TEXT PRIMARY KEY,
  title TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS matter_assignment (
  user_id TEXT NOT NULL REFERENCES user(user_id),
  matter_id TEXT NOT NULL REFERENCES matter(matter_id),
  PRIMARY KEY (user_id, matter_id)
);
CREATE TABLE IF NOT EXISTS session (
  token_hash TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES user(user_id),
  csrf TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_record (
  doc_id TEXT PRIMARY KEY,
  matter_id TEXT NOT NULL REFERENCES matter(matter_id),
  filename TEXT NOT NULL,
  source TEXT NOT NULL,
  received_at TEXT NOT NULL,
  file_type TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  content_hash TEXT NOT NULL,
  uploader_id TEXT NOT NULL,
  page_count INTEGER NOT NULL DEFAULT 0,
  ocr_confidence REAL NOT NULL DEFAULT 1.0,
  extraction_status TEXT NOT NULL DEFAULT 'pending'
    CHECK (extraction_status IN ('pending','running','done','failed','escalated')),
  request_text TEXT NOT NULL DEFAULT '',
  UNIQUE (matter_id, content_hash)
);
CREATE TABLE IF NOT EXISTS document_page (
  doc_id TEXT NOT NULL REFERENCES document_record(doc_id),
  page_no INTEGER NOT NULL,
  text TEXT NOT NULL,
  PRIMARY KEY (doc_id, page_no)
);
CREATE TABLE IF NOT EXISTS extraction_note (
  note_id INTEGER PRIMARY KEY AUTOINCREMENT,
  doc_id TEXT NOT NULL REFERENCES document_record(doc_id),
  kind TEXT NOT NULL CHECK (kind IN ('abstained','rejected','schema','info')),
  field_type TEXT,
  reason TEXT NOT NULL,
  detail TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fact (
  fact_id TEXT PRIMARY KEY,
  matter_id TEXT NOT NULL REFERENCES matter(matter_id),
  doc_id TEXT NOT NULL REFERENCES document_record(doc_id),
  field_type TEXT NOT NULL
    CHECK (field_type IN ('date','provider','treatment','diagnosis','amount','follow_up')),
  value TEXT NOT NULL,
  page INTEGER NOT NULL CHECK (page >= 1),
  passage TEXT NOT NULL CHECK (length(trim(passage)) > 0),
  status TEXT NOT NULL
    CHECK (status IN ('Client allegation','Extracted','Verified','Conflicting','Rejected','Attorney conclusion')),
  version INTEGER NOT NULL DEFAULT 1,
  model_version TEXT,
  prompt_version TEXT,
  created_at TEXT NOT NULL,
  reviewer_id TEXT REFERENCES user(user_id),
  reviewed_at TEXT,
  previous_value TEXT,
  event_provider TEXT,
  event_date TEXT,
  event_ref TEXT,
  needs_info INTEGER NOT NULL DEFAULT 0,
  review_note TEXT,
  CHECK (status NOT IN ('Verified','Attorney conclusion')
         OR (reviewer_id IS NOT NULL AND reviewed_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS fact_matter ON fact(matter_id, status);

CREATE TABLE IF NOT EXISTS passage_view (
  view_id INTEGER PRIMARY KEY AUTOINCREMENT,
  fact_id TEXT NOT NULL REFERENCES fact(fact_id),
  fact_version INTEGER NOT NULL,
  reviewer_id TEXT NOT NULL REFERENCES user(user_id),
  viewed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conflict_flag (
  flag_id TEXT PRIMARY KEY,
  matter_id TEXT NOT NULL REFERENCES matter(matter_id),
  description TEXT NOT NULL,
  resolved INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  resolved_by TEXT,
  resolved_at TEXT,
  resolution_note TEXT
);
CREATE TABLE IF NOT EXISTS conflict_flag_fact (
  flag_id TEXT NOT NULL REFERENCES conflict_flag(flag_id),
  fact_id TEXT NOT NULL REFERENCES fact(fact_id),
  PRIMARY KEY (flag_id, fact_id)
);
CREATE TABLE IF NOT EXISTS gap_flag (
  flag_id TEXT PRIMARY KEY,
  matter_id TEXT NOT NULL REFERENCES matter(matter_id),
  expected_item TEXT NOT NULL,
  basis_fact_id TEXT NOT NULL REFERENCES fact(fact_id),
  resolved INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  resolved_by TEXT,
  resolved_at TEXT,
  resolution_note TEXT
);
CREATE TABLE IF NOT EXISTS queue_item (
  queue_id TEXT PRIMARY KEY,
  matter_id TEXT NOT NULL REFERENCES matter(matter_id),
  doc_id TEXT REFERENCES document_record(doc_id),
  kind TEXT NOT NULL CHECK (kind IN ('out_of_scope','extraction_failed')),
  category TEXT,
  reason TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  created_at TEXT NOT NULL,
  handled_by TEXT,
  handled_at TEXT,
  outcome TEXT
);
CREATE TABLE IF NOT EXISTS chronology_draft (
  draft_id TEXT PRIMARY KEY,
  matter_id TEXT NOT NULL REFERENCES matter(matter_id),
  generated_at TEXT NOT NULL,
  generated_by TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  accepted_by TEXT,
  accepted_at TEXT
);
CREATE TABLE IF NOT EXISTS chronology_entry (
  draft_id TEXT NOT NULL REFERENCES chronology_draft(draft_id),
  seq INTEGER NOT NULL,
  section TEXT NOT NULL CHECK (section IN ('main','review')),
  fact_id TEXT NOT NULL REFERENCES fact(fact_id),
  entry_date TEXT,
  description TEXT NOT NULL,
  status TEXT NOT NULL,
  doc_id TEXT NOT NULL,
  page INTEGER NOT NULL,
  passage TEXT NOT NULL,
  PRIMARY KEY (draft_id, seq)
);
CREATE TABLE IF NOT EXISTS audit_entry (
  entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
  timestamp TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  matter_id TEXT,
  target_id TEXT,
  before_value TEXT,
  after_value TEXT,
  detail TEXT,
  prev_hash TEXT NOT NULL,
  entry_hash TEXT NOT NULL
);

-- ---- Write rules enforced at the data layer (NFR-06, FR-13, NFR-10) ----
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_entry
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_entry
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;

CREATE TRIGGER IF NOT EXISTS fact_no_delete BEFORE DELETE ON fact
BEGIN SELECT RAISE(ABORT, 'facts are never deleted; reject them instead'); END;

CREATE TRIGGER IF NOT EXISTS fact_insert_status BEFORE INSERT ON fact
WHEN NEW.status NOT IN ('Extracted','Client allegation')
BEGIN SELECT RAISE(ABORT, 'a fact may only be inserted as Extracted or Client allegation'); END;

CREATE TRIGGER IF NOT EXISTS fact_terminal BEFORE UPDATE ON fact
WHEN OLD.status IN ('Rejected','Attorney conclusion')
 AND (NEW.status <> OLD.status OR NEW.value <> OLD.value)
BEGIN SELECT RAISE(ABORT, 'Rejected and Attorney conclusion facts are terminal'); END;

CREATE TRIGGER IF NOT EXISTS fact_verified_needs_view BEFORE UPDATE ON fact
WHEN NEW.status = 'Verified' AND OLD.status <> 'Verified'
 AND NOT EXISTS (
   SELECT 1 FROM passage_view pv JOIN user u ON u.user_id = pv.reviewer_id
   WHERE pv.fact_id = NEW.fact_id AND pv.reviewer_id = NEW.reviewer_id
     AND pv.fact_version = OLD.version AND u.role IN ('paralegal','attorney'))
BEGIN SELECT RAISE(ABORT, 'Verified requires a logged passage view by a paralegal or attorney'); END;

CREATE TRIGGER IF NOT EXISTS fact_conclusion_needs_attorney BEFORE UPDATE ON fact
WHEN NEW.status = 'Attorney conclusion' AND OLD.status <> 'Attorney conclusion'
 AND (OLD.status <> 'Verified'
      OR NOT EXISTS (SELECT 1 FROM user u WHERE u.user_id = NEW.reviewer_id AND u.role = 'attorney'))
BEGIN SELECT RAISE(ABORT, 'Attorney conclusion requires a Verified fact and an attorney'); END;
"""


class Database:
    """One shared SQLite connection, serialised by a re-entrant lock.

    `tx()` nests: only the outermost block begins/commits, so a component can write its
    change and its audit entry atomically.
    """

    def __init__(self, path: str = ":memory:"):
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.RLock()
        self._depth = 0
        self.conn.executescript(SCHEMA)

    @contextmanager
    def tx(self):
        with self._lock:
            outer = self._depth == 0
            if outer:
                self.conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self.conn
            except BaseException:
                self._depth -= 1
                if outer:
                    self.conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outer:
                    self.conn.execute("COMMIT")

    def all(self, sql: str, params=()) -> list:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params=()):
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def close(self) -> None:
        with self._lock:
            self.conn.close()
