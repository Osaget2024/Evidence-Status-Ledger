# Problem definition

Source: Solution Design Report (revised Nov 29, 2026), Sections 1 and 2, and Assignment 1. This page is the short form that the prototype was built against.

## The problem

In a personal-injury practice, facts reach a matter through calls, emails, provider and insurer portals, and mail. Staff rebuild timelines by hand, and it is often unclear whether a given date, amount or diagnosis is:

1. a **client allegation**,
2. something an AI or a person **extracted** from a document and nobody has checked,
3. **verified** evidence,
4. in **conflict** with another document, or
5. an **attorney's conclusion**.

The result is rework, conflicts found late, chronology statements detached from the passage that supports them, and summaries that look authoritative when the evidence is missing.

## What the prototype does about it

An AI step proposes source-linked candidate facts from treatment records and bills. A paralegal reviews each one next to its source passage. Only reviewed facts reach the chronology draft. Everything the AI touches is labelled **Not reviewed** until a human decides.

> AI proposes. A human decides which facts count.

## Stakeholders and authority

| Role | Goal | Authority in this system |
|---|---|---|
| Intake specialist | Capture the first account once | Provides client allegations; no legal decisions |
| Paralegal (primary user) | Fast, accurate matter record | Uploads documents; verifies, corrects or rejects candidate facts |
| Attorney | Trustworthy basis for advice | Sole authority for analysis, valuation, negotiation and attorney conclusions; accepts a chronology draft |
| Compliance / administrator | Confidentiality and auditability | Reviews the audit trail and oversight metrics; no access to document text |
| Client | Accurate, timely handling | Source of accounts and documents (not a user of this prototype) |

## Scope of this prototype

**In scope:** ingest treatment records and bills for a matter; candidate fact extraction with source references; review workbench; conflict and gap flags; chronology draft built from reviewed facts; audit log; role and matter access control.

**Out of scope:** legal analysis, case valuation, client communication, deadline and task management, real client data, integration with live case systems, OCR.

## Alternatives considered (and why not first)

| Alternative | Why not first |
|---|---|
| Generic chatbot over case files | Answers look authoritative, hide status and conflicts, hard to audit |
| Auto-summary of each document | Loses the per-fact source link and review state; adds another unreviewed artifact |
| Full case-management replacement | Too large for a first capability; does not address the fact-status problem |
| **Evidence-Status Ledger (chosen)** | Small, testable, targets the allegation / extracted / verified / conflict / conclusion distinction, keeps humans in control |

## Success looks like

- Every fact shows where it came from (document, page, passage) and how far it has been checked.
- No AI output is presented as verified fact; the main chronology contains reviewed facts only.
- A paralegal can see conflicts and missing records instead of discovering them late.
- An attorney can see who verified what, when, and what the previous value was.

How each of these is tested is in [REQUIREMENTS.md](REQUIREMENTS.md) and [VALIDATION_REPORT.md](VALIDATION_REPORT.md).

## What has not been validated with people

Proof of demand (a discovery conversation with a practicing paralegal or attorney) and the acceptance thresholds are still **proposals to confirm in discovery**, as the design report states. This prototype uses synthetic data only; nothing here shows that real records or real staff behave the same way.
