# Security and data handling

This is a **course prototype for synthetic data only**. It is not hardened for real client or patient information, and it must not be used for any.

## Data rules

- Never commit real client, patient or provider data, credentials, API keys or tokens. The repository contains only generated, fictional documents (`SAMPLE PATIENT <letter>`, placeholder providers). `tests/test_evaluation.py` scans the corpus for emails, phone numbers and SSN-shaped strings and requires placeholder patient names. The one email-like string in the injection set uses the reserved `.example` domain on purpose.
- `.gitignore` excludes databases, `data/.demo-credentials.json` and `.env`. Demo passwords are random per install unless you set `LEDGER_DEMO_PASSWORD` yourself.
- If you ever see something that looks real in the repository, stop and tell the author; do not copy it elsewhere.

## What the prototype does protect

| Area | Control | Check |
|---|---|---|
| Who can write facts | AI can only create `Extracted`; only an authenticated reviewer verifies, only an attorney concludes, only the Detector sets `Conflicting`. Enforced in code, with database triggers as a second layer | `tests/test_ledger_controls.py` |
| Matter isolation | Every read and write checks the session against the matter assignment; denials are audited | `tests/test_intake.py`, `tests/test_web.py` |
| Untrusted documents | Document text goes to the model inside fenced tags as data, with no tools; output is schema-checked and passage-validated; all text is HTML-escaped; strict CSP forbids scripts | `tests/test_validator.py`, `tests/test_pipeline.py`, `tests/test_web.py` |
| Web session | PBKDF2-SHA256 passwords, hashed server-side session tokens, CSRF token on every POST, HttpOnly + SameSite=Strict cookie, loopback bind by default, upload size limit | `tests/test_web.py` |
| Audit | Append-only (triggers) and hash-chained; `python -m ledger check` verifies | `tests/test_ledger_controls.py` |

## What it does not protect (known limits)

- **No TLS** and **no login rate limiting**. Keep the default loopback bind (`127.0.0.1`). The server prints a warning if you bind elsewhere.
- **SQLite triggers are not a security boundary.** Anyone who can open the database file as its owner can remove them. They guard against bugs, not against the file owner.
- **No real identity provider**; users and roles are created by the seed script.
- **Capability secrets live in process memory.** A process that is compromised can use them.
- **NFR-12 is a module boundary, not a sandbox.** The extraction code receives only text and imports no storage code, but the process still has network access.
- **No OCR** and no scanning of uploaded files for malware. Do not upload untrusted files you would not open yourself.
- **Audit log retention** for the life of a matter is a policy, not implemented.

## Using a live model (optional, off by default)

Set `LEDGER_EXTRACTOR=anthropic` and export `ANTHROPIC_API_KEY` yourself. Then document text is sent to `https://api.anthropic.com`, the only host the adapter accepts. Consequences you own:

- Only do this with synthetic or explicitly authorized data (NFR-01).
- NFR-03 also requires that matter data is not used for model training. That is a setting and a contract with the model provider; **this code cannot enforce or verify it**. Check your provider account and terms before using any non-synthetic data.
- The adapter is tested with a stubbed transport only and has not been run against the live API here.
- Keep the key in your shell environment, never in a file inside the repository.

## Reporting a problem

Open an issue on the repository's Issues tab describing what you saw. Please do not include real data, real keys, or working exploit payloads for real credentials.
