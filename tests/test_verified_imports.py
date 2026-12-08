"""import_package(..., verify=...): an isolated probe process loads the package first and
classifies ordinary errors, native crashes, timeouts and shutdown hangs; only a passing
package is loaded into the caller's runtime. Ordinary imports start no subprocess.

Fixtures are pure-R packages installed into a temporary Environment. Their failure modes are
generic stand-ins for real ones: a native crash (signal 11, like the rJava JVM SIGBUS), an
exit finalizer that never returns (the mechanism of the reticulate shutdown hang), an
.onLoad error, and a slow smoke test."""
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from test_dependencies import _install, run

FIXTURES = {
    "vOk": {"R": "f <- function() 41 + 1\n"},
    "vErr": {"R": ".onLoad <- function(lib, pkg) stop('backend library could not be initialised')\n"},
    "vCrash": {"R": ".onLoad <- function(lib, pkg) tools::pskill(Sys.getpid(), %dL)\n" % signal.SIGSEGV},
    "vHang": {"R": ".onLoad <- function(lib, pkg) {\n"
                   "  e <- new.env(); assign('.keep', e, envir = topenv())\n"
                   "  reg.finalizer(e, function(x) Sys.sleep(1e5), onexit = TRUE)\n}\n"},
}


@pytest.fixture(scope="module")
def env_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("verify") / "env"
    lib = Path(run(f'out["lib"] = str(ob.Environment(path={str(path)!r}).library)')["lib"])
    for name, spec in FIXTURES.items():
        _install(lib, name, spec)
    return path


ATTEMPT = '''
env = ob.Environment(path=ENV)
def attempt(name, **kw):
    try:
        p = ob.import_package(name, environment=env, **kw)
        return {"loaded": True, "value": p.f() if name == "vOk" else None}
    except ob.PackageVerificationError as e:
        return {"type": type(e).__name__, "outcome": e.outcome, "signal": e.signal, "message": str(e),
                "is_load_error": isinstance(e, ob.PackageLoadError), "r_message": e.r_message,
                "in_main": ob.r.eval(f"'{name}' %in% loadedNamespaces()")}
'''


def go(env_path, body):
    return run(f"ENV = {str(env_path)!r}\n" + ATTEMPT + textwrap.dedent(body))


def test_a_passing_package_is_verified_then_loaded(env_path):
    out = go(env_path, '''
out["plain"] = attempt("vOk", verify=True)
out["smoke"] = attempt("vOk", verify="stopifnot(vOk::f() == 42)")
''')
    assert out["plain"] == {"loaded": True, "value": 42.0}
    assert out["smoke"] == {"loaded": True, "value": 42.0}


def test_ordinary_errors_are_reported_and_the_package_is_not_loaded(env_path):
    out = go(env_path, 'out["e"] = attempt("vErr", verify=True)')["e"]
    assert out["type"] == "PackageVerificationError" and out["is_load_error"]
    assert out["outcome"] == "error" and "backend library could not be initialised" in out["message"]
    assert "NOT loaded into this runtime" in out["message"] and out["in_main"] is False


def test_native_crashes_are_contained_and_named(env_path):
    out = go(env_path, 'out["e"] = attempt("vCrash", verify=True)')["e"]
    assert out["outcome"] == "crashed" and out["signal"] == "SIGSEGV"
    assert "native crash" in out["message"] and out["in_main"] is False     # this process survived


def test_timeouts_are_reported(env_path):
    out = go(env_path, 'out["e"] = attempt("vOk", verify={"smoke": "Sys.sleep(600)", "timeout": 8})')["e"]
    assert out["outcome"] == "timeout" and "within 8 s" in out["message"] and out["in_main"] is False


def test_shutdown_hangs_are_detected(env_path):
    out = go(env_path, 'out["e"] = attempt("vHang", verify={"shutdown_timeout": 5})')["e"]
    assert out["outcome"] == "shutdown_hang" and "could not exit" in out["message"]
    assert out["in_main"] is False


def test_ordinary_imports_start_no_subprocess(env_path):
    out = go(env_path, '''
import subprocess
ob.configure(environment=env)                       # R itself is started (and selected) first
def refuse(*a, **k):
    raise AssertionError("subprocess started during an ordinary import")
subprocess.Popen = subprocess.run = refuse
out["plain"] = attempt("vOk")
''')
    assert out["plain"] == {"loaded": True, "value": 42.0}


def test_doctor_reports_package_health_with_the_same_probe(env_path):
    out = run(f'''
from omopbridge.cli import doctor
rep = doctor(package="vCrash", environment=ob.Environment(path={str(env_path)!r}))
out["checks"] = {{c["check"]: [c["status"], c["detail"]] for c in rep["checks"] if c["check"].startswith("package:")}}
rep = doctor(package="vOk", environment=ob.Environment(path={str(env_path)!r}), smoke="vOk::f()")
out["ok"] = {{c["check"]: c["status"] for c in rep["checks"] if c["check"].startswith("package:")}}
''')
    assert out["checks"]["package:vCrash:dependencies"][0] == "ok"
    assert out["checks"]["package:vCrash:embedded_load"] == ["error", "native crash (SIGSEGV)"]
    assert out["ok"] == {"package:vOk:dependencies": "ok", "package:vOk:embedded_load": "ok"}


def test_verification_cache_distinguishes_smoke_options_and_environment(env_path):
    out = go(env_path, '''
import os
import omopbridge.environment as envmod
calls = []
real = envmod._probe_package
def counting(*a, **k):
    calls.append(k.get("smoke"))
    return real(*a, **k)
envmod._probe_package = counting
rt = ob.configure(environment=env)
rep = rt.dependency_report("vOk")
def v(spec):
    before = len(calls); rt._verify("vOk", None, spec, rep); return len(calls) - before
out["first"] = v(True)
out["same"] = v(True)                                      # cached
out["smoke"] = v("vOk::f()")                               # different smoke test
out["smoke_again"] = v("vOk::f()")
out["timeout"] = v({"timeout": 123})                       # different configuration
os.environ["JAVA_HOME"] = "/nonexistent/jdk-for-cache-test"
out["java_home"] = v(True)                                 # environment changed
''')
    assert out == {"first": 1, "same": 0, "smoke": 1, "smoke_again": 0, "timeout": 1, "java_home": 1}


@pytest.mark.parametrize("case", ["timeout", "shutdown_hang"])
def test_probe_and_its_child_processes_are_cleaned_up(env_path, tmp_path, case):
    pidfile = tmp_path / "child.pid"
    spawn = f'system("sleep 600 & echo $! > {pidfile}")'
    spec = ({"smoke": spawn + "; Sys.sleep(600)", "timeout": 8} if case == "timeout"
            else {"smoke": spawn, "shutdown_timeout": 5})
    name = "vOk" if case == "timeout" else "vHang"
    out = go(env_path, f'out["e"] = attempt({name!r}, verify={spec!r})')["e"]
    assert out["outcome"] == case
    pid = int(pidfile.read_text().strip())
    import time
    for _ in range(50):                                    # the kill is immediate; allow reaping
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(pid, signal.SIGKILL)
        pytest.fail(f"child process {pid} survived the {case} cleanup")
