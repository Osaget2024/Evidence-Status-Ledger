"""Authentication, sessions and per-matter access (NFR-02, NFR-06).

Humans authenticate with a password and receive an opaque session token. Every ledger
call that needs a human re-validates the token against the database, so a caller cannot
forge "I am the Workbench" by constructing an object.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Iterable, List, Optional

from .audit import AuditLog
from .db import Database
from .models import ROLES
from .util import parse_iso, utcnow, utcnow_iso


class AuthError(Exception):
    """Not authenticated (no or expired session)."""


class AccessDenied(Exception):
    """Authenticated, but not allowed (wrong role or unassigned matter)."""

    audit_action = "denied.access"


@dataclass(frozen=True)
class Principal:
    user_id: str
    display_name: str
    role: str
    csrf: str


class Auth:
    def __init__(self, db: Database, audit: AuditLog, iterations: int = 200_000, session_hours: int = 8):
        self.db, self.audit = db, audit
        self.iterations, self.session_hours = iterations, session_hours

    # ---- users and assignments -------------------------------------------------
    def _hash(self, password: str, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, self.iterations)

    def create_user(self, user_id: str, display_name: str, role: str, password: str) -> None:
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}")
        if len(password) < 8:
            raise ValueError("password must be at least 8 characters")
        salt = secrets.token_bytes(16)
        with self.db.tx() as c:
            c.execute("INSERT INTO user (user_id, display_name, role, pw_salt, pw_hash) VALUES (?,?,?,?,?)",
                      (user_id, display_name, role, salt, self._hash(password, salt)))
        self.audit.log("system", "user.create", target_id=user_id, detail={"role": role})

    def add_matter(self, matter_id: str, title: str) -> None:
        with self.db.tx() as c:
            c.execute("INSERT INTO matter (matter_id, title) VALUES (?,?)", (matter_id, title))
        self.audit.log("system", "matter.create", target_id=matter_id, matter_id=matter_id)

    def assign(self, user_id: str, matter_id: str) -> None:
        with self.db.tx() as c:
            c.execute("INSERT OR IGNORE INTO matter_assignment (user_id, matter_id) VALUES (?,?)",
                      (user_id, matter_id))
        self.audit.log("system", "matter.assign", target_id=user_id, matter_id=matter_id)

    # ---- sessions --------------------------------------------------------------
    def login(self, user_id: str, password: str) -> Optional[str]:
        user = self.db.one("SELECT * FROM user WHERE user_id = ?", (user_id,))
        salt = user["pw_salt"] if user else b"\0" * 16
        candidate = self._hash(password, salt)
        ok = bool(user) and hmac.compare_digest(candidate, user["pw_hash"])
        if not ok:
            self.audit.log(user_id[:64], "auth.login_failed")
            return None
        token = secrets.token_urlsafe(32)
        expires = utcnow() + timedelta(hours=self.session_hours)
        with self.db.tx() as c:
            c.execute("INSERT INTO session (token_hash, user_id, csrf, created_at, expires_at) VALUES (?,?,?,?,?)",
                      (hashlib.sha256(token.encode()).hexdigest(), user_id, secrets.token_urlsafe(16),
                       utcnow_iso(), expires.strftime("%Y-%m-%dT%H:%M:%S.%fZ")))
        self.audit.log(user_id, "auth.login")
        return token

    def logout(self, token: Optional[str]) -> None:
        if token:
            with self.db.tx() as c:
                c.execute("DELETE FROM session WHERE token_hash = ?", (hashlib.sha256(token.encode()).hexdigest(),))

    def principal(self, token: Optional[str]) -> Optional[Principal]:
        if not token:
            return None
        row = self.db.one(
            "SELECT s.csrf, s.expires_at, u.user_id, u.display_name, u.role FROM session s "
            "JOIN user u ON u.user_id = s.user_id WHERE s.token_hash = ?",
            (hashlib.sha256(token.encode()).hexdigest(),))
        if not row or parse_iso(row["expires_at"]) < utcnow():
            return None
        return Principal(row["user_id"], row["display_name"], row["role"], row["csrf"])

    # ---- authorisation ---------------------------------------------------------
    def has_matter(self, user_id: str, matter_id: str) -> bool:
        return self.db.one("SELECT 1 AS x FROM matter_assignment WHERE user_id = ? AND matter_id = ?",
                           (user_id, matter_id)) is not None

    def matters_for(self, p: Principal) -> List[dict]:
        return self.db.all(
            "SELECT m.matter_id, m.title FROM matter m JOIN matter_assignment a ON a.matter_id = m.matter_id "
            "WHERE a.user_id = ? ORDER BY m.matter_id", (p.user_id,))

    def require(self, token: Optional[str], roles: Optional[Iterable[str]] = None,
                matter_id: Optional[str] = None) -> Principal:
        """Return the authenticated principal or raise. Every denial is audited (NFR-02)."""
        p = self.principal(token)
        if p is None:
            raise AuthError("authentication required")
        if roles is not None and p.role not in tuple(roles):
            self.audit.log(p.user_id, "denied.role", matter_id=matter_id,
                           detail={"role": p.role, "allowed": list(roles)})
            raise AccessDenied(f"role {p.role!r} may not do this")
        if matter_id is not None and not self.has_matter(p.user_id, matter_id):
            self.audit.log(p.user_id, "denied.cross_matter", matter_id=matter_id,
                           detail={"reason": "user not assigned to matter"})
            raise AccessDenied("you are not assigned to this matter")
        return p
