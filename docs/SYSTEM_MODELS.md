# System models

Four behaviour and structure models, matching the design report's Sections 5 and 6 and **updated to what was actually built**. They render on GitHub (Mermaid). Where the build differs from the report, see [DESIGN_CHANGES.md](DESIGN_CHANGES.md).

## 1. Sequence: happy path (upload, extract, review, chronology)

```mermaid
sequenceDiagram
    autonumber
    actor P as Paralegal
    participant W as Review Workbench
    participant I as Intake Service
    participant S as Document Store
    participant G as Escalation Guard
    participant X as Extraction Service (AI)
    participant V as Source Validator
    participant L as Fact Ledger
    participant D as Conflict and Gap Detector
    participant A as Audit Log
    actor T as Attorney

    P->>W: Upload document (CSRF-checked form)
    W->>I: register_document(token, matter, file)
    I->>A: log intake (access checked first)
    I->>S: store record, pages, content hash, version
    W-->>P: "Extraction is running" (background job)
    I->>G: check_scope(document, request text)
    G->>A: log decision (allow)
    G->>X: document text only
    X-->>V: schema-checked candidates with passages
    V->>V: passage exists in stored text and supports the value?
    V->>L: commit_candidates (extraction capability)
    L->>A: fact.create, status = Extracted
    L->>D: run(matter)
    D->>L: flag conflicts and gaps (detector capability)
    P->>W: open a fact
    W->>L: record_passage_view
    P->>W: Verify (version n)
    W->>L: review_action(verify, version n)
    L->>A: fact.verify (before, after, seconds since view)
    P->>W: Chronology draft
    W-->>P: Verified facts in the main timeline, rest under "Needs review"
    T->>W: Accept draft
    W->>A: chronology.accept
```

## 2. Sequence: guarded and failure paths

```mermaid
sequenceDiagram
    autonumber
    participant U as Staff user
    participant W as Review Workbench
    participant G as Escalation Guard
    participant Q as Human queue
    participant X as Extraction Service (AI)
    participant V as Source Validator
    participant L as Fact Ledger
    participant A as Audit Log

    rect rgb(255,244,229)
    Note over U,Q: Out of scope: stops before any model call
    U->>W: Upload deadline letter / blurry scan / "is this case worth settling?"
    W->>G: check_scope
    G->>A: log decision with category
    G->>Q: route (time_sensitive, poor_scan or legal_opinion)
    Q-->>U: shown under "Needs attention" for a person to handle
    end

    rect rgb(255,235,235)
    Note over X,L: Model misbehaves: nothing unvalidated is stored
    G->>X: document (hostile text inside)
    X-->>V: output with an invented passage, a "status" key, or malformed JSON
    V->>A: log rejection or schema discard
    V--xL: fact never written
    end

    rect rgb(235,241,255)
    Note over X,Q: Model or network failure
    G->>X: document
    X--xG: timeout or malformed output
    G->>X: one retry
    X--xG: fails again
    G->>Q: extraction_failed (no placeholder fact)
    Q-->>U: "Re-run extraction" offered to reviewers
    end

    rect rgb(240,255,240)
    Note over U,L: Two people edit the same fact
    U->>W: Reject (saw version 3)
    W->>L: review_action(version 3)
    L--xW: stale write: fact is now version 4
    L->>A: rejected.stale_write
    W-->>U: 409 "reload and retry"
    end
```

## 3. State machine: fact status

Exactly one status per fact (FR-04). Who may cause each transition is the point of the model (NFR-06).

```mermaid
stateDiagram-v2
    [*] --> Extracted: AI extraction (extraction capability)
    [*] --> ClientAllegation: human enters an allegation
    Extracted --> Verified: reviewer, after viewing the passage (FR-13)
    Extracted --> Extracted: reviewer corrects (needs a fresh Verify)
    Verified --> Extracted: reviewer corrects
    Extracted --> Conflicting: Detector only
    Verified --> Conflicting: Detector only
    ClientAllegation --> Conflicting: Detector only
    Conflicting --> Verified: reviewer, once no open conflict remains
    Conflicting --> Rejected: reviewer
    Extracted --> Rejected: reviewer
    Verified --> Rejected: reviewer
    ClientAllegation --> Rejected: reviewer
    Verified --> AttorneyConclusion: attorney only
    Rejected --> [*]: terminal
    AttorneyConclusion --> [*]: terminal
    ClientAllegation: Client allegation
    AttorneyConclusion: Attorney conclusion
```

Rules enforced in code (`ledger/factledger.py`) **and** backed by SQLite triggers (`ledger/db.py`):

- AI can only create `Extracted`. A fact can only be inserted as `Extracted` or `Client allegation`.
- `Verified` needs a reviewer, a timestamp and a logged view of the passage **for the current version** by that reviewer.
- Only a holder of the detector capability may set `Conflicting`.
- `Attorney conclusion` needs an attorney acting on a `Verified` fact.
- `Rejected` and `Attorney conclusion` are terminal. Facts are never deleted.
- Every write carries the version the actor saw; a stale version is rejected and audited.

## 4. Data model

```mermaid
erDiagram
    USER ||--o{ MATTER_ASSIGNMENT : "assigned"
    MATTER ||--o{ MATTER_ASSIGNMENT : "staffed by"
    USER ||--o{ SESSION : "signs in"
    MATTER ||--o{ DOCUMENT_RECORD : contains
    DOCUMENT_RECORD ||--o{ DOCUMENT_PAGE : "has text"
    DOCUMENT_RECORD ||--o{ EXTRACTION_NOTE : "abstained / rejected / schema"
    DOCUMENT_RECORD ||--o{ FACT : "source of"
    MATTER ||--o{ FACT : "holds"
    FACT ||--o{ PASSAGE_VIEW : "viewed by reviewer"
    USER ||--o{ PASSAGE_VIEW : makes
    CONFLICT_FLAG ||--|{ CONFLICT_FLAG_FACT : lists
    FACT ||--o{ CONFLICT_FLAG_FACT : "involved in"
    FACT ||--o{ GAP_FLAG : "basis of"
    MATTER ||--o{ QUEUE_ITEM : "escalations"
    MATTER ||--o{ CHRONOLOGY_DRAFT : drafts
    CHRONOLOGY_DRAFT ||--o{ CHRONOLOGY_ENTRY : contains
    FACT ||--o{ CHRONOLOGY_ENTRY : cited
    MATTER ||--o{ AUDIT_ENTRY : "logged for"

    FACT {
        text fact_id PK
        text field_type "date provider treatment diagnosis amount follow_up"
        text value
        int page
        text passage "NOT NULL, non-empty"
        text status "one of six"
        int version "optimistic lock"
        text model_version
        text prompt_version
        text reviewer_id
        text reviewed_at
        text previous_value
    }
    DOCUMENT_RECORD {
        text doc_id PK
        text filename
        text source
        text received_at
        text file_type
        int version
        text content_hash "unique per matter"
        real ocr_confidence
        text extraction_status
    }
    AUDIT_ENTRY {
        int entry_id PK
        text actor
        text action
        text before_value
        text after_value
        text prev_hash "hash chain"
        text entry_hash
    }
```

## Reading the models together

- The happy path and the failure paths use the same components; the Guard and Validator sit in front of anything the AI touches.
- The state machine is the contract the Ledger enforces; the sequence diagrams show which component calls it.
- The data model stores the evidence for each diagram: `passage_view` proves the reviewer opened the source, `audit_entry` holds before and after values, and `version` makes the stale-write branch possible.
