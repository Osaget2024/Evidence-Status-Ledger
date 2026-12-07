# Synthetic data

Everything in this folder is **fictional and generated** by `scripts/generate_synthetic.py` (seed 4010). Provider names are generic placeholders, patients are `SAMPLE PATIENT <letter>`, and all dates, amounts and reference numbers are invented. No real client, patient, provider or record is represented, and none may be added to this repository.

Each `set_*/labels.json` holds the hand-labelled expected results used by `scripts/evaluate.py` and the tests. `demo/` is the short story used by `python -m ledger seed-demo`.
