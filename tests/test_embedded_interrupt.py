"""Ctrl-C during embedded R calls: R is interrupted, KeyboardInterrupt is raised, the user's
signal handling is preserved and no interrupt leaks into a later call.

Real signals are sent in disposable processes with a hard timeout (an R loop that cannot be
interrupted would otherwise hang the suite). Unit tests use a fake backend."""
import json
import os
import signal
import subprocess
import sys
import textwrap
import time

import pytest

from omopbridge import runtime
from omopbridge.runtime import _Interruptible

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX signals")

PRELUDE = textwrap.dedent('''
    import json, os, signal, threading, time
    import omopbridge as ob
    LOOP = "{x <- 0; for (i in 1:1e10) x <- x + 1; x}"
    def interrupt(fn, after=0.8, times=1, gap=0.2):
        """Run fn, sending SIGINT to this process meanwhile. Returns [outcome, detail, seconds]."""
        sent = threading.Event()
        def send():
            for _ in range(times):
                os.kill(os.getpid(), signal.SIGINT); time.sleep(gap)
            sent.set()
        threading.Timer(after, send).start()
        t0, out, late = time.time(), None, 0
        try:
            out = ["returned", fn()]
        except BaseException as e:
            out = [type(e).__name__, str(e)]
        out.append(round(time.time() - t0, 2))
        while not sent.is_set():                  # later presses reach ordinary Python code
            try:
                sent.wait(5)
            except KeyboardInterrupt:
                late += 1
        return out
    def state():
        return {"default": signal.getsignal(signal.SIGINT) is signal.default_int_handler,
                "pending": ob.configure().backend.interrupt_pending(),
                "next": ob.r.eval("{s <- 0; for (i in 1:200000) s <- s + 1; s}")}
    def done(**kw):
        print("RESULT " + json.dumps(kw), flush=True); os._exit(0)
''')
# A shell starts background jobs with Ctrl-C ignored, and children inherit that; start as a
# terminal or notebook Python does, so these tests do not depend on how the suite was launched.
SIGINT_AS_IN_A_TERMINAL = "import signal as _s; _s.signal(_s.SIGINT, _s.default_int_handler)\n"
GOOD = {"default": True, "pending": False, "next": 200000.0}


def run(code, timeout=60):
    p = subprocess.run([sys.executable, "-c", SIGINT_AS_IN_A_TERMINAL + PRELUDE + textwrap.dedent(code)], capture_output=True, text=True,
                       timeout=timeout, env=dict(os.environ, RPY2_CFFI_MODE="ABI"))
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, (p.returncode, p.stdout[-1500:], p.stderr[-1500:])
    return json.loads(lines[-1][7:])


@pytest.mark.parametrize("call", [
    "lambda: ob.r.eval('Sys.sleep(20)')",
    "lambda: ob.r.eval(LOOP)",
    "lambda: ob.import_package('base')['Sys.sleep'](20)",
    "lambda: ob.import_package('base').eval(ob.r.expr(LOOP))",
    "lambda: ob.r.eval('function() ' + LOOP, convert='preserve')()"])
def test_ctrl_c_interrupts_r_and_later_calls_work(call):
    res = run(f"ob.configure(); out = interrupt({call}); done(out=out, state=state())")
    assert res["out"][0] == "KeyboardInterrupt" and "not rolled back" in res["out"][1]
    assert res["out"][2] < 5 and res["state"] == GOOD


def test_repeated_interrupts_are_predictable():
    res = run('''
        ob.configure()
        outs = [interrupt(lambda: ob.r.eval(LOOP), after=0.4, times=3, gap=0.15) for _ in range(3)]
        done(outs=[o[0] for o in outs], state=state())
    ''')
    assert res["outs"] == ["KeyboardInterrupt"] * 3 and res["state"] == GOOD


def test_interrupts_around_the_end_of_a_call_never_leak_into_the_next():
    res = run('''
        import random
        random.seed(3); ob.configure(); bad, seen = [], []
        for i in range(25):
            out = interrupt(lambda: ob.r.eval(f"{{Sys.sleep(0.15); {i}}}"), after=random.uniform(0.10, 0.22), gap=0)
            seen.append(out[0])
            if out[0] not in ("KeyboardInterrupt", "returned"): bad.append(out)
            s = state()
            if s != {"default": True, "pending": False, "next": 200000.0}: bad.append(s)
        done(bad=bad, seen=sorted(set(seen)))
    ''', timeout=120)
    assert res["bad"] == [] and "KeyboardInterrupt" in res["seen"]


def test_r_errors_are_not_mistaken_for_interrupts():
    res = run('''
        ob.configure()
        outs = []
        for code in ("stop('real')", "stop(structure(class = c('interrupted', 'error', 'condition'), "
                     "list(message = 'interrupt', call = NULL)))", "stop('')"):
            try: ob.r.eval(code)
            except BaseException as e: outs.append(type(e).__name__)
        value = ob.r.eval("list(ok = FALSE, interrupted = TRUE)", convert="preserve")
        done(outs=outs, value=type(value).__name__, state=state())
    ''')
    assert res["outs"] == ["RExecutionError"] * 3 and res["value"] == "RObject" and res["state"] == GOOD


def test_r_code_may_handle_the_interrupt_itself():
    res = run('''
        ob.configure()
        a = interrupt(lambda: ob.r.eval("tryCatch({repeat {}}, interrupt = function(e) 'handled')"))
        b = interrupt(lambda: ob.r.eval("tryCatch(Sys.sleep(20), interrupt = function(e) 'handled')"))
        done(a=a[:2], b=b[:2], state=state())
    ''')
    assert res["a"] == res["b"] == ["returned", "handled"] and res["state"] == GOOD


def test_native_code_without_interrupt_checks_is_reported_afterwards_and_effects_remain():
    res = run('''
        ob.configure()
        ob.r.eval("marker <- 0")
        out = interrupt(lambda: ob.r.eval("{x <- sort(runif(4e7)); marker <- 1; length(x)}"), after=0.3)
        done(out=out[0], marker=ob.r.eval("marker"), state=state())
    ''')
    assert res["out"] == "KeyboardInterrupt" and res["state"] == GOOD
    assert res["marker"] in (0.0, 1.0)          # not rolled back; whether it ran is timing


@pytest.mark.parametrize("handler", ["lambda s, f: calls.append(1)", "signal.SIG_IGN"])
def test_custom_handlers_survive_r_starting_and_are_never_replaced(handler):
    res = run(f'''
        calls = []
        mine = {handler}
        signal.signal(signal.SIGINT, mine)
        ob.configure()
        kept = signal.getsignal(signal.SIGINT) == mine
        out = interrupt(lambda: ob.r.eval("{{e <- proc.time()[[3]]; while (proc.time()[[3]] - e < 1.5) {{}}; 'v'}}"))
        done(kept=kept, out=out[:2], calls=len(calls), still=signal.getsignal(signal.SIGINT) == mine)
    ''')
    assert res["kept"] and res["still"] and res["out"] == ["returned", "v"]
    assert res["calls"] == (0 if "SIG_IGN" in handler else 1)


def test_calls_from_other_threads_leave_signal_handling_alone():
    """A busy R call in a worker finishes; the main thread gets KeyboardInterrupt as usual.
    (Ctrl-C while R *sleeps* in a worker is unsafe in R itself: see the README.)"""
    res = run('''
        ob.configure(); got = []
        t = threading.Thread(target=lambda: got.append(ob.r.eval(
            "{e <- proc.time()[[3]]; while (proc.time()[[3]] - e < 1.5) {}; 'v'}")))
        def main():
            t.start(); t.join()
        out = interrupt(main); t.join()
        done(out=out[0], got=got, state=state())
    ''')
    assert res["out"] == "KeyboardInterrupt" and res["got"] == ["v"] and res["state"] == GOOD


def test_the_r_lock_is_free_after_an_interrupt():
    res = run('''
        rt = ob.configure(); interrupt(lambda: ob.r.eval(LOOP)); got = []
        t = threading.Thread(target=lambda: got.append(ob.r.eval("1 + 1"))); t.start(); t.join(10)
        done(got=got, depth=getattr(ob.runtime._TLS, "depth", 0), state=state())
    ''')
    assert res["got"] == [2.0] and res["depth"] == 0 and res["state"] == GOOD


# -- handler installation and restoration ----------------------------------------------------------
class Flag:
    """A backend's interrupt flag."""
    def __init__(self, supported=True):
        self.value, self.supported = False, supported

    def set_interrupt_pending(self, pending):
        self.value = pending and self.supported
        return self.supported

    def interrupt_pending(self):
        return self.value


@pytest.fixture
def default_sigint():
    before = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    yield signal.default_int_handler
    signal.signal(signal.SIGINT, before)


def press():
    os.kill(os.getpid(), signal.SIGINT)
    time.sleep(0.01)


def test_the_handler_is_restored_on_every_exit(default_sigint):
    flag = Flag()
    with _Interruptible(flag):
        assert signal.getsignal(signal.SIGINT) is not default_sigint
    assert signal.getsignal(signal.SIGINT) is default_sigint
    for error in (RuntimeError, KeyboardInterrupt, SystemExit):
        with pytest.raises(error):
            with _Interruptible(flag):
                raise error
        assert signal.getsignal(signal.SIGINT) is default_sigint


def test_an_interrupt_r_did_not_notice_is_reported_and_cleared(default_sigint):
    flag = Flag()
    with _Interruptible(flag) as guard:
        press(); press()
        assert flag.value
    assert guard.unnoticed and guard.count == 2 and not flag.value
    with _Interruptible(flag) as guard:
        press()
        flag.value = False                          # R acted on it
    assert not guard.unnoticed


def test_without_backend_support_ctrl_c_behaves_as_before(default_sigint):
    with pytest.raises(KeyboardInterrupt):
        with _Interruptible(Flag(supported=False)):
            press()
    assert signal.getsignal(signal.SIGINT) is default_sigint


def test_a_handler_chosen_during_the_call_is_kept(default_sigint):
    chosen = lambda s, f: None
    with _Interruptible(Flag()):
        signal.signal(signal.SIGINT, chosen)
    assert signal.getsignal(signal.SIGINT) is chosen


@pytest.mark.parametrize("error", [ValueError, OSError])
def test_failing_to_install_the_handler(default_sigint, monkeypatch, error):
    def fail(*args):
        raise error("cannot install")
    with monkeypatch.context() as m:
        m.setattr(runtime.signal, "signal", fail)
        if error is ValueError:                     # e.g. a subinterpreter: the call goes ahead
            with _Interruptible(Flag()) as guard:
                pass
            assert guard.count == 0
        else:
            with pytest.raises(OSError):
                with _Interruptible(Flag()):
                    pass
    assert signal.getsignal(signal.SIGINT) is default_sigint


def test_failing_to_restore_the_handler_never_disables_ctrl_c(default_sigint, monkeypatch):
    flag, real = Flag(), signal.signal

    def fail_to_restore(number, handler):
        if handler is signal.default_int_handler:
            raise OSError("cannot restore")
        return real(number, handler)
    with monkeypatch.context() as m:
        m.setattr(runtime.signal, "signal", fail_to_restore)
        with pytest.raises(OSError):
            with _Interruptible(flag):
                press()
    assert not flag.value
    with pytest.raises(KeyboardInterrupt):
        press()


# -- Jupyter ---------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def kernel():
    manager = pytest.importorskip("jupyter_client.manager")
    pytest.importorskip("ipykernel")
    km, kc = manager.start_new_kernel(kernel_name="python3", env=dict(os.environ, RPY2_CFFI_MODE="ABI"))

    def execute(code, interrupt_after=None, timeout=90):
        message, out, error, end = kc.execute(code), [], None, time.monotonic() + timeout
        if interrupt_after is not None:
            time.sleep(interrupt_after)
            km.interrupt_kernel()
        while time.monotonic() < end:
            m = kc.get_iopub_msg(timeout=max(1, end - time.monotonic()))
            if m["parent_header"].get("msg_id") != message:
                continue
            if m["msg_type"] == "stream":
                out.append(m["content"]["text"])
            elif m["msg_type"] == "error":
                error = m["content"]["ename"]
            elif m["msg_type"] == "status" and m["content"]["execution_state"] == "idle":
                return error, "".join(out)
        raise TimeoutError(code)
    yield execute
    kc.stop_channels()
    km.shutdown_kernel(now=True)


def test_interrupt_kernel_interrupts_r_and_keeps_the_notebook(kernel):
    error, out = kernel("import signal, omopbridge as ob\nkept = 41\nob.r.eval('x <- 1')\n"
                        "print(signal.getsignal(signal.SIGINT) is signal.default_int_handler)")
    assert error is None and out.strip().endswith("True")      # ordinary cells: Python's default
    for code in ("Sys.sleep(30)", "{i <- 0; repeat i <- i + 1}"):
        for _ in range(2):
            error, _ = kernel(f"ob.r.eval('{code}')", interrupt_after=1.5)
            assert error == "KeyboardInterrupt"
            error, out = kernel("print(kept + 1, ob.r.eval('x + 1'), ob.import_package('stats').median([1, 2, 9]))")
            assert error is None and "42 2.0 2" in out


def test_await_cells_keep_jupyters_own_handler(kernel):
    """IPython installs its own SIGINT handler for cells that use await; it is respected."""
    error, out = kernel("import asyncio, signal, omopbridge as ob\nob.configure()\nawait asyncio.sleep(0)\n"
                        "h = signal.getsignal(signal.SIGINT)\nv = ob.r.eval('1 + 1')\n"
                        "print(h is not signal.default_int_handler, signal.getsignal(signal.SIGINT) is h, v)")
    assert error is None and "True True 2.0" in out
