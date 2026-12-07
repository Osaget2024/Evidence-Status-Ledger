# Agent AI pipeline: project management and implementation

This project uses AI in two different places, and they are kept apart on purpose:

1. **Inside the product** (runtime): one AI step proposes candidate facts. Everything around it is deterministic and human-gated.
2. **Around the product** (project management and implementation): an AI coding assistant (Claude, Anthropic) drafted the plan, code, tests and documentation under human-set boundaries.

The design report (Section 8.3) set the rules for the second: *generated artifacts are tested and reviewed before merge; GenAI must not write the status-transition enforcement logic unless a test proves that a non-Workbench caller cannot set Verified or Attorney conclusion; each stage records the AI assistance used, what was verified and what was rejected.* The sections below show how the build met those rules, and where it does not yet.

## A. Runtime pipeline (inside the product)

```mermaid
flowchart LR
    D[Document] --> G{{Escalation Guard<br/>deterministic}}
    G -- out of scope --> Q[Human queue]
    G --> X[Extraction<br/>the only AI step]:::ai
    X --> S{{Schema check +<br/>Source Validator<br/>deterministic}}
    S -- rejected --> L[(Audit Log)]
    S --> F[(Fact Ledger<br/>status = Extracted)]
    F --> H([Human review<br/>Workbench]):::human
    H -- Verified --> C[Chronology draft]
    C --> A([Attorney accepts]):::human
    classDef ai fill:#ffe8cc,stroke:#d9822b
    classDef human fill:#dff3e3,stroke:#3c9a5f
```

### AI authority boundary

| The AI extraction step **may** | The AI extraction step **may not** (and what stops it) |
|---|---|
| Read the text of one document | Receive anything else: no database handle, no other matter, no tools (`tests/test_pipeline.py`, `tests/test_architecture.py`) |
| Return candidate facts as strict JSON, each with a passage | Set any status other than `Extracted` (ledger rule + DB trigger; `tests/test_ledger_controls.py`) |
| Abstain ("not found") | Invent a value (Validator rejects unsupported passages; 16 of 16 fabricated rejected) |
| | Change behaviour because of text inside a document (fenced input, no tools, schema discard; 5 of 5 injection documents, `tests/test_validator.py`) |
| | Reach a network host other than the approved endpoint (host allow-list; `tests/test_pipeline.py`) |
| | Decide scope: legal opinion, deadlines and poor scans are stopped **before** the model call (Guard; 8 of 8 legal prompts) |

### Human checkpoints in the product

| Checkpoint | Who | What is enforced |
|---|---|---|
| Open the source passage | Paralegal / attorney | Verify is unavailable until the passage for the **current version** has been viewed and logged (FR-13) |
| Verify, correct, reject, needs info | Paralegal / attorney | Authenticated, role- and matter-checked, version-checked, audited with before and after values |
| Resolve a conflict | Paralegal / attorney | Must view the kept passages; both versions logged |
| Handle an out-of-scope item | Paralegal / attorney | Closing a queue item requires an outcome and note |
| Attorney conclusion, accept chronology | Attorney only | Attorney role and a Verified fact; stale drafts refused |
| Oversight review | Compliance / attorney | Verification rate, edit rate and median time-to-verify; rubber-stamp pattern flagged (NFR-13) |

## B. Development pipeline (project management and implementation)

```mermaid
flowchart TD
    R[Author's requirements<br/>Assignments 1 and 2 + revised design report] --> P[Plan: tasks and build order<br/>Claude proposes]
    P --> B[Build one stage<br/>Claude drafts code and tests]
    B --> T{Tests and release gates pass?}
    T -- no --> F[Claude reads the failure, fixes the code or the test]
    F --> T
    T -- yes --> K[Commit per stage with<br/>AI-Assisted trailer]
    K --> V([Author review before merge]):::human
    V -- changes --> B
    V -- accept --> M[Push to GitHub]
    classDef human fill:#dff3e3,stroke:#3c9a5f
```

### Roles

| Role | Who | Responsibility |
|---|---|---|
| Product owner and accountable author | Ostinson Saget | Scope, architecture, requirements, thresholds, final decisions, review and merge |
| Planning and implementation agent | Claude (Anthropic) | Task list, code, tests, synthetic data, documentation, running the tests and gates, reporting limits |
| Test suite and release gates | Automated | The objective check on every stage; the agent cannot mark a stage done while they fail |
| Version control | Git | One commit per stage, authored under the author's name, with an `AI-Assisted:` trailer so AI involvement is visible in history |

### Stages (the design report's build order, Section 8.1: controls before features)

| Stage | Built | Agent work | Evidence the stage now has | Commit |
|---|---|---|---|---|
| 1 | Document Store, Intake Service, Audit Log, auth, DB invariants | Schema, hash-chained log, duplicate and version handling | Intake and access tests; append-only trigger tests | `0483c17` |
| 2 | Fact Ledger: statuses, versioning, capability-gated writers | Write rules, optimistic locking | Write-control tests (forged tokens, direct SQL, stale writes) | `60e02e0` |
| 3 | Escalation Guard, Source Validator, Extraction Service, pipeline | Guard rules, validator, extractor adapters, failure handling | Guard, validator, injection and fabrication tests | `44fc691` |
| 4-6 | Review Workbench, Conflict and Gap Detector, Chronology Service, CLI | Server-rendered UI, rules, template chronology | Review-flow, detector and chronology tests; live browser walkthrough | `1a2d82c` |
| 7 | Synthetic corpus and labels, test helpers | Deterministic generator (seed 4010); author owns the labels | Evaluation results; one hand label corrected (disclosed) | `7e13879` |
| 8 | Test suite, evaluation harness, release gates | Tests named by requirement ID; 12 gates | All tests and gates pass | `c58e5ac` |
| 9 | Validation report, traceability, docs, repo standards | Generated reports, documentation, CI, templates | `scripts/evaluate.py --check`, `scripts/traceability_check.py --check` | see `git log` |

### Controls on the agent

- **Tests are the gate, not the agent's opinion.** The full suite (179 tests) and the 12 release gates must pass; CI runs them on every push. Stages 1 to 6 were exercised with smoke scripts and a live run as they were built, and the requirement-named suite was written after them (see below).
- **The agent cannot grade itself on accuracy.** The extraction numbers come from `scripts/evaluate.py` against hand labels, and the report states what they do not prove.
- **Failures were fixed, not hidden.** The development record in [GENAI_USE_RECORD.md](GENAI_USE_RECORD.md) lists defects the agent introduced and caught, including a hand-label correction that raised measured precision (disclosed in the validation report).
- **No secrets or real data.** The agent worked only with synthetic data, in a workspace with no access to the author's files or any API key. The optional live-model path is the author's to run with the author's own key.
- **Honest limits are part of the deliverable.** Untested paths (live API, usability timing, OCR, PDF extraction) are listed in the README, the validation report and the traceability matrix.

### Where this pipeline falls short of the design report's rules

- **Enforcement logic was written by the AI.** Section 8.3 says GenAI must not write the status-transition enforcement logic *unless a test proves* a non-Workbench caller cannot set Verified or Attorney conclusion. That test exists and passes (`tests/test_ledger_controls.py`, seven `NFR06` tests plus the DB-trigger tests), so the condition is met as written, but this is the most security-critical code in the repository and **needs the author's own line-by-line review** before it is trusted.
- **Tests were written after the code, by the same assistant.** The design report puts controls before features, and the controls were built first, but their tests came after stage 6 rather than with each stage, and tests and code share an author. Correlated mistakes are possible. Mitigations: the write-control tests attack the code from outside (forged tokens, raw SQL, tampered audit rows), and the author's review below is the independent check. Mutation testing was not run.
- **Review before merge is the author's step.** The commits record AI assistance; they do not record that the author has read the code. The checklist in [GENAI_USE_RECORD.md](GENAI_USE_RECORD.md) and the pull-request template exist so that review can be recorded.
- **Re-running acceptance after a model or prompt change (NFR-09)** is automated in CI for the stand-in extractor only. No live-model baseline exists yet.
