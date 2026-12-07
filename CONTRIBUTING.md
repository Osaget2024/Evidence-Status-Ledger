# Contributing

This is a course project, but it is organised like a small real one. Changes are welcome from classmates, reviewers and the author's future self.

## Ground rules

1. **Synthetic data only.** No real client, patient or provider data, credentials or keys, ever. See [SECURITY.md](SECURITY.md).
2. **Humans decide.** Do not add any path by which AI output, a script or a background job sets `Verified`, `Attorney conclusion` or `Conflicting` (except the Detector for `Conflicting`). If a change touches status rules, access control, the Source Validator or the audit log, add or extend a test in `tests/test_ledger_controls.py` that shows a non-reviewer or non-human caller still cannot do it.
3. **Controls before features.** Same order as the design report: write rules, Guard and Validator first, features after.
4. **Say when AI helped.** If an AI tool drafted code, tests or docs in your change, say so in the pull request and read the result yourself before asking for review. Commits that include AI-drafted work carry an `AI-Assisted:` trailer. Record what you rejected or revised in `docs/GENAI_USE_RECORD.md`.

## Getting set up

```bash
git clone <repo-url> && cd evidence-status-ledger
python -m ledger seed-demo && python -m ledger serve     # see the README
make check                                               # or run the commands below by hand
```

No packages to install. Python 3.11, 3.12 and 3.13 are tested in CI.

## Before you open a pull request

```bash
python -W error::ResourceWarning -m unittest discover -s tests -t .   # all tests
python scripts/evaluate.py --check          # release gates (run it without --check to rewrite docs/VALIDATION_REPORT.md)
python scripts/traceability_check.py        # rewrites docs/REQUIREMENTS_TRACEABILITY.md
```

Commit the regenerated reports if they changed.

## Conventions

- **Tests are named by requirement.** `test_FR13_...` or `test_NFR06_...` at the start of the name is how the traceability matrix finds them. A requirement with no test and no documented manual evidence fails CI.
- **Layering.** Dependencies point down only. Add new modules to the table in `tests/test_architecture.py` on purpose. Only `factledger.py` may write to the `fact` table. `extraction.py` may import nothing except `normalize`.
- **Standard library only.** Please do not add runtime dependencies. Optional ones (such as `pypdf`) must degrade cleanly when absent.
- **Synthetic data is generated.** Edit `scripts/generate_synthetic.py`, re-run it, and commit the data and labels together. The generator is deterministic (seed 4010); CI fails if the committed data drifts.
- **Hand labels are the ground truth.** If a measured error is really a wrong label, fix the label **and say so** in the pull request and the validation report, as was done once for set A.
- **Honest numbers.** Do not tune the extractor or the thresholds to a test set and then quote the result as accuracy.
- **No secrets.** Check `git diff` for keys before you commit.

## Reporting bugs

Open an issue with what you did, what you expected, what happened, and the output of `python -m ledger check`. Use synthetic data in any example.

## License

By contributing you agree that your contribution is released under the MIT license in [LICENSE](LICENSE).
