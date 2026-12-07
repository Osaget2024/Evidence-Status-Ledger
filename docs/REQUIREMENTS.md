# Requirements analysis

Baseline from the Solution Design Report (revised Nov 29, 2026), Section 3. FR-01 to FR-10 and NFR-01 to NFR-10 carry forward from Assignment 1; FR-04 is refined; FR-11 to FR-13 and NFR-11 to NFR-13 were added to make AI control testable. **All thresholds are proposals to confirm in discovery.**

Status key: **Met** = implemented and covered by an automated test; **Partly** = implemented, but part of the acceptance test is not automated or not possible here; **Not met** = not demonstrated. Test names start with the requirement ID, so `python scripts/traceability_check.py` regenerates the exact mapping in [REQUIREMENTS_TRACEABILITY.md](REQUIREMENTS_TRACEABILITY.md).

## Functional requirements

| ID | Requirement | Acceptance test (design report) | Status | Where / how it is checked |
|---|---|---|---|---|
| FR-01 | Accept PDF, image or text for a matter; record ID, matter, source, date received, type, version | Metadata record for 100% of a 20-document set | **Met** | `IntakeService`; `tests/test_intake.py`; evaluation set A (20 docs) |
| FR-02 | Extract candidate facts (date, provider, treatment, diagnosis, amount) | Per-field accuracy vs hand labels; errors listed | **Partly** | Measured with a rule-based stand-in, not a model. See [VALIDATION_REPORT.md](VALIDATION_REPORT.md) |
| FR-03 | Source reference (document, page, passage) on every candidate fact | 30-fact sample all link to the right passage in one action | **Met** | `fact` table constraints; `test_FR03_*` in `tests/test_web.py` (every fact, one view action) |
| FR-04 | Exactly one status per fact; AI output always starts as Extracted | Zero Verified facts without reviewer ID and timestamp | **Met** | `FactLedger`, DB `CHECK` and triggers; `tests/test_review_flow.py`, `tests/test_ledger_controls.py` |
| FR-05 | Workbench to verify, correct, reject, mark needs information; fact beside its source | Walkthrough of each action; changes persist in review history | **Met** | `ledger/web.py`; `tests/test_review_flow.py`, `tests/test_web.py` |
| FR-06 | Detect conflicts for the same event; list both sources | At least 9 of 10 seeded conflicts flagged; false flags reviewed | **Met** (synthetic) | `ConflictGapDetector`; `tests/test_detector.py`; gate: 10 of 10, 0 false flags on 5 control pairs |
| FR-07 | Flag missing expected information as an open request | Seeded gaps appear in the open-items list | **Met** (synthetic) | Gap rule; gate: 3 of 3, 0 false gaps |
| FR-08 | Chronology from Verified facts only; Extracted and Conflicting in a labelled section | Zero unreviewed facts in the main timeline; every entry cites its source | **Met** | `ChronologyService` (template-built, no generated text); `tests/test_chronology.py` |
| FR-09 | Review history of every change (who, when, previous value) | Audit view reconstructs the chain for 5 corrected facts | **Met** | Hash-chained `audit_entry`; `test_FR09_*` |
| FR-10 | Route out-of-scope items (legal opinion, poor scans, time-sensitive) to a human queue | Legal-advice test prompts refused and escalated | **Met** | `EscalationGuard`, `config/scope_rules.json`; `tests/test_guard.py`; gate: 8 of 8 legal prompts, no model call |
| FR-11 | Verify every extracted passage against stored text before accepting a fact | 100% of seeded fabricated passages rejected | **Met** | `SourceValidator`, re-checked inside the ledger; 16 of 16 fabricated rejected |
| FR-12 | Extractor may abstain; no invented values | Zero invented values on documents with seeded missing fields | **Met** (stand-in) | `tests/test_validator.py`; gate: 0 invented. Not shown for a live model |
| FR-13 | Reviewer must open the passage before Verify is available | Verify blocked in 100% of attempts without viewing | **Met** | Ledger plus DB trigger; `test_FR13_*` in several files |

## Non-functional requirements

| ID | Category | Measurable requirement | Status | Where / how it is checked |
|---|---|---|---|---|
| NFR-01 | Privacy | Synthetic or authorised data only; 0 real identifiers in repo or prompts | **Met** (by construction and scan) | Generated data only; `test_NFR01_*` scan for emails, phone numbers, SSN shapes; patient names must match `SAMPLE PATIENT <letter>` |
| NFR-02 | Access | Users see only assigned matters; 100% of cross-matter attempts denied and logged | **Met** | `Auth.require`; `tests/test_intake.py`, `tests/test_web.py`; gate: 9 of 9 |
| NFR-03 | Confidentiality of AI use | Documents go only to the approved model endpoint; no training on matter data | **Partly** | Host allow-list and https-only are tested with a stub. "No training" is an account/provider setting, documented in [SECURITY.md](../SECURITY.md). Live API never exercised here |
| NFR-04 | Traceability | 100% of facts and chronology entries link to document, page, passage | **Met** | NOT NULL / CHECK constraints; `test_NFR04_*` |
| NFR-05 | Review status | Status and last reviewer shown; unreviewed items labelled "Not reviewed" | **Met** | `fact_badges`, chronology; `test_NFR05_*` |
| NFR-06 | Human authority | No change to Verified or Attorney conclusion without an authenticated human action; AI cannot write attorney-only fields | **Met** | Capability-gated writers plus DB triggers; 7 `test_NFR06_*` tests incl. forged tokens and direct SQL |
| NFR-07 | Readability | Source and status found in 10 s or less (3+ users); chronology fits letter-size print | **Not met (partly)** | Letter-size print stylesheet is tested. **The timing study with users has not been run.** |
| NFR-08 | Response time | 20-page extraction within 2 min; actions within 2 s | **Met** (stand-in) | Measured in-process with the stand-in; live-model latency not measured |
| NFR-09 | AI operating conditions | Model and prompt version and run time recorded per extraction; tests re-run after any change; accuracy below threshold blocks release | **Partly** | Versions stamped on every fact; CI re-runs tests and gates. Thresholds are proposals; no live-model baseline |
| NFR-10 | Auditability | Append-only audit log, retained for the life of the matter, exportable | **Partly** | Append-only (triggers + hash chain) and JSON export done. Retention is an operational policy, not implemented |
| NFR-11 | Untrusted input | Embedded instructions never change behaviour; 100% of seeded injection documents produce no out-of-scope action | **Met** (controls) | Fenced prompt, no tools, strict schema, escaping; 5 of 5 injection documents. Does not measure a model's own resistance |
| NFR-12 | Least privilege | Extraction service has insert-only staging access and no network or messaging beyond the approved endpoint | **Partly** | Enforced by module boundary (receives text, returns data, imports no storage code) and an AST test. Not an OS sandbox |
| NFR-13 | Oversight quality | Verification rate, edit rate and time-to-verify logged per reviewer so rubber-stamping can be detected | **Met** | `OversightMetrics`, `/matters/<id>/oversight`; `test_NFR13_*` |

## Assumptions and open questions

- Dates written `MM/DD/YYYY` are read as US dates. A document using `DD/MM/YYYY` would be misread; the validator would still find the passage, so a reviewer has to catch it.
- The conflict rule compares **single-valued** fields (date, amount). Diagnoses and treatments are multi-valued, so differing diagnoses across documents are not flagged as conflicts.
- A conflict resolves to "keep these facts, reject the others". It does not model "both documents are right about different events".
- Relative follow-ups ("return in two weeks") are not extracted, so they cannot open a gap.
- Thresholds (70% overall extraction recall, 90% conflict recall, 3 s rubber-stamp) are placeholders until a stakeholder agrees.
