"""RSession (ADR 0014): independent, persistent R sessions in their own processes.

Covers the CP1 feasibility results as regression tests, plus the CP2 decisions:
- startup, runtime selection and environment checks;
- ownership, references and the session registry;
- error reconstruction and transfer failures;
- precise refusal of parent-registered converters;
- the conversion contract through a session, with explicit session expectations;
- stop, timeouts, faults in the protocol, and process-group cleanup;
- Ctrl-C (D1), live output (D2) and bounded logs (D3);
- parent death (the always-on watchdog) and interpreter exit;
- DuckDB, and PostgreSQL when a disposable server is configured.

Destructive cases (crashes, kills, SIGINT, parent death) run in disposable subprocesses.
Timings are asserted only as generous bounds; they are not performance claims.
"""
import gc
import json
import os
import pathlib
import pickle
import signal
import subprocess
import sys
import textwrap
import threading
import time
import warnings

import pytest

import omopbridge as ob
import omopbridge.session as S
from omopbridge import RSession, RSessionError

ROOT = pathlib.Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "posix", reason="RSession needs POSIX process groups")


# -- helpers ---------------------------------------------------------------------------------
PRELUDE = textwrap.dedent('''
    import gc, json, os, signal, subprocess, sys, threading, time, warnings
    import omopbridge as ob, omopbridge.session as S
    S._TESTING = True
    def group(pgid):
        out = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,stat="], capture_output=True, text=True).stdout
        return [int(l.split()[0]) for l in out.splitlines()
                if len(l.split()) >= 3 and int(l.split()[1]) == pgid and not l.split()[2].startswith("Z")]
    TIMERS = []
    def sigint(after, n=1, gap=0.5):
        def f():
            for _ in range(n):
                os.kill(os.getpid(), signal.SIGINT); time.sleep(gap)
        t = threading.Timer(after, f); t.start(); TIMERS.append(t)
    def attempt(fn):
        t0 = time.monotonic()
        try:
            try:
                value = fn(); out = {"outcome": "returned", "value": repr(value)[:80]}
            finally:
                for t in TIMERS:
                    t.join()                       # a late signal lands inside this try
                TIMERS.clear(); time.sleep(0.05)
        except KeyboardInterrupt as e:
            out = {"outcome": "KeyboardInterrupt", "message": str(e)}
        except BaseException as e:
            out = {"outcome": type(e).__name__, "message": str(e)[:200], "cause": getattr(e, "cause", None)}
        out["seconds"] = round(time.monotonic() - t0, 2)
        return out
    def after(s):
        out = {"kept": s.is_running(), "cause": s.info()["cause"]}
        if out["kept"]:
            out["in_sync"] = s.r.eval("paste('in', 'sync')") == "in sync"
        pgid = s.info()["pgid"]
        out["stopped"] = s.stop(); time.sleep(0.2)
        out["group_left"] = len(group(pgid))
        return out
    def done(obj):
        print("RESULT " + json.dumps(obj, default=repr))
''')


# A shell starts background jobs with Ctrl-C ignored, and children inherit that; start as a
# terminal or notebook Python does, so these tests do not depend on how the suite was launched.
SIGINT_AS_IN_A_TERMINAL = "import signal as _s; _s.signal(_s.SIGINT, _s.default_int_handler)\n"


def run_py(code, timeout=300, env=None):
    """Run code in a fresh interpreter; return the 'RESULT {json}' it printed."""
    p = subprocess.run([sys.executable, "-c", SIGINT_AS_IN_A_TERMINAL + PRELUDE + textwrap.dedent(code)], capture_output=True, text=True,
                       timeout=timeout, cwd=str(ROOT), env=env or dict(os.environ), stdin=subprocess.DEVNULL)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, f"no result (exit {p.returncode}):\n{p.stderr[-3000:]}"
    return json.loads(lines[-1][7:])


def group_alive(pgid):
    out = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,stat="], capture_output=True, text=True).stdout
    return [int(l.split()[0]) for l in out.splitlines()
            if len(l.split()) >= 3 and int(l.split()[1]) == pgid and not l.split()[2].startswith("Z")]


@pytest.fixture
def testing(monkeypatch):
    monkeypatch.setattr(S, "_TESTING", True)


@pytest.fixture(scope="module")
def omb():
    """One shared session for the functional tests (with OMOPBridge's test hooks)."""
    S._TESTING = True
    try:
        s = RSession()
    finally:
        S._TESTING = False
    yield s
    s.stop()


def registry(s):
    gc.collect()
    s.r._test("registry")                        # sends pending releases
    return s.r._test("registry")


# -- startup and runtime selection ---------------------------------------------------------
def test_creating_a_session_never_starts_r_in_this_process():
    res = run_py('''
        s = ob.RSession()
        base = s.import_package("base")
        done({"rpy2_loaded": any(m.startswith("rpy2") for m in sys.modules),
              "embedded_r": __import__("omopbridge.runtime").runtime._RUNTIME is not None,
              "value": base.paste("a", "b"), "info": {k: s.info()[k] for k in ("state", "r_version", "python")},
              "stopped": s.stop()})
    ''')
    assert res["rpy2_loaded"] is False and res["embedded_r"] is False
    assert res["value"] == "a b" and res["info"]["state"] == "ready" and res["stopped"] is True


def test_notebook_pattern_without_a_with_block(omb):
    """Create once, use across 'cells', state persists; stop() is idempotent and final."""
    s = RSession()
    pid = s.info()["pid"]
    s.r.eval("counter <- 0")
    for _ in range(3):                              # three later cells
        s.r.eval("counter <- counter + 1")
    assert s.r.eval("counter") == 3.0
    stats = s.import_package("stats")
    fit = stats.lm(s.r.formula("dist ~ speed"), data=s.r.eval("cars", convert="preserve"))
    assert fit.classes == ("lm",)
    assert omb.r.eval("exists('counter')") is False        # sessions are independent
    assert s.stop() is True and s.stop() is True
    assert not s.is_running() and s.info()["state"] == "stopped"
    for use in (lambda: s.r.eval("1"), lambda: stats.median([1, 2]), lambda: fit.to_python(), lambda: str(fit)):
        with pytest.raises(RSessionError, match="stopped") as e:
            use()
        assert e.value.cause == "stopped"
    assert not group_alive(pid)


def test_context_manager_is_an_optional_convenience():
    with RSession() as s:
        assert s.import_package("base").nchar("abc") == 3
        pid = s.info()["pid"]
    assert not s.is_running() and not group_alive(pid)


def test_runtime_selection_errors_come_before_launch(tmp_path):
    from omopbridge.exceptions import RuntimeSelectionError
    with pytest.raises(RuntimeSelectionError, match="not an R installation"):
        RSession(r_home=str(tmp_path))
    real_home = subprocess.run(["R", "RHOME"], capture_output=True, text=True, check=True).stdout.strip()
    env = ob.Environment(path=tmp_path / "env", r_home=real_home)
    with pytest.raises(RuntimeSelectionError, match="is bound to R at"):
        RSession(env, r_home=str(tmp_path))
    for bad in ({"call_timeout": 0}, {"call_timeout": -1}, {"startup_timeout": 0}, {"call_timeout": True}):
        with pytest.raises(ValueError, match="positive number"):
            RSession(**bad)


def test_parent_r_and_environment_are_inherited():
    res = run_py('''
        rt = ob.configure()
        s = ob.RSession()
        done({"parent": rt.r_home, "child": s.info()["r_home"], "stop": s.stop()})
    ''')
    assert os.path.realpath(res["parent"]) == os.path.realpath(res["child"])


@pytest.mark.parametrize("fault,cause", [("startup_crash", "process_exit"), ("startup_hang", "startup_timeout")])
def test_failed_startup_leaves_no_process(monkeypatch, fault, cause):
    monkeypatch.setattr(S, "_TESTING", True)
    monkeypatch.setattr(S, "_FAULT", fault)
    before = set(_children())
    with pytest.raises(RSessionError) as e:
        RSession(startup_timeout=4)
    assert e.value.stage == "startup" and e.value.cause == cause and e.value.cleanup_ok is True
    if fault == "startup_crash":
        assert e.value.signal == "SIGSEGV" and e.value.exit_code == -signal.SIGSEGV
    time.sleep(0.2)
    assert set(_children()) <= before


def test_startup_warning_as_error_leaves_no_process(monkeypatch):
    monkeypatch.setattr(S, "_TESTING", True)
    monkeypatch.setattr(S, "_FAULT", "startup_warning")
    before = set(_children())
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(RuntimeWarning, match="injected startup warning"):
            RSession()
    time.sleep(0.2)
    assert set(_children()) <= before


def test_a_different_python_environment_is_refused(monkeypatch):
    real = S._child.versions
    monkeypatch.setattr(S._child, "versions", lambda: {**real(), "numpy": "0.0-different"})
    with pytest.raises(RSessionError, match="Python environment differs") as e:
        RSession()
    assert e.value.cause == "environment_mismatch" and e.value.cleanup_ok is True


def test_fault_hooks_cannot_be_enabled_from_the_environment(monkeypatch):
    monkeypatch.setenv("OMB_PROTO_FAULT", "startup_crash")
    with RSession() as s:
        with pytest.raises(ValueError, match="unknown RSession operation"):
            s.r._test("registry")


def _children():
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True).stdout
    return [int(l.split()[0]) for l in out.splitlines() if len(l.split()) >= 3
            and int(l.split()[1]) == os.getpid() and os.path.basename(l.split(None, 2)[2]) != "ps"]


# -- ownership and references -----------------------------------------------------------------
def test_ownership_is_explicit(omb):
    from omopbridge.exceptions import InvalidHandleError
    base = omb.import_package("base")
    local = ob.r.eval("1:3", convert="preserve")
    remote = omb.r.eval("1:3", convert="preserve")
    with pytest.raises(InvalidHandleError, match="embedded R of this process, not to the RSession"):
        base.length(local)
    with pytest.raises(InvalidHandleError, match="belongs to RSession pid"):
        ob.import_package("base").length(remote)
    with pytest.raises(InvalidHandleError, match="belongs to RSession pid"):
        ob.r.expr("length(x)", x=remote)
    with RSession() as other:
        with pytest.raises(InvalidHandleError, match="another RSession"):
            other.import_package("base").length(remote)
        with pytest.raises(InvalidHandleError, match="another RSession"):
            other.import_package("base").length([1, {"nested": remote}])
    with pytest.raises(TypeError, match="cannot be pickled"):
        pickle.dumps(remote)
    with pytest.raises(RSessionError, match="no local rpy2 object"):
        remote.native
    assert not isinstance(remote, ob.RObject)                 # documented (ADR 0014)
    assert base.length(remote) == 3


def test_repeated_and_nested_references(omb):
    np = pytest.importorskip("numpy")
    base = omb.import_package("base")
    a, b = omb.r.eval("local({e <- new.env(); list(e, e)})", convert="preserve").to_python()
    assert a._id != b._id and base.identical(a, b) is True
    holder = omb.r.eval("local({e <- new.env(); list(e)})", convert="preserve")
    assert base.identical(holder[0], holder[0]) is True       # one id per transmission
    gen = omb.r.eval("R6::R6Class('C', public = list(n = 0, inc = function() { self$n <- self$n + 1; "
                     "invisible(self) }))", convert="preserve")
    obj = gen["new"]()
    aliases = base.list(obj, obj)
    aliases[0]["inc"](); aliases[0]["inc"]()
    assert aliases[1]["n"].to_python() == 2.0 and obj["n"].to_python() == 2.0
    del aliases
    gc.collect()
    assert obj["n"].to_python() == 2.0
    df = omb.r.eval("tibble::tibble(id = 1:2, m = list(lm(dist ~ speed, cars), lm(dist ~ 1, cars)))",
                    convert="preserve").to_pandas()
    assert str(df["m"].dtype) == "object" and df["m"][0].classes == ("lm",)
    nested = omb.r.eval("list(a = 1L, fit = lm(dist ~ speed, cars), inner = list(f = y ~ x))").to_python()
    assert nested["fit"].classes == ("lm",) and nested["inner"]["f"].classes == ("formula",)
    arr = np.empty(2, dtype=object)
    arr[0], arr[1] = nested["fit"], df["m"][1]
    assert base.length(arr) == 2
    pd = pytest.importorskip("pandas")
    with pytest.raises(ob.ConversionError):                     # as embedded
        base.length(pd.DataFrame({"m": [nested["fit"]]}))


def test_registry_releases_and_failed_transfers(testing):
    with RSession() as s:
        base = s.import_package("base")
        start = registry(s)["size"]
        held = [s.r.eval("new.env()", convert="preserve") for _ in range(200)]
        assert registry(s)["size"] == start + 200 and s.info()["live_proxies"] >= 200
        del held
        assert registry(s)["size"] == start
        with pytest.raises(RSessionError, match="could not be transferred") as e:
            s.r._test("bad_result")                           # child-side pickling failure
        assert e.value.cause == "transfer" and registry(s)["size"] == start
        with pytest.raises(RSessionError, match="could not be rebuilt") as e:
            s.r._test("child_only")                           # parent-side unpickling failure
        assert e.value.cause == "transfer" and registry(s)["size"] == start
        with pytest.raises(RSessionError, match="cannot be sent") as e:
            base.identity(lambda x: x)                       # an argument that cannot travel
        assert e.value.cause == "transfer"
        base.eval(s.r.expr("1"))                              # cache base.eval first
        start = registry(s)["size"]
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(ob.RWarning, match="w-as-error"):
                base.eval(s.r.expr("{warning('w-as-error'); lm(dist ~ speed, cars)}"))
        assert registry(s)["size"] == start
        assert base.paste("still", "in", "sync") == "still in sync"
        assert s.is_running()


# -- errors -----------------------------------------------------------------------------------------
def test_errors_are_rebuilt_like_embedded(omb, testing):
    base = omb.import_package("base")
    with pytest.raises(ob.RExecutionError, match="plain failure") as e:
        base.stop("plain failure")
    assert e.value.r_classes == ("simpleError", "error", "condition") and e.value.function == "base::stop"
    rlang = omb.import_package("rlang")
    with pytest.raises(ob.RExecutionError) as e:
        rlang.abort("outer", parent=base.simpleError("inner cause"))
    assert "rlang_error" in e.value.r_classes and e.value.r_cause["message"] == "inner cause"
    x = omb.r.eval("list(a = 1)", convert="preserve")
    with pytest.raises(KeyError):
        x["nope"]
    with pytest.raises(IndexError):
        x[5]
    with pytest.raises(ob.PackageNotFoundError) as e:
        omb.import_package("notAPackageAtAll")
    assert e.value.name == "notAPackageAtAll"
    with pytest.raises(ob.PackageVerificationError) as e:
        omb.import_package("splines", verify="stop('smoke failed')")
    assert e.value.outcome == "error" and "smoke failed" in e.value.r_message and e.value.name == "splines"
    with pytest.raises(TypeError, match="takes no environment="):
        omb.import_package("stats", environment=None)
    with pytest.raises(RSessionError, match="CustomChildError: injected") as e:
        omb.r._test("custom_error")
    assert e.value.cause == "remote_exception" and e.value.remote_type.endswith("CustomChildError")
    assert "Traceback" in e.value.remote_traceback


# -- converters ------------------------------------------------------------------------------------
def test_parent_converters_are_refused_precisely_and_restored(omb, testing):
    import decimal
    base = omb.import_package("base")
    undo = ob.register_converter(python_type=decimal.Decimal, to_r=lambda d: str(d))
    try:
        with pytest.raises(ob.ConversionError, match="converters do not apply inside an RSession"):
            base.identity(decimal.Decimal("1.5"))
        assert base.paste("unrelated", "call") == "unrelated call"
    finally:
        undo()
    with pytest.raises(ob.ConversionError, match="No conversion"):     # as without a converter
        base.identity(decimal.Decimal("1.5"))
    fit = omb.r.eval("list(fit = lm(dist ~ speed, cars))", convert="preserve")
    undo = ob.register_converter(r_class="lm", to_python=lambda o: "LM")   # registered after startup
    try:
        assert omb.r.eval("lm(dist ~ speed, cars)").classes == ("lm",)     # automatic: kept, as embedded
        with pytest.raises(ob.ConversionError, match="registered in the parent process"):
            fit.to_python()
        assert omb.r._test("registry")["r_converters"] == []             # restored after a failure
        assert base.nchar("ok") == 2
        assert omb.r._test("registry")["r_converters"] == []             # and after a success
        local = ob.r.eval("list(fit = lm(dist ~ speed, cars))", convert="preserve")
        assert local.to_python() == {"fit": "LM"}                        # embedded precedence unchanged
    finally:
        undo()
    assert fit.to_python()["fit"].classes == ("lm",)                      # unregistered: converts again


# -- the conversion contract through a session ------------------------------------------------------
# Session-specific expectations. The embedded contract (tests/test_conversion_contract.py) is
# unchanged and stays the authority for value semantics.
ISINSTANCE_ROBJECT = {                   # assert isinstance(x, RObject): proxies are not RObjects
    "attributes", "character-bytes-encoding", "database-objects", "difftime", "functions",
    "interface-convert-modes", "list-of-preserved-objects", "named-vector", "s3-s4-r6-extptr",
    "sparse-matrix"}
REFUSED_IN_SESSION = {"interface-register-converter"}    # parent converters are refused, by design


def _contract_through(s, robject_is_session_object):
    import conversion_contract as contract
    from conftest import r_missing_packages

    class Adapter:
        import_package = staticmethod(s.import_package)
        r = s.r
        if robject_is_session_object:
            RObject = S._SessionObject                     # "a preserved, session-owned R object"

        def __getattr__(self, name):
            return getattr(ob, name)

    adapter = Adapter()
    original = contract._om
    contract._om = lambda: adapter
    outcomes = {}
    try:
        for case in contract.CASES:
            if case.status == contract.NOT_VALIDATED:
                outcomes[case.id] = ("not validated", None)
                continue
            if case.requires and r_missing_packages(case.requires):
                outcomes[case.id] = ("skipped", "R packages missing")
                continue
            try:
                case.check()
                outcomes[case.id] = ("passed", None)
            except Exception as exc:
                outcomes[case.id] = ("failed", f"{type(exc).__name__}: {exc}"[:300])
    finally:
        contract._om = original
    return outcomes


def test_conversion_contract_through_a_session():
    with RSession() as s:
        raw = _contract_through(s, robject_is_session_object=False)
        aware = _contract_through(s, robject_is_session_object=True)
    failed = lambda o: {k for k, (outcome, _) in o.items() if outcome == "failed"}
    skipped = {k for k, (outcome, _) in raw.items() if outcome == "skipped"}
    # Raw (contract unmodified): exactly the isinstance assertions and the intended refusal.
    assert failed(raw) == (ISINSTANCE_ROBJECT | REFUSED_IN_SESSION) - skipped, {k: raw[k] for k in failed(raw)}
    for case in ISINSTANCE_ROBJECT - skipped:
        assert raw[case][1].startswith("AssertionError"), raw[case]
    # Session-aware: everything passes except the intended refusal, which fails as designed.
    assert failed(aware) == REFUSED_IN_SESSION - skipped, {k: aware[k] for k in failed(aware)}
    for case in REFUSED_IN_SESSION - skipped:
        assert "converters do not apply inside an RSession" in aware[case][1]


# -- stop, timeouts, protocol faults ------------------------------------------------------------------
def _blocked(fn, box):
    t0 = time.monotonic()
    try:
        box["value"] = fn()
    except BaseException as e:
        box["error"] = e
    box["seconds"] = time.monotonic() - t0


@pytest.mark.parametrize("code", ["Sys.sleep(60)", "{x <- 0; for (i in 1:1e10) x <- x + 1; x}",
                                  "parallel::mclapply(1:4, function(i) Sys.sleep(60), mc.cores = 4)"])
def test_stop_during_a_call_ends_everything_promptly(code):
    s = RSession()
    pgid = s.info()["pgid"]
    boxes = [{} for _ in range(3)]                          # one running call, two queued callers
    threads = [threading.Thread(target=_blocked, args=(lambda: s.r.eval(code), b)) for b in boxes]
    for t in threads:
        t.start()
        time.sleep(0.05)
    time.sleep(2.0)
    t0 = time.monotonic()
    lat = []
    for _ in range(20):                                     # lifecycle calls never wait
        a = time.monotonic(); s.info(); s.is_running(); s.logs(); lat.append(time.monotonic() - a)
    assert max(lat) < 0.5
    assert s.stop() is True
    for t in threads:
        t.join(15)
    assert time.monotonic() - t0 < 10
    for b in boxes:
        assert isinstance(b["error"], RSessionError) and b["error"].cause == "stopped"
    assert not group_alive(pgid)


def test_call_timeout_ends_the_session_and_excludes_waiting_for_the_lock():
    s = RSession(call_timeout=2.0)
    with pytest.raises(RSessionError, match="call_timeout=2.0") as e:
        s.r.eval("Sys.sleep(30)")
    assert e.value.cause == "call_timeout" and e.value.cleanup_ok is True and not s.is_running()
    with pytest.raises(RSessionError, match="call_timeout"):
        s.r.eval("1")
    s = RSession(call_timeout=3.0)
    first, second = {}, {}
    t1 = threading.Thread(target=_blocked, args=(lambda: s.r.eval("{Sys.sleep(2); 1}"), first))
    t2 = threading.Thread(target=_blocked, args=(lambda: s.r.eval("{Sys.sleep(2); 2}"), second))
    t1.start(); time.sleep(0.1); t2.start(); t1.join(); t2.join()
    assert first["value"] == 1.0 and second["value"] == 2.0 and second["seconds"] > 3.0
    s.stop()


@pytest.mark.parametrize("fault,expect", [("stall_reading", "call_timeout"), ("partial_then_hang", "call_timeout"),
                                          ("trickle", "call_timeout"), ("partial_then_crash", "process_exit")])
def test_protocol_faults_cannot_defeat_timeouts(testing, fault, expect):
    np = pytest.importorskip("numpy")
    s = RSession(call_timeout=None if fault == "partial_then_crash" else 2.5)
    pgid = s.info()["pgid"]
    t0 = time.monotonic()
    with pytest.raises(RSessionError) as e:
        if fault == "stall_reading":
            s.r._test("stall_reading")
            s.import_package("base").length(np.arange(30_000_000, dtype="float64"))   # blocks in write()
        else:
            s.r._test(fault)
    assert e.value.cause == expect and time.monotonic() - t0 < 8
    if fault == "partial_then_crash":
        assert e.value.signal == "SIGSEGV" and e.value.exit_code == -signal.SIGSEGV
    assert not group_alive(pgid)


def test_stop_releases_a_caller_blocked_in_write(testing):
    np = pytest.importorskip("numpy")
    s = RSession()
    base = s.import_package("base")
    s.r._test("stall_reading")
    box = {}
    t = threading.Thread(target=_blocked, args=(lambda: base.length(np.arange(30_000_000, dtype="float64")), box))
    t.start(); time.sleep(1.0)
    s.stop(); t.join(10)
    assert isinstance(box["error"], RSessionError) and box["error"].cause == "stopped"


def test_concurrent_sessions_and_concurrent_stops():
    from concurrent.futures import ThreadPoolExecutor
    a, b = RSession(), RSession()
    t0 = time.monotonic()
    with ThreadPoolExecutor(2) as ex:
        pids = list(ex.map(lambda s: s.r.eval("{Sys.sleep(2); Sys.getpid()}"), (a, b)))
    assert time.monotonic() - t0 < 3.8 and len(set(pids)) == 2      # in parallel
    results = []
    threads = [threading.Thread(target=lambda: results.append(a.stop())) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [True] * 5
    b.stop()


def test_two_versions_of_a_package_in_parallel(tmp_path):
    libs = []
    for version in ("1.0", "2.0"):
        lib = tmp_path / f"lib{version}"
        _build_toy(lib, version)
        libs.append(str(lib))
    sessions = [RSession(), RSession()]
    from concurrent.futures import ThreadPoolExecutor
    toys = [s.import_package("ombtoy", lib_loc=[lib]) for s, lib in zip(sessions, libs)]
    t0 = time.monotonic()
    with ThreadPoolExecutor(2) as ex:
        got = list(ex.map(lambda t: t.toy_version(), toys))
    assert got == ["1.0", "2.0"] and [t.version for t in toys] == ["1.0", "2.0"]
    assert time.monotonic() - t0 < 3.8
    for s in sessions:
        s.stop()


def _build_toy(lib, version):
    src = lib.parent / f"src{version}" / "ombtoy"
    (src / "R").mkdir(parents=True)
    (src / "DESCRIPTION").write_text(f"Package: ombtoy\nVersion: {version}\nTitle: Toy\nDescription: Toy.\n"
                                     "License: MIT\nAuthor: Test\nMaintainer: Test <test@example.com>\n")
    (src / "NAMESPACE").write_text("export(toy_version)\n")
    (src / "R" / "toy.R").write_text(f"toy_version <- function() {{ Sys.sleep(1.5); '{version}' }}\n")
    lib.mkdir(parents=True)
    subprocess.run(["R", "CMD", "INSTALL", f"--library={lib}", str(src)], check=True, capture_output=True)


# -- D1: Ctrl-C ------------------------------------------------------------------------------------
INTERRUPTS = {
    # name: (setup + call, expected: "kept" or "ended", extra checks)
    "sys_sleep": ("r = attempt(lambda: s.r.eval('Sys.sleep(30)'))", "kept"),
    "cpu_bound_loop": ("r = attempt(lambda: s.r.eval('{x <- 0; for (i in 1:1e10) x <- x + 1; x}'))", "kept"),
    "r_handler_returns": ("r = attempt(lambda: s.r.eval('tryCatch(Sys.sleep(30), interrupt = function(e) \"caught\")'))",
                          "kept"),
    "on_exit_runs": ("r = attempt(lambda: s.r.eval('(function() { on.exit(assign(\"cleaned\", TRUE, globalenv())); "
                     "Sys.sleep(30) })()')); r['on_exit'] = s.r.eval('exists(\"cleaned\")') if s.is_running() else None",
                     "kept"),
    "r_ignores_interrupt": ("r = attempt(lambda: s.r.eval('{for (i in 1:60) tryCatch(Sys.sleep(1), "
                            "interrupt = function(e) NULL); 1}'))", "ended"),
    "second_interrupt": ("TIMERS.pop().cancel(); sigint(1, n=2, gap=0.5); r = attempt(lambda: s.r.eval("
                         "'{for (i in 1:60) tryCatch(Sys.sleep(1), interrupt = function(e) NULL); 1}'))", "ended"),
    "parallel_descendants": ("pg = s.info()['pgid']; TIMERS.pop().cancel(); sigint(3); "
                             "r = attempt(lambda: s.r.eval('parallel::mclapply(1:4, function(i) Sys.sleep(60), "
                             "mc.cores = 4)')); time.sleep(1); r['group_after'] = len(group(pg))", "kept"),
    "database_query": ("TIMERS.pop().cancel(); DBI = s.import_package('DBI'); con = s.r.eval('DBI::dbConnect(duckdb::duckdb())', "
                       "convert='preserve'); sigint(1.0); r = attempt(lambda: DBI.dbGetQuery(con, "
                       "'select sum(i * i) from range(30000000000) t(i)')); "
                       "r['db_usable'] = int(DBI.dbGetQuery(con, 'select 42 as x').to_pandas()['x'][0]) "
                       "if s.is_running() else None", "kept"),
    "persistent_state_mutation": ("g = s.r.eval('R6::R6Class(\"C\", public = list(n = 0, slow = function() { "
                                  "self$n <- self$n + 1; options(omb_touched = TRUE); Sys.sleep(30); "
                                  "self$n <- self$n + 1 }))', convert='preserve'); o = g['new'](); "
                                  "r = attempt(lambda: o['slow']()); r['n'] = o['n'].to_python(); "
                                  "r['option'] = s.r.eval('getOption(\"omb_touched\")')", "kept"),
    "during_request_transmission": ("import numpy as np; big = np.arange(80_000_000, dtype='float64'); "
                                    "TIMERS.pop().cancel(); sigint(0.4); "
                                    "r = attempt(lambda: s.import_package('base').length(big))", "kept"),
    "child_not_reading": ("import numpy as np; big = np.arange(30_000_000, dtype='float64'); "
                          "s.r._test('stall_reading'); r = attempt(lambda: s.import_package('base').length(big))",
                          "ended"),
    "during_response_transmission": ("TIMERS.pop().cancel(); sigint(1.2); "
                                     "r = attempt(lambda: s.r.eval('{x <- runif(1e7); x}'))", None),
}


@pytest.mark.parametrize("name", sorted(INTERRUPTS))
def test_ctrl_c_interrupts_r_and_keeps_the_session_only_when_safe(name):
    if name == "database_query":
        from conftest import require_r_packages
        require_r_packages("DBI", "duckdb")
    code, expected = INTERRUPTS[name]
    res = run_py(f'''
        s = ob.RSession(); s.r.eval("1")
        sigint(1.0)
        {code}
        done({{"r": r, "after": after(s)}})
    ''')
    r, a = res["r"], res["after"]
    assert r["outcome"] == "KeyboardInterrupt", r
    assert a["group_left"] == 0 and a["stopped"] is True
    if expected == "kept" or (expected is None and a["kept"]):
        assert a["kept"] and a["in_sync"], (r, a)
        assert "was kept" in r["message"] or r["message"] == "", r
    else:
        assert expected in ("ended", None) and not a["kept"] and a["cause"] == "interrupted", (r, a)
        assert "was ended" in r["message"]
    if name == "on_exit_runs":
        assert r["on_exit"] is True
    if name == "parallel_descendants":
        assert r["group_after"] == 1                         # mclapply's workers were stopped
    if name == "database_query":
        assert r["db_usable"] == 42
    if name == "persistent_state_mutation":
        assert r["n"] == 1.0 and r["option"] is True         # partial effects remain: no rollback
    if name in ("r_ignores_interrupt", "child_not_reading"):
        assert r["seconds"] < 6
    if name == "second_interrupt":
        assert r["seconds"] < 2.9                            # before the grace period ends


def test_ctrl_c_near_completion_never_desynchronises():
    res = run_py('''
        import random
        random.seed(7)
        s = ob.RSession(); s.r.eval("1")
        out = []
        for i in range(24):
            if not s.is_running():
                s = ob.RSession()
            sigint(random.uniform(0.15, 0.30))
            r = attempt(lambda: s.r.eval(f"{{Sys.sleep(0.2); {i}}}"))
            kept = s.is_running()
            out.append([r["outcome"], kept, s.r.eval(f"{i} + 1000") == i + 1000 if kept else None])
        s.stop()
        done(out)
    ''', timeout=600)
    for outcome, kept, in_sync in res:
        assert outcome in ("KeyboardInterrupt", "returned")
        assert (not kept) or in_sync is True, res


def test_ctrl_c_before_anything_is_sent_keeps_the_session():
    res = run_py('''
        s = ob.RSession(); base = s.import_package("base")
        big = [str(i) for i in range(30_000_000)]          # slow to pickle, outside the request
        TIMERS.clear(); sigint(0.3)
        r = attempt(lambda: base.length(big))
        done({"r": r, "after": after(s)})
    ''')
    assert res["r"]["outcome"] == "KeyboardInterrupt" and res["after"]["kept"] and res["after"]["in_sync"]


# -- D2 and D3: output and logs ----------------------------------------------------------------------
def test_live_output_is_shown_once_and_bounded(capsys):
    with RSession() as s:
        capsys.readouterr()
        s.r.eval("{cat('hello from R\\n'); message('a message'); 1}")
        s.r.eval("1")
        out = capsys.readouterr().out
        assert out.count("hello from R") == 1 and out.count("a message") == 1
        s.r.eval("{for (i in 1:40) cat(strrep('x', 1e5), '\\n'); cat('the end\\n'); 1}")   # ~4 MB
        out = capsys.readouterr().out
        assert "bytes of session output not shown here; see RSession.logs()" in out
        assert len(out) < 3 * S._RELAY_BACKLOG
        assert "the end" in s.logs()


def test_logs_are_bounded_by_default_complete_on_request_and_survive_stop():
    s = RSession()
    s.r.eval("{for (i in 1:30) cat(strrep('y', 1e6), '\\n'); cat('last line\\n'); 1}")    # ~30 MB
    default = s.logs()
    assert default.startswith("[omopbridge: the first ") and "logs(max_bytes=None)" in default.splitlines()[0]
    assert len(default.encode()) <= S._LOG_DEFAULT + 300 and default.rstrip().endswith("last line")
    small = s.logs(max_bytes=1000)
    assert len(small.encode()) < 1300 and small.rstrip().endswith("last line")
    full = s.logs(max_bytes=None)
    assert len(full) > 30_000_000 and not full.startswith("[omopbridge")
    for bad in (0, -5, 1.5, True):
        with pytest.raises(ValueError, match="max_bytes"):
            s.logs(max_bytes=bad)
    s.stop()
    assert "last line" in s.logs()                            # readable after stop()
    log_dir = os.path.dirname(s.info()["log_file"])
    del s
    gc.collect()
    assert not os.path.exists(log_dir)                        # removed with the object


def test_logs_are_redacted(monkeypatch):
    monkeypatch.setenv("GITHUB_PAT", "ghp_secretvalue123")
    with RSession() as s:
        s.r.eval("cat(Sys.getenv('GITHUB_PAT'), 'postgresql://user:pw@host/db\\n')")
        assert "ghp_secretvalue123" not in s.logs() and "user:pw@" not in s.logs()


# -- parent death and interpreter exit --------------------------------------------------------------
PARENT_STATES = {
    "idle": None,
    "busy_r": "{x <- 0; for (i in 1:1e10) x <- x + 1; x}",
    "parallel_descendants": "parallel::mclapply(1:4, function(i) Sys.sleep(120), mc.cores = 4)",
}


@pytest.mark.parametrize("state", sorted(PARENT_STATES))
def test_parent_death_ends_the_session_group(tmp_path, state):
    info = tmp_path / "pid"
    code = PARENT_STATES[state]
    script = PRELUDE + textwrap.dedent(f'''
        s = ob.RSession()
        code = {code!r}
        if code:
            threading.Thread(target=s.r.eval, args=(code,), daemon=True).start()
        time.sleep(2.5)
        open({str(info)!r}, "w").write(str(s.info()["pgid"]))
        time.sleep(600)
    ''')
    p = subprocess.Popen([sys.executable, "-c", script], cwd=str(ROOT), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    _wait_for(lambda: info.exists() and info.read_text())
    pgid = int(info.read_text())
    assert group_alive(pgid)
    p.kill(); p.wait()
    gone = _wait_for(lambda: not group_alive(pgid), timeout=15)
    for pid in group_alive(pgid):
        os.kill(pid, signal.SIGKILL)
    assert gone, f"session group {pgid} outlived its parent"


def test_parent_death_during_startup(tmp_path):
    script = PRELUDE + "s = ob.RSession()\ntime.sleep(600)\n"
    p = subprocess.Popen([sys.executable, "-c", script], cwd=str(ROOT), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    child = _wait_for(lambda: [c for c in _children_of(p.pid)], timeout=30)
    assert child
    p.kill(); p.wait()
    gone = _wait_for(lambda: not any(_alive(c) for c in child), timeout=15)
    for c in child:
        if _alive(c):
            os.killpg(c, signal.SIGKILL)
    assert gone


def _children_of(ppid):
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
    return [int(l.split()[0]) for l in out.splitlines() if len(l.split()) == 2 and int(l.split()[1]) == ppid]


def _alive(pid):
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


def _wait_for(predicate, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    return predicate()


@pytest.mark.parametrize("ending", ["normal_exit", "del_then_gc", "daemon_thread_mid_call"])
def test_interpreter_exit_stops_forgotten_sessions(tmp_path, ending):
    info = tmp_path / "pgid"
    body = {"normal_exit": "pass",
            "del_then_gc": "del s; gc.collect()",
            "daemon_thread_mid_call": "threading.Thread(target=lambda: _quiet(s), daemon=True).start(); time.sleep(0.5)"}
    script = PRELUDE + textwrap.dedent(f'''
        def _quiet(s):
            try:
                s.r.eval("Sys.sleep(60)")
            except Exception:
                pass
        s = ob.RSession(); s.r.eval("1")
        open({str(info)!r}, "w").write(str(s.info()["pgid"]))
        {body[ending]}
    ''')
    p = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT), capture_output=True, timeout=120)
    assert p.returncode == 0, p.stderr[-2000:]
    pgid = int(info.read_text())
    assert _wait_for(lambda: not group_alive(pgid), timeout=10)


# -- databases ----------------------------------------------------------------------------------------
def test_duckdb_ownership_locks_and_laziness(tmp_path):
    from conftest import require_r_packages
    require_r_packages('DBI', 'duckdb')
    db = str(tmp_path / "synthetic.duckdb")
    a, b = RSession(), RSession()
    try:
        for s, n in ((a, 3), (b, 5)):
            DBI = s.import_package("DBI")
            con = s.r.eval("DBI::dbConnect(duckdb::duckdb())", convert="preserve")
            DBI.dbExecute(con, f"create table t as select range as x from range({n})")
            assert DBI.dbGetQuery(con, "select count(*) as n from t").to_pandas()["n"][0] == n
        rw = "function(p, ro) DBI::dbConnect(duckdb::duckdb(), dbdir = p, read_only = ro)"
        wa = a.r.eval(rw, convert="preserve")(db, False)
        a.import_package("DBI").dbExecute(wa, "create table person as select range as person_id, "
                                              "range % 2 as gender from range(1000)")
        with pytest.raises(ob.RExecutionError, match="lock"):
            b.r.eval(rw, convert="preserve")(db, False)
        dplyr = a.import_package("dplyr")
        lazy = dplyr.count(dplyr.tbl(wa, "person"), a.r.expr("gender"))
        assert lazy.is_lazy_table
        with pytest.raises(ob.ConversionError, match="not materialised automatically"):
            lazy.to_pandas()
        assert sorted(dplyr.collect(lazy).to_pandas()["n"].tolist()) == [500, 500]
        a.stop()                                              # the writer's process ends: lock released
        wb = b.r.eval(rw, convert="preserve")(db, False)
        assert "duckdb_connection" in wb.classes
    finally:
        a.stop(); b.stop()


@pytest.mark.database
@pytest.mark.skipif(not os.environ.get("OMOPBRIDGE_POSTGRES_URL"),
                    reason="PostgreSQL NOT VALIDATED: OMOPBRIDGE_POSTGRES_URL is not set (disposable server only)")
def test_postgresql_work_of_an_ended_session_is_rolled_back():
    from db_backends import postgres_env
    env = postgres_env()
    connect_fn = ("function(h, p, u, pw, d) DBI::dbConnect(RPostgres::Postgres(), host = h, port = as.integer(p), "
                  "user = u, password = pw, dbname = d)")

    def connect(s):
        return s.import_package("base").do_call(s.r.eval(connect_fn, convert="preserve"), {
            "h": env["PGHOST"], "p": env["PGPORT"], "u": env["PGUSER"], "pw": env["PGPASSWORD"],
            "d": env["PGDATABASE"]})

    mon = RSession()
    MDBI = mon.import_package("DBI")
    mcon = connect(mon)
    q = lambda sql: MDBI.dbGetQuery(mcon, sql).to_pandas()
    table = f"omb_rsession_{os.getpid()}"
    MDBI.dbExecute(mcon, f"create table {table} (x int)")
    try:
        s = RSession()
        DBI = s.import_package("DBI")
        con = connect(s)
        DBI.dbExecute(con, "set client_connection_check_interval = '1s'")
        DBI.dbExecute(con, "begin")
        DBI.dbExecute(con, f"insert into {table} values (1), (2)")
        DBI.dbExecute(con, "create temp table omb_tmp_rsession (y int)")
        backend = int(DBI.dbGetQuery(con, "select pg_backend_pid() as p").to_pandas()["p"][0])
        box = {}
        t = threading.Thread(target=_blocked, args=(lambda: DBI.dbGetQuery(con, "select pg_sleep(30)"), box))
        t.start(); time.sleep(1.5)
        s.stop(); t.join(10)
        assert _wait_for(lambda: q(f"select count(*) as n from pg_stat_activity where pid = {backend}")["n"][0] == 0,
                         timeout=15)
        assert q(f"select count(*) as n from {table}")["n"][0] == 0                    # rolled back
        assert q("select count(*) as n from pg_class where relname = 'omb_tmp_rsession'")["n"][0] == 0
    finally:
        MDBI.dbExecute(mcon, f"drop table if exists {table}")
        MDBI.dbDisconnect(mcon)
        mon.stop()


# -- regressions found in review --------------------------------------------------------------------
def test_a_forked_copy_cannot_use_or_end_the_session():
    res = run_py('''
        s = ob.RSession(); log = s.info()["log_file"]
        pid = os.fork()
        if pid == 0:
            try:
                s.r.eval("1"); os._exit(3)
            except ob.RSessionError as e:
                ok = "forked copy" in str(e) and s.stop() is False and not s.is_running()
            sys.exit(0 if ok else 4)                # normal exit: atexit and finalizers run
        _, status = os.waitpid(pid, 0)
        done({"child": os.WEXITSTATUS(status), "alive": s.is_running(), "value": s.r.eval("1 + 1"),
              "log": os.path.exists(log), "stop": s.stop()})
    ''')
    assert res == {"child": 0, "alive": True, "value": 2.0, "log": True, "stop": True}


def test_environment_settings_reach_the_session(tmp_path):
    res = run_py(f'''
        env = ob.Environment("study", path={str(tmp_path / "env")!r}, r_version=">= 4.0",
                             repos=["https://user:secret@example.invalid/cran"])
        s = ob.RSession(env)
        args = subprocess.run(["ps", "-o", "args=", "-p", str(s.info()["pid"])], capture_output=True, text=True).stdout
        out = {{"r": s.info()["r_home"] == env.r.home, "env": s.info()["environment"], "lib": s.info()["lib_paths"][0],
               "want": str(env.library), "secret_in_ps": "secret" in args}}
        s.stop()
        try:
            ob.RSession(ob.Environment("old", path={str(tmp_path / "old")!r}, r_version="< 3.0"))
        except ob.RuntimeSelectionError:
            out["old"] = "refused"
        done(out)
    ''')
    assert res["r"] is True and res["env"] == "study" and res["old"] == "refused"
    assert os.path.realpath(res["lib"]) == os.path.realpath(res["want"]) and res["secret_in_ps"] is False


def test_ctrl_c_during_stop_still_ends_the_session():
    res = run_py('''
        s = ob.RSession(); pgid = s.info()["pgid"]
        s.r.eval("reg.finalizer(globalenv(), function(e) Sys.sleep(60), onexit = TRUE)")
        sigint(1.0)
        r = attempt(s.stop)
        done({"r": r["outcome"], "state": s.info()["state"], "left": len(group(pgid)), "again": s.stop()})
    ''')
    assert res == {"r": "KeyboardInterrupt", "state": "stopped", "left": 0, "again": True}


def test_expression_values_may_have_any_name(omb):
    for name in ("name", "code_value", "op", "self_value"):
        assert "5" in str(omb.r.expr(f"x == !!{name}", **{name: 5}))


def test_a_converter_for_a_common_type_only_affects_values_sent_to_r(omb):
    undo = ob.register_converter(python_type=dict, to_r=lambda d: None)
    try:
        base = omb.import_package("base")
        assert base.paste("a", "b") == "a b"
        for value in ({"x": 1}, [{"x": 1}]):
            with pytest.raises(ob.ConversionError, match="do not apply inside an RSession"):
                base.length(value)
        with pytest.raises(ob.ConversionError, match="do not apply inside an RSession"):
            base.length.invoke([{"x": 1}])
    finally:
        undo()


def test_a_call_from_inside_a_call_on_the_same_thread_is_refused(omb):
    omb._owner = threading.get_ident()
    try:
        with pytest.raises(RSessionError, match="already inside one"):
            omb.r.eval("1")
    finally:
        omb._owner = None


# -- notebooks ---------------------------------------------------------------------------------
def _kernel():
    jc = pytest.importorskip("jupyter_client")
    km, kc = jc.manager.start_new_kernel(kernel_name="python3", cwd=str(ROOT / "examples"))
    return km, kc


def _execute(kc, code, timeout=600):
    """Run code in the kernel; return (status, text output, error name)."""
    msg_id = kc.execute(code)
    out, error = [], None
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        msg = kc.get_iopub_msg(timeout=max(1, end - time.monotonic()))
        if msg["parent_header"].get("msg_id") != msg_id:
            continue
        kind, content = msg["msg_type"], msg["content"]
        if kind == "stream":
            out.append(content["text"])
        elif kind in ("execute_result", "display_data"):
            out.append(content["data"].get("text/plain", ""))
        elif kind == "error":
            error = content["ename"]
        elif kind == "status" and content["execution_state"] == "idle":
            return ("error" if error else "ok"), "".join(out), error
    raise TimeoutError(code[:80])


def test_session_notebook_runs_in_a_fresh_kernel():
    km, kc = _kernel()
    try:
        nb = json.loads((ROOT / "examples" / "07_independent_r_sessions.ipynb").read_text())
        outputs = []
        for cell in nb["cells"]:
            if cell["cell_type"] == "code":
                source = "".join(cell["source"])
                status, text, error = _execute(kc, source)
                assert status == "ok", (source, error, text[-2000:])
                outputs.append(text)
        joined = "\n".join(outputs)
        assert "still a query: True" in joined and "belongs to RSession" in joined
        assert "exceeded call_timeout" in joined and "the first session still works: 2.0" in joined
        assert "stopped cleanly: True" in joined
    finally:
        kc.stop_channels()
        km.shutdown_kernel(now=True)


def test_interrupt_kernel_keeps_the_session_and_its_objects():
    km, kc = _kernel()
    try:
        status, _, _ = _execute(kc, "import omopbridge as ob\nomb = ob.RSession()\n"
                                    "omb.r.eval('kept <- 41')\nfit = omb.r.eval('lm(dist ~ speed, cars)')")
        assert status == "ok"
        msg_id = kc.execute("omb.r.eval('{x <- 0; for (i in 1:1e10) x <- x + 1; x}')")
        time.sleep(3)
        km.interrupt_kernel()
        error = None
        while True:
            msg = kc.get_iopub_msg(timeout=60)
            if msg["parent_header"].get("msg_id") != msg_id:
                continue
            if msg["msg_type"] == "error":
                error = msg["content"]["ename"]
            if msg["msg_type"] == "status" and msg["content"]["execution_state"] == "idle":
                break
        assert error == "KeyboardInterrupt"
        status, text, _ = _execute(kc, "print(omb.is_running(), omb.r.eval('kept + 1'), fit.classes)\n"
                                       "print('stopped:', omb.stop())")
        assert status == "ok" and "True 42.0 ('lm',)" in text and "stopped: True" in text, text
    finally:
        kc.stop_channels()
        km.shutdown_kernel(now=True)


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if sys.platform.startswith("linux"):                       # a zombie is not running
        try:
            return open(f"/proc/{pid}/stat").read().split()[2] != "Z"
        except OSError:
            return False
    return True


def test_kernel_cells_repeat_and_a_restart_or_shutdown_ends_the_session_process():
    """A researcher's pattern: one session used across many cells next to the embedded R; restarting
    or shutting down the kernel must not leave the session's R process behind."""
    km, kc = _kernel()
    try:
        status, text, error = _execute(kc, "import omopbridge as ob\ns = ob.RSession()\nprint('PID', s.info()['pid'])")
        assert status == "ok", (error, text)
        first = int(text.split("PID")[1].split()[0])
        for i in range(20):
            status, text, error = _execute(kc, f"print(s.r.eval('{i} + 1'), ob.r.eval('{i} * 2'))")
            assert status == "ok" and text.strip().splitlines()[-1].split() == [f"{i + 1}.0", f"{i * 2}.0"], (i, error, text)
        km.restart_kernel(now=True)
        kc.wait_for_ready(timeout=120)
        deadline = time.monotonic() + 30
        while _pid_alive(first) and time.monotonic() < deadline:
            time.sleep(0.5)
        assert not _pid_alive(first), "the session process outlived the kernel restart"
        status, text, error = _execute(kc, "import omopbridge as ob\ns = ob.RSession()\nprint('PID', s.info()['pid'])")
        assert status == "ok", (error, text)
        second = int(text.split("PID")[1].split()[0])
    finally:
        kc.stop_channels()
        km.shutdown_kernel(now=True)
    deadline = time.monotonic() + 30
    while _pid_alive(second) and time.monotonic() < deadline:
        time.sleep(0.5)
    assert not _pid_alive(second), "the session process outlived the kernel shutdown"
