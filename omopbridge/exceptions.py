"""Typed OMOPBridge errors.

Every error derives from ``OMOPBridgeError`` and from the closest built-in
exception, so callers can catch either (for example ``ImportError`` for a missing
R package or ``OverflowError`` for an unrepresentable integer).
"""
from __future__ import annotations

from typing import Optional, Sequence


class OMOPBridgeError(Exception):
    """Base class for all OMOPBridge errors."""


class RuntimeUnavailableError(OMOPBridgeError, RuntimeError):
    """R or rpy2 could not be found or initialised."""


class RuntimeStateError(OMOPBridgeError, RuntimeError):
    """The embedded R runtime cannot be used in the current process state.

    Raised, for example, in a forked copy of a process that has already started R, or when R is
    reconfigured after it has started."""


class RuntimeSelectionError(RuntimeUnavailableError):
    """The requested R installation or R version is unavailable or unusable."""


class PackageNotFoundError(OMOPBridgeError, ImportError):
    """The requested R package is not installed in the searched libraries."""


class PackageLoadError(OMOPBridgeError, ImportError):
    """The R package is installed but its namespace failed to load.

    A confirmed cause comes from R itself. A suspected cause is only consistent with the
    failure, such as a system requirement that OMOPBridge cannot check.

    Attributes
    ----------
    name : str or None
        The R package.
    r_message, r_call : str
        R's own message, and the R call that failed; empty if unknown.
    r_classes : tuple of str
        The R condition classes.
    dependency : str or None
        The dependency that failed, if it was not the package itself.
    dependency_path : tuple of str
        From the requested package to the failing dependency.
    issues : tuple of dict
        One entry per dependency problem.
    system_requirements : dict
        Declared system requirements, as ``{package: text}``. They are *not* checked.
    confirmed_cause : str
    suspected_causes : tuple of str
    suggestion : str
        What to try next.
    """

    def __init__(self, message: str, *, name: Optional[str] = None, r_message: str = "",
                 r_classes: Sequence[str] = (), r_call: str = "", dependency: Optional[str] = None,
                 dependency_path: Sequence[str] = (), issues: Sequence[dict] = (),
                 system_requirements: Optional[dict] = None, confirmed_cause: str = "",
                 suspected_causes: Sequence[str] = (), suggestion: str = ""):
        super().__init__(message, name=name)
        self.r_message = r_message
        self.r_classes = tuple(r_classes)
        self.r_call = r_call
        self.dependency = dependency
        self.dependency_path = tuple(dependency_path)
        self.issues = tuple(issues)
        self.system_requirements = dict(system_requirements or {})
        self.confirmed_cause = confirmed_cause
        self.suspected_causes = tuple(suspected_causes)
        self.suggestion = suggestion


class PackageDependencyError(PackageLoadError):
    """A required dependency of the R package is missing or has an incompatible version
    (detected before loading), or the package needs a newer R.

    The details are in ``issues`` and ``dependency_path``; see ``PackageLoadError``."""


class PackageVerificationError(PackageLoadError):
    """``import_package(..., verify=...)``: loading the package in an isolated probe process
    failed, so it was **not** loaded into this runtime.

    Attributes
    ----------
    outcome : str
        ``"error"`` (an ordinary R or Python error), ``"crashed"`` (the process was killed by a
        signal, e.g. a native crash), ``"timeout"`` or ``"shutdown_hang"`` (the package loaded,
        but the process could not exit).
    signal : str or None
        The signal that ended the probe process.
    exit_code : int or None
        The probe's exit code.
    stderr_tail : str
        The end of the probe's error output, redacted.
    crash_reports : tuple of str
        Summaries of native crash reports it wrote, e.g. JVM ``hs_err_pid*.log``.

    See Also
    --------
    PackageLoadError : the attributes shared by all loading errors.
    """

    def __init__(self, message: str, *, outcome: str, signal: Optional[str] = None,
                 exit_code: Optional[int] = None, stderr_tail: str = "",
                 crash_reports: Sequence[str] = (), **kwargs):
        super().__init__(message, **kwargs)
        self.outcome = outcome
        self.signal = signal
        self.exit_code = exit_code
        self.stderr_tail = stderr_tail
        self.crash_reports = tuple(crash_reports)


class PackageVersionError(PackageLoadError):
    """No installed copy of the R package satisfies the requested version."""


class VersionConflictError(PackageVersionError):
    """A different version is already loaded in this process; use a separate process."""


class PackageInstallError(OMOPBridgeError, RuntimeError):
    """Installing an R package failed or was refused (the log tail is included)."""


class ExportNotFoundError(OMOPBridgeError, AttributeError, KeyError):
    """The R package does not export the requested name."""

    def __str__(self) -> str:  # KeyError would otherwise quote the message
        return str(self.args[0]) if self.args else ""


class AmbiguousNameError(OMOPBridgeError, AttributeError):
    """A Python alias matches more than one R name; use the exact R name."""


class ArgumentError(OMOPBridgeError, TypeError):
    """Arguments cannot be matched to the R function's parameters."""


class ConversionError(OMOPBridgeError, ValueError):
    """A value cannot be converted without losing information."""


class IntegerOverflowError(ConversionError, OverflowError):
    """A Python integer cannot be represented exactly by the requested R type."""


class InvalidHandleError(OMOPBridgeError, ValueError):
    """An R object handle does not belong to the active runtime.

    R objects stay in the runtime that made them: the embedded R, or one
    ``omopbridge.RSession``. Convert an object explicitly to use its values elsewhere."""


class RExecutionError(OMOPBridgeError, RuntimeError):
    """R signalled an error. The original R condition message is preserved.

    The same error is raised by package functions, R functions and ``r.eval``, embedded and in an
    ``omopbridge.RSession``. Warnings R gave before the error are still issued as
    ``RWarning``.

    Attributes
    ----------
    r_message : str
        R's own message.
    r_call : str
        The R call that failed, or ``""``.
    r_classes : tuple of str
        The R condition classes, e.g. ``("rlang_error", "error", "condition")``.
    function : str or None
        The R function called from Python, if there was one.
    r_cause : dict or None
        The parent condition (rlang's ``parent``), as ``{"message": ..., "classes": [...]}``.
    """

    def __init__(self, message: str, *, r_message: str = "", r_call: str = "",
                 r_classes: Sequence[str] = (), function: Optional[str] = None,
                 r_cause: Optional[dict] = None):
        super().__init__(message)
        self.r_message = r_message
        self.r_call = r_call
        self.r_classes = tuple(r_classes)
        self.function = function
        #: the R parent condition (rlang ``parent``), if any: {"message": ..., "classes": [...]}
        self.r_cause = r_cause


class RWarning(UserWarning):
    """Warning category for R warnings raised during a call, or while a package loads.

    R's own ``options(warn=)`` is respected: warnings hidden in R are not shown, and
    ``options(warn = 2)`` turns them into errors. Python's ``warnings`` filters apply too.

    Attributes
    ----------
    r_classes : tuple of str
        The R condition classes (e.g. ``lifecycle_warning_deprecated``), so warnings can be told
        apart by R class.
    """

    def __init__(self, message: str = "", r_classes: Sequence[str] = ()):
        super().__init__(message)
        self.r_classes = tuple(r_classes)


class CompatibilityError(OMOPBridgeError):
    """A compatibility check failed under a strict policy, or snapshots cannot be compared."""


class CompatibilityWarning(UserWarning):
    """Interface changes were detected between a baseline and the installed package."""


class RSessionError(OMOPBridgeError, RuntimeError):
    """A failure of an ``omopbridge.RSession`` itself, not of the R code it ran.

    Attributes
    ----------
    stage : str
        ``"startup"`` or ``"call"``.
    cause : str
        What was *observed*. One of ``startup_timeout``, ``environment_mismatch``,
        ``process_exit``, ``call_timeout``, ``stopped``, ``interrupted``, ``protocol``,
        ``transfer``, ``remote_exception`` or ``unsupported``.
    exit_code : int or None
    signal : str or None
        The process exit status, if it ended. A ``SIGKILL`` is reported as such; its sender,
        e.g. an out-of-memory killer, is not inferred.
    log_tail : str
        The end of the redacted session log.
    cleanup_ok : bool or None
        Whether the session's process group was confirmed gone.
    remote_type, remote_traceback : str or None
        For an exception type that is not rebuilt locally, its qualified name and the child's
        traceback, as text.

    Notes
    -----
    When a session ends during database work, the server may continue the query until it
    notices. Interrupted work is not rolled back.
    """

    def __init__(self, message: str, *, stage: str = "call", cause: str = "",
                 exit_code: Optional[int] = None, signal: Optional[str] = None, log_tail: str = "",
                 cleanup_ok: Optional[bool] = None, remote_type: Optional[str] = None,
                 remote_traceback: Optional[str] = None):
        super().__init__(message)
        self.stage, self.cause, self.exit_code, self.signal = stage, cause, exit_code, signal
        self.log_tail, self.cleanup_ok = log_tail, cleanup_ok
        self.remote_type, self.remote_traceback = remote_type, remote_traceback
