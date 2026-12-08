"""Dependency-aware import_package(): checks before loading, informative errors, optional
installation of missing required dependencies, lockfile protection, caching, declared system
requirements, and preservation of R condition classes and warnings.

Every scenario runs in a fresh Python process (one embedded R per process) against small
pure-R fixture packages in a temporary library. Broken states (a dependency removed, an
impossible R requirement) are created after installation, as they happen in real libraries.
"""
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from conftest import _write_package

ROOT = Path(__file__).resolve().parents[1]

FIXTURES = {
    "dC": {},
    "dB": {"Imports": "dC", "NAMESPACE": "import(dC)\n"},
    "dA": {"Imports": "dB", "NAMESPACE": "import(dB)\n"},
    "dOld": {"Imports": "rlang (>= 99.0.0)"},
    "dDescOnly": {"Imports": "dC"},                      # declared in DESCRIPTION, not NAMESPACE
    "dOpt": {"Suggests": "ombNotAPackage999"},
    "dSys": {"SystemRequirements": "Java (>= 8), libfoo"},
    "dRver": {},                                          # DESCRIPTION edited after install
    "dOnLoad": {"Imports": "rlang", "R": ".onLoad <- function(lib, pkg) {\n"
                "  warning('setting up')\n"
                "  rlang::abort('backend unavailable', class = 'omb_backend_error',\n"
                "               parent = simpleError('libfoo.so: cannot open shared object file'))\n}\n"},
    "dWarn": {"R": "f <- function() { rlang::warn('old API', class = 'lifecycle_warning_deprecated'); 1 }\n",
              "Imports": "rlang"},
}


def _install(lib, name, spec, extra_libs=()):
    src = Path(lib).parent / "src" / name
    (src / "R").mkdir(parents=True, exist_ok=True)
    fields = {"Package": name, "Version": "0.1.0", "Title": "Fixture", "Description": "Fixture.",
              "License": "MIT", "Author": "Test", "Maintainer": "Test <test@example.com>"}
    fields.update({k: v for k, v in spec.items() if k not in ("R", "NAMESPACE")})
    (src / "DESCRIPTION").write_text("".join(f"{k}: {v}\n" for k, v in fields.items()))
    code = spec.get("R", "f <- function() 1\n")
    (src / "NAMESPACE").write_text(spec.get("NAMESPACE", "") + ("export(f)\n" if "f <-" in code else ""))
    (src / "R" / "code.R").write_text(code)
    env = {**os.environ, "R_LIBS": os.pathsep.join([str(lib), *map(str, extra_libs)])}
    subprocess.run(["R", "CMD", "INSTALL", "--no-test-load", "--no-docs", f"--library={lib}", str(src)],
                   check=True, capture_output=True, env=env)


@pytest.fixture(scope="module")
def deplib(tmp_path_factory):
    root = tmp_path_factory.mktemp("deps")
    lib = root / "lib"
    lib.mkdir()
    for name, spec in FIXTURES.items():
        _install(lib, name, spec)
    shutil.rmtree(lib / "dC")                              # dA -> dB -> dC: dC disappears later
    desc = lib / "dRver" / "DESCRIPTION"
    desc.write_text(desc.read_text() + "Depends: R (>= 99.0)\n")
    return lib


def run(code, **env):
    full = "import json, warnings, omopbridge as ob\nout = {}\n" + textwrap.dedent(code) + \
           "\nprint('RESULT ' + json.dumps(out, default=str))"
    p = subprocess.run([sys.executable, "-c", full], capture_output=True, text=True, cwd=str(ROOT),
                       env={**os.environ, **env}, timeout=900, stdin=subprocess.DEVNULL)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, p.stderr[-3000:]
    return json.loads(lines[-1][7:])


CATCH = '''
def attempt(name, **kw):
    try:
        ob.import_package(name, **kw)
        return {"loaded": True}
    except ob.OMOPBridgeError as e:
        return {"type": type(e).__name__, "message": str(e), "dependency": getattr(e, "dependency", None),
                "path": list(getattr(e, "dependency_path", ())), "issues": list(getattr(e, "issues", ())),
                "r_classes": list(getattr(e, "r_classes", ())), "confirmed": getattr(e, "confirmed_cause", ""),
                "suspected": list(getattr(e, "suspected_causes", ())),
                "sysreq": getattr(e, "system_requirements", {}),
                "is_import_error": isinstance(e, ImportError), "is_load_error": isinstance(e, ob.PackageLoadError)}
'''


def test_dependency_problems_are_detected_before_loading(deplib):
    out = run(CATCH + f'''
for n in ("dA", "dB", "dDescOnly", "dOld", "dRver"):
    out[n] = attempt(n, lib_loc=[{str(deplib)!r}])
out["loaded_after"] = [n for n in ("dA", "dB", "dDescOnly", "dOld", "dRver")
                       if ob.r.eval(f"'{{n}}' %in% loadedNamespaces()")]
''')
    a = out["dA"]
    assert a["type"] == "PackageDependencyError" and a["is_load_error"] and a["is_import_error"]
    assert a["dependency"] == "dC" and a["path"] == ["dA", "dB", "dC"]           # transitive path
    assert "dA -> dB -> dC" in a["message"] and "install=True" in a["message"]
    assert out["dB"]["path"] == ["dB", "dC"]
    # declared only in DESCRIPTION: R itself would load it and fail later, at call time
    assert out["dDescOnly"]["type"] == "PackageDependencyError" and out["dDescOnly"]["dependency"] == "dC"
    old = out["dOld"]
    assert old["issues"][0]["kind"] == "version" and old["issues"][0]["required"] == ">= 99.0.0"
    assert "never upgraded implicitly" in old["message"] and "'rlang'" in old["message"]
    rv = out["dRver"]
    assert rv["issues"][0]["kind"] == "r_version" and "needs R >= 99.0" in rv["message"]
    assert out["loaded_after"] == []                                             # nothing was loaded


def test_optional_build_and_system_requirements_are_reported_not_enforced(deplib):
    out = run(f'''
for n in ("dOpt", "dSys"):
    p = ob.import_package(n, lib_loc=[{str(deplib)!r}])
    info = p.package_info()
    out[n] = {{"deps": info["dependencies"], "sysreq_field": info["description"].get("SystemRequirements")}}
''')
    assert out["dOpt"]["deps"]["optional_missing"] == ["ombNotAPackage999"]
    assert out["dOpt"]["deps"]["issues"] == []
    sys_ = out["dSys"]["deps"]
    assert sys_["system_requirements"] == {"dSys": "Java (>= 8), libfoo"}        # declared, verbatim
    assert out["dSys"]["sysreq_field"] == "Java (>= 8), libfoo"
    assert "satisfied" not in json.dumps(sys_)                                   # never claimed


def test_load_failures_keep_r_conditions_warnings_and_suspected_causes(deplib):
    out = run(CATCH + f'''
with warnings.catch_warnings(record=True) as w:
    warnings.simplefilter("always")
    out["onload"] = attempt("dOnLoad", lib_loc=[{str(deplib)!r}])
    out["load_warnings"] = [[str(x.message), list(x.message.r_classes)] for x in w if issubclass(x.category, ob.RWarning)]
    p = ob.import_package("dWarn", lib_loc=[{str(deplib)!r}])
    w.clear()
    out["value"] = p.f()
    out["call_warnings"] = [[str(x.message), list(x.message.r_classes), x.filename] for x in w]
try:
    ob.r.eval("function() rlang::abort('outer', class = 'omb_custom', parent = simpleError('root'))")()
except ob.RExecutionError as e:
    out["abort"] = {{"classes": list(e.r_classes), "cause": e.r_cause}}
''')
    on = out["onload"]
    assert on["type"] == "PackageLoadError" and "backend unavailable" in on["message"]
    assert "libfoo.so" in on["message"] and on["r_classes"][-1] == "condition"
    assert any("setting up" in m for m, _ in out["load_warnings"])
    assert out["value"] == 1.0
    msg, classes, filename = out["call_warnings"][0]
    assert "old API" in msg and classes[0] == "lifecycle_warning_deprecated"
    assert filename == "<string>"                                                # caller's line
    assert out["abort"]["classes"][:2] == ["omb_custom", "rlang_error"]
    assert out["abort"]["cause"] == {"message": "root", "classes": ["simpleError", "error", "condition"]}


def test_declared_system_requirements_are_suspected_causes_only(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    _install(lib, "dSysFail", {"SystemRequirements": "libbar (>= 2)",
                               "R": ".onLoad <- function(lib, pkg) stop('cannot open libbar')\n"})
    out = run(CATCH + f'out["e"] = attempt("dSysFail", lib_loc=[{str(lib)!r}])')
    e = out["e"]
    assert e["type"] == "PackageLoadError" and e["confirmed"] == ""
    assert e["suspected"] and "libbar (>= 2)" in e["suspected"][0] and "not checked" in e["suspected"][0]
    assert "Possible causes (unverified)" in e["message"]


@pytest.mark.parametrize("policy", [True, "if_missing"])
def test_missing_required_dependencies_are_installed_only_when_allowed(tmp_path, r_sources, policy):
    """needsvdep -> vdep -> vfix (>= 0.2.0): with install=True the existing installer fetches
    vdep and, recursively, vfix from the (file://) repository; with the default policy it
    only explains."""
    scratch, env_path = tmp_path / "scratch", tmp_path / "env"
    scratch.mkdir()
    env_lib = run(f'out["lib"] = str(ob.Environment(path={str(env_path)!r}).library)')["lib"]
    for t in ("vfix_0.2.0", "vdep_1.0.0"):
        subprocess.run(["R", "CMD", "INSTALL", "--no-docs", f"--library={scratch}", str(r_sources["tar"][t])],
                       check=True, capture_output=True)
    _install(Path(env_lib), "needsvdep", {"Imports": "vdep", "NAMESPACE": "import(vdep)\n"}, extra_libs=[scratch])
    stamp = (Path(env_lib) / "needsvdep" / "DESCRIPTION").stat().st_mtime_ns
    out = run(CATCH + f'''
env = ob.Environment(path={str(env_path)!r})
out["never"] = attempt("needsvdep", environment=env)
p = ob.import_package("needsvdep", environment=env, install={policy!r}, repos=[{r_sources["repo"]!r}])
out["installed"] = env.installed()
out["vdep"] = ob.import_package("vdep").vdep_version()
''')
    assert out["never"]["type"] == "PackageDependencyError"
    assert out["never"]["path"] == ["needsvdep", "vdep"] and "install=True" in out["never"]["message"]
    assert out["installed"] == {"needsvdep": "0.1.0", "vdep": "1.0.0", "vfix": "0.2.0"}
    assert out["vdep"] == "1.0.0 using 0.2.0"
    # the requested package was already installed: only its missing dependencies were added
    assert (Path(env_lib) / "needsvdep" / "DESCRIPTION").stat().st_mtime_ns == stamp


def test_lockfile_restored_libraries_are_never_changed(tmp_path):
    env_path = tmp_path / "env"
    env_lib = Path(run(f'out["lib"] = str(ob.Environment(path={str(env_path)!r}).library)')["lib"])
    _install(env_lib, "lC", {})
    _install(env_lib, "lA", {"Imports": "lC", "NAMESPACE": "import(lC)\n"})
    shutil.rmtree(env_lib / "lC")
    from omopbridge.environment import write_provenance
    write_provenance(env_lib, {"lA": {"version": "0.1.0", "source": "local", "restored_from_lock": True}})
    before = sorted(p.name for p in env_lib.iterdir())
    out = run(CATCH + f'out["e"] = attempt("lA", environment=ob.Environment(path={str(env_path)!r}), install=True)')
    assert out["e"]["type"] == "PackageDependencyError" and "restored from a lockfile" in out["e"]["message"]
    assert sorted(p.name for p in env_lib.iterdir()) == before


def test_dependency_checks_are_cached_and_invalidated_when_libraries_change(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    _install(lib, "cC", {})
    _install(lib, "cA", {"Imports": "cC", "NAMESPACE": "import(cC)\n"})
    out = run(f'''
import shutil, time
rt = ob.configure()
first = rt.dependency_report("cA", [{str(lib)!r}])
out["cached"] = rt.dependency_report("cA", [{str(lib)!r}]) is first
shutil.rmtree({str(lib / "cC")!r})
out["after_removal"] = [i["dependency"] for i in rt.dependency_report("cA", [{str(lib)!r}])["issues"]]
''')
    assert out["cached"] is True
    assert out["after_removal"] == ["cC"]


def test_in_place_version_changes_invalidate_the_cache(tmp_path):
    """An upgrade or downgrade in place (same directory, new DESCRIPTION) must not be hidden by
    the cache, even though the library directory itself does not change."""
    lib = tmp_path / "lib"
    lib.mkdir()
    _install(lib, "vC", {})
    _install(lib, "vA", {"Imports": "vC (>= 0.1.0)", "NAMESPACE": "import(vC)\n"})
    desc = lib / "vC" / "DESCRIPTION"
    out = run(f'''
import os, time
rt = ob.configure()
out["before"] = rt.dependency_report("vA", [{str(lib)!r}])["issues"]
lib_mtime = os.stat({str(lib)!r}).st_mtime_ns
text = open({str(desc)!r}).read().replace("Version: 0.1.0", "Version: 0.0.9")
time.sleep(0.01)
open({str(desc)!r}, "w").write(text)                       # downgraded in place
out["lib_dir_unchanged"] = os.stat({str(lib)!r}).st_mtime_ns == lib_mtime
out["after"] = [(i["dependency"], i["installed"]) for i in rt.dependency_report("vA", [{str(lib)!r}])["issues"]]
''')
    assert out["before"] == [] and out["lib_dir_unchanged"] is True
    assert out["after"] == [["vC", "0.0.9"]]


def test_restored_libraries_refuse_implicit_installation_of_the_package_itself(tmp_path, r_sources):
    env_path = tmp_path / "env"
    env_lib = Path(run(f'out["lib"] = str(ob.Environment(path={str(env_path)!r}).library)')["lib"])
    _install(env_lib, "keep", {})
    from omopbridge.environment import write_provenance
    write_provenance(env_lib, {"keep": {"version": "0.1.0", "source": "local", "restored_from_lock": True}})
    out = run(f'''
try:
    ob.import_package("vfix", environment=ob.Environment(path={str(env_path)!r}), install=True,
                      source="local", path={str(r_sources["src"]["vfix_0.2.0"])!r})
    out["result"] = "installed"
except ob.PackageInstallError as e:
    out["result"] = str(e)
''')
    assert "restored from a lockfile" in out["result"]
    assert not (env_lib / "vfix").exists()


def test_system_requirements_are_unknown_not_satisfied(deplib):
    out = run(f'''
info = ob.import_package("dSys", lib_loc=[{str(deplib)!r}]).package_info()["dependencies"]
out["status"] = info["system_requirement_status"]
''')
    assert out["status"] == {"dSys": "unknown"}
