"""Small shared helpers (time, ids, canonical JSON)."""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone

_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def utcnow_iso() -> str:
    return utcnow().strftime(_TS_FORMAT)


def parse_iso(ts: str) -> datetime:
    return datetime.strptime(ts, _TS_FORMAT).replace(tzinfo=timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


def dumps(obj) -> str:
    """Canonical JSON used for audit payloads and hashes."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
