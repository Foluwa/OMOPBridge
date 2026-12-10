"""Phase 10 CP1 feasibility prototype of RSession (ADR 0014). NOT production code.

One file holds both sides:
- the parent: RSession, its proxies and the framing;
- the child: ``child_main``, started by BOOT, a fresh ``sys.executable -c``.

Fault-injection hooks (``OMB_PROTO_FAULT``) exist only for the experiments.

Protocol: frame = 8-byte big-endian length + body. A body is a 4-byte header length, a
pickled header (plain data), and a pickled payload that may carry persistent references.
Any framing or decoding fault ends the session; nothing is resynchronised.
"""
from __future__ import annotations

import io
import json
import os
import pickle
import select
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import warnings
import weakref

_MAX_FRAME = 64 << 30            # corruption guard only (64 GiB), not a size limit
_TICK = 0.05                     # seconds between lifecycle checks while waiting
_HERE = os.path.dirname(os.path.abspath(__file__))

BOOT = r"""
import os, sys, json
cfg = json.loads(sys.argv[1])
pin, pout = os.dup(0), os.dup(1)                     # protocol channel (non-inheritable, PEP 446)
log = os.open(cfg["log"], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
null = os.open(os.devnull, os.O_RDONLY)
os.dup2(null, 0); os.dup2(log, 1); os.dup2(log, 2)   # all console/native output -> the log
sys.path[:0] = [cfg["omb_parent"], cfg["proto_dir"]]
import proto
proto.child_main(pin, pout, cfg)
"""


# ======================================================================== shared
def _versions():
    import importlib.metadata as md
    import omopbridge
    out = {"python": sys.version.split()[0], "executable": os.path.realpath(sys.executable),
           "omopbridge_file": os.path.realpath(omopbridge.__file__)}
    for p in ("rpy2", "pandas", "numpy"):
        try:
            out[p] = md.version(p)
        except md.PackageNotFoundError:
            out[p] = None
    return out


def _frame(header, payload_bytes):
    h = pickle.dumps(header, protocol=5)
    body = struct.pack(">I", len(h)) + h + payload_bytes
    return struct.pack(">Q", len(body)) + body


def _split(body):
    (hl,) = struct.unpack(">I", body[:4])
    return pickle.loads(body[4:4 + hl]), memoryview(body)[4 + hl:]


# ======================================================================== child
class _ChildOnly:                       # fault injection: a class the parent cannot unpickle
    pass


def _child_write(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def _child_read(fd, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = os.read(fd, n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return bytes(buf)


def child_main(pin, pout, cfg):
    import omopbridge as ob
    from omopbridge import conversion
    from omopbridge.objects import RObject
    from omopbridge.package import Package, RFunction
    fault = os.environ.get("OMB_PROTO_FAULT", "")
    if fault == "startup_crash":
        os.kill(os.getpid(), signal.SIGSEGV)
    if fault == "startup_hang":
        time.sleep(3600)
    if cfg.get("watchdog"):
        ppid = os.getppid()

        def watch():
            while True:
                time.sleep(0.5)
                if os.getppid() != ppid:                       # re-parented: our parent died
                    os.write(2, b"[proto] parent died; ending session group\n")
                    os.killpg(os.getpgrp(), signal.SIGKILL)
        threading.Thread(target=watch, daemon=True).start()

    registry, counter = {}, [0]
    with warnings.catch_warnings(record=True) as startup_w:
        warnings.simplefilter("always")
        env = None
        if cfg["environment"]:
            e = cfg["environment"]
            env = ob.Environment(path=e["path"], isolated=e["isolated"], r_home=e["r_home"])
        rt = ob.configure(r_home=cfg["r_home"], environment=env)
        if fault == "startup_warning":
            warnings.warn("injected startup warning", RuntimeWarning)
    info = {"pid": os.getpid(), "pgid": os.getpgrp(), "r_version": rt.r_version, "r_home": rt.r_home,
            "lib_paths": list(ob.r.eval(".libPaths()") or []), **_versions()}

    def wlist(ws):
        return [(w.category.__name__, str(w.message), list(getattr(w.message, "r_classes", ()) or ()))
                for w in ws]

    def ref_meta(obj):
        if isinstance(obj, RObject):
            i = obj._inspect()
            return {"kind": "object", "classes": list(i["classes"]), "type": i["type"], "s4": bool(i["s4"]),
                    "length": int(i["length"]), "dim": i["dim"], "attrs": list(i["attrs"]),
                    "expression": bool(obj._expression)}
        if isinstance(obj, Package):
            return {"kind": "package", "name": obj.name, "version": str(obj.version),
                    "exports": obj.list_exports(), "aliases": obj.aliases()}
        return {"kind": "function", "package": obj._package.name, "name": obj.r_name}

    class Out(pickle.Pickler):
        def __init__(self, f):
            super().__init__(f, protocol=5)
            self.new_ids = []

        def persistent_id(self, obj):
            if isinstance(obj, (RObject, Package, RFunction)):
                counter[0] += 1
                registry[counter[0]] = obj
                self.new_ids.append(counter[0])
                return ("ref", counter[0], ref_meta(obj))
            if obj is conversion.missing:
                return ("missing",)
            return None

    class In(pickle.Unpickler):
        def persistent_load(self, pid):
            if pid[0] == "ref":
                try:
                    return registry[pid[1]]
                except KeyError:
                    raise ob.InvalidHandleError(f"session reference {pid[1]} was released") from None
            if pid[0] == "missing":
                return conversion.missing
            raise pickle.UnpicklingError(f"unknown persistent id {pid!r}")

    def send(header, payload=None, *, carry_refs=True):
        f = io.BytesIO()
        p = Out(f)
        try:
            p.dump(payload)
        except BaseException:
            for i in p.new_ids:                       # failed transfer: forget what it registered
                registry.pop(i, None)
            raise
        header["ids"] = p.new_ids
        header["registry"] = len(registry)
        _child_write(pout, _frame(header, f.getvalue()))

    def envelope(exc):
        attrs = {}
        for k, v in vars(exc).items():
            try:
                pickle.dumps(v)
                attrs[k] = v
            except Exception:
                attrs[k] = repr(v)
        if isinstance(exc, ImportError) and exc.name is not None:
            attrs["name"] = exc.name
        return {"type": type(exc).__name__, "module": type(exc).__module__, "message": str(exc),
                "args": [a if isinstance(a, (str, int, float)) else repr(a) for a in exc.args],
                "attrs": attrs, "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))}

    FN_ALLOW = {"describe", "invoke"}
    OBJ_METHODS = {"attr", "slot", "invoke", "to_python", "to_pandas"}
    OBJ_PROPS = {"names", "r_class", "slot_names", "attribute_names"}
    PKG_METHODS = {"list_functions", "resolve", "describe", "metadata", "function_metadata", "package_info",
                   "export_metadata", "list_datasets", "dataset"}
    R_HELPERS = {"expr", "eval", "vector", "na", "formula"}

    def run(op, target, args, kwargs):
        if op == "import":
            if "environment" in kwargs:
                raise TypeError("RSession.import_package() takes no environment=: the session's is fixed")
            return ob.import_package(*args, **kwargs)
        if op == "r":
            name, a, k = args
            if name not in R_HELPERS:
                raise AttributeError(name)
            return getattr(ob.r, name)(*a, **k)
        obj = target
        if op == "getattr":
            return getattr(obj, args[0])
        if op == "getitem":
            return obj[args[0]]
        if op == "call":
            return obj(*args, **kwargs)
        if op == "str":
            return str(obj)
        if op == "len":
            return len(obj)
        if op == "prop":
            name = args[0]
            allowed = OBJ_PROPS if isinstance(obj, RObject) else ({"__doc__", "__signature__"} | FN_ALLOW)
            if name not in allowed:
                raise AttributeError(name)
            return getattr(obj, name)
        if op == "method":
            name, a, k = args
            allowed = OBJ_METHODS if isinstance(obj, RObject) else (PKG_METHODS if isinstance(obj, Package) else FN_ALLOW)
            if name not in allowed:
                raise AttributeError(name)
            return getattr(obj, name)(*a, **k)
        # -- test-only operations ----------------------------------------------------
        if op == "test":
            what = args[0]
            if what == "registry":
                return {"size": len(registry), "r_converters": sorted(conversion._R_CONVERTERS)}
            if what == "bad_result":
                return (ob.r.eval("lm(dist ~ speed, cars)", convert="preserve"), threading.Lock())
            if what == "child_only":                    # a class only the child can import
                import types
                m = sys.modules.setdefault("omb_child_only", types.ModuleType("omb_child_only"))
                m.Only = type("Only", (), {"__module__": "omb_child_only"})
                return (ob.r.eval("quote(x)", convert="preserve"), m.Only())
            if what == "custom_error":
                class CustomChildError(Exception):
                    pass
                raise CustomChildError("injected")
            if what == "partial_then_hang":
                _child_write(pout, struct.pack(">Q", 1 << 20) + b"0123456789")
                time.sleep(3600)
            if what == "partial_then_crash":
                _child_write(pout, struct.pack(">Q", 1 << 20) + b"0123456789")
                os.kill(os.getpid(), signal.SIGSEGV)
            if what == "trickle":                       # a slow 10 MB response
                _child_write(pout, struct.pack(">Q", 10 << 20))
                for _ in range(160):
                    _child_write(pout, b"x" * (64 << 10))
                    time.sleep(0.1)
                time.sleep(3600)
            if what == "rusage":
                import resource
                return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            if what == "stall_reading":
                stall[0] = True
                return None
        raise ValueError(f"unknown operation {op!r}")

    stall = [False]
    send({"kind": "ready", "info": info, "warnings": wlist(startup_w)})
    while True:
        try:
            (n,) = struct.unpack(">Q", _child_read(pin, 8))
            if stall[0]:
                time.sleep(3600)                       # fault: stop reading mid-request
            body = _child_read(pin, n)
        except (EOFError, OSError):
            os._exit(0)                                # parent gone or closed: end
        header, payload = _split(body)
        for i in header.get("release", ()):
            registry.pop(i, None)
        if header["op"] == "shutdown":
            send({"kind": "ok", "warnings": []}, None)
            os.close(pout)
            sys.exit(0)                                # normal exit: R exit finalizers run
        installed = []
        for cls in header.get("r_converters", ()):     # parent-registered converters: refuse
            def refuse(_obj, _c=cls):
                raise ob.ConversionError(
                    f"a converter for R class {_c!r} is registered in the parent process; converters "
                    "do not apply inside an RSession, so this conversion is refused instead of "
                    "silently differing. Convert in the parent, or unregister it")
            installed.append(conversion.register_converter(r_class=cls, to_python=refuse))
        with warnings.catch_warnings(record=True) as ws:
            warnings.simplefilter("always")
            try:
                target, args, kwargs = In(io.BytesIO(payload)).load()
                result = run(header["op"], target, args, kwargs)
                del target, args, kwargs
                status, out = "ok", result
            except BaseException as exc:            # noqa: BLE001 - reported to the parent
                status, out = "error", envelope(exc)
            finally:
                for u in installed:
                    u()
        try:
            send({"kind": status, "warnings": wlist(ws)}, out)
        except BaseException as exc:                # the result itself could not be transferred
            err = envelope(exc)
            err["message"] = f"the result could not be transferred: {err['message']}"
            send({"kind": "error", "warnings": wlist(ws)}, err)


# ======================================================================== parent
from omopbridge.exceptions import OMOPBridgeError  # noqa: E402  (no R start: exceptions only)


class RSessionError(OMOPBridgeError, RuntimeError):
    """A failure of the session itself (startup, crash, timeout, stop, protocol)."""

    def __init__(self, message, *, stage="call", cause="", exit_code=None, signal=None, log_tail="",
                 cleanup_ok=None, remote_type=None, remote_traceback=None):
        super().__init__(message)
        self.stage, self.cause, self.exit_code, self.signal = stage, cause, exit_code, signal
        self.log_tail, self.cleanup_ok = log_tail, cleanup_ok
        self.remote_type, self.remote_traceback = remote_type, remote_traceback


class _Abort(Exception):
    pass


_SESSIONS = weakref.WeakSet()


def _stopall():
    for s in list(_SESSIONS):
        try:
            s.stop()
        except Exception:
            pass


import atexit  # noqa: E402
atexit.register(_stopall)


def _rebuild(err):
    """Rebuild a child exception from its envelope: an explicit set of types only."""
    from omopbridge import exceptions as E
    attrs = dict(err["attrs"])
    supported = {n: getattr(E, n) for n in (
        "AmbiguousNameError", "ArgumentError", "ConversionError", "ExportNotFoundError", "IntegerOverflowError",
        "InvalidHandleError", "PackageDependencyError", "PackageInstallError", "PackageLoadError",
        "PackageNotFoundError", "PackageVerificationError", "PackageVersionError", "RExecutionError",
        "RuntimeSelectionError", "RuntimeStateError", "RuntimeUnavailableError", "VersionConflictError")}
    builtin = {"KeyError": KeyError, "IndexError": IndexError, "TypeError": TypeError, "ValueError": ValueError,
               "AttributeError": AttributeError}
    if err["module"].startswith("omopbridge") and err["type"] in supported:
        import inspect
        cls = supported[err["type"]]
        params = inspect.signature(cls.__init__).parameters
        kw = {k: v for k, v in attrs.items() if k in params}
        exc = cls(err["message"], **kw)          # the class's own constructor
        for k, v in attrs.items():
            if k not in kw:                       # the child's values (incl. ImportError.name)
                setattr(exc, k, v)
    elif err["module"] == "builtins" and err["type"] in builtin:
        exc = builtin[err["type"]](*err["args"])
    else:
        exc = RSessionError(f"{err['type']}: {err['message']}", stage="call", cause="remote_exception",
                            remote_type=f"{err['module']}.{err['type']}", remote_traceback=err["traceback"])
    exc.remote_traceback = err["traceback"]
    return exc


def _stacklevel():
    frame, level = sys._getframe(1), 1
    inside = (os.path.dirname(os.path.abspath(__file__)),)
    import omopbridge
    inside += (os.path.dirname(os.path.abspath(omopbridge.__file__)),)
    while frame is not None and os.path.dirname(os.path.abspath(frame.f_code.co_filename)) in inside:
        frame, level = frame.f_back, level + 1
    return level


class RSession:
    def __init__(self, environment=None, *, r_home=None, call_timeout=None, startup_timeout=120.0,
                 relay=True, watchdog=True):
        import omopbridge
        from omopbridge import runtime
        from omopbridge.environment import _subprocess_env, r_installation
        from omopbridge.exceptions import RuntimeSelectionError
        rt = runtime._RUNTIME                     # the parent's effective configuration, if R runs
        if rt is not None:
            r_home = r_home or rt.r_home
            environment = environment if environment is not None else rt.environment
        if environment is not None and environment.r_home and r_home and \
                os.path.realpath(environment.r_home) != os.path.realpath(r_home):
            raise RuntimeSelectionError(f"Environment {environment.name!r} is bound to R at {environment.r_home}, "
                                        f"but r_home={r_home!r} was requested")
        if r_home:
            r_home = r_installation(r_home).home    # validated in a subprocess; never starts R here
        self.call_timeout, self._relay = call_timeout, relay
        self._state, self._state_lock, self._req_lock = "starting", threading.Lock(), threading.Lock()
        self._release, self._proxies, self._cause, self._cleanup_ok = [], 0, "", None
        self._dir = tempfile.mkdtemp(prefix="omopbridge-session-")
        self._log = os.path.join(self._dir, "session.log")
        self._log_pos = 0
        cfg = {"log": self._log, "omb_parent": os.path.dirname(os.path.dirname(os.path.abspath(omopbridge.__file__))),
               "proto_dir": _HERE, "r_home": r_home, "watchdog": watchdog,
               "environment": None if environment is None else
               {"path": str(environment.path), "isolated": environment.isolated, "r_home": environment.r_home}}
        self._environment = environment
        logf = open(self._log, "ab")
        try:
            self._proc = subprocess.Popen([sys.executable, "-c", BOOT, json.dumps(cfg)], stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=logf, bufsize=0, cwd=os.getcwd(),
                                          env=_subprocess_env(r_home), start_new_session=True, close_fds=True)
        finally:
            logf.close()
        self._wfd, self._rfd = self._proc.stdin.fileno(), self._proc.stdout.fileno()
        os.set_blocking(self._wfd, False)
        os.set_blocking(self._rfd, False)
        _SESSIONS.add(self)
        try:
            header, _ = self._read_frame(time.monotonic() + startup_timeout, stage="startup")
            self._info = header["info"]
            mine = _versions()
            bad = {k: (mine[k], self._info.get(k)) for k in mine if mine[k] != self._info.get(k)}
            if bad:
                raise RSessionError(f"the session's Python environment differs from this one: {bad}", stage="startup",
                                    cause="environment_mismatch")
            with self._state_lock:
                self._state = "ready"
            self._warn(header["warnings"])
        except TimeoutError:
            self._terminate("startup_timeout")
            raise RSessionError(f"the session was not ready within startup_timeout={startup_timeout} s; it was "
                                "terminated", stage="startup", cause="startup_timeout", cleanup_ok=self._cleanup_ok,
                                log_tail=self.logs()[-2000:]) from None
        except BaseException as exc:
            self._terminate("startup failed")
            if isinstance(exc, RSessionError):
                exc.cleanup_ok = self._cleanup_ok
            raise

    # ---------------------------------------------------------------- lifecycle (local only)
    def info(self):
        rc = self._proc.returncode
        return {"state": self._state, "pid": self._proc.pid, "live_proxies": self._proxies,
                "pending_releases": len(self._release), "child_registry": getattr(self, "_child_registry", None),
                "exit_code": rc, "cause": self._cause, **getattr(self, "_info", {})}

    def is_running(self):
        return self._proc.poll() is None and self._state == "ready"

    def logs(self):
        from omopbridge.environment import redact
        try:
            with open(self._log, "rb") as f:
                return redact(f.read().decode(errors="replace"))
        except OSError:
            return ""

    def stop(self, timeout=10.0):
        with self._state_lock:
            if self._state in ("stopping", "stopped"):
                first = False
            else:
                first, self._state = True, "stopping"
                self._cause = self._cause or "stopped by stop()"
        if not first:
            deadline = time.monotonic() + timeout
            while self._state != "stopped" and time.monotonic() < deadline:
                time.sleep(_TICK)
            return bool(self._cleanup_ok)
        if self._req_lock.acquire(blocking=False):     # idle: ask the child to exit normally
            try:
                self._write_frame(_frame({"op": "shutdown", "release": []}, pickle.dumps(None)),
                                  time.monotonic() + min(2.0, timeout), lifecycle=True)
                self._proc.wait(timeout=min(5.0, timeout))
            except Exception:
                pass
            finally:
                self._req_lock.release()
        self._terminate(None)
        return bool(self._cleanup_ok)

    def _terminate(self, cause):
        from omopbridge.environment import _kill_process_tree
        with self._state_lock:
            if cause and not self._cause:
                self._cause = cause
            self._state = "stopping"
        _kill_process_tree(self._proc)
        try:
            os.killpg(self._proc.pid, 0)                 # anything left in the group?
            ok = False
        except ProcessLookupError:
            ok = True
        except PermissionError:
            ok = False
        for f in (self._proc.stdin, self._proc.stdout):
            try:
                f.close()
            except Exception:
                pass
        self._cleanup_ok = ok and self._proc.returncode is not None
        with self._state_lock:
            self._state = "stopped"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop()

    def __del__(self):
        try:
            if self._state != "stopped":
                self.stop()
        except Exception:
            pass

    def __repr__(self):
        return f"<RSession pid={self._proc.pid} {self._state}>"

    # ---------------------------------------------------------------- bounded I/O
    def _check(self, deadline, lifecycle=False):
        if not lifecycle and self._state != "ready":
            raise _Abort
        if self._proc.poll() is not None:
            raise _Abort
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError

    def _write_frame(self, data, deadline, lifecycle=False):
        view = memoryview(data)
        while view:
            self._check(deadline, lifecycle)
            _, w, _ = select.select([], [self._wfd], [], _TICK)
            if w:
                try:
                    n = os.write(self._wfd, view[:1 << 20])
                except BlockingIOError:
                    continue
                except BrokenPipeError:
                    raise _Abort
                view = view[n:]

    def _read_exact(self, n, deadline, stage):
        buf = bytearray()
        while len(buf) < n:
            self._pump_log()
            try:
                self._check(deadline)
            except _Abort:
                if stage == "startup" and self._proc.poll() is not None:
                    raise self._dead("the session process exited during startup", "startup")
                raise
            r, _, _ = select.select([self._rfd], [], [], _TICK)
            if r:
                try:
                    chunk = os.read(self._rfd, min(n - len(buf), 1 << 22))
                except BlockingIOError:
                    continue
                if not chunk:
                    self._proc.poll()
                    raise _Abort
                buf += chunk
        return buf

    def _read_frame(self, deadline, stage="call"):
        if stage == "startup":
            self._state = "ready"                         # let _check pass while starting
        try:
            (n,) = struct.unpack(">Q", bytes(self._read_exact(8, deadline, stage)))
            if n > _MAX_FRAME:
                raise RSessionError(f"protocol error: frame length {n}", stage=stage, cause="protocol")
            body = self._read_exact(n, deadline, stage)
        except _Abort:
            if stage == "startup":
                raise self._dead("the session process exited during startup", "startup") from None
            raise
        finally:
            if stage == "startup":
                self._state = "starting"
        return _split(bytes(body))

    def _pump_log(self):
        if not self._relay:
            return
        try:
            with open(self._log, "rb") as f:
                f.seek(self._log_pos)
                data = f.read(1 << 20)
            if data:
                self._log_pos += len(data)
                sys.stdout.write(data.decode(errors="replace"))
        except OSError:
            pass

    def _dead(self, what, stage):
        from omopbridge.environment import _signal_name
        try:
            self._proc.wait(timeout=2.0)              # EOF can arrive before the exit status
        except subprocess.TimeoutExpired:
            pass
        rc = self._proc.returncode
        return RSessionError(f"{what} (exit code {rc}{', ' + _signal_name(rc) if _signal_name(rc) else ''})",
                             stage=stage, cause="process_exit", exit_code=rc, signal=_signal_name(rc),
                             log_tail=self.logs()[-2000:])

    # ---------------------------------------------------------------- requests
    def _request(self, op, target=None, args=(), kwargs=None):
        from omopbridge import conversion
        payload = self._dumps((target, args, kwargs or {}))            # outside the lock
        with self._req_lock:
            if self._state != "ready":
                raise RSessionError(f"this RSession is {self._state} ({self._cause})", cause="stopped")
            release, self._release = self._release, []
            header = {"op": op, "release": release, "r_converters": sorted(conversion._R_CONVERTERS)}
            deadline = time.monotonic() + self.call_timeout if self.call_timeout else None
            try:
                self._write_frame(_frame(header, payload), deadline)
                rheader, body = self._read_frame(deadline)
            except TimeoutError:
                self._terminate("call_timeout")
                raise RSessionError(f"the call exceeded call_timeout={self.call_timeout} s; the session was "
                                    "terminated (database work it started may continue on the server)",
                                    cause="call_timeout", cleanup_ok=self._cleanup_ok) from None
            except _Abort:
                if self._state in ("stopping", "stopped"):
                    raise RSessionError(f"the session was stopped while this call was running ({self._cause})",
                                        cause="stopped", cleanup_ok=self._cleanup_ok) from None
                err = self._dead("the session process ended during the call", "call")
                self._terminate("process_exit")
                err.cleanup_ok = self._cleanup_ok
                raise err from None
            except BaseException:                 # KeyboardInterrupt, protocol errors: never resume reading
                self._terminate("interrupted")
                raise
        self._child_registry = rheader.get("registry")
        made = set()
        try:
            value = self._loads(body, made)
        except BaseException:
            self._release.extend(i for i in rheader["ids"] if i not in made)
            raise
        self._warn(rheader["warnings"])
        if rheader["kind"] == "error":
            raise _rebuild(value)
        return value

    def _warn(self, items):
        from omopbridge.exceptions import RWarning
        level = _stacklevel()
        for cat, msg, classes in items:
            if cat == "RWarning":
                warnings.warn(RWarning(msg, classes), stacklevel=level)
            else:
                c = {"DeprecationWarning": DeprecationWarning, "FutureWarning": FutureWarning,
                     "RuntimeWarning": RuntimeWarning}.get(cat, UserWarning)
                warnings.warn(c(f"[RSession] {msg}"), stacklevel=level)

    def _dumps(self, obj):
        from omopbridge import conversion
        from omopbridge.exceptions import ConversionError, InvalidHandleError
        from omopbridge.objects import RObject
        from omopbridge.package import Package, RFunction
        user_types = tuple(t for t, _ in conversion._PY_CONVERTERS)
        me = self

        class Out(pickle.Pickler):
            def persistent_id(self, o):
                if isinstance(o, _Proxy):
                    if o._s is not me:
                        raise InvalidHandleError("this R object belongs to a different RSession")
                    return ("ref", o._id)
                if isinstance(o, (RObject, Package, RFunction)):
                    raise InvalidHandleError("this R object belongs to the embedded runtime, not to the RSession")
                if o is conversion.missing:
                    return ("missing",)
                if user_types and isinstance(o, user_types):
                    raise ConversionError(f"a converter for Python {type(o).__name__} is registered in this process; "
                                          "converters do not apply inside an RSession. Convert the value first")
                return None
        f = io.BytesIO()
        Out(f, protocol=5).dump(obj)
        return f.getvalue()

    def _loads(self, body, made):
        from omopbridge import conversion
        me = self

        class In(pickle.Unpickler):
            def persistent_load(self, pid):
                if pid[0] == "missing":
                    return conversion.missing
                _, i, meta = pid
                made.add(i)
                return {"object": _SessionObject, "package": _SessionPackage, "function": _SessionFunction}[
                    meta["kind"]](me, i, meta)
        return In(io.BytesIO(body)).load()

    # ---------------------------------------------------------------- public analytical surface
    def import_package(self, name, **kwargs):
        return self._request("import", None, (name,), kwargs)

    @property
    def r(self):
        return _SessionR(self)


# ------------------------------------------------------------------------ proxies
class _Proxy:
    __slots__ = ("_s", "_id", "_meta", "_cache", "__weakref__")

    def __init__(self, s, i, meta):
        self._s, self._id, self._meta, self._cache = s, i, meta, {}
        s._proxies += 1

    def __del__(self):
        try:
            s = self._s
            s._proxies -= 1
            s._release.append(self._id)        # no I/O here: sent with the next request
        except Exception:
            pass

    def __reduce__(self):
        raise TypeError("session-owned R objects cannot be pickled; they live in their RSession")

    def __omopbridge_sexp__(self, rt):
        from omopbridge.exceptions import InvalidHandleError
        raise InvalidHandleError(f"this R object belongs to RSession pid {self._s._proc.pid}, not to the embedded runtime")

    def _req(self, op, *args, **kwargs):
        return self._s._request(op, self, args, kwargs)


class _SessionObject(_Proxy):
    __slots__ = ()
    classes = property(lambda self: tuple(self._meta["classes"]))
    typeof = property(lambda self: self._meta["type"])
    is_s4 = property(lambda self: self._meta["s4"])
    dim = property(lambda self: self._meta["dim"])
    attribute_names = property(lambda self: list(self._meta["attrs"]))
    is_lazy_table = property(lambda self: "tbl_lazy" in self._meta["classes"])

    @property
    def names(self):
        if "names" not in self._cache:
            self._cache["names"] = self._s._request("prop", self, ("names",))
        return self._cache["names"]

    @property
    def r_class(self):
        return tuple(self._s._request("prop", self, ("r_class",)))

    @property
    def slot_names(self):
        return self._s._request("prop", self, ("slot_names",))

    @property
    def native(self):
        raise RSessionError("session-owned R objects have no local native (rpy2) object", cause="unsupported")

    rpy2 = native

    def __len__(self):
        return int(self._meta["length"])

    def __getitem__(self, key):
        return self._s._request("getitem", self, (key,))

    def __iter__(self):
        for i in range(len(self)):
            yield self[i]

    def __contains__(self, name):
        return name in (self.names or [])

    def __call__(self, *args, **kwargs):
        return self._s._request("call", self, args, kwargs)

    def _m(self, name, *a, **k):
        return self._s._request("method", self, (name, a, k))

    def attr(self, name):
        return self._m("attr", name)

    def slot(self, name):
        return self._m("slot", name)

    def invoke(self, args=(), kwargs=None, *, convert="auto"):
        return self._m("invoke", args, kwargs, convert=convert)

    def pipe(self, fn, *args, **kwargs):
        return fn(self, *args, **kwargs)                  # parent side, like RObject.pipe

    def to_python(self, *, converter=None, nullable=False):
        return self._m("to_python", converter=converter, nullable=nullable)

    def to_pandas(self, *, nullable=False):
        return self._m("to_pandas", nullable=nullable)

    def __array__(self, dtype=None, copy=None):
        arr = self.to_python(converter="numpy")
        return arr if dtype is None else arr.astype(dtype)

    def __str__(self):
        return self._s._request("str", self)

    def __repr__(self):
        return f"RObject(classes={self.classes!r}, type={self.typeof!r}, session={self._s._proc.pid})"


class _SessionFunction(_Proxy):
    __slots__ = ()
    r_name = property(lambda self: self._meta["name"])

    def __call__(self, *args, **kwargs):
        return self._s._request("call", self, args, kwargs)

    def invoke(self, args=(), kwargs=None, *, convert="auto"):
        return self._s._request("method", self, ("invoke", (args, kwargs), {"convert": convert}))

    def describe(self):
        return self._s._request("method", self, ("describe", (), {}))

    @property
    def __signature__(self):
        if "sig" not in self._cache:
            self._cache["sig"] = self._s._request("prop", self, ("__signature__",))
        return self._cache["sig"]

    @property
    def __doc__(self):
        if "doc" not in self._cache:
            self._cache["doc"] = self._s._request("prop", self, ("__doc__",))
        return self._cache["doc"]

    def __repr__(self):
        return f"<R function {self._meta['package']}::{self._meta['name']} (session {self._s._proc.pid})>"


class _SessionPackage(_Proxy):
    __slots__ = ()
    name = property(lambda self: self._meta["name"])
    version = property(lambda self: self._meta["version"])

    def list_exports(self):
        return list(self._meta["exports"])

    def aliases(self):
        return dict(self._meta["aliases"])

    def __getattr__(self, attr):
        if attr.startswith("_"):
            raise AttributeError(attr)
        cache = object.__getattribute__(self, "_cache")
        if attr not in cache:
            cache[attr] = self._s._request("getattr", self, (attr,))
        return cache[attr]

    def __getitem__(self, name):
        return self._s._request("getitem", self, (name,))

    def __dir__(self):
        names = {n for n in self._meta["exports"] if n.isidentifier()} | set(self._meta["aliases"])
        return sorted(names)

    def _m(self, name, *a, **k):
        return self._s._request("method", self, (name, a, k))

    for _n in ("list_functions", "resolve", "describe", "metadata", "function_metadata", "package_info",
               "export_metadata", "list_datasets", "dataset"):
        locals()[_n] = (lambda n: lambda self, *a, **k: self._m(n, *a, **k))(_n)
    del _n

    def __repr__(self):
        return f"<R package {self.name} {self.version} (session {self._s._proc.pid})>"


class _SessionR:
    def __init__(self, s):
        self._s = s

    @property
    def missing(self):
        from omopbridge.conversion import missing
        return missing

    def _h(self, name, *a, **k):
        return self._s._request("r", None, (name, a, k))

    def expr(self, code, **values):
        return self._h("expr", code, **values)

    def eval(self, text, *, convert="auto"):
        return self._h("eval", text, convert=convert)

    def vector(self, values, kind):
        return self._h("vector", values, kind)

    def na(self, kind="logical"):
        return self._h("na", kind)

    def formula(self, text):
        return self._h("formula", text)

    def _test(self, what):
        return self._s._request("test", None, (what,))
