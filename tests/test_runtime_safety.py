"""Runtime safety: the lock boundary, threads, fork, object lifetime and error recovery.

Supported threading model (Runtime docstring): every R interaction made through
OMOPBridge (calls, result conversion, element access, vector construction) is serialised
by one re-entrant process-wide lock shared with rpy2. Threads are serialised, not
parallel. A forked child must not use the parent's R.
"""
import gc
import os
import sys
import threading
import time

import pytest

from omopbridge import ConversionError, RExecutionError, RObject, RuntimeStateError, configure, import_package, r

base = import_package("base")
stats = import_package("stats")


def _blocked_while_locked(fn):
    """Run fn in a thread while this thread holds the R lock. Return (blocked, result)."""
    rt = configure()
    out = {}
    rt.lock.acquire()
    try:
        t = threading.Thread(target=lambda: out.setdefault("value", fn()))
        t.start()
        t.join(0.3)
        blocked = t.is_alive()               # still waiting for the lock
    finally:
        rt.lock.release()
    t.join(30)
    assert not t.is_alive()
    return blocked, out.get("value")


@pytest.mark.parametrize("name, fn", [
    ("to_python", lambda x: x.to_python()),
    ("to_pandas", lambda x: x.to_pandas()),
    ("element access", lambda x: x["b"].to_python()),
    ("r.vector", lambda x: r.vector([1, None, 3], "integer").to_python()),
    ("function call + conversion", lambda x: stats.median([1.0, 2.0, 9.0])),
])
def test_conversion_and_element_access_run_inside_the_r_lock(name, fn):
    x = r.eval("data.frame(a = 1:3, b = c('x', NA, 'z'))", convert="preserve")
    blocked, value = _blocked_while_locked(lambda: fn(x))
    assert blocked, f"{name} touched R while another thread held the R lock"
    assert value is not None


def test_concurrent_calls_and_conversions_give_correct_results():
    expected = {k: v for k, v in r.eval("data.frame(k = 1:200, v = sqrt(1:200))").to_python().items()}
    errors = []

    def worker(seed):
        try:
            for i in range(25):
                df = r.eval("data.frame(k = 1:200, v = sqrt(1:200))", convert="preserve")
                got = df.to_python() if i % 2 else {c: list(s) for c, s in df.to_pandas().items()}
                assert got["k"] == expected["k"] and got["v"] == expected["v"]
                assert stats.median([float(seed), 2.0, 3.0]) == sorted([float(seed), 2.0, 3.0])[1]
                assert df["v"].to_python()[3] == expected["v"][3]
        except Exception as exc:  # collected and reported in the main thread
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(s,)) for s in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not errors, errors[:3]


def test_shared_objects_read_from_several_threads():
    objs = [r.eval(f"list(id = {i}L, xs = seq_len({i}))", convert="preserve") for i in range(1, 21)]
    errors = []

    def reader():
        try:
            for _ in range(10):
                for i, o in enumerate(objs, start=1):
                    xs = o["xs"].to_python()            # element access returns RObject
                    assert o["id"].to_python() == i and (len(xs) if isinstance(xs, list) else 1) == i
                    assert o.names == ["id", "xs"]
        except Exception as exc:
            errors.append(repr(exc))

    threads = [threading.Thread(target=reader) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not errors, errors[:3]


def test_handles_released_while_another_thread_holds_the_lock_are_deferred():
    rt = configure()
    rt.lock.acquire()                         # this thread holds the lock ...
    try:
        # build the object here (we hold the lock, re-entrantly); drop it in another thread
        obj = RObject(rt.backend.ri.IntSexpVector(list(range(1000))), rt)
        box = [obj]
        del obj
        t = threading.Thread(target=lambda: (box.clear(), gc.collect()))
        t.start()
        t.join(30)
        assert len(rt._pending) >= 1           # release deferred, not done without the lock
    finally:
        rt.lock.release()
    stats.median([1.0, 2.0])                   # next session drains the queue under the lock
    assert rt._pending == []


def test_objects_survive_python_and_r_garbage_collection():
    keep = r.eval("setNames(as.numeric(1:5000), paste0('n', 1:5000))", convert="preserve")
    for _ in range(20):                        # churn: allocate and drop many R objects
        tmp = [r.vector(list(range(2000)), "integer") for _ in range(20)]
        del tmp
        gc.collect()
        r.eval("invisible(gc(full = TRUE))")
    values = keep.to_python()
    assert values[:3] == [1.0, 2.0, 3.0] and values[-1] == 5000.0
    assert keep.names[:2] == ["n1", "n2"]


def test_conversion_is_exact_while_other_threads_churn_r_memory():
    big = r.eval("as.numeric(1:200000) / 3", convert="preserve")
    stop = threading.Event()

    def churn():
        while not stop.is_set():
            r.eval("x <- rnorm(5e4); invisible(gc())")
            gc.collect()

    t = threading.Thread(target=churn)
    t.start()
    try:
        for _ in range(3):
            arr = big.to_python(converter="numpy")
            assert len(arr) == 200000 and arr[2] == 1.0 and arr[-1] == 200000 / 3
    finally:
        stop.set()
        t.join(60)


def test_r_errors_release_the_lock_and_the_runtime_recovers():
    rt = configure()
    with pytest.raises(RExecutionError):
        base.stop("deliberate failure")
    with pytest.raises(RExecutionError):
        r.eval("stop('from eval')")
    with pytest.raises(ConversionError):        # an exception raised inside a locked conversion
        r.eval("data.frame(a = 1)", convert="preserve").to_python(converter="numpy")
    acquired = []
    t = threading.Thread(target=lambda: acquired.append(rt.lock.acquire(blocking=False)
                                                        and (rt.lock.release() or True)))
    t.start()
    t.join(10)
    assert acquired == [True], "the R lock was left held after an exception"
    assert stats.median([3.0, 1.0, 2.0]) == 2.0 and base.identity(7) == 7


@pytest.mark.skipif(not hasattr(os, "fork") or sys.platform == "win32", reason="needs os.fork")
def test_forked_child_refuses_r_and_never_releases_inherited_handles():
    inherited = r.eval("1:10", convert="preserve")
    pid = os.fork()
    if pid == 0:                               # child: must not touch the parent's R
        code = 0
        try:
            try:
                base.identity(1)
                code |= 1
            except RuntimeStateError:
                pass
            try:
                inherited.to_python()
                code |= 2
            except RuntimeStateError:
                pass
            del inherited                      # finalizer must not release in the child
            gc.collect()
        except BaseException:
            code |= 4
        os._exit(code)
    _, status = os.waitpid(pid, 0)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, f"child status {status}"
    assert inherited.to_python() == list(range(1, 11))   # parent unaffected


# -- deferred releases: drained on session exit, bounded, never in a forked child ------------
def _hold_lock_in_thread(body=None):
    """Start a thread that holds an outermost session until told to stop."""
    rt = configure()
    started, stop, errors = threading.Event(), threading.Event(), []

    def run():
        try:
            with rt.session():
                started.set()
                stop.wait(30)
                if body:
                    body()
        except Exception as exc:  # recorded for the test
            errors.append(exc)
    t = threading.Thread(target=run)
    t.start()
    assert started.wait(10)
    return t, stop, errors


def test_deferred_releases_are_drained_when_the_outermost_session_exits():
    rt = configure()
    objs = [r.vector(list(range(100)), "integer") for _ in range(25)]
    t, stop, _ = _hold_lock_in_thread()
    del objs                                    # another thread holds the lock: all deferred
    assert len(rt._pending) >= 25
    stop.set()
    t.join(30)
    assert rt._pending == []                    # drained by that session's exit, no new R call


def test_deferred_releases_are_drained_on_an_exceptional_session_exit():
    rt = configure()
    objs = [r.vector([1, 2, 3], "integer") for _ in range(10)]

    def fail():
        raise RuntimeError("deliberate failure inside an R session")
    t, stop, errors = _hold_lock_in_thread(fail)
    del objs
    assert len(rt._pending) >= 10
    stop.set()
    t.join(30)
    assert errors and "deliberate" in str(errors[0])   # the original exception is not masked
    assert rt._pending == []


def test_repeated_concurrent_destruction_does_not_leak_preserved_r_objects():
    from rpy2.rinterface_lib import _rinterface_capi as capi
    rt = configure()
    gc.collect()
    stats.median([1.0, 2.0])
    before = len(capi._R_PRESERVED)

    def churn():
        for _ in range(40):
            batch = [r.vector(list(range(20)), "integer") for _ in range(10)]
            del batch

    threads = [threading.Thread(target=churn) for _ in range(8)]
    for t in threads:
        t.start()
    for _ in range(20):
        assert stats.median([3.0, 1.0, 2.0]) == 2.0
    for t in threads:
        t.join(120)
    gc.collect()
    stats.median([1.0, 2.0])                    # one more session: entry and exit drains
    assert rt._pending == []
    assert len(capi._R_PRESERVED) <= before + 10, (before, len(capi._R_PRESERVED))


def test_sustained_activity_keeps_deferred_handles_bounded():
    rt = configure()
    stop, peak = threading.Event(), [0]

    def busy():                                 # back-to-back short sessions
        while not stop.is_set():
            with rt.session():
                time.sleep(0.002)

    def destroy():
        for _ in range(300):
            x = r.vector([1, 2, 3], "integer")
            del x
            peak[0] = max(peak[0], len(rt._pending))

    a, b = threading.Thread(target=busy), threading.Thread(target=destroy)
    a.start()
    b.start()
    b.join(120)
    stop.set()
    a.join(30)
    assert peak[0] <= 10, f"deferred handles accumulated: peak {peak[0]}"
    assert rt._pending == []


def test_conversion_stays_exact_while_deferred_releases_happen_around_it():
    big = r.eval("seq(0, 1, length.out = 100001)", convert="preserve")
    expected_last = 1.0
    stop = threading.Event()

    def destroy():
        while not stop.is_set():
            batch = [r.vector(list(range(50)), "integer") for _ in range(5)]
            del batch

    workers = [threading.Thread(target=destroy) for _ in range(4)]
    for w in workers:
        w.start()
    try:
        for _ in range(5):
            arr = big.to_python(converter="numpy")
            assert len(arr) == 100001 and arr[0] == 0.0 and arr[-1] == expected_last and arr[50000] == 0.5
    finally:
        stop.set()
        for w in workers:
            w.join(60)


_FORK_SHUTDOWN_SCRIPT = r'''
import gc, os, sys
from omopbridge import r, configure
from rpy2.rinterface_lib import _rinterface_capi as capi
keep = r.eval("1:100", convert="preserve")
objs = [r.vector(list(range(50)), "integer") for _ in range(50)]
raw = keep.rpy2                                   # a raw rpy2 object too
preserved_before = len(capi._R_PRESERVED)
pid = os.fork()
if pid == 0:
    hook = capi._release.__name__ == "_omopbridge_no_release_in_forked_child"
    del objs, raw
    gc.collect()
    sys.stdout.write("CHILD hook=%s\n" % hook)
    sys.stdout.flush()
    sys.exit(0)                                   # normal interpreter shutdown in the child
_, status = os.waitpid(pid, 0)
unchanged = len(capi._R_PRESERVED) == preserved_before   # measured before any further parent R call
print("CHILD_EXIT", os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else status >> 8)
print("PARENT", keep.to_python()[:3], len(objs), unchanged, capi._release.__name__)
'''


@pytest.mark.skipif(not hasattr(os, "fork") or sys.platform == "win32", reason="needs os.fork")
def test_forked_child_never_releases_r_objects_even_at_interpreter_shutdown():
    import subprocess
    env = {k: v for k, v in os.environ.items() if k != "R_HOME"}
    proc = subprocess.run([sys.executable, "-c", _FORK_SHUTDOWN_SCRIPT], capture_output=True, text=True,
                          timeout=300, env=env)
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = proc.stdout
    assert "CHILD hook=True" in out, out
    assert "CHILD_EXIT 0" in out, out
    assert "PARENT [1, 2, 3] 50 True _release" in out, out     # parent intact; its release untouched


# -- closeout: late appends, forking from inside a session -----------------------------------
def test_handle_deferred_after_the_final_drain_is_still_released_without_another_session():
    """A handle queued after the exit drain but before the lock is released must not wait for
    some later session (there may never be one)."""
    rt = configure()
    holder = [r.vector(list(range(10)), "integer")]
    original, calls = rt._drain_pending, []

    def drain_then_late_append():
        original()
        calls.append(1)
        if len(calls) == 2:                     # the exit drain of the session below
            t = threading.Thread(target=holder.clear)   # cannot take the lock: defers
            t.start()
            t.join(30)
            assert len(rt._pending) >= 1        # queued after the final drain
    rt._drain_pending = drain_then_late_append
    try:
        with rt.session():
            pass
    finally:
        del rt._drain_pending
    assert len(calls) >= 3                      # entry, exit, then the late release after unlocking
    assert rt._pending == []                    # released once the lock was free, no new session


@pytest.mark.skipif(not hasattr(os, "fork") or sys.platform == "win32", reason="needs os.fork")
@pytest.mark.parametrize("nesting", [1, 2])
def test_fork_from_inside_an_active_session_cannot_use_r_in_the_child(nesting):
    """The child inherits the forking thread's session depth and the (re-entrant) lock owner;
    it must still refuse R instead of taking the nested-session fast path."""
    rt = configure()
    inherited = r.eval("1:5", convert="preserve")

    def fork_here():
        pid = os.fork()
        if pid == 0:
            code = 0
            try:
                for fn in (lambda: base.identity(1), inherited.to_python, lambda: r.eval("1")):
                    try:
                        fn()
                        code |= 1
                    except RuntimeStateError:
                        pass
            except BaseException:
                code |= 4
            os._exit(code)
        return pid
    if nesting == 1:
        with rt.session():
            pid = fork_here()
    else:
        with rt.session(), rt.session():
            pid = fork_here()
    _, status = os.waitpid(pid, 0)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, f"child status {status}"
    assert inherited.to_python() == [1, 2, 3, 4, 5]


_FORK_IN_SESSION_SHUTDOWN_SCRIPT = r'''
import gc, os, sys
from omopbridge import r, configure, RuntimeStateError
from rpy2.rinterface_lib import _rinterface_capi as capi
rt = configure()
keep = r.eval("1:100", convert="preserve")
objs = [r.vector(list(range(50)), "integer") for _ in range(20)]
before = len(capi._R_PRESERVED)
with rt.session(), rt.session():
    pid = os.fork()
    if pid == 0:
        try:
            keep.to_python()
            refused = False
        except RuntimeStateError:
            refused = True
        del objs
        gc.collect()
        print("CHILD refused=%s hook=%s" % (refused, capi._release.__name__ != "_release"), flush=True)
        sys.exit(0)                     # unwinds both sessions, then normal interpreter shutdown
_, status = os.waitpid(pid, 0)
unchanged = len(capi._R_PRESERVED) == before      # measured before any further parent R call
print("CHILD_EXIT", status >> 8)
print("PARENT", keep.to_python()[:3], unchanged)
'''


@pytest.mark.skipif(not hasattr(os, "fork") or sys.platform == "win32", reason="needs os.fork")
def test_fork_inside_a_session_then_normal_shutdown_of_child_and_parent():
    import subprocess
    env = {k: v for k, v in os.environ.items() if k != "R_HOME"}
    proc = subprocess.run([sys.executable, "-c", _FORK_IN_SESSION_SHUTDOWN_SCRIPT], capture_output=True,
                          text=True, timeout=300, env=env)
    assert proc.returncode == 0, proc.stderr[-2000:]           # parent's own shutdown is clean
    assert "CHILD refused=True hook=True" in proc.stdout, proc.stdout + proc.stderr[-2000:]
    assert "CHILD_EXIT 0" in proc.stdout and "PARENT [1, 2, 3] True" in proc.stdout, proc.stdout
