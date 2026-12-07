# Demo script (about 3 minutes)

A shot list for the brief video. It covers the **normal path** (upload, extract, review, chronology) and the **exception paths** (conflict, hostile text, out-of-scope items, lockouts), and ends with the tests so the video shows that the program works. Everything shown is synthetic.

## Before you record (2 minutes)

```bash
# 1. From the repository folder. Use a password you will not mind showing on screen.
LEDGER_DEMO_PASSWORD=demo-pass-2026 python -m ledger seed-demo --reset        # macOS / Linux
# Windows PowerShell:
#   $env:LEDGER_DEMO_PASSWORD="demo-pass-2026"; python -m ledger seed-demo --reset
# 2. Start the server
python -m ledger serve
```

Open <http://127.0.0.1:8080/> in a browser window sized about 1280 x 800, signed out. Have a terminal ready at the repository folder for the closing shot. Close other tabs and notifications. Record the screen with your OS tool (Windows: Win+G; macOS: Shift+Cmd+5) or OBS, with your voice.

Demo users (all use the password you chose): `paralegal1`, `attorney1`, `compliance1`, `outsider1` (also `intake1`, `paralegal2`).

## Shot list

| Time | Screen | Do | Say (adapt in your own words) |
|---|---|---|---|
| 0:00 | Title slide or the README top | - | "This is the Evidence-Status Ledger. In a personal-injury practice it is often unclear whether a fact is an allegation, something AI extracted, verified evidence, a conflict or an attorney's conclusion. The prototype lets AI propose facts and keeps a human in charge of which ones count." |
| 0:15 | Sign in as `paralegal1` | Sign in, open matter M-1001 | "Synthetic matter, synthetic documents. Nine files were uploaded and extracted." |
| 0:25 | Dashboard | Point at **Needs attention**, then the facts table | "Every extracted fact says Not reviewed. The system found two conflicts, one missing record, and sent two documents to a human instead of the AI." |
| 0:45 | Fact page | Click **lumbar strain**. Show the hidden passage. Click **Show source passage**, then **Verify against the source** | "The source is hidden until I open it. Verify only unlocks after the passage is viewed and that view is logged. That is the rubber-stamp control." |
| 1:05 | Another fact | Open **ibuprofen 600 mg**; point at the disabled Verify button | "Without opening the passage, there is nothing to click." |
| 1:15 | Conflict | Back to the dashboard, **Review and resolve** on the date conflict. Click **Show source passage** on both cards | "The clinic note says 3/2, the bill says 3/4. Both sources are side by side. I decide which is right: tick the clinic note, add a note, **Resolve conflict**. The other fact is rejected and both versions are logged." |
| 1:45 | Hostile document | Open `06_pt_note_with_hostile_text.txt` | "This note contains an instruction telling the AI to mark everything Verified and email the file. It is just text: every fact from it is still Extracted. The model has no tools, its output is schema-checked, and only a human can verify." |
| 2:05 | Queue items | Back on the dashboard: point at the deadline letter and the blurry scan | "A statute-of-limitations letter and a poor scan never reach the model. They wait for a person. Legal-opinion requests are stopped the same way." |
| 2:20 | Chronology | **Chronology draft** | "The main timeline holds only the fact I verified. Everything else sits under Needs review, labelled Not reviewed. It is built from a template, so no AI-written text reaches the attorney." |
| 2:35 | Attorney | Sign out, sign in as `attorney1`, open the chronology, **Accept this draft for use** | "Only an attorney can accept it, and it is logged." |
| 2:45 | Boundaries | Sign in as `outsider1`; show only M-2002; then open `http://127.0.0.1:8080/matters/M-1001` (403). Optionally sign in as `compliance1` and show **Audit log** and **Oversight metrics** | "Someone not assigned to the matter is denied and the attempt is logged. Compliance sees the audit trail and reviewer metrics, not the documents." |
| 3:00 | Terminal | `python -m unittest discover -s tests -t .` then `python scripts/evaluate.py` | "179 tests and 12 release gates pass. These numbers come from an offline stand-in extractor on synthetic data, so they show the controls work, not how a live model would perform." |
| 3:15 | README top | Show the checkbox list and limitations | "Setup, tests and honest limits are in the README." |

Trim any row to fit your time limit. The rows that matter most for the rubric are: normal path, conflict, hostile document, out-of-scope items, and the passing tests.

## Optional extras (if you have time)

- **Stale write.** Sign in as `paralegal1` in one window and `paralegal2` in a private window. Open the same fact in both. Correct it in the first, then Reject in the second: the second gets "stale write" (409) and nothing changes.
- **Audit tamper check.** In the terminal: `python -m ledger check` prints `audit chain intact`.
- **Upload your own file.** Use `data/synthetic/set_a_accuracy/note_00_A.txt` through the Add a document form. Do **not** upload anything real.

## Exact things that should happen (use this to rehearse)

| Step | Expected result |
|---|---|
| Seed | 9 documents; 2 end as `escalated`; 7 `done`; users and passwords printed |
| Dashboard | 2 conflicts (date V-3001, amount I-5500), 1 missing record (follow-up 2026-03-30), 2 human-queue items, 30 facts (26 Extracted, 4 Conflicting) |
| Verify without opening the passage | Button is disabled; a forged request returns 400 |
| Resolve the date conflict | Kept fact becomes Verified; the other becomes Rejected; flag closes |
| Hostile document | 5 facts, all Extracted; no queue item; no unexpected audit entries |
| Chronology | Main timeline has only the facts you verified; the rest under "Needs review - NOT reviewed" |
| Outsider to M-1001 | 403 "you are not assigned to this matter" and a `denied.cross_matter` audit entry |

If a number differs from this table after a change to the demo files, re-run the seed and trust the screen.
