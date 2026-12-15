"""The rpy2 implementation of OMOPBridge's backend contract (Phase 5G.1; ADR 0011).

This is the only production module that imports rpy2. The code here was moved out of
``runtime.py`` and ``conversion.py`` unchanged in behaviour: the same rpy2 constructors,
the same per-element work and the same bulk paths. See :mod:`omopbridge.backend` for the
contract and its rules on handles, lifetime, buffers, threads and errors.
"""
from __future__ import annotations

import os
import signal
import threading
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence

from .backend import BackendRError, BackendUnavailableError

# R's NA encodings (R semantics, not rpy2's): NA_integer_ and NA_logical_ are INT_MIN;
# NA_real_ is a NaN with payload 1954.
_NA_INTEGER = -2**31
_NA_REAL_BITS = 0x7FF00000000007A2

# Name of the no-op that replaces rpy2's release function in a forked child.
FORK_NO_RELEASE = "_omopbridge_no_release_in_forked_child"


def _exact_format(a: Any, dtype: Any) -> Any:
    """The buffer with exactly ``dtype``'s format code. NumPy 1.x treats equal-sized types as
    equivalent (e.g. ``longdouble`` on arm64 macOS and Windows, format "g"), so
    ``ascontiguousarray(..., dtype=float64)`` can return them unchanged; rpy2 checks the
    format code. Same itemsize, so the view reinterprets nothing."""
    return a if a.dtype.char == dtype().dtype.char else a.view(dtype)


@contextmanager
def _keep_sigint_handler() -> Iterator[None]:
    """rpy2 resets Python's SIGINT handler to the default while it starts R; put back the
    one the user had (only the main thread may, and only it can have been changed)."""
    main = threading.current_thread() is threading.main_thread()
    before = signal.getsignal(signal.SIGINT) if main else None
    try:
        yield
    finally:
        if before is not None:                 # None: not main thread, or not a Python handler
            signal.signal(signal.SIGINT, before)


def _start_failure(exc: BaseException) -> str:
    """Why R could not be started, as far as can be told without starting it, and what to do."""
    import shutil
    detail = f" Underlying error: {type(exc).__name__}: {exc}"
    if isinstance(exc, ImportError) and (getattr(exc, "name", None) or "").split(".")[0] == "rpy2":
        return ("rpy2, which OMOPBridge uses to run R, is not installed: `python -m pip install rpy2`. "
                "R must be installed first." + detail)
    home = os.environ.get("R_HOME")
    if home and not os.path.isfile(os.path.join(home, "bin", "R")):
        return (f"R_HOME is set to {home!r}, which is not an R installation (no bin/R there). Correct "
                "R_HOME, or unset it so R is found on PATH; `R RHOME` prints the right value." + detail)
    if not home and shutil.which("R") is None:
        return ("R was not found: R_HOME is not set and `R` is not on PATH. Install R "
                "(https://cran.r-project.org), or set R_HOME if it is installed somewhere else." + detail)
    where = f"at {home}" if home else f"on PATH ({shutil.which('R')})"
    return f"R was found {where} but could not be started: {start_problem(str(exc))}" + detail


def _rpy2_version() -> str:
    try:
        from importlib.metadata import version
        return version("rpy2")
    except Exception:
        return "?"


def start_problem(text: str) -> str:
    """What an error from starting embedded R means, and what to do (also used by ``doctor``).

    Distinguishes R functions missing from libR (an R and rpy2 combination that does not work
    together), shared libraries that cannot be loaded, an R without its shared library, and a
    processor-type mismatch. Anything else is reported as it is, without guessing a cause."""
    import re
    low = text.lower()
    m = re.search(r"undefined symbol:?\s*(\S+)|symbol not found:?\s*'?_?(\w+)", text, re.I)
    if m:
        symbol = (m.group(1) or m.group(2) or "").strip("'\"")
        return (f"rpy2 {_rpy2_version()} needs the R function {symbol}, which this R does not provide: "
                "this R and rpy2 combination does not work together. Use a newer R, or an rpy2 version "
                "that supports this R (see 'Tested R and rpy2 versions' in the README). OMOPBridge "
                "never changes either for you.")
    if any(k in low for k in ("wrong elf class", "incompatible architecture", "wrong architecture",
                              "mach-o file, but is an incompatible")):
        return ("R and this Python are built for different processor types (for example arm64 and "
                "x86_64). Use an R and a Python for the same processor; `omopbridge doctor` shows both.")
    m = re.search(r"([\w.+-]*lib[\w.+-]*\.(?:so[\w.]*|dylib))", text)
    if any(k in low for k in ("cannot open shared object", "library not loaded", "image not found",
                              "cannot load library", "no such file")) and m:
        lib = m.group(1)
        if lib.startswith("libR."):
            return (f"R's shared library ({lib}) was not found. Embedding R needs an R built with its "
                    "shared library (configure --enable-R-shlib; CRAN, Posit and Linux distribution "
                    "builds have it). On Linux, if it exists in $(R RHOME)/lib, add that folder to "
                    "LD_LIBRARY_PATH.")
        return (f"a shared library it needs could not be loaded ({lib}). Install the system package "
                "that provides it, or add its folder to LD_LIBRARY_PATH (Linux) or "
                "DYLD_FALLBACK_LIBRARY_PATH (macOS).")
    return "the cause is in the underlying error below. Run `omopbridge doctor` for a full check."


def _check_r_is_complete() -> None:
    """Refuse an R whose base package is missing, before it is embedded.

    Embedded R that cannot open its base package ends the whole process (R calls exit, "Fatal error:
    unable to open the base package"); no exception can be raised once it has started. Checking the
    file first turns that into an error. Other native failures inside R cannot be caught this way:
    run such R code in an RSession, whose separate process contains them."""
    from rpy2.rinterface_lib import openrlib
    home = os.environ.get("R_HOME") or getattr(openrlib, "R_HOME", None)
    if not home or not os.path.isdir(home):
        return                               # reported by rpy2's own failure, with _start_failure
    base = os.path.join(home, "library", "base", "R", "base")
    if not os.path.isfile(base):
        raise BackendUnavailableError(
            f"R at {home} is incomplete: its base package is missing ({base}), so R would end this "
            "Python process while starting. Reinstall R, or select another one (R_HOME or "
            "configure(r_home=...)).")


class Rpy2Backend:
    """R through rpy2 (ABI or API mode). The default and only production backend."""

    name = "rpy2"

    def __init__(self) -> None:
        self.ri: Any = None
        self.ro: Any = None
        self.lock: Any = None
        self._as_call: Any = None
        self._fork_guard = False

    # -- lifecycle --------------------------------------------------------------------------
    def already_started(self) -> bool:
        import sys
        # R cannot have been started without rpy2's embedded module. Importing it here would load
        # rpy2's library finder, which reads R_HOME at import time (rpy2 3.6), before an R home
        # chosen with configure(r_home=...) is in place.
        if "rpy2.rinterface_lib.embedded" not in sys.modules:
            return False
        try:
            from rpy2.rinterface_lib import embedded
            return bool(embedded.isinitialized())
        except Exception:
            return False

    def start(self, interactive: bool = False) -> None:
        try:
            import rpy2.rinterface as ri
            from rpy2.rinterface_lib import embedded
            if not embedded.isinitialized():
                _check_r_is_complete()
                # rpy2's documented start-up option; importing rpy2.robjects would otherwise
                # start R as interactive (rpy2's default). An R started earlier by someone else
                # keeps its own mode: R cannot switch it while running.
                with _keep_sigint_handler():
                    ri.initr(interactive=bool(interactive))
            import rpy2.robjects as ro
            from rpy2.robjects import conversion, default_converter
            import rpy2.robjects.packages  # noqa: F401  (attribute ro.packages)
            from rpy2.rinterface_lib.embedded import RRuntimeError
        except BackendUnavailableError:
            raise
        except Exception as exc:  # rpy2 raises various types when R is absent
            raise BackendUnavailableError(_start_failure(exc)) from exc
        from rpy2.rinterface_lib import openrlib
        self.ri, self.ro = ri, ro
        self.lock = openrlib.rlock            # rpy2's process-wide re-entrant R lock
        self._conversion, self._converter = conversion, default_converter
        self._RRuntimeError = RRuntimeError
        self._NULL = ri.NULL
        self._Sexp = ri.Sexp
        T = ri.RTYPES
        self._types = {T.NILSXP: "NULL", T.LGLSXP: "logical", T.INTSXP: "integer", T.REALSXP: "double",
                       T.CPLXSXP: "complex", T.STRSXP: "character", T.VECSXP: "list", T.RAWSXP: "raw",
                       T.CLOSXP: "closure", T.BUILTINSXP: "builtin", T.SPECIALSXP: "special",
                       T.ENVSXP: "environment", T.SYMSXP: "symbol", T.LANGSXP: "language",
                       T.PROMSXP: "promise", T.EXPRSXP: "expression", T.EXTPTRSXP: "externalptr",
                       T.S4SXP: "S4", T.LISTSXP: "pairlist", T.CHARSXP: "char",
                       T.BCODESXP: "bytecode", T.WEAKREFSXP: "weakref", T.DOTSXP: "..."}
        self._quote_types = (T.LANGSXP, T.SYMSXP, T.PROMSXP)
        self._na = {"logical": ri.NA_Logical, "integer": ri.NA_Integer, "double": ri.NA_Real,
                    "complex": ri.NA_Complex, "character": ri.NA_Character}
        self._na_scalar = (ri.NA_Logical, ri.NA_Integer, ri.NA_Character)
        self._ctor = {"logical": ro.BoolVector, "integer": ro.IntVector, "double": ro.FloatVector,
                      "complex": ro.ComplexVector, "character": ro.StrVector, "list": ri.ListSexpVector}
        self._fork_guard = _fork_guard_compatible()

    def info(self) -> Dict[str, Any]:
        try:
            from importlib.metadata import version
            v: Optional[str] = version("rpy2")
        except Exception:
            v = None
        return {"backend": self.name, "rpy2": v, "rpy2_cffi_mode": os.environ.get("RPY2_CFFI_MODE")}

    def session(self) -> Any:
        return self._conversion.localconverter(self._converter)

    def fork_guard_available(self) -> bool:
        return self._fork_guard

    def disable_release_in_forked_child(self) -> bool:
        return disable_release_in_forked_child()

    # -- evaluation -------------------------------------------------------------------------
    def eval_source(self, code: str) -> Any:
        try:
            return self.ro.r(code)
        except self._RRuntimeError as exc:
            raise BackendRError(str(exc)) from None

    def member(self, env: Any, name: str) -> Any:
        return env[name]

    def _quoted(self, value: Any) -> Any:
        """rpy2 inlines argument values into the call it evaluates, so a language object or
        symbol would be *evaluated* instead of passed. Wrap those in quote()."""
        if isinstance(value, self._Sexp) and value.typeof in self._quote_types:
            if self._as_call is None:
                self._as_call = self.ri.baseenv["as.call"]
            return self._as_call(self.ri.ListSexpVector([self.ri.SexpSymbol("quote"), value]))
        return value

    def call(self, fn: Any, args: Sequence[Any], quote: bool = True) -> Any:
        try:
            if quote:
                return fn(*[self._quoted(a) for a in args])
            return fn(*args)
        except self._RRuntimeError as exc:
            raise BackendRError(str(exc)) from None

    # -- construction -----------------------------------------------------------------------
    def null(self) -> Any:
        return self._NULL

    def vector(self, kind: str, values: Sequence[Any], coerce: Optional[Callable[[Any], Any]] = None,
               has_na: bool = True, mask: Optional[Sequence[Any]] = None) -> Any:
        """See :meth:`omopbridge.backend.RBackend.vector`. Extensions used to keep one pass:
        ``has_na=False`` declares that ``values`` contain no NA (no NA mapping); ``mask``
        gives NA positions instead of ``None`` elements."""
        ctor = self._ctor[kind]
        if kind == "list":
            return ctor(list(values))
        if mask is not None:
            na = self._na[kind]
            if coerce is None:
                return ctor([na if m else v for v, m in zip(values, mask)])
            return ctor([na if m else coerce(v) for v, m in zip(values, mask)])
        if not has_na:
            return ctor(values if coerce is None else [coerce(v) for v in values])
        na = self._na[kind]
        if coerce is None:
            return ctor([na if v is None else v for v in values])
        return ctor([na if v is None else coerce(v) for v in values])

    def vector_from_array(self, kind: str, array: Any, na: Any = None) -> Any:
        """Bulk construction (one copy). logical/integer from int32 data, double from float64
        data; ``na`` (bool array) marks NA positions, written with R's own NA encodings
        (NA_integer_/NA_logical_ = INT_MIN; NA_real_ = the R NA bit pattern, not NaN)."""
        import numpy as np
        if kind in ("logical", "integer"):
            a = _exact_format(np.ascontiguousarray(array, dtype=np.int32), np.int32)
            if na is not None and na.any():
                a = a.copy()
                a[na] = _NA_INTEGER
            cls = self.ri.BoolSexpVector if kind == "logical" else self.ri.IntSexpVector
            return cls.from_memoryview(memoryview(a))
        if kind == "double":
            a = _exact_format(np.ascontiguousarray(array, dtype=np.float64), np.float64)
            if na is not None and na.any():
                a = a.copy()
                a.view(np.int64)[na] = _NA_REAL_BITS
            return self.ri.FloatSexpVector.from_memoryview(memoryview(a))
        return self._ctor[kind](array)

    def double_from_bytes(self, buf: memoryview) -> Any:
        return self.ri.FloatSexpVector.from_memoryview(buf)   # copies the exact bit patterns

    # -- introspection ----------------------------------------------------------------------
    def is_handle(self, value: Any) -> bool:
        return isinstance(value, self._Sexp)

    def is_null(self, handle: Any) -> bool:
        return handle is self._NULL or handle is None

    def typeof(self, handle: Any) -> str:
        return self._types.get(handle.typeof, str(handle.typeof))

    def names(self, handle: Any) -> Optional[List[Optional[str]]]:
        n = handle.names
        if n is self._NULL:
            return None
        na = self._na["character"]
        return [None if v is na else v for v in n]

    def length(self, handle: Any) -> int:
        return len(handle)

    def item(self, handle: Any, index: int) -> Any:
        return handle[index]

    def iter_values(self, handle: Any) -> Iterator[Any]:
        return iter(handle)

    def values(self, handle: Any, coerce: Optional[Callable[[Any], Any]] = None) -> List[Any]:
        na = (self._na["complex"],) if handle.typeof == self.ri.RTYPES.CPLXSXP else self._na_scalar
        if coerce is None:
            return [None if any(v is m for m in na) else v for v in handle]
        return [None if any(v is m for m in na) else coerce(v) for v in handle]

    def buffer(self, handle: Any) -> memoryview:
        return handle.memoryview()

    # -- console ----------------------------------------------------------------------------
    def set_interrupt_pending(self, pending: bool) -> bool:
        from rpy2.rinterface_lib import openrlib
        try:
            openrlib.rlib.R_interrupts_pending = int(pending)
        except Exception:
            return False
        return True

    def interrupt_pending(self) -> bool:
        from rpy2.rinterface_lib import openrlib
        try:
            return bool(openrlib.rlib.R_interrupts_pending)
        except Exception:
            return False

    def set_console(self, out: Optional[Callable[[str], None]], err: Optional[Callable[[str], None]]) -> None:
        from rpy2.rinterface_lib import callbacks
        if not hasattr(callbacks, "_omopbridge_defaults"):
            callbacks._omopbridge_defaults = (callbacks.consolewrite_print,
                                              callbacks.consolewrite_warnerror)
        if out is None or err is None:
            callbacks.consolewrite_print, callbacks.consolewrite_warnerror = callbacks._omopbridge_defaults
        else:
            callbacks.consolewrite_print, callbacks.consolewrite_warnerror = out, err

    # -- escape hatch -----------------------------------------------------------------------
    def native(self, handle: Any) -> Any:
        return handle


# -- fork safety (private rpy2 internals, isolated here) -------------------------------------
# rpy2's object finalisers call R_ReleaseObject through rinterface_lib._rinterface_capi._release,
# without a lock and on any thread, including during a forked child's garbage collection or
# interpreter shutdown. A forked child must never touch the parent's R, so the child replaces
# that private function with a no-op. This depends on rpy2 internals: _fork_guard_compatible()
# checks them at start, tests/test_rpy2_backend.py pins the behaviour, and Runtime warns if the
# check fails.
def _fork_guard_compatible() -> bool:
    try:
        from rpy2.rinterface_lib import _rinterface_capi as capi
        return callable(getattr(capi, "_release", None))
    except Exception:
        return False


def disable_release_in_forked_child() -> bool:
    """Replace rpy2's release function with a no-op (call only in a forked child)."""
    try:
        from rpy2.rinterface_lib import _rinterface_capi as capi
        if not callable(getattr(capi, "_release", None)):
            return False

        def _omopbridge_no_release_in_forked_child(cdata: Any) -> None:
            return None
        capi._release = _omopbridge_no_release_in_forked_child
        return True
    except Exception:   # rpy2 internals changed: nothing safer is possible in a child
        return False
