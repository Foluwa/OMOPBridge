"""OMOPBridge: universal Python access to installed R packages through rpy2.

The universal core (this package) has no OMOP dependency: any compatible
installed R package can be imported without a wrapper or registry entry.
"""
from .conversion import missing, register_converter
from .exceptions import (AmbiguousNameError, ArgumentError, ConversionError, ExportNotFoundError,
                         IntegerOverflowError, InvalidHandleError, OMOPBridgeError, PackageLoadError,
                         PackageNotFoundError, RExecutionError, RuntimeStateError,
                         RuntimeUnavailableError, RWarning)
from .objects import RObject
from .package import Package, RFunction
from .runtime import R, Runtime, configure, diagnostics, import_package, r

__version__ = "0.1.0"

__all__ = [
    "AmbiguousNameError", "ArgumentError", "ConversionError", "ExportNotFoundError",
    "IntegerOverflowError", "InvalidHandleError", "OMOPBridgeError", "Package", "PackageLoadError",
    "PackageNotFoundError", "R", "RExecutionError", "RFunction", "RObject", "RWarning", "Runtime",
    "RuntimeStateError", "RuntimeUnavailableError", "configure", "diagnostics", "import_package",
    "missing", "r", "register_converter",
]
