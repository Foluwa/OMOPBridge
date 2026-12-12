"""Run existing R Shiny applications in independent native R processes.

One generic mechanism for any R Shiny application: OMOPBridge starts ``Rscript`` (never the
embedded R) with the chosen R installation and library paths, runs ``shiny::runApp`` on

- an application directory (``app.R``, or ``ui.R`` + ``server.R``), e.g. one written by a
  package's own generator (``OmopViewer::exportStaticApp``, ``PhenotypeR::shinyDiagnostics``,
  each with ``open = FALSE``), or
- an R expression evaluated in that process: if it returns a Shiny app object
  (``shiny::shinyApp``, ``OmopViewer::launchDynamicApp()``) it is run; if it starts the app
  itself (a package launcher), it can use ``.omb_host`` and ``.omb_port``, and
  ``options(shiny.host, shiny.port, shiny.launch.browser = FALSE)`` are already set.

OMOPBridge manages the lifecycle only: port, readiness, logs, termination and cleanup. The R
packages provide the application. Data reaches the process through files the analytical
session wrote (exported summarised results, generated app directories, SQLite, RDS): live R
objects and connections are never transferred.

HTTP readiness means the Shiny server answers; it does not show that every reactive output
works. The app listens on loopback by default; this is local execution, not deployment.
"""
from __future__ import annotations

import atexit
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import weakref
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from .exceptions import OMOPBridgeError

PathLike = Union[str, "os.PathLike[str]"]
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_RUNNING: "weakref.WeakSet[ShinyApp]" = weakref.WeakSet()

_LAUNCH_R = r"""
local({
  libs <- Sys.getenv("OMB_SHINY_LIBS")
  if (nzchar(libs)) .libPaths(c(strsplit(libs, .Platform$path.sep, fixed = TRUE)[[1]],
                                 if (Sys.getenv("OMB_SHINY_ISOLATED") == "1") character() else .libPaths()))
})
# packages installed without an Environment (ADR 0015), unless the app's Environment is isolated
local({
  home <- Sys.getenv("OMB_HOME")
  lib <- file.path(home, "library", sprintf("R-%s.%s-%s", R.version$major,
                                             sub("[.].*$", "", R.version$minor), R.version$arch))
  if (nzchar(home) && dir.exists(lib) && Sys.getenv("OMB_SHINY_ISOLATED") != "1") .libPaths(c(.libPaths(), lib))
})
.omb_host <- Sys.getenv("OMB_SHINY_HOST")
.omb_port <- as.integer(Sys.getenv("OMB_SHINY_PORT"))
options(shiny.host = .omb_host, shiny.port = .omb_port, shiny.launch.browser = FALSE)
.omb_kind <- Sys.getenv("OMB_SHINY_KIND")
.omb_source <- Sys.getenv("OMB_SHINY_SOURCE")
if (identical(.omb_kind, "directory")) {
  shiny::runApp(.omb_source, host = .omb_host, port = .omb_port, launch.browser = FALSE)
} else {
  .omb_value <- eval(parse(text = .omb_source), envir = globalenv())
  if (inherits(.omb_value, "shiny.appobj"))
    shiny::runApp(.omb_value, host = .omb_host, port = .omb_port, launch.browser = FALSE)
}
"""


class ShinyAppError(OMOPBridgeError, RuntimeError):
    """A Shiny application could not be started, stopped unexpectedly, or could not be stopped.

    The message states what failed, the identifiable cause, host and port, exit code or signal,
    the original R error, a suggestion and whether cleanup succeeded.

    Attributes
    ----------
    log_tail : str
        The end of R's output, redacted.
    r_error : str
        R's own error, if known.
    exit_code : int or None
    signal : str or None
        How the process ended.
    host : str or None
    port : int or None
    cleanup_ok : bool or None
        True when no process owned by the app is left running.
    """

    def __init__(self, message: str, *, log_tail: str = "", exit_code: Optional[int] = None,
                 signal: Optional[str] = None, r_error: str = "", host: Optional[str] = None,
                 port: Optional[int] = None, cleanup_ok: Optional[bool] = None):
        super().__init__(message)
        self.log_tail = log_tail
        self.exit_code = exit_code
        self.signal = signal
        self.r_error = r_error
        self.host = host
        self.port = port
        self.cleanup_ok = cleanup_ok


# Known R/Shiny failure texts -> (identifiable cause, suggestion). Generic, not package-specific.
_CAUSES = [
    (r"there is no package called .([A-Za-z0-9.]+).",
     "R package {0!r} is not installed in the selected R library",
     "install it into the Environment you pass (environment=...), e.g. "
     "Environment(...).install({0!r}); OMOPBridge never installs packages when launching an app"),
    (r"(address already in use|Failed to create server|EADDRINUSE)",
     "the port is already in use", "choose another port, or omit port= to select a free one"),
    (r"(Permission denied|EACCES)",
     "permission denied (ports below 1024 usually need administrator rights; or a file is not readable)",
     "use a port of 1024 or above, and check file permissions of the application directory"),
    (r"(cannot allocate|Cannot allocate memory|vector memory (limit|exhausted))",
     "R ran out of memory", "free memory, use smaller inputs, or run on a larger machine"),
    (r"(unexpected (symbol|string constant|numeric constant|'[^']*'|end of input)|parse\()",
     "the application's R code has a syntax error", "fix the R code (see the R error below)"),
]


def _diagnose(log: str) -> tuple:
    """(cause, suggestion, R error lines) from an R log; empty strings when not recognised."""
    import re
    errs = [l.strip() for l in log.splitlines() if re.match(r"\s*(Error|Fehler|Erreur)\b", l) or "Error in" in l]
    r_error = "\n".join(errs[-3:])
    for pattern, cause, hint in _CAUSES:
        m = re.search(pattern, log)
        if m:
            arg = m.group(1) if m.groups() else ""
            return cause.format(arg), hint.format(arg), r_error
    return "", "", r_error


def _free_port(host: str) -> int:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def _port_available(host: str, port: int) -> Optional[str]:
    """None if (host, port) can be bound now, else the OS's reason."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError as exc:
            return exc.strerror or str(exc)
    return None


class ShinyApp:
    """An R Shiny application running in its own native R process.

    Call ``start`` and ``stop``, or use it as a context manager. Several apps can run at
    once; each is stopped (with its process group) on ``stop``, at exit, or on error.

    Parameters
    ----------
    directory : str or path, optional
        An app directory or ``app.R`` file. Give this or ``expression``, not both.
    expression : str, optional
        R code that returns a Shiny app (``"OmopViewer::launchDynamicApp()"``) or starts one itself,
        using ``.omb_host`` and ``.omb_port`` if it needs them.
    environment : Environment, optional
        Whose R installation and library to use (default: the active runtime's, else the default R).
    r_home : str or path, optional
        The R installation to use.
    host : str, default "127.0.0.1"
        Must be loopback unless ``allow_remote=True``.
    port : int, optional
        A fixed port. By default a free one is chosen.
    startup_timeout : float, default 120
        Seconds allowed for the app to be ready.
    allow_remote : bool, default False
        Permit other addresses. This only binds the address; it adds no authentication.
    env : dict of str to str, optional
        Extra environment variables for the app's process.

    Attributes
    ----------
    host : str
    port : int or None
        None until the app starts, unless you chose one.

    Raises
    ------
    ValueError
        For options that do not fit together, or a host that is not allowed.
    FileNotFoundError
        If ``directory`` is not a Shiny app.

    Warnings
    --------
    This runs an app on your own computer; it is not a way to publish one. An app other people can
    reach shows them its data, with no password.

    Notes
    -----
    The app cannot see your R objects. Give it data in files.

    Examples
    --------
    >>> from omopbridge import ShinyApp
    >>> app = ShinyApp("my_app").start()  # doctest: +SKIP
    >>> app.url  # doctest: +SKIP
    >>> app.stop()  # doctest: +SKIP
    True
    """

    def __init__(self, directory: Optional[PathLike] = None, *, expression: Optional[str] = None,
                 environment: Any = None, r_home: Optional[PathLike] = None, host: str = "127.0.0.1",
                 port: Optional[int] = None, startup_timeout: float = 120.0, allow_remote: bool = False,
                 env: Optional[Dict[str, str]] = None):
        if (directory is None) == (expression is None):
            raise ValueError("give exactly one of directory= or expression=")
        if port is not None and (not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535):
            raise ValueError(f"port must be an integer from 1 to 65535, or None for a free port; got {port!r}")
        try:
            socket.getaddrinfo(host, None)
        except socket.gaierror as exc:
            raise ValueError(f"host {host!r} cannot be resolved ({exc.strerror})") from None
        if host not in _LOOPBACK and not allow_remote:
            raise ValueError(f"host {host!r} is not loopback; pass allow_remote=True to bind it "
                             "explicitly (no authentication is added: this is not a deployment)")
        if directory is not None:
            d = Path(directory).expanduser().resolve()
            if d.is_file() and d.name.lower() == "app.r":
                d = d.parent
            if not (d / "app.R").exists() and not ((d / "ui.R").exists() and (d / "server.R").exists()):
                raise FileNotFoundError(f"{d} is not a Shiny application directory "
                                        "(no app.R, or ui.R and server.R)")
            self.kind, self.source = "directory", str(d)
        else:
            self.kind, self.source = "expression", str(expression)
        self.environment = environment
        self.r_home = os.fspath(r_home) if r_home else None
        self.host, self.port = host, port
        self.startup_timeout = float(startup_timeout)
        self.extra_env = dict(env or {})
        self._proc: Optional[subprocess.Popen] = None
        self._tmp: Optional[str] = None

    # -- lifecycle --------------------------------------------------------------------------
    @property
    def url(self) -> str:
        """The app's address. Usable once it has started."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}/"

    def _command(self) -> List[str]:
        from .environment import _rscript_for, default_r_home
        env = self.environment
        if env is None:
            from . import runtime
            rt = runtime._RUNTIME
            env = getattr(rt, "environment", None) if rt is not None else None
            self.environment = env
        try:
            home = self.r_home or (env.r.home if env is not None else None) or default_r_home()
        except Exception as exc:
            raise ShinyAppError(f"cannot select R for the app: {exc}. Suggestion: pass a valid "
                                "environment= or r_home= (see omopbridge doctor).",
                                host=self.host, port=self.port, cleanup_ok=True) from None
        rscript = _rscript_for(Path(home)) if home else None
        if rscript is None:
            exe = None if self.r_home else shutil.which("Rscript")
            if not exe:
                raise ShinyAppError(f"no Rscript found {'under ' + repr(home) if home else 'on PATH'}. "
                                    "Suggestion: install R, or pass r_home= / environment= pointing to "
                                    "an R installation.", host=self.host, port=self.port, cleanup_ok=True)
            rscript = Path(exe)
        return [str(rscript), "--no-init-file", "--no-site-file", "-e", _LAUNCH_R]

    def start(self) -> "ShinyApp":
        """Start the R process and wait until this app is ready (``startup_timeout``).

        Ready means: our process is alive, our R log reports Shiny listening on exactly this
        host and port, and that URL answers. A server started by someone else on the same port
        is therefore never mistaken for this app. An explicitly requested port that is busy is
        an error (never silently replaced); an automatically chosen port is retried, at most
        three times, if another process takes it before Shiny binds it.

        Returns
        -------
        ShinyApp
            This app.

        Raises
        ------
        ShinyAppError
            If the app cannot start, or is not ready in time.
        """
        if self.is_running():
            return self
        cmd = self._command()
        explicit = self.port is not None
        if explicit:
            reason = _port_available(self.host, self.port)
            if reason:
                raise ShinyAppError(
                    f"cannot start the app: port {self.port} on {self.host} is not available ({reason}). "
                    "Suggestion: choose another port, or omit port= to select a free one.",
                    host=self.host, port=self.port, cleanup_ok=True)
        for attempt in range(1 if explicit else 3):
            if not explicit:
                self.port = _free_port(self.host)
            self._launch(cmd)
            try:
                self._wait_ready()
                return self
            except ShinyAppError as exc:
                conflict = "port is already in use" in str(exc)
                if explicit or not conflict or attempt == 2:
                    raise
            except BaseException:
                self.stop()
                raise
        return self  # pragma: no cover

    def _launch(self, cmd: List[str]) -> None:
        from .environment import _subprocess_env
        child = _subprocess_env(self.r_home)
        child.update(self.extra_env)
        env = self.environment
        from .environment import _omopbridge_home
        child.update(OMB_HOME=str(_omopbridge_home()),
                     OMB_SHINY_LIBS=str(env.library) if env is not None else "",
                     OMB_SHINY_ISOLATED="1" if (env is not None and env.isolated) else "0",
                     OMB_SHINY_HOST=self.host, OMB_SHINY_PORT=str(self.port),
                     OMB_SHINY_KIND=self.kind, OMB_SHINY_SOURCE=self.source)
        self._tmp = tempfile.mkdtemp(prefix="omopbridge-shiny-")
        log = open(os.path.join(self._tmp, "app.log"), "wb")
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                          env=child, cwd=self._tmp, start_new_session=os.name == "posix")
        except OSError as exc:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None
            raise ShinyAppError(f"cannot start R ({cmd[0]}): {exc.strerror or exc}. Suggestion: check the "
                                "R installation (omopbridge doctor) and its permissions.",
                                host=self.host, port=self.port, cleanup_ok=True) from None
        finally:
            log.close()
        _RUNNING.add(self)

    def _listening(self, log: str) -> bool:
        return f"Listening on {self.url.rstrip('/')}" in log or \
            f"Listening on http://{self.host}:{self.port}" in log

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            code = self._proc.poll() if self._proc else None
            if code is not None:
                self._fail("the R process exited before the app was ready", code)
            if self._listening(self.logs()):
                try:
                    with urllib.request.urlopen(self.url, timeout=2) as resp:
                        if resp.status == 200 and b"shiny" in resp.read(200_000).lower():
                            return
                except (urllib.error.URLError, ConnectionError, socket.timeout, OSError):
                    pass
            time.sleep(0.25)
        self._fail(f"the app was not ready within {self.startup_timeout:.0f} s", None, timeout=True)

    def _fail(self, what: str, code: Optional[int], timeout: bool = False) -> None:
        """Stop everything this app started, then raise an actionable ShinyAppError."""
        log = self.logs()
        cause, hint, r_error = _diagnose(log)
        host, port = self.host, self.port
        sig = None
        if code is not None and code < 0:
            try:
                sig = signal.Signals(-code).name
            except ValueError:
                sig = f"signal {-code}"
        cleanup_ok = self.stop()
        if timeout and not cause:
            cause = ("no 'Listening on' message from Shiny yet" if "Listening on" not in log
                     else "Shiny reported listening but the URL did not answer")
            hint = "increase startup_timeout= for slow apps, or check the log below"
        parts = [f"Shiny app at {host}:{port}: {what}" + (f" (exit code {code})" if code is not None and code >= 0 else "")
                 + (f" (terminated by {sig})" if sig else "") + "."]
        if cause:
            parts.append(f"Cause: {cause}.")
        if r_error:
            parts.append("R error:\n" + r_error)
        if hint:
            parts.append(f"Suggestion: {hint}.")
        parts.append("Cleanup: " + ("all processes stopped." if cleanup_ok else "some processes may still be running."))
        tail = log[-4000:]
        if tail.strip():
            parts.append("R log (tail):\n" + tail[-1500:])
        raise ShinyAppError("\n".join(parts), log_tail=tail, exit_code=code, signal=sig, r_error=r_error,
                            host=host, port=port, cleanup_ok=cleanup_ok)

    def is_running(self) -> bool:
        """True while the app's R process is running."""
        return self._proc is not None and self._proc.poll() is None

    def check(self) -> None:
        """Raise an error if the app's process stopped unexpectedly (e.g. a crash).

        Raises
        ------
        ShinyAppError
        """
        if self._proc is not None and self._proc.poll() is not None:
            self._fail("the app stopped unexpectedly", self._proc.returncode)

    def logs(self) -> str:
        """The R process output so far (redacted).

        Returns
        -------
        str
            Empty once the app has been stopped.
        """
        from .environment import redact
        if not self._tmp:
            return ""
        try:
            return redact(Path(self._tmp, "app.log").read_text(errors="replace"))
        except OSError:
            return ""

    def stop(self, timeout: float = 10.0) -> bool:
        """Stop the app and everything it started (its process group). Idempotent.

        Parameters
        ----------
        timeout : float, default 10
            Seconds to wait for it to exit.

        Returns
        -------
        bool
            True when no process owned by the app is left running.
        """
        proc, self._proc = self._proc, None
        ok = True
        if proc is not None:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM) if os.name == "posix" else proc.terminate()
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    pass
            try:                               # anything left in the group (children)
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, AttributeError):
                pass
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                ok = False
            if os.name == "posix":             # is any member of the group still alive?
                try:
                    os.killpg(proc.pid, 0)
                    ok = False
                except (ProcessLookupError, PermissionError):
                    pass
        _RUNNING.discard(self)
        if self._tmp:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None
        return ok

    @staticmethod
    def running() -> List["ShinyApp"]:
        """The apps started in this Python session that are still running.

        Returns
        -------
        list of ShinyApp
        """
        return [a for a in list(_RUNNING) if a.is_running()]

    def __enter__(self) -> "ShinyApp":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def __del__(self) -> None:
        try:
            self.stop()
        except Exception:
            pass

    def __repr__(self) -> str:
        state = "running" if self.is_running() else "stopped"
        what = Path(self.source).name if self.kind == "directory" else "expression"
        return f"ShinyApp({what}, {state}" + (f", {self.url}" if self.is_running() else "") + ")"


@atexit.register
def _stop_all() -> None:
    for app in list(_RUNNING):
        try:
            app.stop()
        except Exception:
            pass
