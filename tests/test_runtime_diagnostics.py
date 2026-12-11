"""When R cannot start, the error names the actual cause: rpy2 missing, R_HOME wrong, R absent, or R
present but failing to start."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX paths and shell scripts")

ATTEMPT = ("import omopbridge as ob\n"
           "try:\n    ob.import_package('base').mean([1, 2])\n"
           "except ob.RuntimeUnavailableError as e:\n    print('MESSAGE', e)\n")


def message(env, prelude=""):
    full = {k: v for k, v in os.environ.items() if k not in ("R_HOME", "RPY2_CFFI_MODE")}
    full.update(env, RPY2_CFFI_MODE="ABI")
    p = subprocess.run([sys.executable, "-c", prelude + ATTEMPT], capture_output=True, text=True,
                       cwd=str(ROOT), env=full, timeout=120)
    found = [l for l in p.stdout.splitlines() if l.startswith("MESSAGE")]
    assert found, p.stdout + p.stderr[-2000:]
    return found[0]


def test_missing_rpy2():
    text = message({}, "import sys\nsys.modules['rpy2'] = None\n")
    assert "rpy2" in text and "is not installed" in text and "R must be installed first" in text


def test_r_home_pointing_nowhere(tmp_path):
    text = message({"R_HOME": str(tmp_path / "no-R-here")})
    assert "R_HOME is set to" in text and "not an R installation" in text


def test_no_r_anywhere(tmp_path):
    text = message({"PATH": str(tmp_path)})
    assert "R was not found" in text and "pip install rpy2" not in text


def test_r_present_but_broken(tmp_path):
    fake = tmp_path / "R"
    (fake / "bin").mkdir(parents=True)
    script = fake / "bin" / "R"
    script.write_text("#!/bin/sh\nexit 1\n")
    script.chmod(0o755)
    text = message({"R_HOME": str(fake)})
    assert "R was found at" in text and "could not be started" in text
