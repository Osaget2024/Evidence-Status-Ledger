# Design changes: what the build changed or decided relative to the design report

For the author, when updating the Solution Design Report PDF. Each item is where the working program differs from, refines, or adds to the revised report (Nov 29, 2026). Nothing here contradicts a requirement; items marked **decision** are choices the report left open.

| # | Report section | What the report says | What was built and why |
|---|---|---|---|
| 1 | 6.4 Conflict rule | Facts conflict when they share matter, provider and an "overlapping event window" | **Refined to a testable rule.** Single-valued fields only (date, amount); different documents; same provider; same bill/visit reference **or** same date of service; values differ after normalisation. Overlapping sets merge into one flag. Diagnoses and treatments are multi-valued, so they are not compared. |
| 2 | 6.4 Gap rule | Follow-up with no matching record opens a gap after N days | **Concrete.** A `follow_up` fact with no `date` fact from another document, same provider, within N days (default 14), once the as-of date passes follow-up plus N. A later record closes it automatically; a reviewer can close it with a reason. |
| 3 | 5.3 Conflict resolution | Reviewer resolves a conflict | **Decision: keep-list.** The reviewer views each passage, keeps the facts that are right (corroborating facts may all be kept), the rest are rejected. Both versions are audited. A single-winner design wrongly rejected corroborating facts. |
| 4 | 5.3 Status table | Detector is the only writer of Conflicting | Implemented with a capability secret. **Added:** a Verified fact that becomes conflicting loses Verified until a human resolves the conflict; an open conflict blocks single-fact Verify. |
| 5 | FR-13 | Verify unlocks after the passage is viewed | **Strengthened.** The view is logged per reviewer **and per fact version**; Verify needs a matching view, enforced in the ledger and by a database trigger. A correction creates a new version and so needs a new view. |
| 6 | FR-05 | "Needs information" action | **Decision: a flag, not a status.** It keeps the fact's status and version and appears in the chronology's open items. |
| 7 | 6 Chronology | Template-built draft | **Added:** fingerprint of the facts at generation, so an attorney cannot accept a stale draft; attorney-only acceptance (audited); Markdown export; letter-size print stylesheet. |
| 8 | 6.5 Error handling | Extraction failure goes to a human queue | **Added a second queue kind**, `extraction_failed`, with one automatic retry, no placeholder fact, and a "Re-run extraction" action. |
| 9 | NFR-13 | Metrics logged per reviewer | Implemented as an oversight page computed from the audit log. **Proposed rubber-stamp rule:** at least 5 verifications, zero edits and median seconds-to-verify under 3.0. The numbers are placeholders. |
| 10 | NFR-10 | Append-only audit log | **Hash-chained** (each entry stores the previous hash) plus update/delete triggers; `python -m ledger check` verifies the chain. JSON export per matter. Retention policy not implemented. |
| 11 | Roles | Compliance reviews the audit trail | Compliance sees the audit log and oversight metrics but **no document text and no fact pages** (least privilege). Note the audit log itself records fact values in its before/after columns, so it is still sensitive. |
| 12 | Access (not specified) | - | **Added prototype authentication:** PBKDF2-SHA256 passwords, hashed session tokens stored server-side, CSRF tokens, HttpOnly SameSite=Strict cookie, strict CSP, loopback bind by default. No TLS, no rate limiting. |
| 13 | 6.1 Intake | Record ID, matter, source, date, type, version | **Added:** duplicate detection by content hash per matter (links to the existing record), version bump for the same filename with new content, filename sanitising, size limit (5 MB default). |
| 14 | Extraction Service | GenAI with constraints | **Decision: default is an offline rule-based stand-in** (`rules-standin-1.0`) so the program runs anywhere with no key or network; the live-model adapter is optional and **untested against the live API**. The accuracy numbers therefore describe the stand-in. |
| 15 | 7.4 Release gates | Safety and quality gates | Implemented as `scripts/evaluate.py` (12 gates). The 70% overall recall threshold is **a placeholder** this prototype chose; the report asks for a stakeholder-agreed value. |
| 16 | OCR | Guard checks OCR quality | Images are accepted and stored and a low recorded OCR confidence (< 0.80) escalates, but **no OCR engine is bundled**, so text in images is not read. |
| 17 | Dates | Not specified | **Assumption:** `MM/DD/YYYY` is read as a US date. Also read: ISO dates, `March 2, 2026`, `2 March 2026`. |
| 18 | 4.6 Infrastructure | Open item | **Decision:** Python standard library only, SQLite, one process, server-rendered HTML with no JavaScript. A prototype choice, not a deployment recommendation. |
| 19 | 8.3 AI-assisted development | GenAI must not write the enforcement logic unless a test proves it | The AI did draft that logic; the proving tests exist and pass. See [AI_PIPELINE.md](AI_PIPELINE.md#where-this-pipeline-falls-short-of-the-design-reports-rules): the author's own review is still outstanding. |
| 20 | 8.1 Build order | Controls before features | Followed: stages 1 to 6 in order, one commit each, then tests and gates, then documents. |

## Things the report should say now that they are known

- Accuracy numbers come from a rule-based stand-in on synthetic, templated documents. They show the harness and controls work; they do not predict live-model accuracy.
- NFR-07's 10-second timing with three or more users has not been run.
- NFR-03's "no training on matter data" is an account setting with the model provider, not something this code can enforce.
- NFR-12 is enforced by module boundaries and an import test, not by an OS sandbox.
- Not covered: TLS, login rate limiting, OCR, retention policy, multi-process deployment, real data.
