"""Test package. Tests must not depend on the developer's shell, so any LEDGER_* setting or API key
that is exported when the tests start (for example from running the demo) is removed here."""
import os

for _name in [n for n in os.environ if n.startswith("LEDGER_") or n == "ANTHROPIC_API_KEY"]:
    del os.environ[_name]
