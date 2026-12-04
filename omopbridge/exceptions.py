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
    """The R package is installed but its namespace failed to load."""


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
                 r_classes: Sequence[str] = (), function: Optional[str] = None):
        super().__init__(message)
        self.r_message = r_message
        self.r_call = r_call
        self.r_classes = tuple(r_classes)
        self.function = function


class RWarning(UserWarning):
    """Warning category for R warnings raised during a call."""


class CompatibilityError(OMOPBridgeError):
    """A compatibility check failed under a strict policy, or snapshots cannot be compared."""


class CompatibilityWarning(UserWarning):
    """Interface changes were detected between a baseline and the installed package."""
