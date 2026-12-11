# Phase 5G (proposed): Backend abstraction and dependency isolation

> **Phase 5G.1 implemented (2026-12-06, awaiting review):** `backend.py`,
> `_rpy2_backend.py` and `RObject.native` exist; see ADR 0011 and
> `docs/audits/phase5g1-implementation-report.md`. **Phase 5G.2** (the bulk-conversion
> optimisation in section 2b) is implemented and awaiting review; see
> `docs/audits/phase5g2-implementation-report.md`.

Status: **approved (2026-12-05); 5G.1 implemented, 5G.2 not started.** It sits after Phase 5F and before
Phase 6. Audit date: 2026-12-05 (code at the Phase 5E state).

**Prerequisites before any 5G code changes:**
- Phase 5E complete, with its benchmark evidence preserved;
- Phase 5F complete;
- a clean Git checkpoint of that state.

**Approved decisions:**
- the two-module architecture (`backend.py`, `_rpy2_backend.py`);
- rpy2 as the default and only production backend, with no plugins, registries,
  extra dependencies or alternative production backends;
- `RObject.rpy2` retained for backwards compatibility;
- a new backend-neutral accessor, `RObject.native`, documented as returning a
  backend-specific object;
- a minimal **test-only** fake backend to demonstrate isolation without importing
  rpy2;
- preserving the public API, conversion policy, 29 R helpers, runtime ownership, lazy
  execution and scientific workflows.

Section 2a ("Contract refinements") and section 7 ("Acceptance criteria") include the
review's refinements.

**Goal.** Isolate OMOPBridge's dependency on rpy2 behind a small internal contract
owned by OMOPBridge. A future alternative R execution backend, or our own native
interoperability layer, could then replace rpy2 without changing:

- the public API;
- the conversion policy;
- package discovery and metadata;
- the scientific workflows;
- OMOPComposer integration.

rpy2 stays the only implemented backend, and the default.

---

## 1. Audit findings

### 1.1 Direct rpy2 imports (production code)

| Module | Imports | Where |
|---|---|---|
| `runtime.py` | `rpy2.rinterface_lib.embedded` (checks for an already-started R) | `Runtime.__init__`, lazy |
| `runtime.py` | `rpy2.rinterface as ri`, `rpy2.robjects as ro`, `robjects.conversion`, `default_converter`, `robjects.packages`, `RRuntimeError` | `Runtime.__init__`, lazy |
| `runtime.py` | `rpy2.rinterface_lib.callbacks` | `Runtime.set_console` |

**No other production module imports rpy2.** The rest reach it through
`Runtime.ri` and `Runtime.ro`, which are handed around as attributes.

### 1.2 Dependency map: indirect use through `rt.ri` / `rt.ro`

| Module | rpy2 capability used | Approx. sites |
|---|---|---|
| `conversion.py` | **Constructors:** `ro.BoolVector`, `IntVector`, `FloatVector` (including from NumPy arrays), `ComplexVector`, `StrVector`; `ri.ListSexpVector`, `StrSexpVector`, `IntSexpVector`, `FloatSexpVector.from_memoryview` (exact integer64 bits). **NA sentinels:** `ri.NA_Logical`, `NA_Integer`, `NA_Real`, `NA_Character`, `NA_Complex`. **NULL:** `ri.NULL`. **Introspection:** `sexp.typeof`, `ri.RTYPES`, iteration over atomic vectors, `sexp.memoryview()` (bulk numeric reads), `isinstance(x, ri.Sexp)` | about 60 |
| `runtime.py` | everything above, plus `ro.r(code)` (bootstraps the helper environment), environment member lookup (`_h[name]`), calling R closures, `ri.baseenv`, `ri.SexpSymbol` (quoting language arguments), `RRuntimeError`, the converter context (`localconverter(default_converter)`), console callbacks, embedded-R detection | about 55 |
| `package.py` | `ro.StrVector` and `ri.NULL` to build helper arguments | about 9 |
| `objects.py` | `ro.StrVector` (helper arguments); the **`RObject.rpy2` public property** | about 6 |
| `introspection.py` | `ro.StrVector` (helper arguments) | 3 |
| `environment.py`, `compatibility.py`, `cli.py` | **none at runtime.** They use R in subprocesses (`Rscript`). `cli.py` reports the rpy2 version and CFFI mode | 0 (strings only) |
| `exceptions.py`, `__init__.py` | docstrings only | 0 |

### 1.3 Capabilities by concern

| Concern | Current mechanism | rpy2-specific? |
|---|---|---|
| **Runtime start and lifecycle** | `R_HOME` set before import; embedded-R detection; one R per process; `Runtime.pid` fork guard; lazy start through `configure()` | Partly. The fork guard and one-R rule are OMOPBridge's own. Detection and start belong to rpy2. |
| **Helper bootstrap** | 29 R helpers (`call`, `inspect`, `element`, `load_namespace`, `rd_info`, `set_attr`, `eval_text`, ...) defined as R source and evaluated once with `ro.r` | **No.** The helpers are plain R and backend-neutral, a major strength. Only "evaluate source, get members" is backend-specific. |
| **Package loading and function execution** | `h$call` runs `do.call`-style calls in R, inside `tryCatch`/`withCallingHandlers`, and returns `list(ok, value, message, call, classes, warnings)` | **No.** Errors and warnings are captured in R. The backend only calls a closure with positional arguments. |
| **Argument quoting** | Language objects and symbols are wrapped in `quote()`, because rpy2 inlines argument values | Yes (an rpy2 call semantic). Belongs inside the backend. |
| **Conversion policy** | `conversion.py` decides *what* to convert, using `h$inspect` (types, classes, NA mask, attributes, levels, dims, computed in R) | The policy is neutral. The vector constructors and bulk reads are backend primitives. |
| **Bulk and numeric performance paths** | `memoryview()` reads; `FloatVector(np.ndarray)`; `from_memoryview` for integer64 | Yes. These must stay primitives of the contract, or conversion gets slower. |
| **Native object preservation** | `RObject` wraps an opaque handle plus its owning `Runtime`; `check_owned` | Neutral design. rpy2 keeps the R object alive (preserve/release) as long as the handle exists. |
| **Errors** | Helper bootstrap: `RRuntimeError` mapped to `RExecutionError`. User calls: R-level `tryCatch` result | Mostly neutral. One rpy2 exception type, at the boundary. |
| **Warnings** | Collected in R, re-issued as `RWarning` | Neutral |
| **Console** | Replaces rpy2's `consolewrite_print` and `consolewrite_warnerror` (stream mode) | Yes: backend-specific |
| **Concurrency** | Process-wide `threading.RLock` around every R interaction; converter context per session | The lock is OMOPBridge's and stays in `Runtime`. The converter context is rpy2-specific. |
| **Memory** | rpy2 reference counting releases R objects when Python drops the handle | Backend responsibility: the contract requires that handles keep R objects alive. |
| **Lazy database execution** | Entirely in R (dbplyr / CDMConnector); `is_lazy_table` is a class check through `h$inspect` | **No.** Unaffected by the backend. |

### 1.4 Public exposure of rpy2

| Surface | Status | Note |
|---|---|---|
| `RObject.rpy2` | **public, documented** (ADR 0003, README) | The escape hatch. Used once in the tests (`tests/test_core.py:235`). |
| `Runtime.ri` / `Runtime.ro` | attributes of an exported class, undocumented | De facto internal. Used only by OMOPBridge modules. |
| `Runtime.set_console("rpy2")` and `OMOPBRIDGE_R_CONSOLE=rpy2` | public, documented | The mode name refers to rpy2's default handlers. |
| `omopbridge.diagnostics()` and `omopbridge doctor` | report the rpy2 version and `RPY2_CFFI_MODE` | Informational |
| `RuntimeUnavailableError` message | tells users to install rpy2 | Text only |
| Tests | `tests/test_phase3.py` imports `rpy2...embedded`; `tests/test_core.py` uses `.rpy2` | These become rpy2-backend tests |

### 1.5 Direct handle operations outside the runtime (beyond imports)

The review asked for handles to be treated as **opaque** outside the backend. Today
several modules still operate on rpy2 handles directly. Counts are by pattern, as of
the Phase 5E code:

| Operation | `conversion.py` | `runtime.py` | `objects.py` | `package.py` |
|---|---|---|---|---|
| `.typeof` / `RTYPES` checks | 1 | 2 | 1 | 0 |
| `.names` on a handle | 2 | 4 | 2 | 0 |
| `isinstance(x, ri.Sexp)` | 1 | 1 | 0 | 0 |
| identity tests against `ri.NULL` | 4 | 2 | 0 | 0 |
| NA sentinels (`ri.NA_*`) | 10 | 1 | 0 | 0 |
| iterating a handle (`for v in sexp`) | 5 | 2 | 0 | 0 |
| indexing a handle (`sexp[i]`) | 4 | 0 | 0 | 0 |
| `dict(zip(res.names, res))` (helper result records) | 1 | 2 | 1 | 1 |
| `fields[...][0]` element access on helper results | 0 | 4 | 0 | 0 |
| `sexp.memoryview()` (bulk read) | 1 | 0 | 0 | 0 |

Each of these becomes a backend call, or uses `plain()` on the helper's result. After
migration, no module other than `_rpy2_backend.py` may index, iterate, read attributes
of, or type-check a backend handle. An AST test enforces this (section 7).
`introspection.py` only passes handles through (`fn_sexp` parameters).

---

## 2. Proposed architecture

```
public API (unchanged)
  import_package, r, RObject, Package/RFunction, conversion policy, metadata, environments
        │
  Runtime  (omopbridge-owned: lock, fork guard, R selection, 29 R helpers, error mapping,
        │   ownership checks, console mode)
        │  uses only ↓
  backend.py         RBackend Protocol + Handle type + BackendRError   (no rpy2)
        ▲ implemented by
  _rpy2_backend.py   Rpy2Backend: the ONLY module that imports rpy2
```

**`backend.py`** (standard-library `typing.Protocol`; about 120 lines, mostly
docstrings). The contract covers only what the current code does:

| Group | Methods (indicative) | Replaces |
|---|---|---|
| Lifecycle | `start(r_home) -> None`, `already_started() -> bool`, `info() -> dict` (name, version, mode) | `Runtime.__init__` imports, embedded check, doctor fields |
| Evaluation | `eval_source(code) -> Handle`, `member(env, name) -> Handle`, `call(fn, *args) -> Handle` (quoting language arguments internally; raises `BackendRError`) | `ro.r`, `_h[name]`, `helper(*args)`, `_quoted`, `RRuntimeError` |
| Session | `session()` context manager for any per-call backend state | `localconverter(default_converter)` |
| Construction | `null()`, `vector(kind, values)` (kinds: logical, integer, double, complex, character, list; `None` = NA), `vector_from_array(kind, ndarray)` (bulk), `double_from_bytes(buf)` (exact integer64 bits) | `ro.*Vector`, `ri.*SexpVector`, NA sentinels, `from_memoryview` |
| Introspection | `is_handle(x)`, `is_null(h)`, `typeof(h) -> str` (R type name), `names(h)`, `length(h)`; bulk reads `na_mask(h)`, `numeric_buffer(h)` (borrowed, read-only, session-scoped), `strings(h)` (section 2b) | `isinstance(..., ri.Sexp)`, `typeof`/`RTYPES`, per-element iteration, `memoryview()` |
| Console | `set_console(out, err)`, `default_console()` | rpy2 callbacks |
| Escape hatch | `native(h) -> object` | `RObject.rpy2` |

**`_rpy2_backend.py`** (about 250 lines) holds the code that is rpy2-specific today:
imports, the embedded check, the converter context, quoting, constructors,
memoryviews and callbacks. It is moved, not rewritten.

**What stays out of the backend** (backend-neutral, OMOPBridge-owned):
- the conversion **policy** (`conversion.py` decides what and how to convert, using
  `h$inspect` and the contract's primitives);
- the 29 R helpers and the error and warning protocol;
- the lock, fork guard and ownership;
- `RObject`;
- package discovery and metadata;
- environments, lockfiles and compatibility (already subprocess-based);
- the validation and performance frameworks.

**Deliberately not added:** backend registries, plugin entry points, factories or
configuration options. `Runtime` constructs `Rpy2Backend()` directly. A second
backend, if one ever exists, is chosen by a single explicit argument in that phase.

### 2a. Contract refinements (approved at review)

**Opaque handles.** `Handle` is an opaque type outside `_rpy2_backend.py`. Callers may
only:
- store a handle;
- pass it to backend methods or R helpers;
- wrap it in `RObject`.

Every inspection goes through the contract, or through the R `inspect` helper.

**Distinctions that must be preserved exactly:**

| R value | Representation today (kept) |
|---|---|
| NULL | `None` at the API; `backend.null()` / `backend.is_null(h)` internally |
| typed NA (logical, integer, double, character, complex, integer64) | `None` elements in Python; typed NA in R (`r.na(kind)`, `r.vector([...None...], kind)`) |
| NaN vs NA (double) | distinct: the R `inspect` helper reports the NA mask; NaN stays `float('nan')` |
| missing argument | the `r.missing` sentinel. It is never converted; the R `call` helper omits the argument |
| integer64 | exact bit patterns, unchanged: `double_from_bytes` and buffer reads |
| class and other attributes | set with R's `attr<-` (`set_attr` helper, which keeps the OBJECT bit), never a backend slot setter |
| Date / POSIXct | days or seconds since the epoch, with `tzone`; out-of-range dates as in Phase 5C |
| factors, S4 and other specialised objects | stay handles; converted only by the explicit policy |

**Bulk conversion and buffers: no new copies.** The contract exposes
`buffer(h) -> memoryview`. It is a **read-only view** of the vector's memory (R's
column-major order), valid only while the handle is referenced and inside a backend
session, and must be copied by the consumer before the session ends.
- Today the code makes **two** copies (`memoryview(...).tobytes()`, then
  `np.frombuffer(...).copy()`). The mechanical migration keeps that.
- Reducing it to one copy is allowed only as a separate step, adopted if the
  performance framework shows a benefit and equivalence is unchanged.
- Bulk construction from NumPy arrays (`vector_from_array`) stays a single
  backend-side copy, as today.

**Object lifetime, buffers, GC, threads and ownership** (written into `backend.py`
docstrings and ADR 0011):
- *Lifetime:* a handle keeps its R object alive until Python drops the last
  reference. rpy2 implements this with R's preserve/release; any backend must
  guarantee the same.
- *Buffer ownership:* buffer views borrow R memory. They are never stored, and never
  used outside the session or after the handle is released.
- *Garbage collection:* R's GC may run at any R call. Only handles protect objects.
- *Thread safety:* the backend is **not** thread-safe. `Runtime` serialises all
  access with the existing process-wide `RLock`, which stays in `Runtime`, not the
  backend.
- *Runtime ownership:* every `RObject` belongs to one `Runtime`
  (`check_owned`, unchanged). There is one embedded R per process, and the fork guard
  stays in `Runtime`.

**Errors, warnings and chaining:**
- User calls keep today's R-level capture (`h$call`: message, call, condition classes,
  warnings re-issued as `RWarning`), unchanged.
- The backend's own error type becomes `BackendRError`, carrying the original R
  message text unchanged.
- **Today `Runtime.run` raises `RExecutionError ... from None`**, deliberately hiding
  rpy2's exception. Preserving behaviour means keeping that. Exposing the backend
  exception as `__cause__` would be a behaviour change, left for review (section 8).

**Initialisation:** lazy start (`configure()` on first use), `R_HOME` before start,
and embedded-R detection (an R already started by rpy2 elsewhere in the process),
all unchanged.

**`RObject.native` (public API addition):**
- returns the backend's native object, under rpy2 the same object `.rpy2` returns;
- documented as backend-specific and outside the stability guarantees of OMOPBridge's
  own API;
- `RObject.rpy2` remains as an alias for backwards compatibility.

Both are escape hatches. OMOPBridge's own code uses neither (enforced, section 7).

**Test-only fake backend** (`tests/_fake_backend.py`, under about 100 lines,
never shipped):
- a pure-Python implementation of the parts of the contract needed to construct
  vectors, inspect them and run `plain()` and the constructor paths of
  `conversion.py`;
- it proves those paths work **without rpy2 imported**, checked with `sys.modules`.

It does not emulate R semantics beyond what those tests need.

### 2b. Refinements from the pre-5G audit and remediation (2026-12-05)

The pre-5G remediation (`docs/audits/pre-phase5g-remediation.md`) settled the runtime
boundary and measured the conversion bottleneck. These requirements are now part of the
contract.

**Controlled execution of every R helper call.** All helper invocations go through
`Runtime.run` (or `Runtime.call` for package functions): `_quoted` handling, error
translation, the R lock. The remediation already rerouted the last direct call
(`make_data_frame`). The contract exposes no way to call a helper outside it.

**Session and lock boundary (implemented in the remediation, preserved by 5G).**
- Every R interaction runs inside `Runtime.session()`: calls, conversion, element
  access, vector construction and buffer reads.
- The lock is rpy2's process-wide re-entrant `openrlib.rlock`, and nested sessions are
  cheap (depth counter).
- `RObject` releases its handle under the lock, or defers the release.
- The backend's `session()` is the only place R state is entered.

**Bulk primitives (they replace per-element iteration):**

| Primitive | Purpose | Today (measured on 1M rows) |
|---|---|---|
| `na_mask(h) -> numpy.ndarray[bool]` | R's NA positions for an atomic vector in one bulk operation (for double and complex: `is.na & !is.nan`) | about 51% of `to_pandas` time: per-column NA lists built element by element by `plain()` |
| `numeric_buffer(h) -> memoryview` | read-only view of logical, integer or double memory (R column-major) | the NumPy path already uses it; the pandas path does not (about 45% of the time is per-element reads) |
| `strings(h) -> list[str \| None]` | character vector to Python strings in bulk (NA as `None`) | per-element `__getitem__` |
| `double_from_bytes(buf)` and `vector_from_array(kind, ndarray)` | bulk construction (integer64 bit patterns; NumPy arrays) | exists |

**Buffer ownership and lifetime:**
- `numeric_buffer` returns a **borrowed, read-only** view, valid only inside the
  session that produced it and while the handle is referenced.
- Consumers copy exactly once (for example `numpy.frombuffer(...).copy()`) before
  leaving the session.
- **No zero-copy arrays escape a session.** NumPy or pandas data never aliases R
  memory, because R's GC could invalidate it.

**Opaque handles.** Outside the backend, handles are stored, passed to the backend or
helpers, or wrapped in `RObject`. They are never indexed, iterated or type-checked.
Section 1.5's AST check enforces this.

**Typed NA, NaN, NULL and missing arguments** keep the semantics of section 2a. The bulk
primitives must reproduce them exactly: double and complex NA vs NaN, typed NA per kind,
NULL as `None`, and `r.missing` never converted.

**Measuring the optimisation separately.** 5G is done in two attributable steps, each
gated by the full regression suites and all 10 native-R benchmarks:

1. **The mechanical backend refactor**, which must show no performance change against
   the pre-5G baseline (`validation-results/baselines/performance/`, at least 10 fresh
   processes per side).
2. **The bulk-conversion optimisation** (the primitives above, reusing the existing
   NumPy bulk paths and avoiding per-element Python iteration), measured as its own
   before/after against step 1, for throughput and peak memory.

No package-specific conversion rules and no unsafe zero-copy behaviour are allowed.

---

## 3. Where full isolation is impractical or not worth it

1. **Embedding semantics.** "One R per process", `R_HOME` before start, the fork
   guard and the GIL plus a global lock are properties of embedding R. Any in-process
   backend shares them.
   An **out-of-process** backend (Rserve-like) would change object identity, memory
   behaviour and per-call cost. It is not a drop-in replacement, and the contract
   doesn't pretend it is.
2. **Bulk conversion speed.** The memoryview and `ndarray → vector` paths must stay
   primitives of the contract. Abstracting them into element-wise calls would make
   large conversions noticeably slower.
3. **`RObject.rpy2` is public API.** It stays, delegating to `backend.native(h)`. A
   neutral alias (for example `RObject.native`) is a separate API decision for review.
   Removing `.rpy2` would break users.
4. **The `"rpy2"` console mode name** is public. It stays, meaning "the backend's
   default handlers".
5. **Tests that deliberately check rpy2 behaviour** (`test_phase3` embedded detection,
   `test_core` foreign handle) stay as rpy2-backend tests.
6. **Error text.** `BackendRError` wraps rpy2's message unchanged. Another backend may
   word errors differently; OMOPBridge's own R-level error capture (`h$call`) is
   unaffected.

---

## 4. Migration strategy

Each step preserves behaviour and passes the full suites before the next.

0. **Baselines.** Record:
   - the current suite counts: 43 original; offline and network passed/skipped;
   - all 10 validation benchmark statuses;
   - a performance baseline (`python -m validation.performance` on GiBleed and
     synth_10k, interop and conversion workflows, 5 repetitions).
1. **Introduce the contract.** Add `backend.py` and `_rpy2_backend.py` by moving the
   rpy2-specific code. `Runtime` holds `self.backend`. `rt.ri`/`rt.ro` stay as
   **temporary internal aliases**, so the other modules keep working unchanged.
2. **Migrate `runtime.py`:** start, session, `run`/`call`, quoting, console, `plain`.
3. **Migrate `conversion.py`** (the largest step, mechanical): constructors, NA,
   introspection, bulk paths. Guarded by `test_conversion`, `test_phase5c_framework`
   (empty, out-of-range dates, lists) and all package benchmarks.
4. **Migrate the small sites** in `package.py`, `objects.py` and `introspection.py`.
5. **Remove the aliases.** Add an AST test: **no `rpy2` import or attribute access
   outside `_rpy2_backend.py`**.
6. **Validate:** full regression suites, all validation benchmarks (statuses
   unchanged), the Phase 5B database test, and a performance comparison with the
   step-0 baseline.
7. **Document:**
   - ADR 0011 (backend contract);
   - updates to ADR 0001 (runtime) and ADR 0003 (ownership, `.rpy2`);
   - the README architecture note.

## 5. Risks

| Risk | Mitigation |
|---|---|
| Subtle conversion regressions: NA identity, integer64 bit patterns, the `class` attribute's OBJECT bit, factor codes, time zones | Mechanical moves only, no behaviour changes. Covered by `test_conversion`, the 5C framework tests and the 10 native-R benchmarks (any status change blocks the phase). |
| Overhead in hot paths: per-call cost (measured at about 0.8 ms per call through OMOPBridge) and bulk conversion | One extra Python method call per operation (well under 1 µs) is below 0.1% of the per-call cost. Bulk paths stay primitives. Verified with the performance framework (below). |
| A contract shaped too closely around rpy2 | Express it in R terms (R type names, NA as `None`, column-major bytes), not rpy2 classes. Keep it minimal. |
| Over-engineering | No registry, plugins or configuration. One backend. The contract is limited to current call sites. |
| Breaking the `.rpy2` escape hatch | Keep it, delegating to the backend. The API decision on a neutral alias is separate. |
| Lock and lifecycle regressions | The lock and fork guard stay in `Runtime`, unchanged. Covered by the core tests. |
| Lazy database execution | Unaffected: it's R-side. The 5B test and the `cohorts`/`patient_profiles` performance workflows confirm it. |

## 6. Estimated scope

| Item | Size |
|---|---|
| `backend.py` | about 120 lines (Protocol, types, docs) |
| `_rpy2_backend.py` | about 250 lines (mostly moved code) |
| `runtime.py` | about −120 / +60 lines |
| `conversion.py` | about 60 mechanical call-site changes |
| `package.py`, `objects.py`, `introspection.py` | about 20 call sites |
| New tests | contract conformance tests for `Rpy2Backend`; the AST isolation test |
| Docs | ADR 0011, updates to ADR 0001/0003 and the README |
| Effort | about 2–4 working days plus validation runs (suites about 30 min; benchmarks about 15 min; a performance comparison of about 30–60 min) |

No new dependencies. Public API unchanged.

## 7. Acceptance criteria (refined at review)

1. **Isolation**, enforced by AST tests:
   - `rpy2` is imported or referenced only in `omopbridge/_rpy2_backend.py`.
   - No other production module indexes, iterates, reads attributes of, or type-checks
     a backend handle (section 1.5).
   - No production code outside `objects.py`'s accessor definitions uses `.rpy2` or
     `.native`.
2. **Fake backend:** the contract tests pass with `tests/_fake_backend.py`, and
   `rpy2` is absent from `sys.modules` in that test process.
3. **Contract tests** for `Rpy2Backend` cover:
   - NULL, typed NA, NaN and missing arguments;
   - integer64 bit patterns;
   - class and attribute setting;
   - Dates and POSIXct, including out-of-range values;
   - lists and data frames;
   - buffer views;
   - errors and warnings;
   - lifetime (a handle stays valid after unrelated R allocations and garbage
     collection).
4. **Public API:**
   - `omopbridge.__all__` and the public signatures are unchanged;
   - the **one intentional addition is `RObject.native`**, documented (README, ADR
     0003/0011) with its backend-specific return type;
   - `.rpy2`, console modes and `diagnostics()` are backwards compatible.
     `diagnostics()` may gain a `backend` entry.
5. **Regression:** all existing tests pass, with the same pass and skip counts and
   reasons as the baseline (the original 43, offline and network), plus the new
   contract and isolation tests.
6. **Scientific equivalence:** all 10 validation benchmarks keep their statuses and
   result-set counts. `tests/test_omop_5b.py` passes, and `validation/status.json`
   (the documented limitations) is unchanged.
7. **Performance**, measured with `python -m validation.performance` on the same
   machine, baseline vs migrated, interleaved:
   - **Metrics:** execution time for each analytical step, `call_overhead_1000`,
     conversion **throughput** (rows per second for `convert_to_pandas` and
     `convert_from_pandas`) and **peak RSS**.
   - **A confidence interval that contains 0 is not proof of no regression.**
     Acceptance needs evidence that any regression is small: the **upper bound** of
     the bootstrap 95% interval of the relative median difference (migrated vs
     baseline) must be ≤ **+2%** (the initial target).
   - **Inconclusive** (the interval crosses +2%): increase repetitions (5 → 10 → 20
     fresh processes per side) and re-evaluate. If it is still inconclusive at 20,
     report it as inconclusive with the data, and do not accept on that metric
     without review.
   - **A clear regression above 2%** blocks acceptance until it's explained and
     fixed, or explicitly accepted at review.
8. **No new dependencies**; no registries, factories or plugins; `Rpy2Backend` is
   the only production backend.
9. **Documentation:**
   - ADR 0011: the contract, lifetime, buffers, threads, ownership, errors, and the
     limits in section 3;
   - updates to ADR 0001 and ADR 0003;
   - a README note on `.native`.

## 8. Decisions

**Resolved at review (2026-12-05):**
- Phase 5G approved, after 5F and before Phase 6.
- `RObject.rpy2` kept, and `RObject.native` added.
- A test-only fake backend, as in section 2a.

**Open, to be raised during implementation:**
- **Exception chaining in `Runtime.run`.** It currently uses `from None`. Keep it
  (the default: no behaviour change), or attach the backend error as `__cause__`?
- **A single-copy buffer path** for numeric conversion. Adopt it only with
  performance evidence and unchanged equivalence (section 2a).
