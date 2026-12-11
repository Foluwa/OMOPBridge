# Pre-Phase 5G audit (Phases 0–5F)

Audit date: 2026-12-05. Scope: the whole repository at the Phase 5F state (HEAD
`0940719` plus uncommitted work). **This is an audit only.** No production code was
changed and nothing was staged, removed or committed.

One disclosure: to scan the *staged* contents for credentials, the auditor ran
`git write-tree`. It doesn't change the index, branches or working tree, but it wrote
one unreferenced tree object into `.git/objects`. That object is harmless and is
removed by routine `git gc`.

**Method.**
- The production modules, the test suite, and the docs and examples were each read in
  full by a dedicated read-only reviewer.
- The auditor checked the high-impact claims against the code (each is marked
  *verified*).
- The auditor also ran targeted read-only measurements:
  - recomputing the performance statistics from the raw data;
  - profiling the 1M-row conversion;
  - verifying the lockfile;
  - scanning for credentials and home paths;
  - inventorying Git.

**Classification.**

| Field | Values |
|---|---|
| Kind | **DEFECT** (confirmed), **RISK** (potential), **DESIGN** (intentional), **UPSTREAM** (R behaviour), **ENH** (future enhancement) |
| Severity | critical, high, medium, low, info |
| Action | **A1** must fix before the checkpoint · **A2** must fix before Phase 5G · **A3** address during Phase 5G · **A4** later phases · **A5** no action |
| Complexity | S (< 1 h), M (≤ 1 day), L (> 1 day) |

---

## 1. Executive summary

The repository is **healthy, and scientifically sound** for the claims it makes.

- **Validation results are confirmed:**
  - The 10 native-R benchmarks have 0 failed result sets.
  - Every tolerance is the strict default (rtol 1e-12, atol 0). No result loosens it.
  - There are only 3 column exclusions (TreatmentPatterns), each justified and
    compensated by full subject-keyed comparisons.
  - The Phase 5E statistics reproduce exactly from the raw measurements: **264 of 264
    metrics** recomputed independently, 0 mismatches, 0 order violations, and all 252
    processes accounted for.
- **No critical findings.**
- **The findings that matter most:**
  1. **High, verified RISK: R memory is read outside the runtime lock** during result
     conversion (`package.py:345`, `conversion.py`). Single-threaded use, which is what
     every test and benchmark does, is unaffected. Multi-threaded callers could
     corrupt data or crash.
  2. **High, verified performance DEFECT: conversion to pandas is element-wise
     Python.** At 1M rows, about 95% of the 29 s is per-element iteration through rpy2
     (36M `__getitem__` calls): 51% building per-column NA masks, 45% reading values.
     The fix aligns with Phase 5G's bulk primitives.
  3. **Medium, hygiene: the Git staging area contains files deleted from disk**
     (`examples/old/*`, `examples.zip`). Three of them contain the user's home path,
     and committing the index as it stands would add them to history. **A1.**
  4. **Medium, security DEFECTs (small):**
     - `GH_TOKEN` is not redacted from logs;
     - a lockfile `restore: "local"` entry without `sha256` builds an arbitrary path;
     - a fake GitHub-format token in a test may trigger push protection.
  5. **Medium, reproducibility:** duckdb 2.0.0.9000 is locked from r-universe **without
     a commit**, so it may not be restorable later. The lockfile restore has **not been
     verified on a clean environment**.
  6. **Medium, documentation:**
     - stale statements (5E "planned"; phase 5 "deferred");
     - conflicting `RPY2_CFFI_MODE` advice;
     - the 5G proposal's `RObject.native` is not marked "not implemented" everywhere;
     - hard-coded result counts in notebooks will drift.
  7. **Test-suite gaps for 5G:** no backend contract tests; little coverage of
     multi-threaded conversion, a real fork, object lifetime/GC, or several conversion
     edge cases (section 5). Some skip probes treat "Rscript failed" as "package not
     installed".
- **Phase 5G readiness: ready after the A1 and A2 items** (about 1–2 days): the lock
  boundary decision, the missing regression tests and the hygiene fixes. Section 12
  covers the details.

## 2. Overall repository health

| Area | Health | Basis |
|---|---|---|
| Architecture and layering | good | The universal core has no OMOP or package-specific code. The only class-name check, `tbl_lazy`, enforces the generic no-implicit-collect rule. rpy2 is imported in one module. |
| Code quality | fair to good | No TODOs. 3 dead imports. Duplicated small helpers (9+ `_as_list` copies, 4 version lookups). 4–5 overly long functions in `environment.py`. Consistency issues with exceptions and typing. |
| Scientific validation | very good | Strict tolerances, justified exclusions, structural empty-result policy, native-reproducibility rule hardened by a real failure case. All specs strictly validated. |
| Performance evidence | good | Reproducible statistics, alternating order, fresh processes, equivalence gate. Limitations: n = 3–5 per side, one host, warm cache. |
| Conversion correctness | good, with edge cases | Core semantics (NA/NaN/NULL/missing, integer64, Dates, POSIXct time zones, factors) are tested. Several untested edge cases (section 6). |
| Security | good | No `shell=True`. Subprocesses use argument lists. Redaction on logs and reports. Credential-bearing URLs refused. 3 small defects (section 8). |
| Reproducibility | good | Manifests, a verified-provenance lockfile, checksum-verified datasets. Clean-environment restore not yet verified. One unpinned dev package. |
| Tests | good, with gaps | 225 tests. Original 43 unweakened. Some weak assertions in `test_universal.py`. Skip-probe misclassification risk (section 9). |
| Documentation | fair to good | Accurate API usage, all links resolve. Some stale statements and duplication that will drift (section 10). |
| Git hygiene | needs attention | The staging area and working tree are out of step (section 11). |

---

## 3. Architecture and code quality

| # | Finding | Evidence | Kind / Sev | Action | Cx |
|---|---|---|---|---|---|
| 3.1 | Import cycles broken by function-level imports: runtime↔package, runtime↔environment, objects↔conversion. They work, but hide the dependency direction. | `runtime.py:474,743`; `environment.py:745,757,942`; `objects.py:26,73,96,125` | RISK / low | A3 (the backend module clarifies layering) | M |
| 3.2 | Modules reach into each other's private parts: `environment` reads `runtime._RUNTIME`; `runtime` imports `environment._resolve_source` and `package._convert_result`; `conversion` stores an undeclared `rt._local_tz` on Runtime. | `environment.py:746,758,943`; `runtime.py:552,743`; `conversion.py:483-486` | RISK / low | A3 (declare these as internal APIs, or move them) | S–M |
| 3.3 | Dead imports and attributes: `RuntimeSelectionError` (`runtime.py:14`), `rpy2.robjects.packages` (`runtime.py:303`), `pandas` in `_datetime_unit` (`conversion.py:614`); `Runtime.lib_paths` set but never read (`runtime.py:382`); unused `info` parameter (`conversion.py:458`). | as listed | DEFECT / low | A3 | S |
| 3.4 | Duplicated helpers: `_as_list`/`_listify` 3 named plus 6 inline copies; 4 installed-version lookups; 2 Python-subprocess spawners (one drops `R_HOME`, one doesn't); POSIXct construction ×3; the int32 range check ×4. | `runtime.py:606`; `introspection.py:54`; `conversion.py:413,189,317,349,144,197,292,359`; `cli.py:33,42`; `compatibility.py:64` | RISK / low (drift) | A3 for the conversion ones (the touched code); A4 for the rest | M |
| 3.5 | Overly long functions: `install_package` (~150 lines, about 25 branches), `restore` (~130 lines with a nested closure), the `_INSTALL_R` script (~150 R lines; warnings grep-scanned for failure), `Runtime.import_package` (~85 lines), `cli.doctor` (~100 lines). | `environment.py:762-914,1142-1270,540-687`; `runtime.py:463-548`; `cli.py:53-151` | RISK / medium (change risk) | A4 (not on the 5G path; the tests protect them) | L |
| 3.6 | Exceptions are inconsistent: plain `ValueError`/`TypeError` for argument errors in about 20 places, plus semantic mismatches. `ExportNotFoundError` is used for "not a function", `VersionConflictError` for an unsatisfied version, `RWarning` for an R-version mismatch in a lockfile. `RExecutionError` from `Runtime.run` lacks `r_classes`/`function`. | `package.py:107,328`; `runtime.py:362,476,480,546,725`; `environment.py:1172` | DESIGN debt / low | A4 (changing exception types is an API change: an ADR plus a deprecation path) | M |
| 3.7 | `plain()` called without its runtime argument falls back to `configure()`. For a directly constructed `Runtime`, that may not be the object's owner. | `package.py:29,54,156,164,349`; `objects.py:68,87,111,162`; others | RISK / low | A3 (pass the owner explicitly) | S |
| 3.8 | Typing is weak at key boundaries: `runtime: Any` throughout; missing return types on `Runtime.call`, `helper`, `import_package` and the `R` methods. | `runtime.py:402,429,463,705-745` | low | A3 (the backend contract gives real types) | S |
| 3.9 | Public surface: `compatibility.check`, `CompatibilityReport` and several `environment` helpers are public by name but absent from the top-level `__all__`. | `__init__.py:25-35`; `compatibility.py:247` | low | A4 (decide deliberately) | S |
| 3.10 | The universal core is OMOP-free. `tbl_lazy` checks are a generic rule. | `objects.py:134`; `conversion.py:697` | DESIGN | A5 | – |
| 3.11 | Directory structure (`omopbridge/` core, `validation/` outside the library, `tests/`, `examples/`, `docs/decisions`) is appropriate. 5G adds two modules. | – | DESIGN | A5 | – |

## 4. rpy2 dependency and Phase 5G readiness

**Direct imports, reconfirmed:** `runtime.py` only (lines 291, 300-304, 345), and
lazily. **Indirect use** goes through `rt.ri`/`rt.ro`:

| Module | rpy2 operations |
|---|---|
| `conversion.py` | about 60 sites: constructors, NA sentinels, `ri.NULL` identity (438, 450, 527, 694), iteration (433, 465, 470, 501, 548), indexing (538, 550, 650, 666), `memoryview` (455), `isinstance(..., ri.Sexp)` (240), `.typeof` (321), `from_memoryview` (175) |
| `package.py` | 11 sites |
| `objects.py` | 7 sites, including `res.names` and iteration (110) |
| `introspection.py` | 3 sites |

The proposal's section 1.5 table matches this.

| # | Finding | Evidence | Kind / Sev | Action | Cx |
|---|---|---|---|---|---|
| 4.1 | **Conversion reads R memory outside `session()`, so without the process-wide lock.** `RFunction.__call__` converts the result after the `with rt.session()` block ends. `_native`, `_numpy` and `_pandas` then iterate, index and memoryview the handle unlocked, and `objects.py:110` does the same. R isn't thread-safe: another thread's R call (allocation or GC) during an unlocked read can corrupt results or crash. The 8-thread test (`test_core.py:165`) calls `sd` (a scalar result) and doesn't exercise this. | **verified** `package.py:340-345`; `conversion.py:433-666`; `objects.py:110` | RISK / **high** | **A2**: decide the boundary (convert inside the session, or document "single-threaded conversion") and add a multi-threaded conversion test. The 5G contract (sessions plus buffer validity) depends on this decision. | M |
| 4.2 | A direct helper call bypasses `Runtime.run`: `rt.helper("make_data_frame")(...)` has no `RRuntimeError → RExecutionError` translation and no `_quoted`. | `conversion.py:395` | DEFECT / low | A3 (route through `run`) | S |
| 4.3 | Console callbacks monkeypatch rpy2 module globals and store defaults on rpy2's module. | `runtime.py:345-360` | DESIGN / info | A3 (moves into the backend unchanged) | S |
| 4.4 | **Backend primitives the current code needs** beyond the proposal: (a) **bulk NA mask** (today a per-element Python list from `h$inspect`; it should be a buffer or mask primitive); (b) **bulk string extraction** for character vectors (no buffer exists; today it's per element); (c) **bulk typed reads for integer/logical/double in the pandas path** (only the NumPy path uses `memoryview` today); (d) an explicit **"evaluate helper with arguments" primitive** that always applies `_quoted`. Without (a)–(c), the contract would preserve today's 34,000 rows/s. | profile (section 5.6); `conversion.py:429-433,626-660`; `runtime.py:637` | ENH / high (perf) | A3 (add to the contract); the speed-up itself is A3 or A4 with equivalence gates | M |
| 4.5 | The proposal's "no new copies" is consistent. Today's path copies twice (`tobytes` + `np.frombuffer().copy()`) **and** goes element-wise. The mechanical step keeps behaviour; the single-copy path is a separate, measured step. | `conversion.py:455-459,579-599` | DESIGN | A3 | – |
| 4.6 | `_plain` treats a double NA as `nan`, not `None` (omits `NA_Real`), contradicting its docstring. Internal helpers only; not user-visible today. | **verified** `runtime.py:632` | DEFECT / low | A3 (fix during the move, with a test) | S |
| 4.7 | Tests coupled to rpy2 internals will need porting: `configure().ro.packages.importr`/`ro.IntVector`/`ro.r` (`test_universal.py:17-19,91`), `model._value` (`:36`), `good.rpy2` (`test_core.py:235`), `embedded.isinitialized` (`test_phase3.py:86,93`), and console mode `"rpy2"` (`test_phase5c_framework.py:192`). `test_core.py:52-55` asserts the exact set of loaded modules, so adding `backend` will intentionally fail it. | as listed | RISK / medium | A3 (planned changes; keep the intent of the original 43; document each edit) | S–M |
| 4.8 | The proposal's method count is acceptable: about one extra Python call per R operation (< 1 µs) against a per-call cost of 0.79 ms, measured in 5E. | 5E report | DESIGN | A5 | – |

## 5. Scientific equivalence and validation

| # | Finding | Evidence | Kind / Sev | Action | Cx |
|---|---|---|---|---|---|
| 5.1 | **Native R and OMOPBridge run independently**: separate fresh processes (`runner.py`), separate database copies, identical parameters and seeds; inputs are compared as `input_*` results. | `validation/runner.py`; specs | DESIGN | A5 | – |
| 5.2 | **No hidden loosening:** all 10 specs use rtol 1e-12, atol 0, with no per-result tolerances. `numeric_text` compares only numeric estimate types numerically; other text stays exact. | spec inventory (2026-12-05) | DESIGN | A5 | – |
| 5.3 | **Exclusions:** only 3, all TreatmentPatterns (`personId`, `sortOrder`, `time_stamp`), with technical reasons. They're compensated by full comparisons keyed by `subject_id` and per-subject sequences, with a one-to-one person-map check. Expected-empty: 1 (OmopStudyBuilder `initStudy` returns NULL by design). | `validation/benchmarks/treatment_patterns/spec.json`; `omop_study_builder/spec.json` | DESIGN | A5 | – |
| 5.4 | **Unordered comparisons are used widely** (0–19 per benchmark) without a recorded per-result reason. They're multisets, so duplicates, missing and extra rows still fail. But a row-order defect in OMOPBridge would go unnoticed for those results. Conversion keeps order today, and `test_conversion` checks it. | specs; `validation/compare.py` | RISK / low | A4: add an optional `"unordered_reason"` or compare ordered where R guarantees order | S |
| 5.5 | **Native reproducibility is checked in only 5 of 10 benchmarks** (`reference_repeats: 2`). The other 5 are all exact. Repeats would show whether exactness is stable. | specs | ENH / low | A4 | S |
| 5.6 | **Native-instability rule:** a result is `not_validated` only when it fails both OMOPBridge-vs-R and R-vs-R. Columns that are stable across native runs are still compared, and a difference there stays `failed`. When native R changes row membership, the stable columns are compared as distinct rows. **Residual:** in that distinct-rows mode, a bridge defect that only changes multiplicities would show as `not_validated`, never as a pass. This applies only to TreatmentPatterns `counts_age`. Confirmed on the real network-suite evidence. | `validation/compare.py` (`apply_native_reproducibility`); `tests/test_phase5c_framework.py` | DESIGN / info | A5 | – |
| 5.7 | **Spec validation:** all 10 specs and `perf.json` pass the strict validator (unknown and duplicate keys, types, reasons); 44 tests. | `validation/spec.py`; `tests/test_spec_validation.py` | DESIGN | A5 | – |
| 5.8 | **Encoding:** the canonical encoders preserve kind, class, NA positions, NaN vs NA, integer64 as exact text, Dates as ISO, POSIXct as epoch seconds, and named-column NaN masks (fixed in 5C). The R/Python encoders are cross-checked by tests. | `validation/R/omb_validation.R`; `validation/bridge.py`; `tests/test_validation_framework.py` | DESIGN | A5 | – |
| 5.9 | **Performance-gate equivalence at scale compares aggregates for patient-level workflows** (for example PatientProfiles counts by sex, age group and flag, plus totals), not the full patient-level table, at 1M. Matching aggregates with differing individual rows is unlikely but not excluded. | `validation/perf/workflows/patient_profiles/*` | RISK / low | A4: add an order-independent row hash computed on each side from the collected table | M |
| 5.10 | **Claims vs evidence:** claims stay within the tested functions, versions (one host), datasets (GiBleed, package mocks, synthetic up to 1M at about 4 records per person) and backend (DuckDB). PostgreSQL is consistently "not validated". Two wording issues: notebook 02 says "DuckDB: validated", which needs a scope ("5B workflow; benchmarks on DuckDB"), and the master plan's Phase 5 gate says "DuckDB/PostgreSQL". | `examples/02…ipynb` cell 16; `OMOPBridge_Master_Implementation_Plan_Universal_First.md:455` | DEFECT (docs) / low | A1 (one-line edits) | S |

## 6. Performance and scalability

| # | Finding | Evidence | Kind / Sev | Action | Cx |
|---|---|---|---|---|---|
| 6.1 | **Statistics verified independently:** medians and IQRs recomputed from `raw.json` with NumPy for 264 metrics, 0 mismatches. 252 processes, 0 errors. Repetitions as reported (5 per side; 3 at 1M). 0 violations of the alternating order. | `validation-results/performance/20261205T101327/{raw,report}.json` | verified | A5 | – |
| 6.2 | **Timing boundaries:** steps are timed in-process around identical calls. Conversion appears only on the OMOPBridge side and is reported as OMOPBridge-only. Equivalence capture and fingerprints run outside the timed steps. Memory is `os.wait4` peak RSS on both sides (it includes the R that Rscript execs; checked with an 800 MB allocation). | `validation/perf_recorder.py`; `validation/R/omb_perf.R`; `performance.py:run_process` | DESIGN | A5 | – |
| 6.3 | **Bootstrap with n = 3–5 processes per side is coarse.** The percentile intervals are discrete and can exclude 0 by chance. The single "OMOPBridge faster" result (1M incidence, n = 3) is correctly reported as unexplained, not claimed. | 5E record | RISK / medium (interpretation) | A3/A4: use ≥ 10 processes for any decision-relevant comparison (5G acceptance already escalates 5 → 10 → 20) | S |
| 6.4 | **Scaling across densities** is fixed. Slopes are computed only within one density group (GiBleed 80.6 records per person vs synthetic 4.05); `--refresh-report` recomputed them without touching `raw.json`. | `performance.py:_scalability`; test | verified | A5 | – |
| 6.5 | **Equivalence and consistency checks are meaningful:** the first run compares outputs under the ADR 0009 rules; every repetition is fingerprinted. The verification run showed all repetitions consistent. The main run predates fingerprints, so its consistency reads "not recorded". | `report.json`; verification run in a scratch folder | DESIGN / info | A4: re-run the main benchmark with fingerprints when convenient | M (machine time) |
| 6.6 | **The 1M `to_pandas` cost of 29 s explained** by profiling (54 s under the profiler). About 51% comes from `inspect` → `plain()` turning each column's 1M-element NA mask into Python element by element (`runtime.py:637`); about 45% from `_atomic_values` reading values element by element (`conversion.py:429-433`, via `_pandas_column`); 36M rpy2 `__getitem__` calls in all. **The NumPy path's bulk `memoryview` reads are not used for pandas.** Also, each column needs its own `h$inspect` R call (`conversion.py:666`). Character columns have no bulk path. | profile on synth_1m, 2026-12-05 | DEFECT (perf) / **high** | A3: bulk NA masks and typed reads through the backend contract, gated by the conversion tests, the 10 benchmarks and the performance framework | M–L |
| 6.7 | Conversion from pandas takes 6.7 s per 1M rows; the cause is similar (per-element Python list construction for several dtypes). | `conversion.py:330-376` | DEFECT (perf) / medium | A3 | M |
| 6.8 | **5M is not configured; 10M is configured but disabled.** With current conversion, the interop and cohorts workflows at 10M would spend about 300 s per conversion iteration. With 3 iterations × 6 processes, the 7,200 s timeout risks being hit. | `validation/perf/perf.json` | RISK / medium | A2 if 10M runs before 5G (reduce iterations or exclude conversion steps at 10M); otherwise A3 (rerun after the bulk paths) | S |

## 7. Data conversion and runtime safety

**Tested** (per the test audit): NA/NaN/NULL distinct per type; missing vs NULL
arguments; integer64 exact values, NA and overflow; integer range; Dates including
out-of-range values; POSIXct with named and UTC zones and pre-1900 values; factors
(ordered and with NA); Unicode; nested and empty lists; duplicate names rejected;
matrices and arrays (NumPy); data frames and tibbles; S3/S4; R errors with classes;
warnings; console modes; the simulated fork guard; an 8-thread lock test; ownership;
lazy tables.

| # | Finding | Evidence | Kind / Sev | Action | Cx |
|---|---|---|---|---|---|
| 7.1 | NumPy bytes arrays (`S` dtype) become `"b'abc'"` strings, which is silent corruption. | **verified** `conversion.py:302-303` | DEFECT / medium | A2 (small fix plus test, before moving the code) | S |
| 7.2 | The NumPy converter for complex vectors with NA raises a raw `TypeError` instead of `ConversionError`. | **verified** `conversion.py:603` | DEFECT / low | A2 | S |
| 7.3 | Silent sub-microsecond precision loss: `datetime64[ns]` → `us` (313); pandas datetimes via `ns/1e9` float (347); `longdouble` → float64 (300); `Fraction` → float (153). Fractional R Dates are floored (475); POSIXct is rounded to µs (506). This conflicts with "never rounds" for these types. | `conversion.py` as listed | RISK / medium | A2: decide and document (reject vs round explicitly) and test | M |
| 7.4 | Time zones: an unknown or invalid `tzone` falls back to Python's *local* zone through a bare `except`. R's session zone is cached permanently in `rt._local_tz`. | `conversion.py:481-509` | RISK / medium | A3 (raise or fall back to UTC explicitly; test with the TZ env var) | S |
| 7.5 | pandas double columns merge NA and NaN into NaN. Documented. | `conversion.py:657-658` | DESIGN (lossy) / info | A5 | – |
| 7.6 | Untested edge cases: complex values, raw vectors, Inf/-Inf round trip; DST-ambiguous local times; POSIXlt, difftime, hms; empty factors; named atomic → Python; `list(a = NULL)`; matrix dimnames and character matrices; zero-row data frame through `to_pandas`; R closures and environments returned; multiple warnings, warning followed by error, `options(warn=2)`; runtime usability after errors; **real fork**; lock re-entrancy; **object lifetime after GC**; latin1 or bytes strings. | test audit | RISK / medium | A2 for the 5G-critical subset (real fork, GC/lifetime, multi-threaded conversion, error recovery); A3 for the rest | M |
| 7.7 | `R.vector` expands only list, tuple and range. A NumPy array or generator becomes one element and then errors. | `runtime.py:716` | RISK / low | A3 | S |
| 7.8 | Lazy database execution is never collected implicitly: tested at three layers. | `objects.py:129-147`; tests | DESIGN | A5 | – |
| 7.9 | Console handling is tested in both modes. | `tests/test_phase5c_framework.py` | DESIGN | A5 | – |

## 8. Reproducibility and dependency management

| # | Finding | Evidence | Kind / Sev | Action | Cx |
|---|---|---|---|---|---|
| 8.1 | **Lockfile verified against the installed library:** 112 packages, all provenance verified; 111 from CRAN, duckdb from r-universe. The 3 apparent version "mismatches" (Matrix, lattice, survival) are older copies shadowed in R's system library; the user-library versions locked are the ones that load first. | `validation/validation.lock.json` | verified / info | A5 | – |
| 8.2 | **duckdb 2.0.0.9000 is locked without a commit** (`RemoteSha: null`). r-universe serves only its latest build, so restore may fail or give different code later. | lockfile `packages.duckdb` | RISK / medium | A2: pin to a CRAN release, or record the r-universe commit or tarball, and re-lock | S |
| 8.3 | **Restore on a clean environment has not been tested.** The guide describes it as possible, not verified. | `docs/reproducing.md` §2 | info | A4: run it once on a clean machine or in WSL2 (the 64 GB plan) and record the result | M |
| 8.4 | Declared vs tested compatibility is documented: declared Python ≥ 3.9, rpy2 ≥ 3.5, R 4.x; tested 3.9.6 / 3.6.9 / 4.5.2 on macOS arm64. Linux (WSL2) and Windows are untested. Windows memory measurement is reported as not measured by design. | `examples/README.md`; `Performance_Todo_64GB.md` | DESIGN | A5 | – |
| 8.5 | No undeclared Python dependencies in the core (`rpy2` only; pandas and NumPy optional). The validation framework uses only the standard library plus project dependencies. | `pyproject.toml` | verified | A5 | – |
| 8.6 | Datasets: GiBleed is pinned by sha256; performance datasets have manifests (rows, content hashes, file sha256 re-verified every run, import refused on mismatch). | `validation/datasets.py`; `validation/performance.py` | DESIGN | A5 | – |

## 9. Security

No credentials, tokens or connection strings with real secrets were found in tracked
or working files. Sensitive values were not reproduced in this report.

| # | Finding | Evidence | Kind / Sev | Action | Cx |
|---|---|---|---|---|---|
| 9.1 | `GH_TOKEN` is unset in child processes but is **not** in `_SECRET_VARS`, so its value isn't redacted from logs or errors. | **verified** `environment.py:98,571,995` | DEFECT / medium | A1 or A2 (one-line fix plus a test) | S |
| 9.2 | A lockfile entry with `restore: "local"` and **no `sha256`** builds whatever local path it names. The check runs only `if entry.get("sha256")`. | **verified** `environment.py:1194-1199` | DEFECT / medium (an untrusted lockfile could build arbitrary code) | A2: require the hash or explicit `allow_unverified` | S |
| 9.3 | `tests/test_phase4.py:24` holds a deliberately fake token in GitHub's token format, for redaction tests. Not a secret, but **GitHub push protection may block a push**. | **verified** | RISK / medium (blocks pushing) | A1: build the string at runtime | S |
| 9.4 | **The staging area holds files deleted from disk** that contain the user's home path: `examples/old/examples.qmd`, `examples/old/omopsketch.ipynb`, `examples/old/sample.ipynb` (one occurrence each). Committing the index as it stands puts them in history. | `git show :<path>` (read-only) | RISK / medium (privacy) | **A1**: `git rm -r --cached examples/old examples.zip` before committing | S |
| 9.5 | Subprocesses: all use argument lists; no `shell=True`, `os.system` or `popen`. `cli.py:42` interpolates `r_home` with `%r` into Python source (safe literal; JSON-in-argv as in `compatibility.py` would be more consistent). | as listed | DESIGN / info | A4 | S |
| 9.6 | `r.eval`/`r.expr`/`r.formula` run R code. Documented as trusted input only. | `runtime.py:697-698,734-745`; README | DESIGN | A5 | – |
| 9.7 | Database cleanup drops only schemas the code created: `omb_` prefix plus an assertion in tests, uuid-named schemas in notebook 02. | `tests/test_omop_5b.py:103`; notebook 02 | DESIGN | A5 | – |
| 9.8 | Temporary files: Python uses `TemporaryDirectory`/`mkdtemp` (OK). Some R-side `tempfile()` files (`_BUILD_TOOLS_R`; `untar` in `local_missing`) stay in R's session temporary folder until the session ends. | `environment.py:332,585` | RISK / low | A4 | S |
| 9.9 | Notebook 02 puts the PostgreSQL password into the kernel's environment (`PGPASSWORD`) and leaves it there after connecting. | notebook 02, cell 13 | RISK / low | A4 (clear it after connecting) | S |
| 9.10 | Reports and run manifests are scrubbed (`redact()`; home folder shown as `~`). A test scans committed artefacts. Token values shorter than 6 characters, or tokens only in `~/.Renviron`, are not redacted. | `validation/runner.py`; `performance.py`; `tests/test_reproducibility.py` | DESIGN / info | A5 | – |

## 10. Tests

**Count reconciliation (verified).** 225 tests are collected: 214 + 11 offline and
222 + 3 network. History:
- An earlier offline run had **189** passing.
- **190** after `test_unstable_row_membership_compares_stable_columns_as_distinct_rows`
  was added with the `counts_age` fix.
- **214** after `tests/test_performance_framework.py` (13) and
  `tests/test_reproducibility.py` (11) were added (190 + 24 = 214).

Skips:
- *Offline:* 9 network-gated, 1 PostgreSQL, 1 toolchain.
- *Network:* PostgreSQL, toolchain, and the GitLab compiled-code fixture (also a
  toolchain cause).

| # | Finding | Evidence | Kind / Sev | Action | Cx |
|---|---|---|---|---|---|
| 10.1 | **The original 43 are not weakened.** The only change since `d36e68f` widens the exact loaded-module set by 2 modules in `test_universal_gate_without_omop_packages`; it's still exact equality. | `git diff d36e68f -- tests/test_core.py` | verified | A5 | – |
| 10.2 | Weak assertions in `test_universal.py`: a tautology (`:43`), truthiness (`:44`), type-only checks in `test_dates`, and a bridge-vs-itself comparison (`:36`). Stronger duplicates exist in `test_core`/`test_conversion`. Also `test_core.py:92` (always true), `test_omop_5b.py:336,348` (`RExecutionError` without a message match). | as listed | DEFECT (test) / low | A3 (strengthen where touched; don't weaken the 43) | S |
| 10.3 | **Skip probes can misclassify failures.** Package-presence probes treat *any* Rscript failure (broken R, `R_HOME`, `.Rprofile`) as "package not installed", so the OMOP, benchmark and performance tests would skip rather than fail. `_has()` in `test_phase5c_framework.py` raises `TypeError` at collection if Rscript is missing. | `test_omop_5a.py:44-48`; `test_benchmarks_phase5c.py:65`; `test_performance_framework.py:113`; `test_phase5c_framework.py:28-32` | RISK / medium | A2: probe R first (fail if R itself fails), then skip only for genuinely missing packages; one shared helper | S–M |
| 10.4 | Silent partial coverage: the omopgenerics case is dropped without a skip if the package is missing (`test_phase5c_framework.py:61-62`); loops over possibly-empty collections (`test_benchmarks_phase5c.py:85,97`). | as listed | RISK / low | A3 | S |
| 10.5 | Environment-dependent: hard-coded R `4.5.2` and `R-4.5-aarch64` (`test_phase3.py:71-303`); the date-mask "today or yesterday" (`test_omop_5a.py:173-178`); RSS > 600 MB (`test_performance_framework.py:67`). Global state: `OMOP_DATA_FOLDER` set permanently (`test_omop_5a.py:61`), `setdefault` of `OMOPBRIDGE_VALIDATION_DIR` (first module wins), the console-mode assertion is order-dependent, and `clear_annotations()` clears all annotations. | as listed | RISK / medium (portability to WSL2 or the 64 GB machine) | A2 for the R version and architecture constants (the 64 GB run will hit them); A4 for the rest | S |
| 10.6 | `user_library_untouched` compares DESCRIPTION modification times only, and isn't applied to core, conversion or performance modules. | `test_phase3.py:31`; `test_phase4.py:311` | RISK / low | A4 | S |
| 10.7 | On failure, `test_omop_5b.py:239-244` writes evidence into the repository's `validation-results/` (ignored by Git) if the environment variable is unset. | as listed | info | A5 | – |
| 10.8 | **Coverage for 5G:** see 7.6. There are no backend contract tests, which the 5G plan already includes. | test audit | RISK / medium | A2 (the critical subset) / A3 | M |

## 11. Documentation and examples

All API usage in the notebooks and docs matches the code. All relative links and
anchors resolve.

| # | Finding | Evidence | Kind / Sev | Action | Cx |
|---|---|---|---|---|---|
| 11.1 | Stale: "Formal performance benchmarking is planned for Phase 5E". | `examples/README.md:100-101` | DEFECT / low | A1 | S |
| 11.2 | Stale: README scope section lists "OMOP specialisations (phase 5)" as deferred, and describes only phases 0–4. | `README.md:413-447` (427) | DEFECT / low | A1 | S |
| 11.3 | Conflicting `RPY2_CFFI_MODE` advice: an unconditional `export … ABI` vs "leave it unset unless doctor recommends it". | `README.md:26,363`; `validation/README.md:23` vs `examples/README.md:29-33`; `docs/reproducing.md:23` | DEFECT / low | A1 | S |
| 11.4 | The 5G proposal describes `RObject.native` as a documented addition, but it isn't implemented. The phase 5 status table has no 5G row. | `docs/phase5g-backend-abstraction-proposal.md:16,346`; `docs/phase5-plan.md:5-12` | DEFECT / low | A1 (add a "not implemented" header and a status row) | S |
| 11.5 | ADR 0009's status line omits the 5C extension; ADR 0001 has no "extended by 0006" note; ADR heading styles are inconsistent. | `docs/decisions/0009…:3`; 0001 | DEFECT / low | A1 for 0009; A4 for the rest | S |
| 11.6 | Notebooks 03, 04, 05 and 06 hard-code benchmark result counts in markdown, which will drift. The report computes them live. | notebooks' "Validation status" cells | RISK / low | A4 (link to the report instead of numbers) | S |
| 11.7 | Duplicated guidance likely to drift: R syntax workarounds (×3), `RPY2_CFFI_MODE` (×7), not-validated lists (×5), performance run instructions (×5). Canonical homes: `phase5-plan` roadmap, `docs/reproducing.md`, `validation/status.json`, `validation/README.md` plus ADR 0010. | doc audit | RISK / low | A4 | M |
| 11.8 | Large notebook outputs (base64 PNGs): 03 is 1.4 MB, 05 is 0.8 MB, 04 is 0.74 MB, 06 is 0.33 MB, 08 is 0.2 MB. No personal paths or credentials (verified by test). | `examples/*.ipynb` | info | A4 (lower the figure DPI, or keep as is: the outputs are deliberate) | S |
| 11.9 | The reproduction guide's skip description ("GitLab fixture with compiled code") and the plan's ("toolchain") describe the same skip differently. | `docs/reproducing.md:88`; `phase5-plan.md:236` | low | A4 | S |

## 12. Phase 5G readiness assessment

**Ready to start once these are done (about 1–2 days):**

1. **Decide the lock and conversion boundary (4.1)** and encode it in a test: R reads
   happen only inside `session()`, or conversion is documented as single-threaded with
   a test proving concurrent calls are serialised. The contract's buffer-lifetime rule
   depends on this.
2. **Add the 5G-critical regression tests (7.6, 10.8):**
   - a real `multiprocessing` fork guard;
   - object lifetime after `gc()` and unrelated R allocations;
   - runtime usability after an R error;
   - multiple warnings;
   - multi-threaded conversion;
   - zero-row data frame `to_pandas`;
   - named atomic → Python;
   - complex, Inf and raw vectors.
3. **Fix the small verified defects** that sit in code 5G will move, so the move is
   purely mechanical: 7.1 (bytes dtype), 7.2 (complex NA), 4.6 (`_plain` NA_Real),
   7.3 (document or decide the precision policy).
4. **Fix skip-probe misclassification (10.3)** and the R-version constants (10.5), so a
   broken environment can't produce a "green" run with skips.
5. **Record a performance baseline with fingerprints**, using ≥ 10 processes for the
   interop and conversion workflows, for the 5G acceptance comparison (6.3, 6.5).

**Add to the 5G proposal:** the bulk primitives for NA masks and string extraction
(4.4); routing `make_data_frame` through `run` (4.2); a note that the 5G performance
acceptance must use ≥ 10 processes per side (6.3).

## 13. Recommended actions by priority

| Priority | Items |
|---|---|
| **A1: before the checkpoint** | 9.4 (unstage the deleted `examples/old/*`, `examples.zip`) · 9.3 (fake token built at runtime) · 9.1 (`GH_TOKEN` redaction, one line plus a test) · 11.1–11.5 (stale docs, ABI advice, 5G "not implemented" header, ADR 0009 status) · 5.10 (two wording scopes) |
| **A2: before Phase 5G** | 4.1 (lock boundary plus test) · 7.1, 7.2, 7.3 (conversion defects and precision policy) · 9.2 (local restore needs a hash) · 8.2 (pin duckdb) · 10.3, 10.5 (skip probes, version constants) · 7.6 / 10.8 (5G-critical tests) · 6.8 (if running 10M before 5G) · a fingerprinted ≥ 10-process baseline |
| **A3: during Phase 5G** | 4.2–4.7, 3.1–3.4 (conversion part), 3.7, 3.8, 6.6, 6.7 (bulk conversion, with equivalence gates), 7.4, 7.7, 10.2, 10.4 |
| **A4: later phases** | 3.4 (rest), 3.5, 3.6, 3.9, 5.4, 5.5, 5.9, 6.5 re-run, 8.3 clean-restore verification, 9.5, 9.8, 9.9, 10.5 (rest), 10.6, 11.6–11.9 |
| **A5: no action** | 3.10, 3.11, 4.8, 5.1–5.3, 5.6–5.8, 6.1, 6.2, 6.4, 7.5, 7.8, 7.9, 8.1, 8.4–8.6, 9.6, 9.7, 9.10, 10.1, 10.7 |

**Additional tests required** (all in A2/A3): multi-threaded conversion; real fork;
GC/lifetime; error recovery; multiple warnings and warning-then-error; zero-row
`to_pandas`; named atomic → Python; complex, Inf and raw; NumPy `S` dtype; complex NA
(NumPy); precision policy (ns datetimes, longdouble); invalid `tzone`; `GH_TOKEN`
redaction; local restore without a hash refused; skip-probe behaviour when R itself
fails; the backend contract suite and fake-backend isolation (5G).

## 14. Recommended Git checkpoint contents

**Include** (after the A1 items):

| Group | Files |
|---|---|
| Production | `omopbridge/conversion.py`, `objects.py`, `package.py`, `runtime.py` (5C fixes: console, dates); `pyproject.toml` |
| Validation | `validation/` (framework, 10 benchmarks, `spec.py`, `performance.py`, `perf_recorder.py`, `perf/` workflows and `perf.json`, `R/`, `status.json`, `validation.lock.json`, README) |
| Tests | `tests/` (all new test files, `tests/r/`) |
| Examples | the 8 notebooks, `README.md`, `benchmark.qmd`, `validation-report.qmd`, `.gitignore` |
| Docs | `docs/` (ADRs 0009, 0010; `phase5-plan.md`; `reproducing.md`; the 5G proposal; this audit) |
| Top level | `README.md`, `.gitignore`, `Performance_Todo_64GB.md`, `OMOPBridge_Master_Implementation_Plan_Universal_First.md` and `docs/decisions/0004…` (already modified) |

**Exclude:**
- `examples/old/*` and `examples.zip`: unstage them, because they're deleted from disk
  and three contain home paths. `examples/sample.ipynb` and `examples/universal_loader.py`
  stay deleted, as intended (they're in history at `d36e68f`).
- `validation-results/` (1.9 GB, ignored).
- `examples/outputs/`, `.venv/`, `.pytest_cache/`, `.DS_Store`, `examples/.Rhistory`,
  `examples/.Rproj.user/` (all ignored).
- `DOC.md` (ignored by the root `.gitignore`).
- Performance datasets (`~/.cache/omopbridge/perf`; regenerable and outside the
  repository).

**Evidence outside Git.** The latest run of each benchmark plus the performance run
total about **420 MB** (most of it OmopSketch at 197 MB and TreatmentPatterns at 87 MB).
Archive those run folders, with the 4 dataset manifests (`*.json` from the performance
cache), as a dated tarball next to the repository, or in release or artefact storage.
Record its sha256 in `docs/phase5-plan.md`. Earlier runs (the remaining about 1.5 GB)
are superseded and can be discarded **after** the archive is checked. That is a
separate, explicit decision, not part of this audit.

**Suggested commands, for review only and not run:**

```bash
git rm -r --cached --ignore-unmatch examples/old examples.zip
git add -A
git status          # review before committing
git commit -m "Phase 5C-5F: package validation, examples, performance framework, reproducibility"
```
