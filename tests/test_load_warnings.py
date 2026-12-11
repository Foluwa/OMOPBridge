"""Warnings while a package loads follow R's options(warn=) and warning.expression, embedded and in
an RSession. Native R (Rscript), loading the same packages in the same order, is the reference."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_dependencies import _install

ROOT = Path(__file__).resolve().parents[1]

PACKAGES = {
    "wQuiet": {},
    "wInfo": {"R": ".onLoad <- function(lib, pkg) { packageStartupMessage('INFO startup'); message('INFO plain') }\n"
                   ".onAttach <- function(lib, pkg) warning('WARN attach')\n"},
    "wHook": {"R": ".onLoad <- function(lib, pkg) { warning('WARN one'); warning('WARN two') }\n"},
    "wDep": {"Imports": "wDepHook", "NAMESPACE": "import(wDepHook)\n"},
    "wDepHook": {"R": ".onLoad <- function(lib, pkg) warning('WARN dependency')\n"},
    # its dependency loads before its own hook fails: a partially loaded set of namespaces
    "wFail": {"Imports": "wQuiet", "NAMESPACE": "import(wQuiet)\n",
              "R": ".onLoad <- function(lib, pkg) { warning('WARN before'); stop('hook failed') }\n"},
}
STEPS = ["wInfo", "wHook", "wHook", "wDep", "wDep", "wFail", "wFail"]          # repeated imports too
LOADED = sorted(PACKAGES)
SETTINGS = {"-1": "options(warn = -1)", "0": "options(warn = 0)", "1": "options(warn = 1)",
            "2": "options(warn = 2)",
            "expression": "options(warning.expression = quote(assign('omb_n', get0('omb_n', globalenv(), "
                          "ifnotfound = 0) + 1, globalenv())))"}
WARNINGS = ["WARN attach", "WARN one", "WARN two", "WARN dependency", "WARN before"]


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    lib = tmp_path_factory.mktemp("load") / "lib"
    lib.mkdir()
    for name in ("wQuiet", "wInfo", "wHook", "wDepHook", "wDep", "wFail"):
        _install(lib, name, PACKAGES[name])
    return lib


def reported(text):
    return [w for w in WARNINGS if f"{w}" in text]


def native(lib, setting):
    """Per step: error message (or ""), loaded test packages, warnings R itself reports."""
    lines = [SETTINGS[setting]]
    for i, name in enumerate(STEPS):
        lines += [f"cat('@@{i}\\n', file = stderr())",
                  f"e <- tryCatch({{loadNamespace('{name}', lib.loc = '{lib}'); ''}}, error = conditionMessage)",
                  f"cat('STEP', jsonlite::toJSON(list(error = e, loaded = I(sort(intersect(loadedNamespaces(), "
                  f"c({', '.join(map(repr, LOADED))}))))), auto_unbox = TRUE), '\\n')"]
    lines += ["cat('COUNT', get0('omb_n', globalenv(), ifnotfound = 0), '\\n')"]
    p = subprocess.run([shutil.which("Rscript"), "--vanilla", "-"], input="\n".join(lines) + "\n",
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    out = p.stdout.splitlines()
    steps = [json.loads(l[5:]) for l in out if l.startswith("STEP ")]
    chunks = p.stderr.split("@@")[1:]
    for step, chunk in zip(steps, chunks):
        # the text of a caught error is not printed, so stderr holds only reported warnings
        step["warnings"] = reported(chunk)
    count = float(next(l for l in out if l.startswith("COUNT ")).split()[1])
    return steps, count


def bridge(lib, setting, mode):
    code = f'''
import json, warnings, omopbridge as ob
s = ob.RSession() if {mode!r} == "rsession" else None
r, load = (s.r, s.import_package) if s else (ob.r, ob.import_package)
r.eval({"{" + SETTINGS[setting] + "; NULL}"!r})
before = r.eval("getOption('warn')")
steps = []
for name in {STEPS!r}:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            load(name, lib_loc=[{str(lib)!r}]); error = ""
        except ob.PackageLoadError as e:
            error = e.r_message
    loaded = r.eval("paste(sort(intersect(loadedNamespaces(), c({', '.join(repr(p) for p in LOADED)}))), collapse = '|')")
    steps.append(dict(error=error, loaded=loaded.split('|'), warnings=[str(w.message) for w in caught
                      if issubclass(w.category, ob.RWarning)]))
count = r.eval("get0('omb_n', globalenv(), ifnotfound = 0)")
assert r.eval("getOption('warn')") == before
if s: s.stop()
print("RESULT " + json.dumps([steps, count]))
'''
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT),
                       stdin=subprocess.DEVNULL, timeout=300)
    found = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert found, p.stderr[-3000:]
    steps, count = json.loads(found[-1][7:])
    for step in steps:
        assert len(step["warnings"]) == len(reported("\n".join(step["warnings"]))), step   # each once
        step["warnings"] = reported("\n".join(step["warnings"]))
    return steps, count


@pytest.mark.parametrize("setting", list(SETTINGS))
@pytest.mark.parametrize("mode", ["embedded", "rsession"])
def test_loading_agrees_with_native_r(lib, setting, mode):
    if mode == "rsession" and os.name != "posix":
        pytest.skip("RSession needs POSIX")
    assert bridge(lib, setting, mode) == native(lib, setting)


def test_the_reference_covers_what_it_should(lib):
    """Guards the comparison above: native R really does warn, fail and stay silent as intended."""
    normal, _ = native(lib, "0")
    strict, _ = native(lib, "2")
    silent, _ = native(lib, "-1")
    assert [s["warnings"] for s in normal] == [[], ["WARN one", "WARN two"], [], ["WARN dependency"], [],
                                               ["WARN before"], ["WARN before"]]
    assert all("hook failed" in s["error"] for s in normal[-2:]) and "wQuiet" in normal[-1]["loaded"]
    assert strict[0]["error"] == "" and "wInfo" in strict[0]["loaded"]           # messages are not warnings
    assert "(converted from warning) WARN one" in strict[1]["error"] and "wHook" not in strict[1]["loaded"]
    assert not any(s["warnings"] for s in silent)


def test_an_interrupt_while_loading_is_not_a_load_error(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    _install(lib, "wInterrupt", {"R": ".onLoad <- function(lib, pkg) { if (Sys.getenv('OMB_I') == '1') "
                                      "rlang::interrupt() }\n"})
    code = (f"import os, omopbridge as ob\nob.r.eval('Sys.setenv(OMB_I = \"1\")')\n"
            f"try:\n    ob.import_package('wInterrupt', lib_loc=[{str(lib)!r}])\n"
            "except KeyboardInterrupt:\n    print('INTERRUPTED', ob.r.eval('1 + 1'))\n")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT), timeout=120)
    assert "INTERRUPTED 2.0" in p.stdout, p.stdout + p.stderr[-2000:]
