"""Audit probe: how OMOPBridge reports package installation, dependency, load and runtime failures.

Builds small pure-R fixture packages (no compiled code) in a temporary library, then runs
every scenario in a disposable subprocess through OMOPBridge. It records the exception type,
message and attributes exactly as a user would see them, and the same scenario's native-R
behaviour. Nothing is installed outside the temporary library; no production code changes.

Usage: python validation/feasibility/package_health_audit.py [SCENARIO ...]
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

FIXTURES = {
    # Imports ombDepA, which is removed after installation (R CMD INSTALL refuses a missing dependency)
    "ombDepA": {"R": "f <- function() 1\n"},
    "ombMissingDep": {"Imports": "ombDepA"},                     # not referenced in NAMESPACE
    "ombMissingDepNs": {"Imports": "ombDepA", "NAMESPACE": "import(ombDepA)\n"},   # referenced
    # Imports an installed package at an impossible minimum version
    "ombOldDep": {"Imports": "rlang (>= 99.0.0)"},
    # .onLoad signals a classed condition (with an rlang parent) from inside the namespace
    "ombOnLoadFails": {"Imports": "rlang", "R": ".onLoad <- function(lib, pkg) {\n"
                       "  parent <- simpleError('libfoo.so: cannot open shared object file')\n"
                       "  rlang::abort('ombOnLoadFails could not initialise its backend', "
                       "class = 'omb_backend_error', parent = parent)\n}\n"},
    # Declares system requirements; loads fine because nothing checks them
    "ombSysReqs": {"SystemRequirements": "Java (>= 8), libxml2, GNU make",
                   "R": "f <- function() 1\n"},
    # Fine itself, but one of its Suggests is missing and its function needs it
    "ombSuggests": {"Suggests": "ombNotAPackage456", "Imports": "rlang",
                    "R": "f <- function() { rlang::check_installed('ombNotAPackage456'); 1 }\n"},
}


def build_fixtures(lib):
    src = Path(tempfile.mkdtemp())
    for name, spec in FIXTURES.items():
        d = src / name
        (d / "R").mkdir(parents=True)
        fields = {"Package": name, "Version": "0.1.0", "Title": "Fixture", "Description": "Fixture.",
                  "License": "MIT", "Encoding": "UTF-8"}
        fields.update({k: v for k, v in spec.items() if k not in ("R", "NAMESPACE")})
        (d / "DESCRIPTION").write_text("".join(f"{k}: {v}\n" for k, v in fields.items()))
        (d / "NAMESPACE").write_text(spec.get("NAMESPACE", "") + ("export(f)\n" if "f <-" in spec.get("R", "") else ""))
        (d / "R" / "code.R").write_text(spec.get("R", "NULL\n"))
        # --no-test-load so fixtures that cannot load still install, like a broken real install
        p = subprocess.run(["R", "CMD", "INSTALL", "--no-test-load", "--no-docs", "--no-multiarch",
                            f"--library={lib}", str(d)], capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(p.stderr[-800:])
    import shutil
    shutil.rmtree(Path(lib) / "ombDepA")          # the recursive dependency disappears later


PROBE = textwrap.dedent('''
    import json, sys, warnings
    import omopbridge as ob
    lib, scenario = sys.argv[1], sys.argv[2]
    rec = {}
    def describe(e):
        d = {"type": type(e).__name__, "mro": [c.__name__ for c in type(e).__mro__[1:4]], "message": str(e)}
        for a in ("name", "r_message", "r_call", "r_classes", "function", "dependency", "dependency_path", "confirmed_cause", "suspected_causes", "r_cause"):
            if hasattr(e, a): d[a] = getattr(e, a)
        d["cause"] = repr(e.__cause__)[:300] if e.__cause__ else None
        d["context"] = repr(e.__context__)[:300] if e.__context__ else None
        return d
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        try:
            if scenario == "missing":
                ob.import_package("ombNotInstalledAnywhere")
            elif scenario == "abort_classed":
                ob.r.eval("function() rlang::abort('outer failure', class = 'omb_custom', parent = simpleError('root cause'))")()
            elif scenario == "warning_classed":
                rec["value"] = ob.r.eval("function() { rlang::warn('deprecated thing', class = 'lifecycle_warning_deprecated'); 1 }")()
            elif scenario == "rjava_bad_java_home":
                import os; os.environ["JAVA_HOME"] = "/nonexistent/jdk"
                ob.Environment("feasibility", isolated=False).activate()
                ob.import_package("rJava")
                rec["loaded"] = True
            elif scenario.startswith("suggests_call"):
                p = ob.import_package("ombSuggests", lib_loc=[lib]); rec["value"] = p.f()
            else:
                p = ob.import_package(scenario, lib_loc=[lib])
                rec["loaded"] = True
                rec["package_info_keys"] = sorted(p.package_info()["description"])
        except Exception as e:
            rec["exception"] = describe(e)
    rec["warnings"] = [f"{x.category.__name__}: {x.message} {getattr(x.message, 'r_classes', '')}"[:300] for x in w]
    print("RESULT " + json.dumps(rec, default=str))
''')

NATIVE = {
    "ombMissingDep": "loadNamespace('ombMissingDep', lib.loc = LIB)",
    "ombOldDep": "loadNamespace('ombOldDep', lib.loc = LIB)",
    "ombMissingDepNs": "loadNamespace('ombMissingDepNs', lib.loc = c(LIB, .libPaths()))",
    "ombOnLoadFails": "loadNamespace('ombOnLoadFails', lib.loc = LIB)",
}

SCENARIOS = ["missing", "ombMissingDep", "ombMissingDepNs", "ombOldDep", "ombOnLoadFails", "ombSysReqs", "suggests_call",
             "abort_classed", "warning_classed", "rjava_bad_java_home"]


def run(scenario, lib):
    env = {**os.environ, "RPY2_CFFI_MODE": os.environ.get("RPY2_CFFI_MODE", "ABI")}
    try:
        p = subprocess.run([sys.executable, "-c", PROBE, lib, scenario], capture_output=True, text=True,
                           timeout=120, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return {"omopbridge": {"timeout_s": 120, "last_output": out[-400:]}}
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    res = {"omopbridge": json.loads(lines[-1][7:]) if lines else {"exit": p.returncode, "stderr": p.stderr[-800:]}}
    if scenario in NATIVE:
        q = subprocess.run(["Rscript", "-e", f"LIB <- commandArgs(TRUE)[1]; tryCatch({NATIVE[scenario]}, error = function(e) "
                            "cat('CLASS:', paste(class(e), collapse = ','), '\\nMESSAGE:', conditionMessage(e), '\\n'))", lib],
                           capture_output=True, text=True, timeout=120)
        res["native_r"] = (q.stdout + q.stderr).strip()[-800:]
    return res


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as lib:
        build_fixtures(lib)
        for s in (sys.argv[1:] or SCENARIOS):
            print(s, json.dumps(run(s, lib), default=str).replace(lib, "<LIB>"), flush=True)
