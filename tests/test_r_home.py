"""An explicitly selected R is started with the R_HOME its own start-up script declares, so child
R processes do not print "ignoring environment value of R_HOME" (which rpy2 3.5 reads as data)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omopbridge.environment import default_r_home
from omopbridge.runtime import _declared_r_home

ROOT = Path(__file__).resolve().parents[1]
HOME = default_r_home()
pytestmark = pytest.mark.skipif(not HOME or os.name != "posix", reason="needs R with a bin/R script")


def declared():
    for line in open(os.path.join(HOME, "bin", "R")):
        if line.startswith("R_HOME_DIR="):
            return line.split("=", 1)[1].strip().strip("'\"")


def test_the_declared_home_replaces_another_spelling_of_the_same_folder():
    assert _declared_r_home(os.path.realpath(HOME)) == declared()
    assert _declared_r_home(declared()) == declared()


def test_another_folder_is_never_substituted(tmp_path):
    fake = tmp_path / "R"
    (fake / "bin").mkdir(parents=True)
    (fake / "bin" / "R").write_text(f"#!/bin/sh\nR_HOME_DIR={HOME}\n")
    assert _declared_r_home(str(fake)) == str(fake)
    assert _declared_r_home(str(tmp_path / "missing")) == str(tmp_path / "missing")


def test_r_starts_with_a_home_its_own_script_accepts():
    """R_HOME as it is when R starts: rpy2 then runs R's scripts with it, and reads their output."""
    code = ("import os, subprocess, omopbridge as ob\n"
            "from omopbridge import _rpy2_backend as b\n"
            "start = b.Rpy2Backend.start\n"
            "def record(self, **kw):\n"
            "    global seen\n"
            "    seen = os.environ['R_HOME']\n"
            "    return start(self, **kw)\n"
            "b.Rpy2Backend.start = record\n"
            f"ob.configure(r_home={os.path.realpath(HOME)!r})\n"
            "p = subprocess.run([os.path.join(seen, 'bin', 'R'), '--vanilla', '--no-echo', '-e', 'cat(1)'],"
            " capture_output=True, text=True, env=dict(os.environ, R_HOME=seen))\n"
            "print('CHILD', repr(p.stdout + p.stderr))\n")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT),
                       env={k: v for k, v in os.environ.items() if k != "R_HOME"}, timeout=120)
    assert "CHILD '1'" in p.stdout, p.stdout + p.stderr
