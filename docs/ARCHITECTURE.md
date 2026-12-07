# Solution architecture

The build follows the design report's layered version of the course's **Canonical Architecture 1 (Document Intelligence Agentic AI Pipeline)**, keeps its component names, and records each departure with the requirement behind it. Diagrams of behaviour are in [SYSTEM_MODELS.md](SYSTEM_MODELS.md).

## Pipeline at a glance

```mermaid
flowchart LR
    subgraph People
      P([Paralegal]):::human
      T([Attorney]):::human
      C([Compliance]):::human
    end
    SD[Source documents<br/>synthetic] --> IN[Intake Service]
    IN --> DS[(Document Store)]
    DS --> EG{{Escalation Guard}}
    EG -- out of scope --> HQ[Human queue]
    EG -- in scope: text only --> AI[GenAI Extraction Service<br/>schema output, must cite, may abstain, no tools]:::ai
    AI --> SV{{Source Validator}}
    SV -- "rejected / discarded (logged)" --> AL[(Audit Log)]
    SV --> FL[(Fact Ledger<br/>status, version, write rules)]
    FL <--> CG[Conflict and Gap Detector]
    FL <--> WB[Review Workbench]
    WB <--> P
    FL --> RS[Report Service<br/>template, no generated text]
    RS --> CH[Chronology draft]
    CH --> T
    AL --- C
    IN -.-> AL
    EG -.-> AL
    FL -.-> AL
    WB -.-> AL
    classDef ai fill:#ffe8cc,stroke:#d9822b
    classDef human fill:#dff3e3,stroke:#3c9a5f
```

Orange is the only AI component. Everything else is deterministic code.

## Mapping to the canonical pipeline

| Canonical element | This build | Code | Difference |
|---|---|---|---|
| Source Documents | Treatment records and bills (synthetic) | `data/synthetic/` | None |
| API / CLI Ingestion | Intake Service | `ledger/documents.py` (`IntakeService`), upload form in `ledger/web.py` | None. Access is checked before anything is stored; duplicates are linked, same-name new content bumps the version |
| Document Store | Document Store | `ledger/documents.py` (`DocumentStore`), tables `document_record`, `document_page` | None |
| GenAI Extraction Service | Extraction Service | `ledger/extraction.py`, orchestration in `ledger/pipeline.py` | **Constrained**: strict JSON schema, must cite a passage, may abstain, has no tools. Default is an offline rule-based stand-in; a live-model adapter is optional (see below) |
| Knowledge / Fact Store | Fact Ledger | `ledger/factledger.py`, `ledger/db.py` | Adds status, version and write rules enforced in code **and** at the data layer |
| Human Review Workbench | Review Workbench | `ledger/web.py` | None; corrections are logged |
| GenAI Report Service | Report Service (Chronology) | `ledger/chronology.py` | **Departure**: deterministic and templated, no generated text |
| Reviewable Report / Work Product | Chronology draft | `chronology_draft`, `chronology_entry` | None |
| Authorized Reviewer / Decision Maker | Attorney | role `attorney` | None |

## Departures from the canonical model (each traces to a requirement)

| Departure | Where | Why | Requirement |
|---|---|---|---|
| **Escalation Guard** | Between Document Store and Extraction (`ledger/guard.py`, `config/scope_rules.json`) | One checkpoint before any model call keeps legal-opinion requests, poor scans and time-sensitive items away from the model instead of trusting the model to refuse | FR-10, NFR-06 |
| **Source Validator** | Between Extraction and Fact Ledger (`ledger/validator.py`) | Confirms each returned passage exists in the stored text and supports the value, so invented evidence never enters the store. The ledger repeats the check on commit | FR-11, FR-12, NFR-04 |
| **Conflict and Gap Detector** | Attached to the Fact Ledger (`ledger/detector.py`) | Rule-based comparison across facts already stored; more testable than asking a model to notice contradictions inside one call | FR-06, FR-07 |
| **Non-generative Report Service** | Report stage | Entries are built from reviewed fact fields, so no unreviewed model text reaches the attorney | FR-08, NFR-05 |
| **Audit Log** | Written by every component (`ledger/audit.py`) | The canonical diagram has no audit element; the office requires one | FR-09, NFR-10 |
| **Corrections do not train the model** | Workbench to Extraction | The loop exists for accuracy review only; matter data is never used for training | NFR-03, NFR-09 |

## Layers (dependencies point downward only)

| Layer | Modules | Role |
|---|---|---|
| Presentation | `web.py` (Review Workbench, read-only chronology), `cli.py` | Where staff and attorneys work |
| Composition root | `app.py` | Builds the components and issues the two internal capabilities, once |
| Application | `pipeline.py`, `detector.py`, `chronology.py`, `oversight.py` | Workflow rules and services |
| Domain / data | `factledger.py`, `documents.py`, `queue.py`, `guard.py`, `validator.py`, `extraction.py`, `models.py`, `normalize.py` | Facts, statuses, write rules |
| Infrastructure | `db.py` (SQLite), `audit.py`, `auth.py`, `config.py`, `util.py` | Storage, identity, settings |

`tests/test_architecture.py` enforces this: every module has a declared layer, no module imports from its own layer or above, only `factledger.py` contains SQL that writes to the `fact` table, and `extraction.py` imports nothing except text normalisation.

## How the write rules are enforced (NFR-06)

Defence in depth, because "the model cannot set Verified" has to survive a bug as well as an attack:

1. **Capability secrets.** `build_app` issues two secrets once: `extraction` (may only insert `Extracted` facts, and only after the Validator) and `detector` (may only set `Conflicting` and open or close flags). They are passed to the components that need them and cannot be re-issued. Methods that accept a capability check it; methods that accept a human call check the **session token against the database** and the role on every call.
2. **Re-validation inside the ledger.** `commit_candidates` re-runs the passage check, so a caller that bypasses the Validator still cannot store an unsupported fact.
3. **SQLite triggers and constraints.** Insert is limited to `Extracted` / `Client allegation`; `Verified` needs a reviewer, timestamp and a matching logged passage view by a paralegal or attorney; `Attorney conclusion` needs an attorney; terminal statuses cannot change; facts cannot be deleted; audit rows cannot be updated or deleted.
4. **Optimistic locking.** Every write names the version the actor saw; stale writes are rejected and audited.
5. **Tamper evidence.** Audit entries are hash-chained; `python -m ledger check` and `AuditLog.verify_chain()` detect edits.

`tests/test_ledger_controls.py` attacks each layer: forged and re-issued capabilities, wrong roles, direct SQL, tampered audit rows. **The triggers are a safety net against bugs, not a security boundary**: anyone who can open the SQLite file as its owner can drop them.

## The extraction boundary (NFR-11, NFR-12)

- `ledger/extraction.py` takes page text and returns plain data. It imports only `normalize`, receives no database handle, and exposes no tools.
- `RuleBasedExtractor` (`rules-standin-1.0`) is the default so the program runs offline with no key. **It is a stand-in for a model, not a model.**
- `AnthropicExtractor` is the optional live adapter (`LEDGER_EXTRACTOR=anthropic`, key in `ANTHROPIC_API_KEY`). It sends the document inside `<document>` / `<page>` tags with closing tags escaped, a system prompt that calls the text untrusted data, **no `tools`**, and refuses any endpoint not on the host allow-list (`https://api.anthropic.com` by default). **It is tested with a stubbed transport and has never been run against the live API in this repository.**
- The output goes through strict schema parsing: unknown keys (such as a `status` smuggled in by hostile text) invalidate the fact, which is discarded and logged.

## Rules worth knowing

- **Conflict rule.** Single-valued fields only (date, amount). Facts from different documents, same provider, same visit/bill reference **or** same date of service, values different after normalisation. Overlapping groups merge into one flag. A Verified fact that becomes conflicting loses Verified until a human resolves it.
- **Conflict resolution.** A reviewer opens each passage, keeps the fact(s) that are right (corroborating facts may all be kept) and the rest are rejected. Both versions are logged.
- **Gap rule.** A `follow_up` fact with no `date` fact from another document, same provider, within N days (default 14) of the follow-up date opens a gap once the as-of date passes follow-up plus N. A later matching record closes it automatically; a reviewer may close it with a reason.
- **Chronology.** Main timeline = `Verified` and `Attorney conclusion` facts sorted by date. Everything else is listed under "Needs review - NOT reviewed". A fingerprint of the facts stops an attorney accepting a draft that has gone stale.
- **Escalation.** Allowed request types come from `config/scope_rules.json`; legal-opinion and time-sensitive patterns are regular expressions; an OCR confidence below 0.80 escalates. Every decision is audited.

## Technology choices

Python 3.11+ standard library only (sqlite3, http.server, email, hashlib, unittest): nothing to install, nothing to audit beyond the repository, and the same code runs on a laptop for the demo. The UI is server-rendered HTML with no JavaScript (strict CSP). Optional: `pypdf` for PDF text if you install it yourself. The design report left infrastructure mapping open (4.6); SQLite and a single process are a prototype choice, not a deployment recommendation.

## Known limits

No TLS and no login rate-limiting (loopback only by default); no OCR; no real identity provider; one process; SQLite triggers are not a security boundary; dates read as US `MM/DD/YYYY`; see [REQUIREMENTS.md](REQUIREMENTS.md#assumptions-and-open-questions) and [VALIDATION_REPORT.md](VALIDATION_REPORT.md#what-is-not-covered).
