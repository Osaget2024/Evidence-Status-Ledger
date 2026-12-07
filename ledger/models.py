"""Shared constants and plain data types (no behaviour, no I/O)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

FIELD_TYPES = ("date", "provider", "treatment", "diagnosis", "amount", "follow_up")

# Section 5.3 of the revised design report, plus the six statuses of FR-04.
STATUSES = (
    "Client allegation",
    "Extracted",
    "Verified",
    "Conflicting",
    "Rejected",
    "Attorney conclusion",
)
# Statuses that are NOT human-reviewed and must carry a "Not reviewed" label (NFR-05).
UNREVIEWED = ("Client allegation", "Extracted", "Conflicting")
MAIN_TIMELINE_STATUSES = ("Verified", "Attorney conclusion")

ROLES = ("intake", "paralegal", "attorney", "compliance")
STAFF_READ = ("intake", "paralegal", "attorney")
REVIEWERS = ("paralegal", "attorney")


@dataclass(frozen=True)
class CandidateFact:
    """A candidate fact proposed by the extraction service.

    Everything in here is UNTRUSTED until the Source Validator has checked it
    against the stored document text.
    """

    field_type: str
    value: str
    page: int
    passage: str
    event_provider: Optional[str] = None
    event_date: Optional[str] = None
    event_ref: Optional[str] = None
