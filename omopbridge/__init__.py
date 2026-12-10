"""OMOPBridge: universal Python access to installed R packages through rpy2.

The universal core (this package) has no OMOP dependency: any compatible
installed R package can be imported without a wrapper or registry entry.
"""
from .conversion import missing, register_converter
from .environment import (Environment, InstallResult, RestoreResult, RInstallation, VersionSpec,
                          find_r_installations, install_package, lock, r_installation, restore,
                          select_r)
from .exceptions import (AmbiguousNameError, ArgumentError, CompatibilityError, CompatibilityWarning,
                         ConversionError, ExportNotFoundError,
                         IntegerOverflowError, InvalidHandleError, OMOPBridgeError,
                         PackageDependencyError, PackageInstallError, PackageLoadError, PackageNotFoundError,
                         PackageVerificationError, PackageVersionError, RExecutionError, RSessionError,
                         RuntimeSelectionError,
                         RuntimeStateError, RuntimeUnavailableError, RWarning, VersionConflictError)
from .applications import ShinyApp, ShinyAppError
from .artifacts import OutputDirectory
from .objects import RObject
from .package import Package, RFunction
from .runtime import R, Runtime, configure, diagnostics, import_package, r
from .session import RSession
from . import compatibility
from .compatibility import compare, snapshot
from .introspection import annotate, validate_arguments

__version__ = "0.1.0"

__all__ = [
    "AmbiguousNameError", "ArgumentError", "CompatibilityError", "CompatibilityWarning",
    "ConversionError", "RestoreResult", "annotate", "compare", "compatibility", "lock", "restore",
    "snapshot", "validate_arguments", "Environment", "ExportNotFoundError",
    "InstallResult", "IntegerOverflowError", "OutputDirectory", "ShinyApp", "ShinyAppError", "InvalidHandleError", "OMOPBridgeError", "Package",
    "PackageDependencyError", "PackageInstallError", "PackageLoadError", "PackageNotFoundError",
    "PackageVerificationError", "PackageVersionError", "R",
    "RExecutionError", "RFunction", "RSession", "RSessionError", "RInstallation", "RObject", "RWarning", "Runtime",
    "RuntimeSelectionError", "RuntimeStateError", "RuntimeUnavailableError", "VersionConflictError",
    "VersionSpec", "configure", "diagnostics", "find_r_installations", "import_package",
    "install_package", "missing", "r", "r_installation", "register_converter", "select_r",
]
