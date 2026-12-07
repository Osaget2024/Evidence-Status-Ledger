"""Runtime settings. Everything can be overridden with LEDGER_* environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default):
    raw = os.environ.get("LEDGER_" + name)
    if raw is None:
        return default
    return type(default)(raw) if not isinstance(default, tuple) else tuple(raw.split(","))


@dataclass
class Settings:
    db_path: str = str(ROOT / "data" / "ledger.db")
    host: str = "127.0.0.1"
    port: int = 8080
    # Escalation Guard (FR-10)
    scope_rules_path: str = str(ROOT / "config" / "scope_rules.json")
    ocr_min_confidence: float = 0.80
    # Gap rule (FR-07): days after a scheduled follow-up before an absent record opens a gap
    gap_days: int = 14
    # Extraction service: "rules" (offline stand-in, default) or "anthropic" (live model)
    extractor: str = "rules"
    anthropic_model: str = "claude-sonnet-5-5"
    anthropic_endpoint: str = "https://api.anthropic.com/v1/messages"
    # NFR-03 / NFR-12: documents may only be sent to these hosts
    model_allowed_hosts: tuple = ("api.anthropic.com",)
    model_timeout_s: int = 60
    # Auth
    pbkdf2_iterations: int = 200_000
    session_hours: int = 8
    max_upload_bytes: int = 5 * 1024 * 1024
    # NFR-13: a median verify time under this many seconds is flagged as possible rubber-stamping
    min_verify_seconds: float = 3.0
    background_extraction: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        base = cls()
        for field in base.__dataclass_fields__:
            setattr(base, field, _env(field.upper(), getattr(base, field)))
        if os.environ.get("LEDGER_BACKGROUND_EXTRACTION", "").lower() in ("0", "false", "no"):
            base.background_extraction = False
        return base
