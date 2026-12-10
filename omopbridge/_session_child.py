"""The child side of :class:`omopbridge.RSession` (ADR 0014). Private.

A session child is a fresh ``python -c`` process started by ``session.py``. It runs the
ordinary embedded OMOPBridge on the real ``Package``/``RFunction``/``RObject`` objects and
answers one request at a time over the pipes it inherited.

Protocol: a frame is an 8-byte big-endian length followed by a body. A body is a 4-byte
header length, a pickled header (plain data) and a pickled payload, which may carry
persistent references to R objects held in this process. Requests and responses carry a
sequence number. Any framing or decoding fault ends the session; nothing is ever
resynchronised. Both processes must trust each other: this is not a security boundary.

This module is imported by both sides. Importing it must not start R or load rpy2.
"""
from __future__ import annotations

import io
import os
import pickle
import signal
import struct
import sys
import threading
import time
import traceback
import warnings

# Started as: python -c BOOT, with one line of JSON configuration on stdin. The protocol uses copies of the inherited
# stdin/stdout pipes (os.dup makes them non-inheritable, PEP 446). Descriptors 0, 1 and 2 are
# then redirected, so console and native output from R and packages can only reach the
# session log, never the protocol.
BOOT = r"""
import json, os, sys
line = b""
while not line.endswith(b"\n"):
    c = os.read(0, 1)
    if not c:
        os._exit(1)
    line += c
cfg = json.loads(line)
pin, pout = os.dup(0), os.dup(1)
log = os.open(cfg["log"], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
null = os.open(os.devnull, os.O_RDONLY)
os.dup2(null, 0); os.dup2(log, 1); os.dup2(log, 2)
sys.path.insert(0, cfg["package_parent"])
from omopbridge import _session_child
_session_child.main(pin, pout, cfg)
"""

WATCHDOG_INTERVAL = 0.5          # seconds between parent-liveness checks in the child


# ======================================================================== shared
def versions() -> dict:
    """What must match between parent and child: interpreter and key package versions."""
    import importlib.metadata as md
    here = os.path.dirname(os.path.realpath(__file__))
    out = {"python": sys.version.split()[0], "omopbridge_dir": here}
    for name in ("rpy2", "pandas", "numpy"):
        try:
            out[name] = md.version(name)
        except md.PackageNotFoundError:
            out[name] = None
    return out


def frame(header: dict, payload: bytes) -> bytes:
    h = pickle.dumps(header, protocol=5)
    body = struct.pack(">I", len(h)) + h + payload
    return struct.pack(">Q", len(body)) + body


def split(body: bytes):
    (hl,) = struct.unpack(">I", body[:4])
    return pickle.loads(body[4:4 + hl]), memoryview(body)[4 + hl:]


# ======================================================================== child
def _write(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _read(fd: int, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = os.read(fd, n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return bytes(buf)


def _start_watchdog() -> None:
    """End this session's process group if the parent dies (best effort).

    EOF on the request pipe is noticed only while idle. During a long R call, or with
    forked R workers, only this thread notices re-parenting."""
    ppid = os.getppid()

    def watch() -> None:
        while True:
            time.sleep(WATCHDOG_INTERVAL)
            if os.getppid() != ppid:
                try:
                    os.write(2, b"[omopbridge] RSession parent process ended; stopping the session\n")
                finally:
                    os.killpg(os.getpgrp(), signal.SIGKILL)
    threading.Thread(target=watch, name="omopbridge-session-watchdog", daemon=True).start()


class _Interrupts:
    """SIGINT in the child interrupts R only while a request is being evaluated.

    While evaluating, the handler sets R's own ``R_interrupts_pending`` flag, which is what
    rpy2's event callback does for a ``KeyboardInterrupt``. R then raises its interrupt
    condition at its next interrupt check (loops, ``Sys.sleep``, package code that checks).
    Raising ``KeyboardInterrupt`` instead is unreliable: it can land in rpy2's callback
    wrapper, outside the code that converts it, and be lost (seen with CPU-bound loops, in
    embedded mode too).

    Outside the evaluation window (reading or sending a frame), the signal is only recorded,
    and it is applied when evaluation starts. Records and R's flag are cleared when a new
    request frame begins and when evaluation ends, so an interrupt cannot leak into the next
    request."""

    def __init__(self, backend) -> None:
        self.evaluating = False
        self.pending = False
        self.delivered = False
        self._backend = backend
        signal.signal(signal.SIGINT, self._handler)

    def _handler(self, signum, frame) -> None:
        if not self.evaluating:
            self.pending = True
            return
        self.delivered = True
        if not self._backend.set_interrupt_pending(True):
            raise KeyboardInterrupt

    def new_request(self) -> None:
        self.pending = self.delivered = False
        self._backend.set_interrupt_pending(False)

    def enter(self) -> None:
        self.evaluating = True
        if self.pending:
            self.pending, self.delivered = False, True
            raise KeyboardInterrupt

    def leave(self) -> None:
        self.evaluating = False
        self._backend.set_interrupt_pending(False)


def main(pin: int, pout: int, cfg: dict) -> None:
    fault = cfg.get("fault") or ""
    if fault == "startup_crash":
        os.kill(os.getpid(), signal.SIGSEGV)
    if fault == "startup_hang":
        time.sleep(3600)
    _start_watchdog()
    for stream in (sys.stdout, sys.stderr):      # now the log file: write through line by line
        try:
            stream.reconfigure(line_buffering=True)
        except Exception:
            pass

    import omopbridge as ob
    from omopbridge import conversion
    from omopbridge.objects import RObject
    from omopbridge.package import Package, RFunction

    registry: dict = {}
    counter = [0]
    with warnings.catch_warnings(record=True) as startup_warnings:
        warnings.simplefilter("always")
        env = None
        if cfg["environment"]:
            e = cfg["environment"]
            env = ob.Environment(e["name"], path=e["path"], isolated=e["isolated"], r_home=e["r_home"],
                                 repos=e["repos"] or None)
        rt = ob.configure(r_home=cfg["r_home"], environment=env)
        if fault == "startup_warning":
            warnings.warn("injected startup warning", RuntimeWarning)
    interrupts = _Interrupts(rt.backend)             # after configure(): rpy2 resets SIGINT while starting R
    info = {"pid": os.getpid(), "pgid": os.getpgrp(), "r_version": rt.r_version, "r_home": rt.r_home,
            "environment": None if env is None else env.name,
            "lib_paths": list(ob.r.eval("as.list(.libPaths())", convert="native") or []), **versions()}

    def wlist(ws) -> list:
        return [(w.category.__name__, str(w.message), list(getattr(w.message, "r_classes", ()) or ()))
                for w in ws]

    def ref_meta(obj) -> dict:
        if isinstance(obj, RObject):
            i = obj._inspect()
            return {"kind": "object", "classes": list(i["classes"]), "type": i["type"], "s4": bool(i["s4"]),
                    "length": int(i["length"]), "dim": i["dim"], "attrs": list(i["attrs"])}
        if isinstance(obj, Package):
            return {"kind": "package", "name": obj.name, "version": str(obj.version), "path": obj.path,
                    "exports": obj.list_exports(), "aliases": obj.aliases()}
        return {"kind": "function", "package": obj._package.name, "name": obj.r_name}

    class Out(pickle.Pickler):
        def __init__(self, f) -> None:
            super().__init__(f, protocol=5)
            self.new_ids: list = []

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
                    raise ob.InvalidHandleError(f"session reference {pid[1]} was already released") from None
            if pid[0] == "missing":
                return conversion.missing
            raise pickle.UnpicklingError(f"unknown persistent id {pid!r}")

    def send(header: dict, payload=None) -> None:
        f = io.BytesIO()
        p = Out(f)
        try:
            p.dump(payload)
        except BaseException:
            for i in p.new_ids:                   # a failed transfer forgets what it registered
                registry.pop(i, None)
            raise
        header["ids"] = p.new_ids
        header["registry"] = len(registry)
        for stream in (sys.stdout, sys.stderr):  # console output reaches the log before the reply
            try:
                stream.flush()
            except Exception:
                pass
        _write(pout, frame(header, f.getvalue()))

    def envelope(exc: BaseException) -> dict:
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
                "attrs": attrs,
                "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))}

    # The public operations a proxy may ask for; anything else is refused.
    function_props = {"__doc__", "__signature__"}
    function_methods = {"describe", "invoke"}
    object_props = {"names", "r_class", "slot_names"}
    object_methods = {"attr", "slot", "invoke", "to_python", "to_pandas"}
    package_methods = {"list_functions", "resolve", "describe", "metadata", "function_metadata",
                       "package_info", "export_metadata", "list_datasets", "dataset"}
    r_helpers = {"expr", "eval", "vector", "na", "formula"}

    def run(op, target, args, kwargs):
        if op == "import":
            if "environment" in kwargs:
                raise TypeError("RSession.import_package() takes no environment=: "
                                "a session's Environment is chosen when it starts")
            return ob.import_package(*args, **kwargs)
        if op == "r":
            name, a, k = args
            if name not in r_helpers:
                raise AttributeError(name)
            return getattr(ob.r, name)(*a, **k)
        if op == "getattr":
            return getattr(target, args[0])
        if op == "getitem":
            return target[args[0]]
        if op == "call":
            return target(*args, **kwargs)
        if op == "str":
            return str(target)
        if op == "prop":
            allowed = object_props if isinstance(target, RObject) else function_props
            if args[0] not in allowed:
                raise AttributeError(args[0])
            return getattr(target, args[0])
        if op == "method":
            name, a, k = args
            allowed = (object_methods if isinstance(target, RObject) else
                       package_methods if isinstance(target, Package) else function_methods)
            if name not in allowed:
                raise AttributeError(name)
            return getattr(target, name)(*a, **k)
        if op == "test" and cfg.get("testing"):
            return _test_op(args[0], ob, registry, conversion, pout, state)
        raise ValueError(f"unknown RSession operation {op!r}")

    state = {"stall": False}
    send({"kind": "ready", "seq": 0, "info": info, "warnings": wlist(startup_warnings)})
    while True:
        try:
            (n,) = struct.unpack(">Q", _read(pin, 8))
            interrupts.new_request()
            if state["stall"]:
                time.sleep(3600)                  # test hook: stop reading mid-request
            body = _read(pin, n)
        except (EOFError, OSError):
            os._exit(0)                           # the parent closed the pipe or ended
        header, payload = split(body)
        for i in header.get("release", ()):
            registry.pop(i, None)
        if header["op"] == "shutdown":
            send({"kind": "ok", "seq": header["seq"], "warnings": []}, None)
            os.close(pout)
            sys.exit(0)                           # a normal exit: R's exit finalisers run
        state["converters_before"] = sorted(conversion._R_CONVERTERS)
        refusals = []
        for cls in header.get("r_converters", ()):
            def refuse(_obj, _c=cls):
                raise ob.ConversionError(
                    f"a converter for R class {_c!r} is registered in the parent process; converters "
                    "do not apply inside an RSession, so this conversion is refused rather than "
                    "silently differing. Convert in the parent, or unregister the converter")
            refusals.append(conversion.register_converter(r_class=cls, to_python=refuse))
        with warnings.catch_warnings(record=True) as ws:
            warnings.simplefilter("always")
            warnings.simplefilter("ignore", ResourceWarning)     # ignored by default, as embedded
            try:
                try:
                    interrupts.enter()
                    target, args, kwargs = In(io.BytesIO(payload)).load()
                    result = run(header["op"], target, args, kwargs)
                    del target, args, kwargs
                finally:
                    interrupts.leave()
                status, out = "ok", result
            except BaseException as exc:          # noqa: BLE001 - every failure is reported back
                status, out = "error", envelope(exc)
            finally:
                for undo in refusals:
                    undo()
        reply = {"kind": status, "seq": header["seq"], "warnings": wlist(ws),
                 "interrupted": interrupts.delivered}
        try:
            send(dict(reply), out)
        except BaseException as exc:              # the result itself could not be transferred
            err = envelope(exc)
            err["message"] = f"the result could not be transferred to Python: {err['message']}"
            err["attrs"]["transfer"] = True
            send({**reply, "kind": "error"}, err)
        result = out = None                       # do not keep the last result alive


def _test_op(what, ob, registry, conversion, pout, state):
    """Fault injection for OMOPBridge's own tests. Reachable only when the parent started the
    session with its private testing flag; never through the environment."""
    if what == "registry":
        return {"size": len(registry), "r_converters": state["converters_before"]}   # before this request
    if what == "bad_result":                      # a result that cannot be pickled
        return (ob.r.eval("lm(dist ~ speed, cars)", convert="preserve"), threading.Lock())
    if what == "child_only":                      # a result the parent cannot unpickle
        import types
        m = sys.modules.setdefault("omb_child_only", types.ModuleType("omb_child_only"))
        m.Only = type("Only", (), {"__module__": "omb_child_only"})
        return (ob.r.eval("quote(x)", convert="preserve"), m.Only())
    if what == "custom_error":
        class CustomChildError(Exception):
            pass
        raise CustomChildError("injected")
    if what in ("partial_then_hang", "partial_then_crash"):
        _write(pout, struct.pack(">Q", 1 << 20) + b"0123456789")
        if what == "partial_then_crash":
            os.kill(os.getpid(), signal.SIGSEGV)
        time.sleep(3600)
    if what == "trickle":                         # a slow 10 MiB response
        _write(pout, struct.pack(">Q", 10 << 20))
        for _ in range(160):
            _write(pout, b"x" * (64 << 10))
            time.sleep(0.1)
        time.sleep(3600)
    if what == "stall_reading":
        state["stall"] = True
        return None
    raise ValueError(f"unknown test operation {what!r}")
