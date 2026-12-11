"""OMOPBridge's internal R backend contract (Phase 5G.1; ADR 0011).

``Runtime`` reaches R only through an object implementing :class:`RBackend`. The one
production implementation is :class:`omopbridge._rpy2_backend.Rpy2Backend`, the only
production module that imports rpy2. This module imports nothing from any backend.

The contract is expressed in R terms (R type names, ``None`` for NA and NULL elements,
column-major bytes), not in terms of a particular Python library. It covers exactly the
operations OMOPBridge performs today; it is not a plugin interface, and there is no
registry or configuration that selects a backend.

**Handles.** A *handle* is an opaque backend object representing one R value. Outside the
backend, code may only store a handle, pass it to backend methods or R helpers (through
``Runtime.run``/``Runtime.call``), or wrap it in :class:`omopbridge.RObject`. It never
indexes, iterates, type-checks or reads attributes of a handle directly (enforced by
``tests/test_backend_isolation.py``).

**Lifetime.** A handle keeps its R object alive until Python drops the last reference to
it. R's garbage collector may run at any R call; only handles protect objects. Releasing a
handle touches R memory, so ``RObject`` releases its handle under the runtime lock (or
defers the release, see ``Runtime.session``).

**Buffers.** :meth:`RBackend.buffer` returns a *borrowed, read-only* view of a vector's
memory in R's column-major order. It is valid only inside the session that produced it
and while the handle is referenced, and the consumer copies it before leaving the
session. No NumPy or pandas data may alias R memory.

**Threads.** A backend is not thread-safe. ``Runtime`` serialises every R interaction
with the re-entrant lock the backend exposes as :attr:`RBackend.lock` (the lock the
backend library itself uses, so the two cannot deadlock on ordering) and enters
:meth:`RBackend.session` inside it. Nested sessions are counted by ``Runtime``.

**Ownership and processes.** One embedded R per process. Every ``RObject`` belongs to one
``Runtime`` (``Runtime.check_owned``). The fork guard is ``Runtime``'s; a backend only
provides :meth:`RBackend.disable_release_in_forked_child`.

**Errors.** A failure inside R during :meth:`RBackend.eval_source` or :meth:`RBackend.call`
raises :class:`BackendRError` with R's message text unchanged. User-level calls capture
errors and warnings in R (the ``call`` helper), so they do not depend on a backend's
exception types.
"""
from __future__ import annotations

from typing import Any, Callable, ContextManager, Dict, Iterator, List, Optional, Sequence

try:                                    # Python >= 3.8
    from typing import Protocol, runtime_checkable
except ImportError:                     # pragma: no cover
    Protocol = object                   # type: ignore

    def runtime_checkable(cls):         # type: ignore
        return cls

Handle = Any
"""An opaque backend object for one R value (see the module docstring)."""

#: Element kinds accepted by :meth:`RBackend.vector`.
VECTOR_KINDS = ("logical", "integer", "double", "complex", "character", "list")

#: R type names returned by :meth:`RBackend.typeof` (as R's ``typeof()``).
R_TYPES = ("NULL", "logical", "integer", "double", "complex", "character", "list", "raw",
           "closure", "builtin", "special", "environment", "symbol", "language", "promise",
           "expression", "externalptr", "S4", "pairlist", "char", "bytecode", "weakref", "...")


class BackendRError(Exception):
    """R signalled an error while the backend evaluated code or called a function.

    ``str(exc)`` is R's message text, unchanged."""


class BackendUnavailableError(Exception):
    """The backend (or R itself) could not be loaded. The message says what to install."""


@runtime_checkable
class RBackend(Protocol):
    """Everything ``Runtime`` and the conversion policy need from an R backend."""

    #: Short backend name, e.g. ``"rpy2"`` (also the name of the default console mode).
    name: str
    #: The process-wide re-entrant lock serialising R access (see "Threads").
    lock: Any

    # -- lifecycle --------------------------------------------------------------------------
    def already_started(self) -> bool:
        """True if an embedded R was already started in this process by this backend's
        library (before OMOPBridge). Callable before :meth:`start`."""

    def start(self, interactive: bool = False) -> None:
        """Load the backend and start (or attach to) the embedded R. ``R_HOME`` is read from
        the environment. ``interactive`` sets R's interactive mode when this call starts R;
        an R that was already running keeps its mode. Raises :class:`BackendUnavailableError`."""

    def info(self) -> Dict[str, Any]:
        """Diagnostics: at least ``{"backend": name}``, plus backend-specific version and
        mode entries (for rpy2: ``rpy2`` and ``rpy2_cffi_mode``)."""

    def session(self) -> ContextManager[Any]:
        """Enter per-call backend state (e.g. a neutral conversion context). ``Runtime``
        enters it only while holding :attr:`lock`."""

    def disable_release_in_forked_child(self) -> bool:
        """Called in a forked child (``os.register_at_fork``): make sure the child never
        releases R objects inherited from the parent, including at interpreter shutdown.
        Returns True if this is guaranteed."""

    def fork_guard_available(self) -> bool:
        """True if :meth:`disable_release_in_forked_child` is known to work with the loaded
        backend version (a compatibility check, made at start)."""

    # -- evaluation -----------------------------------------------------------------------------
    def eval_source(self, code: str) -> Handle:
        """Evaluate R source text in R's global environment; return the last value."""

    def member(self, env: Handle, name: str) -> Handle:
        """The object bound to ``name`` in the R environment ``env``."""

    def call(self, fn: Handle, args: Sequence[Any], quote: bool = True) -> Handle:
        """Call the R function ``fn`` with positional arguments (handles). With ``quote``,
        language objects and symbols are passed as values, never evaluated (callers whose
        arguments can never be language objects may pass ``quote=False``). Raises
        :class:`BackendRError`."""

    # -- construction ----------------------------------------------------------------------------
    def null(self) -> Handle:
        """R ``NULL``."""

    def vector(self, kind: str, values: Sequence[Any], coerce: Optional[Callable[[Any], Any]] = None,
               has_na: bool = True, mask: Optional[Sequence[Any]] = None) -> Handle:
        """An R vector of ``kind`` (one of :data:`VECTOR_KINDS`). ``None`` elements become the
        kind's NA (for ``list``: elements are handles). Other elements are passed through
        ``coerce`` when given, in the same single pass, and must then be Python
        bool/int/float/complex/str as the kind requires. ``has_na=False`` declares that no
        element is NA (no NA mapping is done); ``mask`` (truthy = NA) replaces ``None``
        detection. The backend performs no other validation or rounding: the conversion
        policy has already decided every value."""

    def vector_from_array(self, kind: str, array: Any, na: Any = None) -> Handle:
        """Bulk construction from a 1-D NumPy array (``logical``/``integer``: int32 data,
        logical as 0/1; ``double``: float64). One backend-side copy. ``na`` (a bool array)
        marks NA positions; the backend writes R's typed NA there (for doubles NA, never
        NaN; NaN values in the data stay NaN)."""

    def double_from_bytes(self, buf: memoryview) -> Handle:
        """A double vector whose 8-byte elements are exactly the given bit patterns (used for
        bit64 integer64)."""

    # -- introspection -------------------------------------------------------------------------
    def is_handle(self, value: Any) -> bool:
        """True if ``value`` is a handle of this backend."""

    def is_null(self, handle: Handle) -> bool:
        """True if the handle is R ``NULL``."""

    def typeof(self, handle: Handle) -> str:
        """R's ``typeof()`` name (see :data:`R_TYPES`)."""

    def names(self, handle: Handle) -> Optional[List[Optional[str]]]:
        """The ``names`` attribute as a list (NA names as ``None``), or None if absent."""

    def length(self, handle: Handle) -> int:
        """R's ``length()``."""

    def item(self, handle: Handle, index: int) -> Handle:
        """Element ``index`` (0-based) of a list, as a handle."""

    def iter_values(self, handle: Handle) -> Iterator[Any]:
        """Iterate a vector's elements without copying it first. For a list, the elements are
        handles; for an atomic vector, Python scalars.
        NA elements are unspecified backend objects: callers decide NA positions with R's
        own mask (the ``inspect`` helper). Doubles are floats (NA and NaN both NaN)."""

    def values(self, handle: Handle, coerce: Optional[Callable[[Any], Any]] = None) -> List[Any]:
        """An atomic vector's elements as a list. NA of logical, integer, character and
        complex vectors becomes ``None``; doubles stay floats (NA and NaN both NaN). Other
        elements are passed through ``coerce`` when given."""

    def buffer(self, handle: Handle) -> memoryview:
        """Borrowed, read-only view of a non-empty logical, integer, double or complex
        vector's memory (column-major); see "Buffers"."""

    # -- console -------------------------------------------------------------------------------
    def set_console(self, out: Optional[Callable[[str], None]],
                    err: Optional[Callable[[str], None]]) -> None:
        """Route R's console output and error streams to ``out``/``err``; ``None`` restores
        the backend's own default handlers."""

    # -- interrupts ----------------------------------------------------------------------------
    def set_interrupt_pending(self, pending: bool) -> bool:
        """Set or clear R's own "user interrupt pending" flag, which R honours at its next
        interrupt check. Returns False if unsupported."""

    def interrupt_pending(self) -> bool:
        """Whether that flag is set, i.e. R has not yet acted on the interrupt."""

    # -- escape hatch --------------------------------------------------------------------------
    def native(self, handle: Handle) -> Any:
        """The backend's own object for a handle (``RObject.native``). Backend-specific and
        outside OMOPBridge's API stability guarantees."""
