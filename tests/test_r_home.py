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


# --- an inherited R_HOME (F2) ------------------------------------------------------------------
def _run(code, **env):
    full = {k: v for k, v in os.environ.items() if k != "R_HOME"}
    full.update(env)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=full,
                          cwd=str(ROOT), timeout=300)


@pytest.mark.parametrize("spelling", ["trailing-slash", "symlink"])
def test_an_inherited_r_home_in_another_spelling_is_normalised(tmp_path, spelling):
    home = os.path.realpath(HOME)
    if spelling == "trailing-slash":
        value = home + "/"
    else:
        value = str(tmp_path / "Rlink")
        os.symlink(home, value)
    code = ("import os, omopbridge as ob\n"
            "assert ob.r.eval('1 + 1') == 2\n"
            "print('HOME', os.environ['R_HOME'])\n"
            "s = ob.RSession(); assert s.r.eval('1 + 1') == 2; s.stop()\n"
            "print('VERIFY', ob.import_package('tools', verify=True).name)\n")
    out = _run(code, R_HOME=value)
    assert out.returncode == 0, out.stderr[-2000:]
    assert f"HOME {declared()}" in out.stdout and "VERIFY tools" in out.stdout


def test_an_inherited_r_home_that_is_not_r_is_reported_never_replaced(tmp_path):
    """Embedded R, RSession and install_package all refuse it; none falls back to the R on PATH."""
    missing = str(tmp_path / "no-R-here")
    code = ("import omopbridge as ob\n"
            "for name, call in (('embedded', lambda: ob.r.eval('1')),\n"
            "                   ('session', lambda: ob.RSession()),\n"
            "                   ('install', lambda: ob.install_package('ombNoSuchPackage123'))):\n"
            "    try:\n"
            "        call(); print(name, 'STARTED')\n"
            "    except Exception as e:\n"
            "        print(name, 'REFUSED', type(e).__name__, str(e).replace(chr(10), ' ')[:300])\n")
    out = _run(code, R_HOME=missing)
    assert out.returncode == 0, out.stderr[-2000:]
    lines = dict(line.split(" ", 1) for line in out.stdout.splitlines() if line.split(" ", 1)[0] in
                 ("embedded", "session", "install"))
    assert set(lines) == {"embedded", "session", "install"}, out.stdout
    for name, text in lines.items():
        assert text.startswith("REFUSED") and "no-R-here" in text, (name, text)


def test_configure_with_an_explicit_home_overrides_a_broken_inherited_one():
    code = "import omopbridge as ob\nprint('HOME', ob.configure(r_home=%r).r_home)\n" % HOME
    out = _run(code, R_HOME="/nonexistent-R-home")
    assert out.returncode == 0, out.stderr[-2000:]
    assert "HOME" in out.stdout


# --- start-up failures name their cause (F5) ----------------------------------------------------
@pytest.mark.parametrize("error, expected", [
    ("symbol 'R_getVar' not found in library '/usr/lib/R/lib/libR.so': /usr/lib/R/lib/libR.so: "
     "undefined symbol: R_getVar", "needs the R function R_getVar"),
    ("dlopen(/x/libR.dylib, 0x0002): Symbol not found: _R_getVar", "needs the R function R_getVar"),
    ("cannot load library '/opt/R/lib/libR.so': libR.so: cannot open shared object file: No such file "
     "or directory", "R's shared library (libR.so) was not found"),
    ("libicuuc.so.70: cannot open shared object file: No such file or directory",
     "could not be loaded (libicuuc.so.70)"),
    ("dlopen(/x/libR.dylib): mach-o file, but is an incompatible architecture (have 'x86_64', need "
     "'arm64')", "different processor types"),
    ("/x/libR.so: wrong ELF class: ELFCLASS32", "different processor types"),
])
def test_start_failures_are_classified(error, expected):
    from omopbridge._rpy2_backend import start_problem
    assert expected in start_problem(error)


def test_an_unrecognised_start_failure_does_not_guess_a_cause():
    from omopbridge._rpy2_backend import start_problem
    text = start_problem("OSError: [Errno 22] Invalid argument")
    assert "processor" not in text and "omopbridge doctor" in text


# --- an R that cannot open its base package (F6) ------------------------------------------------
def _r_without_base(tmp_path):
    """A disposable R home: links to this R, except that the base package's code is missing."""
    real = os.path.realpath(HOME)
    fake = tmp_path / "R-without-base"
    fake.mkdir()
    for entry in os.listdir(real):
        if entry != "library":
            os.symlink(os.path.join(real, entry), fake / entry)
    lib = fake / "library"
    lib.mkdir()
    for pkg in os.listdir(os.path.join(real, "library")):
        if pkg != "base":
            os.symlink(os.path.join(real, "library", pkg), lib / pkg)
    (lib / "base" / "R").mkdir(parents=True)
    for entry in os.listdir(os.path.join(real, "library", "base")):
        if entry != "R":
            os.symlink(os.path.join(real, "library", "base", entry), lib / "base" / entry)
    return str(fake)


def test_an_r_without_its_base_package_is_an_error_not_a_dead_process(tmp_path):
    broken = _r_without_base(tmp_path)
    code = ("import omopbridge as ob\n"
            "try:\n    ob.r.eval('1')\n"
            "except ob.RuntimeUnavailableError as e:\n    print('REFUSED', e)\n")
    out = _run(code, R_HOME=broken)
    assert out.returncode == 0, (out.returncode, out.stderr[-2000:])   # the process survives
    assert "REFUSED" in out.stdout and "base package is missing" in out.stdout


def test_an_rsession_on_such_an_r_fails_without_ending_python(tmp_path):
    broken = _r_without_base(tmp_path)
    code = ("import omopbridge as ob\n"
            "try:\n    ob.RSession(r_home=%r)\n"
            "except Exception as e:\n    print('REFUSED', type(e).__name__)\n"
            "print('PYTHON ALIVE')\n" % broken)
    out = _run(code)
    assert out.returncode == 0 and "PYTHON ALIVE" in out.stdout, out.stderr[-2000:]
    assert "REFUSED" in out.stdout
