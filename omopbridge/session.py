"""Independent, persistent R sessions in their own processes (ADR 0014).

``RSession`` runs ordinary OMOPBridge in a child process with its own embedded R, and gives
the parent the same analytical API through private, composition-based proxies. Embedded
execution stays the default and is unchanged. Importing this module never starts R.

Typical notebook use::

    omb = RSession()                       # ready when this returns
    dplyr = omb.import_package("dplyr")
    ...
    omb.stop()                             # idempotent; the session's objects then raise

The two processes must trust each other: arguments and results travel as pickles over
private pipes. RSession isolates runtime state and ordinary failures (errors, crashes,
termination), not malicious code, and it shares the host's memory and CPU.
"""
from __future__ import annotations

import atexit
import io
import json
import os
import pickle
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import warnings
import weakref
from typing import Any, Optional

from . import _session_child as _child
from .exceptions import RSessionError

__all__ = ["RSession"]

_TICK = 0.05                     # seconds between lifecycle checks while waiting on the child
_MAX_FRAME = 64 << 30            # corruption guard (64 GiB), not a size limit
_INTERRUPT_GRACE = 2.0           # seconds R gets to stop after Ctrl-C before the session is ended
_LOG_DEFAULT = 10 << 20          # logs(): default bound on what is returned (10 MiB)
_RELAY_CHUNK = 64 << 10          # live output: bytes read per tick
_RELAY_BACKLOG = 1 << 20         # live output: further behind than this, skip ahead (marked)
_LOG_TAIL = 4000                 # characters of log attached to errors

# Private test controls (OMOPBridge's own tests only). Never read from the environment, so
# an inherited variable cannot switch destructive behaviour on.
_TESTING = False
_FAULT: Optional[str] = None

_SESSIONS: "weakref.WeakSet[RSession]" = weakref.WeakSet()


@atexit.register
def _stop_all() -> None:
    for s in list(_SESSIONS):
        try:
            s.stop()
        except Exception:
            pass


def _remove_log_dir(path: str, pid: int) -> None:
    if os.getpid() == pid:                           # not in a forked copy of the owner
        shutil.rmtree(path, ignore_errors=True)


class _Abort(Exception):
    """The session ended or is stopping: stop waiting for it."""


class _InterruptFailed(Exception):
    """Ctrl-C could not be completed safely; the session must be ended."""


class _SigintGuard:
    """While a request runs in the main thread, Ctrl-C sets a counter instead of raising.

    The request loop then decides, between whole reads and writes, whether the protocol can
    survive an interrupt. A ``KeyboardInterrupt`` raised in the middle of a read could lose
    bytes. Installed only over Python's default handler; any other handler is left alone,
    and then a ``KeyboardInterrupt`` simply ends the session."""

    def __init__(self) -> None:
        self.count = 0
        self._installed = False

    def __enter__(self) -> "_SigintGuard":
        if threading.current_thread() is threading.main_thread() and \
                signal.getsignal(signal.SIGINT) is signal.default_int_handler:
            signal.signal(signal.SIGINT, self._handler)
            self._installed = True
        return self

    def _handler(self, signum, frame) -> None:
        self.count += 1

    def __exit__(self, *exc) -> None:
        if self._installed:
            signal.signal(signal.SIGINT, signal.default_int_handler)


def _rebuild(err: dict) -> BaseException:
    """Rebuild a child exception from its envelope: an explicit set of types only."""
    from . import exceptions as E
    attrs = dict(err["attrs"])
    if attrs.pop("transfer", False):
        return RSessionError(err["message"], cause="transfer", remote_type=f"{err['module']}.{err['type']}",
                             remote_traceback=err["traceback"])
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
        exc = cls(err["message"], **kw)              # the class's own constructor
        for k, v in attrs.items():
            if k not in kw:                          # the child's values (incl. ImportError.name)
                setattr(exc, k, v)
    elif err["module"] == "builtins" and err["type"] in builtin:
        exc = builtin[err["type"]](*err["args"])
    else:
        exc = RSessionError(f"{err['type']}: {err['message']}", cause="remote_exception",
                            remote_type=f"{err['module']}.{err['type']}", remote_traceback=err["traceback"])
    exc.remote_traceback = err["traceback"]          # text only; local tracebacks are not rebuilt
    return exc


def _stacklevel() -> int:
    """Warnings point at the first frame outside OMOPBridge."""
    here = os.path.dirname(os.path.abspath(__file__))
    frame, level = sys._getframe(1), 1
    while frame is not None and os.path.dirname(os.path.abspath(frame.f_code.co_filename)) == here:
        frame, level = frame.f_back, level + 1
    return level


class RSession:
    """An independent, persistent R session in its own process.

    Use it to keep Python running if R crashes, to stop long work, to run analyses at the same
    time, or to run R in the background. It is used like ordinary OMOPBridge. Needs macOS or Linux.

    The constructor returns only when the session's R is running and its Python environment
    matches this one; otherwise it raises an error and leaves no process behind.

    Parameters
    ----------
    environment : Environment, optional
    r_home : str, optional
        The session's Environment and R installation. Left out, they follow the parent's embedded R
        if it is running, and otherwise the defaults a fresh ``omopbridge.configure`` would choose.
        Conflicting choices raise before anything starts.
    call_timeout : float, optional
        Seconds allowed for each analytical call; by default, no limit. It runs from acquiring the
        session's request lock to receiving the complete response; time spent waiting behind another
        thread's call is not counted. An exceeded call **ends the session**.
    startup_timeout : float, default 120
        Seconds allowed for startup.

    Raises
    ------
    RSessionError
        If the session cannot start. Later, if it stops or exceeds ``call_timeout``.
    RuntimeSelectionError
        If the Environment and R installation conflict, or no suitable R is found.
    ValueError
        If a timeout is not a positive number.

    Warnings
    --------
    A session separates failures. It is **not** a security barrier, and it shares this computer's
    memory and processor.

    Stopping a session does not always stop a query already running on a database server.

    Notes
    -----
    **Objects.** R objects, database connections and lazy tables stay in the session. Using one
    in another session, or in embedded R, raises ``InvalidHandleError``. Only what you convert, or
    what is returned as a plain value, comes to Python. The session starts fresh: options, the
    random-number state, loaded packages, objects and registered converters are never inherited.

    **Several at once.** One analytical call runs at a time per session. Use several sessions,
    with threads or ``concurrent.futures``, for parallel work. ``info()``, ``is_running()``,
    ``logs()`` and ``stop()`` never wait for a running call. ``stop()`` during a call ends the
    session at once, and the waiting callers receive ``RSessionError``.

    **Ctrl-C** during a call, in the main thread (including a notebook's *Interrupt kernel*):
    R is interrupted. If it stops within about two seconds and the reply arrives intact,
    the session is kept; otherwise it is ended. ``KeyboardInterrupt`` is raised either way.
    The interrupted operation is **not** rolled back: partial effects (changed objects,
    options, database writes) can remain.

    Examples
    --------
    >>> from omopbridge import RSession
    >>> omb = RSession()  # doctest: +SKIP
    >>> dplyr = omb.import_package("dplyr")  # doctest: +SKIP
    >>> omb.r.eval("1 + 1")  # doctest: +SKIP
    2.0
    >>> omb.stop()  # doctest: +SKIP
    True

    To stop it automatically at the end of a block, use ``with RSession() as omb:``.
    """

    def __init__(self, environment: Any = None, *, r_home: Optional[str] = None,
                 call_timeout: Optional[float] = None, startup_timeout: float = 120.0):
        from . import runtime
        from .environment import _subprocess_env, r_installation, select_r
        from .exceptions import RuntimeSelectionError
        for name, value in (("call_timeout", call_timeout), ("startup_timeout", startup_timeout)):
            if value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0):
                raise ValueError(f"{name} must be a positive number of seconds")
        rt = runtime._RUNTIME                        # the parent's effective configuration, if R runs
        if rt is not None and environment is None:
            environment = rt.environment
        if environment is not None and environment.r_home and r_home and \
                os.path.realpath(environment.r_home) != os.path.realpath(r_home):
            raise RuntimeSelectionError(f"Environment {environment.name!r} is bound to R at {environment.r_home}, "
                                        f"but r_home={r_home!r} was requested")
        spec = environment.r_version if environment is not None else None
        r_home = r_home or (environment.r_home if environment is not None else None)
        if not r_home and rt is not None and (spec is None or spec.satisfied_by(rt.r_version)):
            r_home = rt.r_home
        if not r_home and spec is None:
            # the R the environment names, as for the embedded R: the child process does not inherit
            # R_HOME, and must not fall back to another R on PATH
            r_home = os.environ.get("R_HOME") or None
        if spec is not None:                         # checked in a subprocess; R is not started here
            r_home = select_r(r_home, spec).home
        elif r_home:
            r_home = r_installation(r_home).home
        self._pid, self._owner = os.getpid(), None
        self.call_timeout = call_timeout
        self._state, self._cause, self._cleanup_ok = "starting", "", None
        self._state_lock, self._req_lock = threading.Lock(), threading.Lock()
        self._release: list = []
        self._proxies, self._seq, self._child_registry = 0, 0, None
        self._info: dict = {}
        self._relay_lock = threading.Lock()
        # The log directory outlives stop() and failures so logs() keeps working; it is removed
        # when this object is garbage-collected or the interpreter exits.
        self._dir = tempfile.mkdtemp(prefix="omopbridge-session-")
        self._log = os.path.join(self._dir, "session.log")
        self._log_pos = 0
        weakref.finalize(self, _remove_log_dir, self._dir, self._pid)
        package_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cfg = {"log": self._log, "package_parent": package_parent, "r_home": r_home,
               "environment": None if environment is None else
               {"name": environment.name, "path": str(environment.path), "isolated": environment.isolated,
                "r_home": environment.r_home, "repos": list(environment.repos)},
               "testing": _TESTING, "fault": _FAULT if _TESTING else None}
        logf = open(self._log, "ab")
        try:
            self._proc = subprocess.Popen(
                [sys.executable, "-c", _child.BOOT], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=logf, bufsize=0, env=_subprocess_env(r_home),
                start_new_session=True, close_fds=True)
        finally:
            logf.close()
        self._wfd, self._rfd = self._proc.stdin.fileno(), self._proc.stdout.fileno()
        try:                                         # not argv: `ps` shows argv, repos may hold credentials
            self._proc.stdin.write(json.dumps(cfg).encode() + b"\n")
        except BrokenPipeError:
            pass                                     # reported below as a startup failure
        os.set_blocking(self._wfd, False)
        os.set_blocking(self._rfd, False)
        _SESSIONS.add(self)
        try:
            header, _ = self._read_startup(time.monotonic() + startup_timeout)
            self._info = header["info"]
            mine = _child.versions()
            differ = {k: (mine[k], self._info.get(k)) for k in mine if mine[k] != self._info.get(k)}
            if differ:
                raise RSessionError("the session's Python environment differs from this one "
                                    f"(this process, session): {differ}", stage="startup",
                                    cause="environment_mismatch")
            with self._state_lock:
                self._state = "ready"
            self._warn(header["warnings"])
        except TimeoutError:
            self._terminate("startup_timeout")
            raise RSessionError(f"the session was not ready within startup_timeout={startup_timeout} s and was "
                                "ended", stage="startup", cause="startup_timeout", cleanup_ok=self._cleanup_ok,
                                log_tail=self._tail()) from None
        except BaseException as exc:
            self._terminate("startup failed")
            if isinstance(exc, RSessionError):
                exc.cleanup_ok = self._cleanup_ok
            raise

    # ---------------------------------------------------------------- public analytical surface
    def import_package(self, name: str, **kwargs: Any) -> Any:
        """Import an R package in this session.

        Parameters
        ----------
        name : str
            The R package.
        **kwargs
            As in ``omopbridge.import_package``, except ``environment=``: a session's Environment is
            fixed when it starts.

        Returns
        -------
        object
            A package proxy, used like a ``Package``.

        Raises
        ------
        RSessionError
            If the session has stopped, or exceeds ``call_timeout``.

        See Also
        --------
        omopbridge.import_package : the other errors it can raise.
        """
        return self._request("import", None, (name,), kwargs)

    @property
    def r(self) -> "_SessionR":
        """The helpers of ``omopbridge.r`` (``eval``, ``expr``, ``formula``, ``na``, ``vector``,
        ``missing``), creating objects owned by this session.
        """
        return _SessionR(self)

    # ---------------------------------------------------------------- lifecycle (local only)
    def info(self) -> dict:
        """State, process and version facts. Local: never sends a request to the session.

        Returns
        -------
        dict
            ``live_proxies`` counts this process's objects of the session. ``child_registry`` counts the
            R objects the session holds for them, as of its last reply. Objects released here are freed
            in the session with the next request (``pending_releases``).
        """
        return {"state": self._state, "cause": self._cause or None, "pid": self._proc.pid,
                "exit_code": self._proc.returncode, "call_timeout": self.call_timeout,
                "live_proxies": self._proxies, "pending_releases": len(self._release),
                "child_registry": self._child_registry, "log_file": self._log, **self._info}

    def is_running(self) -> bool:
        """True while the session is ready for calls (local; never waits)."""
        return os.getpid() == self._pid and self._state == "ready" and self._proc.poll() is None

    def logs(self, max_bytes: Optional[int] = _LOG_DEFAULT) -> str:
        """The session's console and diagnostic output (redacted), during and after it.

        Parameters
        ----------
        max_bytes : int or None, default 10 MiB
            Return only the most recent output, after a line saying how much was omitted. None returns
            the whole log.

        Returns
        -------
        str

        Raises
        ------
        ValueError
            If ``max_bytes`` is not positive.

        Notes
        -----
        The log file itself is complete and unbounded on disk. It is deleted when this object is
        garbage-collected or Python exits.
        """
        from .environment import redact
        if max_bytes is not None and (not isinstance(max_bytes, int) or isinstance(max_bytes, bool)
                                      or max_bytes <= 0):
            raise ValueError("max_bytes must be a positive number of bytes, or None for the whole log")
        try:
            with open(self._log, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                omitted = 0
                if max_bytes is not None and size > max_bytes:
                    f.seek(size - max_bytes)
                    data = f.read(max_bytes)
                    cut = data.find(b"\n") + 1            # start at a whole line
                    data = data[cut:]
                    omitted = size - len(data)
                else:
                    data = f.read()
        except OSError:
            return ""
        text = redact(data.decode(errors="replace"))
        if omitted:
            text = (f"[omopbridge: the first {omitted} bytes of this session's log are omitted; "
                    "logs(max_bytes=None) returns all of it]\n" + text)
        return text

    def stop(self) -> bool:
        """End the session and everything it started (its process group). Idempotent.

        An idle session is asked to exit normally first, so R's exit handlers run; a busy
        one is ended at once. In a forked copy of the owning process it does nothing: the session is
        not its to end.

        Returns
        -------
        bool
            True when no process of the session remains.
        """
        if os.getpid() != self._pid:
            return False
        with self._state_lock:
            if self._state in ("stopping", "stopped"):
                first = False
            else:
                first, self._state = True, "stopping"
                self._cause = self._cause or "stopped by stop()"
        if not first:
            deadline = time.monotonic() + 10
            while self._state != "stopped" and time.monotonic() < deadline:
                time.sleep(_TICK)
            if self._state != "stopped":             # the first stop() was interrupted: finish it
                self._terminate(None)
            return bool(self._cleanup_ok)
        try:
            if self._req_lock.acquire(blocking=False):    # idle: ask the child to exit normally
                try:
                    self._seq += 1
                    self._write(_child.frame({"op": "shutdown", "seq": self._seq, "release": []},
                                             pickle.dumps(None)), time.monotonic() + 2.0, lifecycle=True)
                    self._proc.wait(timeout=5.0)
                except Exception:
                    pass
                finally:
                    self._req_lock.release()
        finally:
            self._terminate(None)                         # also after Ctrl-C here
        return bool(self._cleanup_ok)

    def __enter__(self) -> "RSession":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def __del__(self) -> None:
        try:
            if self._state != "stopped":
                self.stop()
        except Exception:
            pass

    def __repr__(self) -> str:
        return f"<RSession pid={self._proc.pid} {self._state}>"

    # ---------------------------------------------------------------- process control
    def _terminate(self, cause: Optional[str]) -> None:
        from .environment import _kill_process_tree
        if os.getpid() != self._pid:
            return
        with self._state_lock:
            if self._state == "stopped":
                return
            if cause and not self._cause:
                self._cause = cause
            self._state = "stopping"
        _kill_process_tree(self._proc)                # SIGKILL to the whole process group
        ok, deadline = False, time.monotonic() + 2.0
        while not ok:                                 # killed descendants may wait to be reaped
            try:
                os.killpg(self._proc.pid, 0)          # anything of the group left?
            except ProcessLookupError:
                ok = True
            except PermissionError:
                pass
            if not ok:
                if time.monotonic() > deadline:
                    break
                time.sleep(_TICK)
        # Close the pipes only while no other thread can be using them: a closed descriptor's
        # number can be reused at once by an unrelated file.
        mine = self._owner == threading.get_ident()
        if mine or self._req_lock.acquire(timeout=5.0):
            try:
                for f in (self._proc.stdin, self._proc.stdout):
                    try:
                        f.close()
                    except Exception:
                        pass
            finally:
                if not mine:
                    self._req_lock.release()
        self._cleanup_ok = ok and self._proc.returncode is not None
        with self._state_lock:
            self._state = "stopped"
        self._relay(final=True)

    def _tail(self) -> str:
        return self.logs(max_bytes=64 << 10)[-_LOG_TAIL:]

    def _dead(self, what: str, stage: str) -> RSessionError:
        from .environment import _signal_name
        try:
            self._proc.wait(timeout=2.0)               # EOF can arrive before the exit status
        except subprocess.TimeoutExpired:
            pass
        rc = self._proc.returncode
        sig = _signal_name(rc)
        return RSessionError(f"{what} (exit code {rc}{', ' + sig if sig else ''})", stage=stage,
                             cause="process_exit", exit_code=rc, signal=sig, log_tail=self._tail())

    # ---------------------------------------------------------------- bounded I/O
    def _alive(self, lifecycle: bool = False) -> None:
        if (not lifecycle and self._state != "ready") or self._proc.poll() is not None:
            raise _Abort

    def _write(self, data: bytes, deadline: Optional[float], lifecycle: bool = False) -> None:
        view = memoryview(data)
        while view:
            self._alive(lifecycle)
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError
            if select.select([], [self._wfd], [], _TICK)[1]:
                try:
                    view = view[os.write(self._wfd, view[:1 << 20]):]
                except BlockingIOError:
                    pass
                except BrokenPipeError:
                    raise _Abort from None

    def _read_startup(self, deadline: float):
        reader = _FrameReader()
        while True:
            if self._proc.poll() is not None and not select.select([self._rfd], [], [], 0)[0]:
                raise self._dead("the session process exited during startup", "startup")
            if time.monotonic() > deadline:
                raise TimeoutError
            if select.select([self._rfd], [], [], _TICK)[0]:
                if not reader.feed(self._rfd):
                    raise self._dead("the session process exited during startup", "startup")
                if reader.done:
                    return reader.result()

    # ---------------------------------------------------------------- requests
    def _request(self, op: str, target: Any = None, args: tuple = (), kwargs: Optional[dict] = None) -> Any:
        if os.getpid() != self._pid:
            raise RSessionError("this RSession belongs to the process that created it, not to a forked copy; "
                                "create a new RSession here", cause="unsupported")
        if self._owner == threading.get_ident():
            raise RSessionError("an RSession call was made while this thread is already inside one (for example "
                                "from a __del__ method)", cause="unsupported")
        kwargs = kwargs or {}
        payload = self._dumps((target, args, kwargs), _user_values(op, args, kwargs))   # outside the lock
        with self._req_lock:
            self._owner = threading.get_ident()
            try:
                rheader, body, interrupted = self._locked_request(op, payload)
            finally:
                self._owner = None
        made: set = set()
        try:
            self._relay(final=True)
            if interrupted:                                   # still in step; the result is discarded
                raise KeyboardInterrupt("the R call was interrupted; the RSession was kept. The operation "
                                        "was not rolled back")
            try:
                value = self._loads(body, made)
            except Exception as exc:
                raise RSessionError(f"the result could not be rebuilt in this Python process: "
                                    f"{type(exc).__name__}: {exc}", cause="transfer") from exc
        except BaseException:
            self._release.extend(i for i in rheader["ids"] if i not in made)
            raise
        self._warn(rheader["warnings"])
        if rheader["kind"] == "error":
            raise _rebuild(value)
        return value

    def _locked_request(self, op: str, payload: bytes):
        """One request and its matched reply, holding the request lock: (header, body, interrupted)."""
        from . import conversion
        with _SigintGuard() as guard:
            if self._state != "ready":
                raise RSessionError(f"this RSession is {self._state} ({self._cause})", cause="stopped")
            self._seq += 1
            seq = self._seq
            n = len(self._release)                            # __del__ may append at any time
            release = self._release[:n]
            del self._release[:n]
            data = _child.frame({"op": op, "seq": seq, "release": release,
                                 "r_converters": sorted(conversion._R_CONVERTERS)}, payload)
            deadline = time.monotonic() + self.call_timeout if self.call_timeout else None
            try:
                rheader, body = self._exchange(data, deadline, guard)
            except _NotSent:
                self._release[:0] = release                   # nothing reached the child
                raise KeyboardInterrupt from None
            except _InterruptFailed as e:
                self._terminate("interrupted")
                raise KeyboardInterrupt(f"the RSession was ended: {e}") from None
            except TimeoutError:
                self._terminate("call_timeout")
                if guard.count:
                    raise KeyboardInterrupt("the RSession was ended (call_timeout reached)") from None
                raise RSessionError(
                    f"the call exceeded call_timeout={self.call_timeout} s; the session was ended. "
                    "Database work it started may continue on the server until the server notices",
                    cause="call_timeout", cleanup_ok=self._cleanup_ok, log_tail=self._tail()) from None
            except RSessionError:
                self._terminate("protocol")
                raise
            except Exception as exc:                          # _Abort, a closed pipe, or a malformed frame
                if self._state in ("stopping", "stopped"):
                    raise RSessionError(f"the session was stopped while this call was running "
                                        f"({self._cause})", cause="stopped",
                                        cleanup_ok=self._cleanup_ok) from None
                if isinstance(exc, _Abort):
                    err = self._dead("the session process ended during the call", "call")
                    self._terminate("process_exit")
                    err.cleanup_ok = self._cleanup_ok
                    raise err from None
                self._terminate("protocol")
                raise RSessionError(f"protocol error: {type(exc).__name__}: {exc}; the session was ended",
                                    cause="protocol", cleanup_ok=self._cleanup_ok) from exc
            except BaseException:                             # never resume reading after this
                self._terminate("interrupted")
                raise
            if rheader.get("seq") != seq:
                self._terminate("protocol")
                raise RSessionError(f"protocol error: reply {rheader.get('seq')} to request {seq}; the session "
                                    "was ended", cause="protocol", cleanup_ok=self._cleanup_ok)
            self._child_registry = rheader.get("registry")
        return rheader, body, bool(guard.count)

    def _exchange(self, data: bytes, deadline: Optional[float], guard: _SigintGuard):
        """Send one request and read its reply, honouring deadline, stop() and Ctrl-C."""
        view = memoryview(data)
        reader = _FrameReader()
        grace: Optional[float] = None
        signalled = False
        while True:
            if guard.count:
                if not signalled and len(view) == len(data):
                    raise _NotSent
                if guard.count > 1:
                    raise _InterruptFailed("a second interrupt arrived before R had stopped")
                if grace is None:
                    grace = time.monotonic() + _INTERRUPT_GRACE
                if not view and not signalled:                 # the whole request is with the child
                    try:
                        os.kill(self._proc.pid, signal.SIGINT)
                    except ProcessLookupError:
                        pass
                    signalled = True
            now = time.monotonic()
            if grace is not None and now > grace:
                raise _InterruptFailed(f"R did not stop within {_INTERRUPT_GRACE:g} s of the interrupt")
            if deadline is not None and now > deadline:
                raise TimeoutError
            self._alive()
            if view:
                if select.select([], [self._wfd], [], _TICK)[1]:
                    try:
                        view = view[os.write(self._wfd, view[:1 << 20]):]
                    except BlockingIOError:
                        pass
                    except BrokenPipeError:
                        raise _Abort from None
                continue
            self._relay()
            if select.select([self._rfd], [], [], _TICK)[0]:
                if not reader.feed(self._rfd):
                    raise _Abort
                if reader.done:
                    return reader.result()

    def _warn(self, items: list) -> None:
        from .exceptions import RWarning
        level = _stacklevel()
        for cat, msg, classes in items:
            if cat == "RWarning":
                warnings.warn(RWarning(msg, classes), stacklevel=level)
            else:
                import builtins
                c = getattr(builtins, cat, None)
                if not (isinstance(c, type) and issubclass(c, Warning)):
                    c = UserWarning                       # a package's own category: by message only
                warnings.warn(c(f"[RSession] {msg}"), stacklevel=level)

    def _dumps(self, obj: Any, user_values: tuple = ()) -> bytes:
        from . import conversion
        from .exceptions import ConversionError, InvalidHandleError
        from .objects import RObject
        from .package import Package, RFunction
        user_types = tuple(t for t, _ in conversion._PY_CONVERTERS)
        me = self

        class Out(pickle.Pickler):
            def persistent_id(self, o):
                if isinstance(o, _Proxy):
                    if o._s is not me:
                        raise InvalidHandleError(f"this R object belongs to another RSession (pid {o._s._proc.pid}); "
                                                 "objects never move between sessions")
                    return ("ref", o._id)
                if isinstance(o, (RObject, Package, RFunction)):
                    raise InvalidHandleError("this R object belongs to the embedded R of this process, not to the "
                                             "RSession; create it in the session instead")
                if o is conversion.missing:
                    return ("missing",)
                return None

        class Check(Out):                             # only values meant for R, not our own structure
            def persistent_id(self, o):
                if user_types and isinstance(o, user_types):
                    raise ConversionError(f"a converter for Python {type(o).__name__} is registered in this process; "
                                          "converters do not apply inside an RSession. Convert the value first")
                return super().persistent_id(o)
        f = io.BytesIO()
        try:
            if user_types:
                for value in user_values:
                    Check(_Discard(), protocol=5).dump(value)
            Out(f, protocol=5).dump(obj)
        except (pickle.PicklingError, TypeError, AttributeError) as exc:
            raise RSessionError(f"an argument cannot be sent to the RSession: {type(exc).__name__}: {exc}",
                                cause="transfer") from exc
        return f.getvalue()

    def _loads(self, body, made: set) -> Any:
        from . import conversion
        me = self
        kinds = {"object": _SessionObject, "package": _SessionPackage, "function": _SessionFunction}

        class In(pickle.Unpickler):
            def persistent_load(self, pid):
                if pid[0] == "missing":
                    return conversion.missing
                _, i, meta = pid
                made.add(i)
                return kinds[meta["kind"]](me, i, meta)
        return In(io.BytesIO(body)).load()

    # ---------------------------------------------------------------- live output (best effort)
    def _relay(self, final: bool = False) -> None:
        """Copy new log output to sys.stdout. Presentation only: it reads a bounded amount,
        never raises, and never affects the call. Output may arrive late; logs() is the record."""
        if not self._relay_lock.acquire(blocking=False):
            return
        try:
            from .environment import redact
            with open(self._log, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                if size - self._log_pos > _RELAY_BACKLOG:     # too far behind: skip, and say so
                    skipped = size - _RELAY_CHUNK - self._log_pos
                    self._log_pos = size - _RELAY_CHUNK
                    sys.stdout.write(f"[omopbridge: {skipped} bytes of session output not shown here; "
                                     "see RSession.logs()]\n")
                budget = _RELAY_BACKLOG if final else _RELAY_CHUNK
                f.seek(self._log_pos)
                data = f.read(budget)
            if not final:
                data = data[:data.rfind(b"\n") + 1]           # whole lines while the call runs
            if data:
                self._log_pos += len(data)
                sys.stdout.write(redact(data.decode(errors="replace")))
                sys.stdout.flush()
        except Exception:
            pass
        finally:
            self._relay_lock.release()


def _user_values(op: str, args: tuple, kwargs: dict) -> tuple:
    """The values in a request that R would receive, i.e. that converters would apply to."""
    if op == "call":
        return (*args, *kwargs.values())
    if op == "r" and args[0] == "expr":
        return tuple(args[2].values())
    if op == "method" and args[0] == "invoke":
        a, k = (tuple(args[1]) + ((), None))[:2] if len(args[1]) < 2 else args[1][:2]
        return (*a, *(k or {}).values())
    return ()


class _Discard:
    def write(self, data: Any) -> int:
        return len(data)


class _NotSent(Exception):
    """Ctrl-C arrived before any byte of the request was sent."""


class _FrameReader:
    """Incremental reader of one frame from a non-blocking descriptor."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.need: Optional[int] = None

    @property
    def done(self) -> bool:
        return self.need is not None and len(self.buf) >= self.need

    def feed(self, fd: int) -> bool:
        want = (8 - len(self.buf)) if self.need is None else (self.need - len(self.buf))
        try:
            chunk = os.read(fd, min(want, 1 << 22))
        except BlockingIOError:
            return True
        if not chunk:
            return False
        self.buf += chunk
        if self.need is None and len(self.buf) == 8:
            (n,) = struct.unpack(">Q", bytes(self.buf))
            if n > _MAX_FRAME:
                raise RSessionError(f"protocol error: frame length {n}", cause="protocol")
            self.need, self.buf = n, bytearray()
        return True

    def result(self):
        return _child.split(bytes(self.buf))


# ------------------------------------------------------------------------ proxies
class _Proxy:
    """A reference to an R object, package or function held by one RSession."""
    __slots__ = ("_s", "_id", "_meta", "_cache", "__weakref__")

    def __init__(self, s: RSession, i: int, meta: dict) -> None:
        self._s, self._id, self._meta, self._cache = s, i, meta, {}
        s._proxies += 1

    def __del__(self) -> None:
        try:
            s = self._s
            s._proxies -= 1
            s._release.append(self._id)              # no I/O here: sent with the next request
        except Exception:
            pass

    def __reduce__(self):
        raise TypeError("objects of an RSession cannot be pickled or copied; they live in their session")

    def __omopbridge_sexp__(self, rt: Any) -> Any:  # passed to the embedded R: refused
        from .exceptions import InvalidHandleError
        raise InvalidHandleError(f"this R object belongs to RSession pid {self._s._proc.pid}, not to the "
                                 "embedded R of this process; objects never move between runtimes")


class _SessionObject(_Proxy):
    """An R value held by an RSession: the public operations of :class:`omopbridge.RObject`.
    ``isinstance(x, RObject)`` is False for it."""
    __slots__ = ()
    classes = property(lambda self: tuple(self._meta["classes"]))
    typeof = property(lambda self: self._meta["type"])
    is_s4 = property(lambda self: self._meta["s4"])
    dim = property(lambda self: self._meta["dim"])
    attribute_names = property(lambda self: list(self._meta["attrs"]))
    is_lazy_table = property(lambda self: "tbl_lazy" in self._meta["classes"])

    @property
    def names(self) -> Any:
        if "names" not in self._cache:
            self._cache["names"] = self._s._request("prop", self, ("names",))
        return self._cache["names"]

    @property
    def r_class(self) -> Any:
        return self._s._request("prop", self, ("r_class",))

    @property
    def slot_names(self) -> Any:
        return self._s._request("prop", self, ("slot_names",))

    @property
    def native(self) -> Any:
        raise RSessionError("objects of an RSession have no local rpy2 object (.native/.rpy2); "
                            "they live in the session process", cause="unsupported")

    @property
    def rpy2(self) -> Any:
        raise RSessionError("objects of an RSession have no local rpy2 object (.native/.rpy2); "
                            "they live in the session process", cause="unsupported")

    def __len__(self) -> int:
        return int(self._meta["length"])

    def __getitem__(self, key: Any) -> Any:
        return self._s._request("getitem", self, (key,))

    def __iter__(self):
        for i in range(len(self)):
            yield self[i]

    def __contains__(self, name: object) -> bool:
        return name in (self.names or [])

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._s._request("call", self, args, kwargs)

    def _m(self, name: str, *a: Any, **k: Any) -> Any:
        return self._s._request("method", self, (name, a, k))

    def attr(self, name: str) -> Any:
        return self._m("attr", name)

    def slot(self, name: str) -> Any:
        return self._m("slot", name)

    def invoke(self, args: Any = (), kwargs: Optional[dict] = None, *, convert: str = "auto") -> Any:
        return self._m("invoke", args, kwargs, convert=convert)

    def pipe(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        return fn(self, *args, **kwargs)              # composed here, like RObject.pipe

    def to_python(self, *, converter: Optional[str] = None, nullable: bool = False) -> Any:
        return self._m("to_python", converter=converter, nullable=nullable)

    def to_pandas(self, *, nullable: bool = False) -> Any:
        return self._m("to_pandas", nullable=nullable)

    def __array__(self, dtype: Any = None, copy: Any = None) -> Any:
        arr = self.to_python(converter="numpy")
        return arr if dtype is None else arr.astype(dtype)

    def __str__(self) -> str:
        return self._s._request("str", self)

    def __repr__(self) -> str:
        return f"RObject(classes={self.classes!r}, type={self.typeof!r}, session={self._s._proc.pid})"


class _SessionFunction(_Proxy):
    """An R function of a package in an RSession: the public operations of
    :class:`omopbridge.RFunction`."""
    __slots__ = ()
    r_name = property(lambda self: self._meta["name"])
    __name__ = property(lambda self: self._meta["name"])

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._s._request("call", self, args, kwargs)

    def invoke(self, args: Any = (), kwargs: Optional[dict] = None, *, convert: str = "auto") -> Any:
        return self._s._request("method", self, ("invoke", (args, kwargs), {"convert": convert}))

    def describe(self) -> dict:
        return self._s._request("method", self, ("describe", (), {}))

    @property
    def __signature__(self) -> Any:
        if "sig" not in self._cache:
            self._cache["sig"] = self._s._request("prop", self, ("__signature__",))
        return self._cache["sig"]

    @property
    def __doc__(self) -> Any:  # type: ignore[override]
        if "doc" not in self._cache:
            self._cache["doc"] = self._s._request("prop", self, ("__doc__",))
        return self._cache["doc"]

    def __repr__(self) -> str:
        return f"<R function {self._meta['package']}::{self._meta['name']} (session {self._s._proc.pid})>"


class _SessionPackage(_Proxy):
    """An R package imported into an RSession: the public operations of
    :class:`omopbridge.Package`."""
    __slots__ = ()
    name = property(lambda self: self._meta["name"])
    version = property(lambda self: self._meta["version"])
    path = property(lambda self: self._meta["path"])

    def list_exports(self) -> list:
        return list(self._meta["exports"])

    def aliases(self) -> dict:
        return dict(self._meta["aliases"])

    def __getattr__(self, attr: str) -> Any:
        if attr.startswith("_"):
            raise AttributeError(attr)
        cache = object.__getattribute__(self, "_cache")
        if attr in cache:
            return cache[attr]
        value = self._s._request("getattr", self, (attr,))
        if isinstance(value, _SessionFunction):       # data exports are read afresh, as embedded
            cache[attr] = value
        return value

    def __getitem__(self, name: str) -> Any:
        return self._s._request("getitem", self, (name,))

    def __dir__(self) -> list:
        return sorted({n for n in self._meta["exports"] if n.isidentifier()} | set(self._meta["aliases"]))

    def _m(self, name: str, *a: Any, **k: Any) -> Any:
        return self._s._request("method", self, (name, a, k))

    def list_functions(self) -> list:
        return self._m("list_functions")

    def resolve(self, name: str) -> str:
        return self._m("resolve", name)

    def describe(self, name: str) -> dict:
        return self._m("describe", name)

    def metadata(self) -> dict:
        return self._m("metadata")

    def function_metadata(self, name: str, *, documentation: bool = True) -> dict:
        return self._m("function_metadata", name, documentation=documentation)

    def package_info(self) -> dict:
        return self._m("package_info")

    def export_metadata(self, path: Any = None, *, functions: bool = True, documentation: bool = True) -> dict:
        return self._m("export_metadata", path, functions=functions, documentation=documentation)

    def list_datasets(self) -> list:
        return self._m("list_datasets")

    def dataset(self, name: str, *, convert: str = "preserve") -> Any:
        return self._m("dataset", name, convert=convert)

    def __repr__(self) -> str:
        return f"<R package {self.name} {self.version} (session {self._s._proc.pid})>"


class _SessionR:
    """``session.r``: the helpers of :data:`omopbridge.r`, owned by one session."""

    def __init__(self, s: RSession) -> None:
        self._s = s

    @property
    def missing(self) -> Any:
        from .conversion import missing
        return missing

    def _h(self, name: str, /, *a: Any, **k: Any) -> Any:
        return self._s._request("r", None, (name, a, k))

    def eval(self, text: str, *, convert: str = "auto") -> Any:
        return self._h("eval", text, convert=convert)

    def expr(self, code: Any, **values: Any) -> Any:
        return self._h("expr", code, **values)

    def formula(self, text: str) -> Any:
        return self._h("formula", text)

    def na(self, kind: str = "logical") -> Any:
        return self._h("na", kind)

    def vector(self, values: Any, kind: str) -> Any:
        return self._h("vector", values, kind)

    def _test(self, what: str) -> Any:               # OMOPBridge's own tests only
        return self._s._request("test", None, (what,))
