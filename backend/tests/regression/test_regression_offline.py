"""Pytest wrapper of run_regression.py. Skipped unless PLAN_DIR is set, so the normal suite stays fast and green.

  PLAN_DIR="/c/Users/you/Downloads" python -m pytest tests/regression -q
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent

pytestmark = pytest.mark.skipif(not os.environ.get("PLAN_DIR", "").strip(), reason="set PLAN_DIR to run the regression check")


TIME_LIMIT = 900  # the script itself judges the 600 s limit; this only guards against a hang


def test_offline_text_rules_match_expected():
    proc = subprocess.run([sys.executable, str(HERE / "run_regression.py")], cwd=str(HERE.parents[1]),
                          env=dict(os.environ), capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=TIME_LIMIT)
    assert proc.returncode == 0, proc.stdout + proc.stderr[-2000:]
