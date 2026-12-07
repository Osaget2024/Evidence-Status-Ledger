# GenAI use record

Written to continue the GenAI Use Record in Assignments 1 and 2 and the revised design report (Section 10). It records what the AI assistant did, how each result was checked, and what was wrong or changed along the way.

**Status: drafted by the AI assistant; the author must read it, correct it, and complete the "Author decision" column before submission.** The author is responsible for final decisions on scope, architecture, requirements and validation. Nothing here has been marked as reviewed on the author's behalf.

## Tool and scope of use

- **Tool:** Claude (Anthropic) as a coding and documentation assistant, working in an isolated cloud workspace with the repository, a shell, and the author's three uploaded documents (final project brief, revised design report, Assignment 2 report).
- **Did not have:** the author's files, any real client or patient data, any API key, network access to the live model API, or the ability to push to GitHub or record the demo video.
- **Used for:** planning the build order and task list, writing the Python code, the unit and integration tests, the synthetic data generator, the evaluation and traceability scripts, the documentation and the repository standards files.
- **Not used for:** the legal or business content of the design (the author's report), real data, or deciding thresholds. Where thresholds appear they are labelled proposals.
- **Runtime AI use:** none by default. The program runs on an offline rule-based stand-in. The optional live-model adapter was never run against the live API here.

## What the assistant drafted, and how it was checked

| Stage / artifact | AI role | How it was checked | Author decision |
|---|---|---|---|
| Stage 1: Document Store, Intake, Audit Log, auth, DB invariants | Drafted schema, hash-chained audit log, access checks | `test_intake`, `test_ledger_controls` (append-only, tamper detection) | [author to complete] |
| Stage 2: Fact Ledger | Drafted status rules, versioning, capability-gated writers, DB triggers | `test_ledger_controls`: forged and re-issued capabilities, wrong roles, direct SQL, stale writes | [author to complete] |
| Stage 3: Guard, Validator, Extraction, pipeline | Drafted rules, validator, both extractors, retry and failure paths | `test_guard`, `test_validator`, `test_pipeline`; injection and fabrication gates | [author to complete] |
| Stages 4-6: Workbench, Detector, Chronology, CLI | Drafted UI, conflict and gap rules, template chronology | `test_review_flow`, `test_detector`, `test_chronology`, `test_web`; live browser walkthrough | [author to complete] |
| Synthetic corpus and labels | Drafted the generator (seed 4010) and hand labels | Spot checks; evaluation results; one label corrected (below) | [author to complete: confirm the labels] |
| Tests and release gates | Drafted 179 tests and 12 gates, named by requirement ID | All pass; `scripts/traceability_check.py` maps them | [author to complete] |
| Validation report, traceability, docs, CI, templates | Drafted | Generated from the scripts where possible; claims cross-checked against code and test output | [author to complete] |

## Security-critical code written by the AI (needs the author's own review)

The design report (8.3) says GenAI must not write the status-transition enforcement logic unless a test proves a non-Workbench caller cannot set Verified or Attorney conclusion. The AI wrote `ledger/factledger.py`, the triggers in `ledger/db.py`, `ledger/auth.py` and `ledger/validator.py`. The proving tests exist (`tests/test_ledger_controls.py`), but a human reading of these four files is the real control. Suggested review order: `db.py` triggers, `factledger.py` (`review_action`, `commit_candidates`, `resolve_conflict`, capability checks), `auth.py` (`require`), `validator.py`.

## Rejected, revised or fixed during the build

Defects the assistant introduced or decisions it reversed, found by running the code and tests:

1. **Conflict resolution.** The first design picked a single winner, which wrongly rejected corroborating facts (two documents agreeing, one outlier). Redesigned to a keep-list: facts that agree may all be kept, the rest are rejected, both versions logged.
2. **Corrected amounts.** A reviewer typing `1250` for `$1,250.00` was rejected as unsupported. Value canonicalisation now accepts plain numbers.
3. **Information leak on unknown matters.** An early test expected a "not found" error for an unknown matter; that reveals which matters exist. Changed to the same access-denied response, and the test updated.
4. **Server form handling.** A hacky multi-value form workaround was replaced with a proper `form_multi` field and `getall`.
5. **Handler dispatch bug.** `fn is not self.login` compared bound methods by identity and always failed to exempt login from CSRF; replaced by equality.
6. **Smoke test.** A manual check picked a fact that was correctly blocked as Conflicting; the behaviour was right and the check was changed.
7. **Connection leaks.** Evaluation and CLI paths left SQLite connections open (ResourceWarning); now closed deterministically.
8. **Environment-dependent tests.** Two CLI tests failed when `LEDGER_DEMO_PASSWORD` was exported in the shell; tests now ignore all `LEDGER_*` and `ANTHROPIC_API_KEY` variables.
9. **Test mislabelling.** Several web tests were tagged with the wrong requirement ID (for example NFR-01 for authentication); retagged so the traceability matrix is accurate.
10. **Wrong evaluation claim.** The generated report first told the reader to run the evaluation against the live model, but the harness ignored that setting. The harness now honours `LEDGER_EXTRACTOR`; that path is untested.
11. **Hand-label correction (disclose to the reader).** On the first full run, one false positive in extraction set A came from the hand label for a bill omitting its `Services:` line. The label was corrected and the data regenerated; the extractor was not changed. This raised measured precision. It is stated in the validation report.

## What was not done or cannot be claimed

- The live `AnthropicExtractor` has not been run; its tests use a stubbed transport. Its first real run may reveal prompt or parsing problems.
- No usability study (NFR-07) was run.
- The tests were written by the same assistant that wrote the code, after the stage code existed. No independent test author and no mutation testing.
- No OCR; PDF text needs the optional `pypdf` package, which was not installed or tested in the workspace.
- No real data of any kind was used; accuracy on real records is unknown.
- GitHub repository creation, push, and the demo video are the author's steps.

## Author review checklist

Tick when done (these boxes are for the author, not the assistant):

- [ ] Read the four security-critical files listed above and ran `python -m unittest discover -s tests -t .`
- [ ] Re-ran `python scripts/evaluate.py` and read the "Read this before quoting any number" section of the validation report
- [ ] Walked the demo path in `docs/DEMO_SCRIPT.md` on my own machine
- [ ] Confirmed or corrected the hand labels in `scripts/generate_synthetic.py`
- [ ] Decided on the thresholds marked as proposals (70% recall, 3 s rubber-stamp) or left them labelled as proposals
- [ ] Updated the Solution Design Report PDF to match [DESIGN_CHANGES.md](DESIGN_CHANGES.md)
- [ ] Completed the "Author decision" column above
- [ ] Confirmed no real client data, credentials or keys are in the repository (`git log -p` and `git grep -i "api_key\|password"`)
