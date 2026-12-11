# ADR 0011 — Backend contract and rpy2 isolation (Phase 5G.1)

Status: accepted (Phase 5G.1, 2026-12-06) · Proposal:
[`docs/phase5g-backend-abstraction-proposal.md`](../archive/phase5g-backend-abstraction-proposal.md)

## Context
Before Phase 5G, rpy2 was imported in `runtime.py`, and its objects (`rt.ri`, `rt.ro`, NA
sentinels, `RTYPES`, `memoryview()`) were used directly by `conversion.py`, `objects.py`
and `package.py`. Replacing rpy2, upgrading it, or reasoning about where R memory is
touched meant reading all of them.

## Decision
- **`omopbridge/backend.py`** defines OMOPBridge's own contract: the `RBackend` protocol,
  the opaque `Handle` type, and the `BackendRError` and `BackendUnavailableError`
  exceptions. It imports no backend library. The contract is expressed in R terms: R type
  names, `None` for NA, and column-major bytes.
- **`omopbridge/_rpy2_backend.py`** (`Rpy2Backend`) is the **only production module that
  imports rpy2**. Its code was moved, not rewritten: the same constructors, per-element
  work, bulk paths, argument quoting, converter context and console callbacks.
- **Construction:** `Runtime` constructs `Rpy2Backend()` directly. There is no registry,
  plugin entry point, factory or configuration option.
- **What OMOPBridge keeps:**
  - the runtime lock discipline and the session depth counter;
  - the fork guard;
  - deferred release;
  - ownership checks;
  - the R helpers (29 at 5G.1; 30 since 5G.2 added `utf8_pack`) and their error and
    warning protocol;
  - the conversion policy.

  The backend contributes the lock object (rpy2's own re-entrant lock), the session
  context and the release primitive.
- **Contract groups:**
  - lifecycle: `already_started`, `start`, `info`, `session`, `fork_guard_available`,
    `disable_release_in_forked_child`;
  - evaluation: `eval_source`, `member`, `call(quote=...)`;
  - construction: `null`, `vector(kind, values, coerce, has_na, mask)`,
    `vector_from_array`, `double_from_bytes`;
  - introspection: `is_handle`, `is_null`, `typeof`, `names`, `length`, `item`,
    `iter_values`, `values`, `buffer`;
  - console: `set_console`;
  - escape hatch: `native`.
- **`vector()` options:** `coerce`, `has_na` and `mask` let the conversion policy keep each
  vector construction to a single pass, as before. The policy decides every value
  (validation, exactness and rounding refusals); the backend only maps NA and builds the
  vector.
- **Lifetime, buffers, threads and ownership** are specified in `backend.py`:
  - a handle keeps its R object alive;
  - `buffer()` is a borrowed, read-only, session-scoped view that the consumer copies before
    leaving the session (the existing two-copy path is kept; reducing copies is Phase 5G.2);
  - backends are not thread-safe, and `Runtime` serialises access;
  - there is one R per process, and every `RObject` belongs to one `Runtime`.
- **Fork workaround:** the private rpy2 workaround (replacing
  `rinterface_lib._rinterface_capi._release` in a forked child) lives in `_rpy2_backend.py`.
  `fork_guard_available()` checks that the private function exists when the backend
  starts. `Runtime` warns if it does not, and `tests/test_rpy2_backend.py` pins it.
- **`RObject.native`** (public addition) returns the backend's object; under rpy2 it is
  the rpy2 object, identical to `RObject.rpy2`, which stays for backwards compatibility.
  Both are escape hatches outside OMOPBridge's API stability guarantees and outside its
  locking.

## Phase 5G.2 additions (bulk conversion)
- `vector_from_array(kind, array, na=mask)`: NA-aware bulk construction for logical,
  integer and double. The backend writes R's own NA encodings (`INT_MIN`; the
  `NA_real_` bit pattern, never NaN), so the conversion policy never handles NA bits.
- Bulk reads use the existing borrowed `buffer()`: one copy into NumPy for contiguous
  vectors (`conversion._copy_array`); matrices and non-contiguous views keep the two-step
  copy.
- The NA mask from the `inspect` helper is read in bulk from R's logical buffer
  (standard library only), instead of element by element.
- Character vectors of at least `conversion._BULK_STRINGS_MIN` elements use the
  OMOPBridge-owned R helper `utf8_pack`: one UTF-8 buffer packed into an integer vector,
  plus byte lengths. It falls back exactly to the per-element path if R cannot build the
  buffer or a string is not valid UTF-8. The contract is unchanged; no Arrow, no new
  dependency.

## Enforcement
- `tests/test_backend_isolation.py`:
  - an AST check that no other production module imports rpy2 or uses `ri`/`ro`, NA
    sentinels, `RTYPES`, `memoryview()` methods, `.typeof`/`.names` on handles, or
    `.rpy2`/`.native` (allowed only on `self` in `objects.py`);
  - a subprocess test that runs the conversion policy, `plain()` and `Runtime.session()` on
    the test-only `tests/_fake_backend.py` with **rpy2 absent from `sys.modules`**;
  - a check that importing `omopbridge` does not import rpy2.
- `tests/test_rpy2_backend.py`: contract conformance of `Rpy2Backend` (NULL, typed NA,
  NaN, bit patterns, buffers, errors, quoting, lifetime, console, fork guard).
- The public conversion contract (`tests/test_conversion_contract.py`) is
  backend-independent and passes unchanged.

## Consequences and limits
- **Embedding semantics are shared by any in-process backend:** one R per process,
  `R_HOME` before start, the fork guard, and the GIL plus one global lock. An
  out-of-process backend would not be a drop-in replacement.
- **Errors in the `call` helper itself:** a failure in R while running the `call` helper
  now surfaces as `BackendRError` rather than rpy2's `RRuntimeError`. User-level R errors
  are captured in R as before and still raise `RExecutionError`. `Runtime.run` still
  raises `RExecutionError ... from None`.
- **Public rpy2 names are kept:** the `"rpy2"` console mode and the `rpy2` and
  `rpy2_cffi_mode` keys of `diagnostics()`, which now come from `backend.info()`.
  `diagnostics()` gains a `backend` key. `cli.py` and `environment.py` still report the
  rpy2 *distribution version* as metadata; they do not import it.
- **Undocumented internals removed:** `Runtime.ri`/`.ro`/`.conversion`/`.converter`/
  `.RRuntimeError` and `Runtime._quoted`. Tests that compare deliberately with raw rpy2 now
  use `runtime.backend.ri/.ro`.
- **Scope:** the bulk-conversion optimisation (bulk `na_mask`/`strings` primitives and fewer
  copies) is Phase 5G.2, measured separately.
