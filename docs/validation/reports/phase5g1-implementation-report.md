# Phase 5G.1 implementation report: backend abstraction and dependency isolation

Date: 2026-12-06. Starting point: commit `e3960ce`. Branch `phase5g1` (worktree), **not
committed, awaiting review**. Design: [`docs/phase5g-backend-abstraction-proposal.md`](../../archive/phase5g-backend-abstraction-proposal.md);
decision record: [ADR 0011](../../decisions/0011-backend-contract.md).

**Scope:**
- **Done:** a mechanical refactor only.
- **Not done:** the Phase 5G.2 bulk-conversion optimisation, alternative backends,
  plugins, new dependencies, and any change to conversion policy or public behaviour
  (other than the approved `RObject.native`).
- **CI:** both workflows remain manual-dispatch only; nothing was dispatched.

## 1. What changed

| File | Change |
|---|---|
| `omopbridge/backend.py` (new) | `RBackend` protocol, opaque `Handle`, `BackendRError`, `BackendUnavailableError`; lifetime, buffer, thread, ownership and error rules |
| `omopbridge/_rpy2_backend.py` (new) | `Rpy2Backend`: the only production module importing rpy2. Holds the moved code: start and embedded detection, rpy2's lock, converter context, argument quoting, constructors, NA mapping, introspection, buffers, console callbacks, and the fork-finalisation workaround with its compatibility check |
| `omopbridge/runtime.py` | uses `self.backend` for start, session, helper bootstrap and lookup, calls, console and `plain()`. Keeps the lock discipline, depth counter, fork guard, deferred release, ownership, the 29 R helpers and error mapping |
| `omopbridge/conversion.py` | mechanical: every rpy2 constructor, NA sentinel, `NULL` test, type check, iteration, indexing and `memoryview()` read goes through the contract. The policy is unchanged |
| `omopbridge/objects.py` | `RObject.native` (new); `RObject.rpy2` delegates to it; element access reads the result record through the contract |
| `omopbridge/package.py` | `NULL` through the contract |
| `omopbridge/cli.py` | a local variable renamed (`rpy2` → `rpy2_version`); behaviour unchanged |
| tests | new: `test_backend_isolation.py`, `test_rpy2_backend.py`, `_fake_backend.py`. Two rpy2-comparison tests now reach rpy2 through `runtime.backend.ri/.ro` (assertions unchanged) |
| docs | ADR 0011 (new); ADR 0001 and 0003; README (architecture, `.native`); proposal and plan status |

## 2. Dependency maps (static, AST)

**Before (`e3960ce`):**

| module | rpy2 imports | rpy2 object uses | backend-contract calls | most frequent rpy2 uses |
|---|---|---|---|---|
| `conversion.py` | 0 | 82 | 0 | StrSexpVector×15, ri×12, FloatVector×9, ro×7, NULL×6, ListSexpVector×5 |
| `objects.py` | 0 | 2 | 0 | NULL×1, ri×1 |
| `package.py` | 0 | 6 | 0 | NULL×3, ri×3 |
| `runtime.py` | 9 | 47 | 0 | RTYPES×12, NULL×7, ri×6, StrVector×5, ro×4, RRuntimeError×2 |

**After (5G.1):**

| module | rpy2 imports | rpy2 object uses | backend-contract calls | most frequent rpy2 uses |
|---|---|---|---|---|
| `_rpy2_backend.py` | 10 | 36 | 0 | ri×7, ro×3, RTYPES×2, NA_Logical×2, NA_Integer×2, NA_Character×2 |
| `conversion.py` | 0 | 0 | 49 |  |
| `objects.py` | 0 | 0 | 2 |  |
| `package.py` | 0 | 0 | 3 |  |
| `runtime.py` | 0 | 0 | 39 |  |

"rpy2 object uses" counts attribute accesses to rpy2 objects and constructors (`ri`, `ro`,
NA sentinels, `RTYPES`, `memoryview()`, `NULL`, vector classes). "Backend-contract calls"
counts calls on the backend object (`be.…`, `rt.backend.…`).

- `cli.py` and `environment.py` report the rpy2 *distribution version* as metadata, in
  `omopbridge doctor` and in lockfiles. They never import rpy2.
- `validation/` records the rpy2 version in its run manifests.

## 3. The backend contract

`omopbridge/backend.py` defines `RBackend` (a `typing.Protocol`, `runtime_checkable`). The
full docstrings are the specification; summary:

| Group | Methods |
|---|---|
| Attributes | `name` (`"rpy2"`); `lock` (the backend library's process-wide re-entrant lock) |
| Lifecycle | `already_started()`, `start()` (raises `BackendUnavailableError`), `info()`, `session()`, `fork_guard_available()`, `disable_release_in_forked_child()` |
| Evaluation | `eval_source(code)`, `member(env, name)`, `call(fn, args, quote=True)` (raises `BackendRError` with R's message unchanged) |
| Construction | `null()`, `vector(kind, values, coerce=None, has_na=True, mask=None)` (kinds: logical, integer, double, complex, character, list; `None` = NA), `vector_from_array(kind, ndarray)`, `double_from_bytes(buf)` |
| Introspection | `is_handle`, `is_null`, `typeof` (R type names), `names`, `length`, `item`, `iter_values`, `values` (NA → `None`; doubles keep NaN), `buffer` (borrowed, read-only, session-scoped) |
| Console | `set_console(out, err)` (`None` restores the backend's defaults) |
| Escape hatch | `native(handle)` |

- **Rules:** opaque handles; lifetime (a handle keeps its object alive); buffers (borrowed,
  copied before the session ends, no aliasing); threads (the backend is not thread-safe,
  and `Runtime` serialises access); ownership (one R per process, `check_owned`); errors.
- **Single pass:** `coerce`, `has_na` and `mask` keep each construction to one pass, as
  before. The policy decides every value; the backend only maps NA and builds.
- **Stays in OMOPBridge** (not backend-specific): the lock discipline and depth counter,
  the fork guard and deferred release, the 29 R helpers and their error and warning
  protocol, `plain()`, the conversion policy, `RObject`, metadata, environments and
  validation.

## 4. Evidence of genuine rpy2 isolation

1. **AST enforcement** (`tests/test_backend_isolation.py`): every production module except
   `_rpy2_backend.py` is parsed. The test fails on:
   - any `import rpy2…` or `from rpy2…`;
   - any use of the names `ri`, `ro` or `rpy2`;
   - any access to rpy2-specific attributes (`.ri`, `.ro`, `RTYPES`, `Sexp`, NA sentinels,
     `.memoryview`, `from_memoryview`, `rlock`, `localconverter`, `RRuntimeError`);
   - handle inspection (`.typeof`, `.names`) and the escape hatches `.rpy2`/`.native`.

   Exceptions: contract calls on the backend object, and the public `RObject` properties
   on `self` inside `objects.py`. A self-test confirms the checker catches seeded
   violations.
2. **Fake backend without rpy2:** a subprocess builds a `Runtime` around the test-only
   `tests/_fake_backend.py`. It then runs `conversion.vector` for every kind with NA,
   the policy refusals (wrong types, NUL, inexact doubles), `to_r` for scalars, lists,
   nested lists and NumPy arrays, `plain()` on a result record, and `Runtime.session()`.
   **`rpy2` is absent from `sys.modules`** at the end of that process.
3. `import omopbridge` (with `conversion` and `backend`) imports no rpy2 module.
4. **Contract conformance of `Rpy2Backend`** (`tests/test_rpy2_backend.py`):
   - typed NA and NULL for every kind (via `None` and via `mask`), against native R
     `identical()`;
   - NaN vs NA and signed zero;
   - bulk construction;
   - exact integer64 bit patterns through `double_from_bytes` and `buffer`;
   - R type names for 9 object types;
   - `BackendRError` with R's message;
   - argument quoting (a symbol is passed, not evaluated, and evaluation fails without
     quoting);
   - handle lifetime across allocations and garbage collection;
   - `.native is .rpy2`;
   - console routing and restore;
   - the fork-guard compatibility check against the installed rpy2.
5. **The public conversion contract** (`tests/test_conversion_contract.py`, 78 cases)
   passes **unchanged**. It never imports rpy2.

## 5. Regression and scientific validation

All verification runs used the refactored code, with fingerprint `d0b8b559…` (unchanged
from start to end); subprocesses were confirmed to import the worktree code.

| Check | Result |
|---|---|
| New backend and isolation tests (`test_backend_isolation.py`, `test_rpy2_backend.py`) | 29 passed |
| Runtime safety (`test_runtime_safety.py`) | 22 passed in 3 consecutive runs |
| Conversion contract and precision | 121 passed, 2 declared not yet validated; **expected behaviour unchanged** |
| 10 scientific benchmarks | 0 failed; 203 exact, 4 equivalent, 3 not validated (210); statuses unchanged |
| Performance runs (equivalence gate) | 28 of 28 dataset × workflow results exact |
| Original suite | 43 passed (after the module-list update below) |
| Offline suite | first run 395 passed, 2 failed, 13 skipped; rerun after the two test fixes: 396 passed, 1 failed (the artefact list); after its fix, `test_reproducibility.py` plus the original suite: 57 of 57 |
| Network suite | 404 passed, 1 failed (the artefact list, fixed since), 5 skipped |
| 8 notebooks (fresh kernels, ABI mode) | 0 cell errors; no home paths in outputs |

**The two failures, both test-only issues (no production change):**
1. **`test_core.py::test_universal_gate_without_omop_packages`** asserts the *exact* list
   of loaded `omopbridge` modules, to prove no OMOP module is imported. The refactor
   legitimately adds `omopbridge.backend` and `omopbridge._rpy2_backend`. The expected
   list was extended; it is still exact.
2. **`test_reproducibility.py::test_committed_artefacts_…[Performance_Todo_64GB.md]`** is
   a **latent defect from commit `e3960ce`**, not from 5G.1. The file was made local-only
   (git-ignored) at the checkpoint, but the scan still required it to exist. It passed
   only in the main working copy, where the ignored file is present, and would fail in
   any clean checkout, including CI. Removed from the list; every committed artefact is
   still scanned.

Skips are unchanged in number and reason: network opt-in, the 2 contract cases declared
not yet validated, PostgreSQL not configured, and the toolchain link probe.

## 6. Performance (interleaved, 20 fresh processes per side)

**Verdict: the +2% acceptance criterion (proposal §7) is _inconclusive_ on this machine.
It is neither met nor failed.** The full acceptance measurement is deferred to the 64 GB
workstation (`docs/workstation-validation.md`, experiment 1).

### Pre-refactoring baseline
Targeted runs on `e3960ce`:
- `20261206T225849`: GiBleed and synth_100k × interop, cohorts and incidence; 10
  processes, 3 iterations;
- `20261206T231629`: synth_1m interop.

Both are all-exact. These are preserved; their session is not comparable with later
sessions (see "Drift").

### Excluded (contaminated) measurements
Excluded, kept on disk and never used for conclusions:
- `20261206T233927`, `20261207T000433`: the machine slept (power log: 00:12:50 onwards);
- `20261207T075314`, `20261207T095314`, `20261207T100718`, `20261207T102630`: lid closed
  on battery at 08:10 ("Clamshell Sleep"; possible battery throttling);
- the repro run under `scratchpad/repro-results` was a diagnostic only.

**Diagnosis of the overnight "stall":** not a code defect. The power log shows sleep from
00:12:50, with only 2-second maintenance wakes. A watchdog reproduction under
`caffeinate` ran 15 of 15 normal repetitions (about 75 s each, all exact).

### The valid experiment
Interleaved blocks in one awake window, on mains power with the lid open, checked by a
power guard before every block. No sleep or wake events between 10:49 and 13:10.

| Order | Block | Code | Runs (config A, config B) |
|---|---|---|---|
| 1 | pre₁ | `e3960ce` | `20261207T104948`, `20261207T111028` |
| 2 | post₁ | 5G.1 (fingerprint `d0b8b559…`) | `20261207T112638`, `20261207T114758` |
| 3 | pre₂ | `e3960ce` | `20261207T120201`, `20261207T122129` |
| 4 | post₂ | 5G.1 | `20261207T123516`, `20261207T125504` |

20 fresh processes per side per metric. All 28 dataset × workflow results are exact
against native R in every block. The decision rule was fixed before the results were
seen:
- **accept:** pooled upper 95% bound ≤ +2% and all three adjacent-pair estimates ≤ +2%;
- **inconclusive:** same-code drift > 1% or disagreeing pairs;
- **regression:** pooled lower bound > +2% or all pairs > +2%.

**Result:** 1 accept, 31 inconclusive, 6 flagged as "regression".

| dataset | workflow | metric | pooled rel [95% CI] | drift pre2/pre1, post2/post1 | pairs p1-r1, p1-r2, p2-r2 | OB/R ratio diff | verdict |
|---|---|---|---|---|---|---|---|
| gibleed | interop | `step.call_overhead_1000.warm` | -0.7% [-2.2, +0.9] | -2.9%, +0.8% | -2.6, +0.3, +1.1 | -0.7% | inconclusive |
| gibleed | interop | `step.convert_to_pandas.warm` | +1.6% [+0.3, +3.0] | -1.0%, +0.3% | +0.8, +1.8, +2.1 | — | inconclusive |
| gibleed | interop | `step.convert_from_pandas.warm` | -0.2% [-0.8, +1.1] | -0.7%, -0.3% | -0.2, +0.4, +0.2 | — | accept |
| gibleed | interop | `step.collect.warm` | +0.9% [-4.1, +5.0] | -0.6%, +3.3% | -1.9, -1.3, +1.9 | -0.6% | inconclusive |
| gibleed | interop | `process.peak_rss_mb` | +1.4% [-0.6, +5.5] | +3.7%, -4.5% | +6.3, +2.5, -2.1 | — | inconclusive |
| gibleed | interop | `phase.runtime_init` | -8.1% [-18.2, +2.5] | -9.1%, +0.2% | -12.2, -3.4, -3.2 | — | inconclusive |
| gibleed | cohorts | `step.convert_to_pandas.warm` | +4.1% [+1.7, +8.9] | -1.2%, -10.1% | +12.6, +13.9, +2.5 | — | regression |
| gibleed | cohorts | `step.collect.warm` | +9.8% [+3.0, +31.8] | +2.2%, -22.3% | +37.6, +34.7, +4.6 | -3.3% | regression |
| gibleed | cohorts | `step.generate_concept_cohorts.warm` | +8.8% [+5.3, +19.5] | -2.0%, -11.8% | +19.5, +21.9, +7.6 | -0.8% | regression |
| gibleed | cohorts | `process.peak_rss_mb` | -2.7% [-6.4, +0.1] | -4.7%, -0.6% | -4.8, -0.1, -0.6 | — | inconclusive |
| gibleed | cohorts | `phase.runtime_init` | -9.7% [-17.3, -3.7] | +10.7%, +17.5% | -17.6, -25.5, -12.5 | — | inconclusive |
| gibleed | incidence_prevalence | `step.convert_to_pandas.warm` | +2.8% [+0.2, +13.8] | -2.9%, -3.2% | +2.3, +5.3, +2.0 | — | inconclusive |
| gibleed | incidence_prevalence | `step.estimate_incidence.warm` | +6.1% [-0.6, +23.3] | -1.1%, -12.6% | +18.3, +19.6, +4.6 | -1.7% | regression |
| gibleed | incidence_prevalence | `step.generate_denominator.warm` | +1.0% [-3.3, +11.4] | -8.0%, -9.7% | +2.7, +11.7, +0.9 | -9.8% | inconclusive |
| gibleed | incidence_prevalence | `process.peak_rss_mb` | -3.6% [-5.7, +4.0] | +4.8%, -0.6% | +0.6, -4.0, -4.6 | — | inconclusive |
| gibleed | incidence_prevalence | `phase.runtime_init` | -3.4% [-12.1, +7.3] | -4.0%, -9.9% | +0.6, +4.8, -5.6 | — | inconclusive |
| synth_100k | interop | `step.call_overhead_1000.warm` | -0.7% [-5.8, +4.4] | -4.3%, -10.7% | +7.4, +12.3, +0.2 | -6.9% | inconclusive |
| synth_100k | interop | `step.convert_to_pandas.warm` | -5.7% [-14.5, +9.2] | -7.7%, -16.0% | +5.4, +14.3, -4.1 | — | inconclusive |
| synth_100k | interop | `step.convert_from_pandas.warm` | -6.7% [-19.5, +0.1] | -14.5%, -12.3% | -8.4, +7.0, -6.2 | — | inconclusive |
| synth_100k | interop | `step.collect.warm` | -2.6% [-20.9, +2.6] | -13.8%, -1.8% | -14.0, -0.2, -2.0 | -5.0% | inconclusive |
| synth_100k | interop | `process.peak_rss_mb` | +3.2% [-1.0, +5.4] | +4.1%, +4.4% | +1.4, -2.6, +1.7 | — | inconclusive |
| synth_100k | interop | `phase.runtime_init` | +10.0% [-7.1, +17.1] | +20.1%, +3.1% | +14.7, -4.6, -1.6 | — | inconclusive |
| synth_100k | cohorts | `step.convert_to_pandas.warm` | +6.3% [-14.1, +32.9] | -17.6%, +7.4% | -10.2, +8.9, +17.0 | — | inconclusive |
| synth_100k | cohorts | `step.collect.warm` | +0.2% [-30.0, +10.2] | -29.3%, +2.7% | -26.9, +3.4, +6.2 | +0.8% | inconclusive |
| synth_100k | cohorts | `step.generate_concept_cohorts.warm` | -6.6% [-34.5, +13.2] | -26.0%, +5.3% | -27.6, -2.1, +3.1 | -5.9% | inconclusive |
| synth_100k | cohorts | `process.peak_rss_mb` | +2.8% [-2.7, +8.6] | +6.9%, -2.3% | +8.6, +1.6, -0.7 | — | inconclusive |
| synth_100k | cohorts | `phase.runtime_init` | +0.7% [-10.0, +7.7] | -4.2%, +0.7% | -3.5, +0.7, +1.3 | — | inconclusive |
| synth_100k | incidence_prevalence | `step.convert_to_pandas.warm` | +1.8% [-0.8, +3.7] | +0.0%, -2.2% | +3.2, +3.2, +0.9 | — | inconclusive |
| synth_100k | incidence_prevalence | `step.estimate_incidence.warm` | +8.9% [+2.2, +23.5] | -1.7%, +2.4% | +8.2, +10.0, +12.7 | +6.0% | regression |
| synth_100k | incidence_prevalence | `step.generate_denominator.warm` | +5.4% [-2.8, +27.8] | -1.0%, -12.7% | +16.1, +17.3, +2.4 | -0.2% | regression |
| synth_100k | incidence_prevalence | `process.peak_rss_mb` | +0.7% [-1.0, +2.3] | +2.9%, -0.7% | +1.9, -0.9, -1.6 | — | inconclusive |
| synth_100k | incidence_prevalence | `phase.runtime_init` | -7.0% [-14.9, +5.3] | +9.3%, +5.5% | -4.1, -12.3, -7.5 | — | inconclusive |
| synth_1m | interop | `step.call_overhead_1000.warm` | -0.3% [-2.1, +0.8] | -2.9%, -0.2% | -2.4, +0.6, +0.4 | -1.6% | inconclusive |
| synth_1m | interop | `step.convert_to_pandas.warm` | +6.8% [-2.7, +13.3] | -12.2%, +10.2% | -7.9, +4.9, +15.6 | — | inconclusive |
| synth_1m | interop | `step.convert_from_pandas.warm` | -2.3% [-9.5, +14.1] | -6.9%, +20.6% | -12.1, -5.5, +13.9 | — | inconclusive |
| synth_1m | interop | `step.collect.warm` | -2.6% [-7.5, +3.4] | -3.3%, +1.2% | -4.7, -1.4, -0.3 | -1.0% | inconclusive |
| synth_1m | interop | `process.peak_rss_mb` | -6.1% [-15.7, +6.6] | -1.7%, -14.4% | +3.0, +4.8, -10.3 | — | inconclusive |
| synth_1m | interop | `phase.runtime_init` | +2.5% [-6.0, +14.3] | +3.0%, -1.9% | +6.0, +2.9, +1.0 | — | inconclusive |

SUMMARY {'accept': 1, 'inconclusive': 31, 'regression': 6}


### Why the result is inconclusive: drift
Identical code measured in two blocks of the same session differed by **up to 10–30%**
(e.g. synth_100k cohorts `collect`, pre₂ vs pre₁, −29%; gibleed cohorts `collect`, post₂
vs post₁, −22%). The variability of this machine is an order of magnitude larger than
the 2% effect the criterion must resolve. A day-apart comparison of identical code had
shown 6–19% (native R 8–12%) before.

### The six flagged metrics, investigated with the existing data
Method: for steps with a native-R counterpart, the *paired* overhead (OMOPBridge − native
R for the same repetition of the same run, adjacent fresh processes) cancels drift at
the scale of minutes.

| Flag | Evidence | Classification |
|---|---|---|
| gibleed cohorts `convert_to_pandas` (no native side) | post₁ noisy (IQR 0.033 s; max 3.2× median); clean blocks: post₂ 0.0857 s vs pre 0.0836–0.0847 s (about +1–2.5%) | **inconclusive**: a small real conversion overhead (an extra layer of contract calls per column) cannot be excluded. Candidate for the targeted benchmark |
| gibleed cohorts `collect` | paired overhead +0.6 ms → +0.8 ms (+0.2 ms on a 4 ms step); post₂ overhead lower than pre | statistical noise (sub-millisecond, one R call) |
| gibleed cohorts `generate_concept_cohorts` | native R slowed equally in post₁ (0.61 vs 0.51 s); paired change +3.4 ms (0.6%) | environmental drift |
| gibleed incidence `estimate_incidence` | paired overhead fell (−2.5%); native R rose equally | environmental drift |
| synth_100k incidence `estimate_incidence` | paired change +0.09 s (4.2%), but its sign alternates per block (pre −0.056/−0.021 s; post +0.014/+0.041 s) against per-block IQRs of 0.14–0.69 s. One OMOPBridge call; directly measured per-call overhead unchanged (`call_overhead_1000` −0.7% [−2.2, +0.9] GiBleed, −0.3% [−2.1, +0.8] 1M) | variability of native R and the database; no evidence of backend overhead of this size |
| synth_100k incidence `generate_denominator` | paired overhead fell (−2.0%) | environmental drift |

**Summary:**
- **R-compute steps:** no measurable backend overhead (per-call overhead unchanged;
  paired overheads scatter around zero).
- **Conversion steps:** a real overhead of about 1–2% cannot be excluded. The only
  accepted metric is gibleed `convert_from_pandas` (−0.2% [−0.8, +1.1]).
- **Peak RSS:** no consistent change (block differences ±5%, within drift).
- **No performance equivalence is claimed.**

### Recommended targeted benchmark (before 5G.2 is measured)
Isolates the backend layer from R computation, databases and drift:
- **Workloads**, in-process, fixed inputs read from an RDS file (no database):
  1. 1,000 trivial calls;
  2. R → pandas conversion of a fixed 100k-row mixed-type data.frame;
  3. pandas → R of the same frame;
  4. 10,000 element accesses (`inspect` and `plain()` path).
- **Design:** pre and post code in **alternating fresh processes with randomised order
  per pair** (not blocks), at least 30 pairs. Analysed as paired differences, so drift
  cancels within each pair.
- **Duration:** about 30–40 minutes. Runnable on the Mac (on mains power) as a screening
  result, and repeated on the workstation for acceptance.

### Deferred to the 64 GB workstation
- full 5E workflow acceptance (5G.1, then 5G.2 as separate checkpoints);
- 1M and 10M scalability;
- peak-memory comparisons;
- PostgreSQL performance;
- batched-retrieval memory.

Details: `docs/workstation-validation.md`.


## 7. Review notes and deliberate differences

**Line-by-line review against `e3960ce`** (every changed line in `conversion.py`,
`runtime.py`, `objects.py` and `package.py`):
- **Constructors:** each rpy2 vector constructor maps to `backend.vector` (or
  `vector_from_array` / `double_from_bytes`) with the same element conversion, applied in
  the same single pass: `coerce=bool/int/_exact_double/complex`, a date or datetime
  function, `has_na=False` where the old code did no NA mapping, and `mask=` where NA
  came from a mask.
- **Attribute-only vectors** (`names`, `class`, `levels`, `tzone`, `dim`, `row.names`)
  were built with rpy2's low-level `rinterface` constructors. They now use the same
  `robjects` constructors as data vectors. R receives identical values; only the Python
  wrapper class of these temporary helper arguments differs.
- **Found and fixed during review:** the first version read helper result records and
  `plain()` list items by *indexing*. The original *iterated* them, and in rpy2 the two
  can return different wrapper classes. Iteration is restored exactly (`iter_values`),
  so `.rpy2` and `.native` return the same object types as before.
- **Deliberate differences**, both in failure paths that do not occur in normal use:
  - an R error inside the `call` helper itself (not in the user's function, whose errors
    R captures) now surfaces as `BackendRError` instead of rpy2's `RRuntimeError`;
  - a failure while evaluating the bundled helper source at start now raises
    `RExecutionError`.
- **Removed undocumented internals:** `Runtime.ri`, `.ro`, `.conversion`, `.converter`,
  `.RRuntimeError` and `._quoted`. `diagnostics()` keeps every key (`rpy2`,
  `rpy2_cffi_mode`, now from `backend.info()`) and gains `backend`.
- **Performance design:** a test of the comparison on two runs of the same code a day
  apart showed session-to-session drift of 6–19% in both OMOPBridge and native R. A
  sequential before/after cannot support a +2% bound, so pre and post were run as
  interleaved blocks and pooled (section 6).

## 8. Remaining limitations

- Embedding semantics are shared by any in-process backend: one R per process, `R_HOME`
  before start, the fork guard, and one global lock. An out-of-process backend would
  not be a drop-in replacement.
- The fork workaround still depends on a private rpy2 function. It is now isolated and
  checked: `fork_guard_available()`, a `RuntimeWarning` if the check fails, and a pinned
  test.
- `.native`/`.rpy2` objects are outside OMOPBridge's locking (unchanged; documented).
- The test-only fake backend implements construction and introspection only. It does
  not emulate R evaluation and is not a second backend.
- Earlier documented limitations are unchanged: PostgreSQL, Linux and Windows,
  compiled-package restore, r-universe provenance, the two contract cases not yet
  validated, and the conversion representation limits.
- Phase 5G.2 (bulk `na_mask`/`strings` primitives and a single-copy buffer path) is not
  started.

## 9. Recommended Git checkpoint

**Recommended single commit: "Phase 5G.1: backend contract and rpy2 isolation".**

**New files:**
- `omopbridge/backend.py` and `omopbridge/_rpy2_backend.py`;
- `tests/_fake_backend.py`, `tests/test_backend_isolation.py` and
  `tests/test_rpy2_backend.py`;
- `docs/decisions/0011-backend-contract.md`;
- this report.

**Modified:**
- `omopbridge/runtime.py`, `conversion.py`, `objects.py`, `package.py`, `cli.py`;
- `tests/test_runtime_safety.py` and `tests/test_universal.py` (rpy2 through
  `backend.ri`/`.ro`), `tests/test_core.py` (module list), `tests/test_reproducibility.py`
  (artefact list);
- `README.md`, ADR 0001 and ADR 0003, the 5G proposal and `docs/phase5-plan.md` (status).

**Prepared in the main working tree since `e3960ce`** (documentation; may be committed with
5G.1 or separately, at your choice):
- the master plan (§8a principles, the Phase 9 refinement, the implementation sequence);
- `docs/proposals/clinical-prediction-demonstration.md` and
  `docs/proposals/pythonic-analytics-extension.md`;
- `docs/workstation-validation.md`.

**Exclude:**
- `validation-results/` (local evidence; all performance runs, including the
  contaminated ones, stay on disk);
- the scratch scripts;
- `DATA_Conversion.md` and `notes.md` (your working documents, untracked).

**Backup of the uncommitted work:**
`../OMOPBridge-evidence/phase5g1-worktree-20261207.{patch,tar.gz,sha256}` (refreshed
after the test fixes and this report; `shasum -c` OK).

**Acceptance status for the checkpoint:**
- **Functional, scientific and safety criteria: met.**
- **Performance (+2%): inconclusive** on this machine, and recorded as a workstation
  acceptance item. That item is not waived.
