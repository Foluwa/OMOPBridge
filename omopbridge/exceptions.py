"""Typed OMOPBridge errors.

Every error derives from :class:`OMOPBridgeError` and from the closest built-in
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
    """The embedded R runtime cannot be used in the current process state."""


class RuntimeSelectionError(RuntimeUnavailableError):
    """The requested R installation or R version is unavailable or unusable."""


class PackageNotFoundError(OMOPBridgeError, ImportError):
    """The requested R package is not installed in the searched libraries."""


class PackageLoadError(OMOPBridgeError, ImportError):
    """The R package is installed but its namespace failed to load.

    Attributes, where known: ``r_message``, ``r_classes`` (the R condition classes) and
    ``r_call``; ``dependency`` and ``dependency_path`` (requested package -> ... -> the
    failing dependency); ``issues`` (one dict per dependency problem); ``system_requirements``
    (declared, *not* checked: ``{package: text}``); ``confirmed_cause``, ``suspected_causes``
    and ``suggestion``. A confirmed cause comes from R itself; a suspected cause is only
    consistent with the failure (e.g. an unchecked system requirement)."""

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
    (detected before loading), or the package needs a newer R."""


class PackageVerificationError(PackageLoadError):
    """``import_package(..., verify=...)``: loading the package in an isolated probe process
    failed, so it was **not** loaded into this runtime.

    ``outcome`` is ``"error"`` (an ordinary R or Python error), ``"crashed"`` (the process
    was killed by a signal, e.g. a native crash), ``"timeout"`` or ``"shutdown_hang"`` (the
    package loaded, but the process could not exit). ``signal``, ``exit_code`` and
    ``stderr_tail`` (redacted) describe the probe process; ``crash_reports`` summarises any
    native crash report files it wrote (e.g. JVM ``hs_err_pid*.log``)."""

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
    """An R object handle does not belong to the active runtime."""


class RExecutionError(OMOPBridgeError, RuntimeError):
    """R signalled an error. The original R condition message is preserved."""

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
    """Warning category for R warnings raised during a call.

    Instances carry ``r_classes``: the R condition classes (e.g.
    ``lifecycle_warning_deprecated``), so warnings can be told apart by R class."""

    def __init__(self, message: str = "", r_classes: Sequence[str] = ()):
        super().__init__(message)
        self.r_classes = tuple(r_classes)


class CompatibilityError(OMOPBridgeError):
    """A compatibility check failed under a strict policy, or snapshots cannot be compared."""


class CompatibilityWarning(UserWarning):
    """Interface changes were detected between a baseline and the installed package."""


class RSessionError(OMOPBridgeError, RuntimeError):
    """A failure of an :class:`~omopbridge.RSession` itself, not of the R code it ran.

    Attributes:
    - ``stage``: ``"startup"`` or ``"call"``.
    - ``cause``: what was *observed*. One of ``startup_timeout``, ``environment_mismatch``,
      ``process_exit``, ``call_timeout``, ``stopped``, ``interrupted``, ``protocol``,
      ``transfer``, ``remote_exception`` or ``unsupported``.
    - ``exit_code`` and ``signal``: the process exit status, if it ended. A ``SIGKILL`` is
      reported as such; its sender, e.g. an out-of-memory killer, is not inferred.
    - ``log_tail``: the end of the redacted session log.
    - ``cleanup_ok``: whether the session's process group was confirmed gone.
    - ``remote_type`` and ``remote_traceback``: for an exception type that is not rebuilt
      locally, its qualified name and the child's traceback, as text.
    """

    def __init__(self, message: str, *, stage: str = "call", cause: str = "",
                 exit_code: Optional[int] = None, signal: Optional[str] = None, log_tail: str = "",
                 cleanup_ok: Optional[bool] = None, remote_type: Optional[str] = None,
                 remote_traceback: Optional[str] = None):
        super().__init__(message)
        self.stage, self.cause, self.exit_code, self.signal = stage, cause, exit_code, signal
        self.log_tail, self.cleanup_ok = log_tail, cleanup_ok
        self.remote_type, self.remote_traceback = remote_type, remote_traceback
