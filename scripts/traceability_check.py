#!/usr/bin/env python3
"""Map every requirement (FR-01..FR-13, NFR-01..NFR-13) to the tests and evidence that cover it.

    python scripts/traceability_check.py            # print the matrix and rewrite docs/REQUIREMENTS_TRACEABILITY.md
    python scripts/traceability_check.py --check    # exit 1 if a requirement has neither a test nor documented manual evidence

A test counts for a requirement when its name starts with `test_FR05_` / `test_NFR08_` (underscore form of the ID).
Requirements that cannot be proven by an automated test are listed in MANUAL with what is missing, so a gap is visible
instead of silently passing.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "REQUIREMENTS_TRACEABILITY.md"

REQS = {
    "FR-01": ("Accept PDF, image or text; record ID, matter, source, date received, type, version", "Intake Service, Document Store"),
    "FR-02": ("Extract candidate facts (date, provider, treatment, diagnosis, amount)", "GenAI Extraction Service"),
    "FR-03": ("Source reference (document, page, passage) on every candidate fact", "Source Validator, Fact Ledger"),
    "FR-04": ("Exactly one status per fact; AI output always starts as Extracted", "Fact Ledger"),
    "FR-05": ("Workbench: verify, correct, reject, needs information; fact beside its source", "Review Workbench"),
    "FR-06": ("Detect conflicts between facts for the same event; list both sources", "Conflict and Gap Detector"),
    "FR-07": ("Flag missing expected information as an open request", "Conflict and Gap Detector"),
    "FR-08": ("Chronology from Verified facts only; Extracted and Conflicting in a labelled section", "Chronology Service"),
    "FR-09": ("Review history of every change (who, when, previous value)", "Fact Ledger, Audit Log"),
    "FR-10": ("Route out-of-scope items (legal opinion, poor scans, time-sensitive) to a human queue", "Escalation Guard, human queue"),
    "FR-11": ("Verify every extracted passage against stored document text", "Source Validator"),
    "FR-12": ("Extractor may abstain; no invented values", "Extraction Service, Source Validator"),
    "FR-13": ("Reviewer must open the source passage before Verify is available", "Review Workbench, Fact Ledger"),
    "NFR-01": ("Synthetic or authorised data only; no real identifiers in repo or prompts", "Repository, synthetic generator"),
    "NFR-02": ("Users see only assigned matters; cross-matter attempts denied and logged", "Auth, Fact Ledger"),
    "NFR-03": ("Documents go only to the approved model endpoint; no training on matter data", "Extraction Service"),
    "NFR-04": ("100% of facts and chronology entries link to document, page, passage", "Fact Ledger, Chronology Service"),
    "NFR-05": ("Status and last reviewer shown; unreviewed items labelled 'Not reviewed'", "Review Workbench, Chronology Service"),
    "NFR-06": ("No change to Verified / Attorney conclusion without an authenticated human action", "Fact Ledger"),
    "NFR-07": ("Reviewer finds source and status in <= 10 s (3+ users); chronology fits letter-size print", "Review Workbench"),
    "NFR-08": ("20-page extraction <= 2 min; workbench actions <= 2 s", "Extraction Service, Review Workbench"),
    "NFR-09": ("Model and prompt version recorded per extraction; acceptance tests re-run on change", "Extraction Service, Fact Ledger"),
    "NFR-10": ("Append-only, exportable audit log", "Audit Log"),
    "NFR-11": ("Instructions embedded in a document never change system behaviour", "Extraction Service, Fact Ledger"),
    "NFR-12": ("Extraction service: insert-only staging, no capability beyond the approved model endpoint", "Extraction Service"),
    "NFR-13": ("Verification rate, edit rate and time-to-verify logged per reviewer", "Audit Log, oversight report"),
}

# Evidence that is not (fully) an automated test. A requirement listed here with status "gap" still fails --check
# only if it has no automated test either.
MANUAL = {
    "NFR-03": ("partial", "Endpoint allow-list is tested with a stubbed transport. The 'no training on matter data' setting is an "
                          "account/provider setting: see SECURITY.md. The live API has not been exercised from this repository."),
    "NFR-07": ("gap", "Print stylesheet is tested. The 10-second reviewer timing with 3+ users has NOT been run."),
    "NFR-09": ("partial", "Versions are stamped and tests re-run in CI. A threshold gate on a live model has not been run."),
    "NFR-10": ("partial", "Append-only is enforced by DB triggers and a hash chain, and export is JSON. Retention for the life of the "
                          "matter is an operational policy, not implemented."),
    "NFR-12": ("partial", "Enforced by module structure (the extractor imports no storage code and receives only text) and an AST test. "
                          "It is not an OS-level sandbox: the process still holds the network stack."),
}


def collect():
    found = defaultdict(list)
    pat = re.compile(r"^\s*def (test_(N?FR)(\d{2})_\w+)\(", re.M)
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        for m in pat.finditer(path.read_text()):
            found[f"{m.group(2)}-{m.group(3)}"].append((path.name, m.group(1)))
    return found


def render(found) -> str:
    lines = ["# Requirements traceability\n",
             "_Generated by `python scripts/traceability_check.py`. Requirement wording is shortened from the Solution Design Report "
             "(revised Nov 29, 2026), Section 3. A test is counted when its name starts with the requirement ID._\n",
             "| ID | Requirement | Component | Automated tests | Other evidence / what is missing |", "|---|---|---|---|---|"]
    for rid, (text, comp) in REQS.items():
        tests = found.get(rid, [])
        files = sorted({f for f, _ in tests})
        t = f"{len(tests)} ({', '.join(files)})" if tests else "none"
        status, note = MANUAL.get(rid, ("", ""))
        extra = (f"**{status.upper()}**: " if status else "") + note
        lines.append(f"| {rid} | {text} | {comp} | {t} | {extra} |")
    lines += ["", "Release gates (`scripts/evaluate.py`) add corpus-level evidence for FR-01, FR-02, FR-06, FR-07, FR-08, FR-10, FR-11, "
              "FR-12, NFR-02, NFR-08 and NFR-11. See [VALIDATION_REPORT.md](VALIDATION_REPORT.md).", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    found = collect()
    missing = [r for r in REQS if not found.get(r) and r not in MANUAL]
    no_test_gaps = [r for r in MANUAL if not found.get(r) and MANUAL[r][0] == "gap"]
    for rid in REQS:
        n = len(found.get(rid, []))
        flag = MANUAL.get(rid, ("",))[0]
        print(f"{rid:7s} tests={n:2d} {('[' + flag + ']') if flag else ''}")
    if not args.check:
        OUT.parent.mkdir(exist_ok=True)
        OUT.write_text(render(found))
        print(f"wrote {OUT.relative_to(ROOT)}")
    if missing:
        print("requirements with no test and no documented manual evidence:", ", ".join(missing), file=sys.stderr)
        return 1
    if no_test_gaps:
        print("note: no automated test for", ", ".join(no_test_gaps), "(documented gap)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
