# Convenience targets. Everything is also available as a plain python command (see README).
PY ?= python3

.PHONY: demo serve test eval trace check ci data clean-demo

demo:           ## load the synthetic demo story (random passwords are printed)
	$(PY) -m ledger seed-demo --reset

serve:          ## run the workbench at http://127.0.0.1:8080/
	$(PY) -m ledger serve

test:           ## unit and integration tests
	$(PY) -W error::ResourceWarning -m unittest discover -s tests -t .

eval:           ## release gates; rewrites docs/VALIDATION_REPORT.md
	$(PY) scripts/evaluate.py

trace:          ## requirement -> test matrix; rewrites docs/REQUIREMENTS_TRACEABILITY.md
	$(PY) scripts/traceability_check.py

data:           ## regenerate the synthetic corpus (deterministic)
	$(PY) scripts/generate_synthetic.py

check: test     ## what CI runs
	$(PY) scripts/evaluate.py --check
	$(PY) scripts/traceability_check.py --check

clean-demo:     ## delete the local demo database and credentials
	rm -f data/ledger.db data/ledger.db-wal data/ledger.db-shm data/.demo-credentials.json
