# Pre-Phase 5G remediation

Date: 2026-12-05. This resolves the findings of
[`pre-phase5g-audit.md`](pre-phase5g-audit.md) (finding numbers below refer to it).

**Scope:** the A1–A8 remediation milestone. **Not in scope, and not done:**
- the Phase 5G backend abstraction;
- the bulk-conversion optimisation;
- deleting historical evidence;
- committing.

The production architecture is unchanged:
- no new modules in `omopbridge/`;
- the public API is unchanged;
- the conversion policy is unchanged except where it was silently lossy (A3).

Status legend: ✅ fixed · 📄 documented (intentionally not changed) · ⏳ unresolved, with a
reason.

## Checklist

| Audit finding | Remediation | Status |
|---|---|---|
| 9.4 staged deleted `examples/old/*`, `examples.zip` (home paths) | A1 | ✅ |
| 9.3 fake GitHub-format token literal | A1 | ✅ |
| 9.1 `GH_TOKEN` not redacted (+ audit of credential variables) | A1 | ✅ |
| 11.1–11.5, 5.10 stale or contradictory docs; 5G and `.native` status; ABI guidance | A1 | ✅ |
| 4.1 R memory read outside the runtime lock | A2 | ✅ |
| 4.2 helper call bypassing `Runtime.run` | A2 | ✅ |
| 7.6 / 10.8 missing runtime-safety regression tests | A2 | ✅ |
| 7.1 NumPy byte strings → `"b'…'"` | A3 | ✅ |
| (new) strings with NUL silently truncated | A3 | ✅ |
| 7.2 complex NA → raw `TypeError` (NumPy) | A3 | ✅ |
| 7.3 silent sub-µs timestamp / precision loss | A3 | ✅ / 📄 (inherent limits documented) |
| (new) zero-length vectors failed in bulk buffer reads | A3 | ✅ |
| 9.2 local restore without a checksum | A4 | ✅ |
| 8.2 duckdb dev version unpinned | A4 | ✅ (commit identified; binary artifact verified) |
| 8.3 clean-environment restore untested | A4 | ✅ partial (pure-R subset verified) / ⏳ compiled packages |
| 10.3 skip probes misclassify broken R | A5 | ✅ |
| 10.5 hard-coded R 4.5.2 / arm64 | A5 | ✅ |
| 6.3 / 6.5 baseline needs at least 10 processes and source identity | A6 | see "New performance baseline" |
| 4.4 / 6.6 / 6.7 bulk primitives for 5G | A7 | ✅ (proposal updated; not implemented, by design) |
| evidence preservation | A8 | ✅ |

Findings classed A3/A4/A5 in the audit and not listed here are unchanged and stay
scheduled as in the audit's section 13.

---

## A1: Repository, security and documentation

| Item | Root cause | Change | Files and functions | Tests |
|---|---|---|---|---|
| Staged deleted archives | `examples/old/` and `examples.zip` were staged, then deleted from disk; 3 files contained a home path | `git rm -r --cached examples/old examples.zip` (index only; nothing deleted on disk). The staged index now contains no home path (verified by scanning every staged blob) | Git index | `tests/test_reproducibility.py` (artefact scan) |
| Fake token literal | `FAKE_TOKEN` was a GitHub-format literal in source | built at runtime by concatenation; same value, no literal | `tests/test_phase4.py` | existing redaction tests |
| Credential redaction | `_SECRET_VARS` missed `GH_TOKEN`, though it is unset for child processes; `PGPASSWORD` (set by the PostgreSQL tests and examples) not masked; two exception paths embedded raw subprocess stderr | added `GH_TOKEN` and `PGPASSWORD` (URL userinfo was already masked for every scheme); redact the "R failed to start" and "R CMD build" error messages; `{v: None for v in _SECRET_VARS}` for anonymous renv runs | `omopbridge/environment.py`: `_SECRET_VARS`, `_query_installation`, `restore`, `_renv_run` | `tests/test_reproducibility.py`: all recognised variables via `redact()`; exceptions from a failing (fake) Rscript; validation runner logs and errors; performance manifests and reports |
| Stale docs | text not updated after 5E and 5F | `examples/README.md` (5E complete, with links); `README.md` scope (phase 5 through 5F complete; 5G approved, not implemented; `RObject.native` pending); master plan Phase 5 gate (PostgreSQL pending); ADR 0009 status line; notebook 02 DuckDB claim scoped to the 5B workflow; `phase5-plan.md` status table gains a 5G row; 5G proposal gets a "Not implemented" banner | docs, notebook 02 (regenerated and re-executed) | artefact scan test |
| `RPY2_CFFI_MODE` | unconditional `export … ABI` in 3 places | one canonical paragraph in `README.md` ("leave unset unless `omopbridge doctor` recommends it"); the others point to it; no document forces ABI mode | `README.md`, `validation/README.md` | – |

## A2: Runtime safety and concurrency

**Root cause.** `RFunction.invoke` converted results after leaving `rt.session()`.
Several other paths constructed R vectors or read R memory without the lock:
- `R.vector`/`eval`, `Package.dataset`, `RObject.__getitem__`;
- argument vectors built by `ro.StrVector(...)` before `rt.run` acquired the lock;
- the direct `make_data_frame` helper call.

**Audit of every R interaction (after the fix):**

| Interaction | Mechanism | Under the lock? |
|---|---|---|
| package function calls | `Runtime.call` inside `RFunction.invoke`'s session; result conversion now inside the same session | ✅ |
| R helper invocation | `Runtime.run` (session, `_quoted`, error translation). `make_data_frame` was rerouted, so there are no direct helper calls left | ✅ |
| result conversion (`from_r`, `to_r`, `to_python`, `vector`) | `@_locked` / session wrappers in `conversion.py` | ✅ |
| direct memory and buffer access (`memoryview`, iteration, indexing) | only inside conversion functions, which are locked | ✅ |
| object inspection and attributes (`inspect`, `attr`, `slot`, `names`, `dim`) | `Runtime.run` + `plain()` (session) | ✅ |
| element access (`obj[key]`) | session around the helper and result-record read | ✅ |
| helper argument construction | `Runtime.strs()` / `Runtime.ints()` build vectors under the lock (all call sites in `package.py`, `objects.py`, `introspection.py`, `runtime.py`) | ✅ |
| console callbacks | run by R during a call (lock held); rpy2's callbacks take the same lock re-entrantly | ✅ |
| `RObject` finalisation | `RObject.__del__` releases under the lock, or defers to `Runtime._pending` if another thread holds it. The outermost session drains the queue on entry and on every exit (including exceptions). In a forked child, R release is disabled entirely (see "Deferred release") | ✅ |
| rpy2 objects obtained through `.rpy2` | released by rpy2 without a lock (upstream) | 📄 documented limitation |

**Design:**
- `Runtime.lock` is rpy2's own process-wide re-entrant `openrlib.rlock`, so one lock
  covers OMOPBridge and rpy2's internally locked operations, with no lock-ordering
  deadlock.
- `Runtime.session()` is re-entrant through a thread-local depth counter. Only the
  outermost session checks for a fork, acquires the lock, activates the converter and
  drains deferred releases. Nested sessions cost a counter increment, so there is no
  repeated converter setup.

**Threading model** (`Runtime` docstring, README limitations, ADR 0003):
- serialised use from several threads is supported;
- parallel R work needs separate processes;
- a forked child raises `RuntimeStateError`.

**Files and functions:**
- `omopbridge/runtime.py`: `Runtime.__init__` (lock, `_pending`), `session`, `strs`,
  `ints`, the `R.formula`/`expr`/`eval` methods;
- `omopbridge/package.py`: `RFunction.invoke`, `Package.dataset`, helper arguments;
- `omopbridge/objects.py`: `RObject.__del__`, `__getitem__`, helper arguments;
- `omopbridge/conversion.py`: `_locked`, `to_r`, `from_r`, `to_python`, `vector`,
  `make_data_frame` via `run`;
- `omopbridge/introspection.py`: helper arguments.

**Deferred release (resolved in this milestone, not deferred to 5G).**
- **Caveat found:** deferred handles were drained only when the next outermost session
  *started*. A handle queued during one long session stayed preserved until some later
  session. If no later session came, it stayed until shutdown, with no bound under
  sustained activity in a session that never ended.
- **Second defect found while testing:** in a forked child, rpy2's own finalisers call
  `R_ReleaseObject` (via `_rinterface_capi._release`) without OMOPBridge involvement,
  both during GC and during interpreter shutdown. The PID check in `RObject.__del__`
  did not cover this path.
- **Fix (`omopbridge/runtime.py`):**
  - The outermost `session()` calls `_drain_pending()` on entry and again in a
    `finally` on exit, so the queue is emptied before the lock is released, whether the
    session ended normally or through an exception. A failure in the exit drain cannot
    mask the caller's exception (each release is guarded and errors are swallowed).
  - `_drain_pending()` pops one handle at a time from the shared list and never replaces
    the list. A handle appended concurrently by `RObject.__del__` in another thread is
    either popped by this drain or stays in the list for the next one. It can never be
    orphaned and released without the lock. `list.append` and `list.pop` are atomic
    under the GIL, and every release happens while holding the lock.
  - `os.register_at_fork(after_in_child=...)` (registered once per process) replaces
    rpy2's `_release` with a no-op in the child. Inherited R objects are therefore never
    released by GC or at interpreter shutdown in a forked child. The parent is untouched.
- **Retention (no fixed bound):** a handle is queued only while another thread holds
  the lock, and is released when that thread's outermost session exits. A handle queued
  in the window after the exit drain and before the lock is released is released straight
  after (closeout fix, below). The queue therefore holds only what was destroyed while
  the lock was held; it has **no fixed size limit**. The measured peak under sustained
  activity (≤ 10, final 0) is an observation from the test, not a guaranteed maximum.
  A session that never exits retains what was destroyed while it was running; this is
  inherent to "never release without the lock", and is documented.
- **Buffer safety:** `numpy`/`pandas` conversion copies out of R memory while holding
  the lock, and every release (immediate or drained) also needs the lock. A release can
  therefore never run while a conversion is reading a buffer. The safe copy is
  unchanged: the single-copy and bulk optimisation remain 5G work.
- **Threading model:** unchanged. The guarantee is tested, serialised multithreaded
  access under the documented runtime model, not unrestricted thread safety of R.

**Tests (`tests/test_runtime_safety.py`, 18 at this point, 22 after the closeout; passed 4 consecutive runs plus the full
suites):**
- `to_python`, `to_pandas`, element access, `r.vector` and call-plus-conversion each
  **block while another thread holds the R lock** (proves the boundary);
- concurrent calls and conversions in 8 threads give exact results;
- several threads read shared `RObject`s;
- a handle released while another thread holds the lock is deferred, then drained;
- objects survive Python and R GC churn;
- conversion stays exact while other threads churn R memory and GC;
- the lock is released after R errors and conversion errors, and the runtime recovers;
- a real `os.fork()` child refuses R, refuses inherited handles, never releases them,
  and the parent is unaffected;
- deferred handles are drained when a long session exits, including through an
  exception, and the original exception propagates;
- 8 threads destroying 3,200 objects leave rpy2's preserved-object table without growth;
- under sustained activity the queue peaks at ≤ 10 and ends at 0;
- conversions stay exact while handles are destroyed and drained around them;
- a real forked child, run as a separate script so that its normal interpreter shutdown
  happens, has release disabled (`CHILD hook=True`), exits cleanly (`CHILD_EXIT 0`) and
  leaves the parent's objects intact (`PARENT [1, 2, 3] 50 True`).

**Before → after:** conversion and element access ran without the lock → they now block
until the lock is free (as the tests show). The per-call overhead is unchanged (see the
baseline).

## A3: Conversion correctness

| Defect | Root cause | Fix | Before → after | Tests (vs native R) |
|---|---|---|---|---|
| NumPy byte strings | `str(v)` on `numpy.bytes_` | strict UTF-8 decode; invalid bytes raise `ConversionError` with position | `"b'abc'"` → `"abc"`; invalid → error | identical to R's `c("abc","été","")`; invalid refused; Python `bytes` still refused |
| NUL in strings (found while auditing adjacent paths) | R truncates C strings at NUL | `_strings()` check on every string path (character vectors, NumPy `U`/`S`, pandas, factor levels) | `"a\x00b"` → `"a"` silently → `ConversionError` | 5 paths parametrised |
| complex NA (NumPy) | `np.array([None], complex)` raises | NA → `nan+nanj`, the documented double rule; native keeps `None` | `TypeError` → array | positions match R `is.na` |
| sub-µs NumPy timestamps → R | `astype("datetime64[us]")` truncation | seconds from each value's own unit: whole seconds exact plus fraction, giving the nearest double | `.123456789` → `.123456` → nearest double | equals the correctly rounded double (R's parser was shown not to be correctly rounded, so it isn't used as the reference) |
| R POSIXct → pandas/NumPy at µs | built through Python `datetime` (µs) | bulk exact-ns conversion from the double (`_posixct_ns`); µs only outside 1677–2262 | sub-µs lost → exact ns; round-trips to the identical double | pandas and NumPy, plus round trip, out-of-range |
| `Fraction` / `longdouble` → double | `float(v)` | `_exact_double` and a NumPy round-trip check; inexact values raise | silent rounding → `ConversionError` (exact values still pass) | both |
| zero-length vectors in bulk reads (regression caught by the GiBleed test) | rpy2 cannot expose a buffer for length 0 | `_raw_bytes` returns `b""` | crash → empty result | 5 cases |

**Documented, inherent limits (📄):**
- R → Python `datetime` rounds to the nearest µs, because Python `datetime` resolution is
  µs.
- Fractional R Dates are floored, as R's `format.Date` does.
- R POSIXct itself is a double (about 0.24 µs at current dates).

These are in the README "Conversion" section and in the tests. All existing conversion
tests pass unchanged.

**Files and functions:** `omopbridge/conversion.py`: `_strings`, `_exact_double`,
`_posixct_ns`, `_vector`, `_from_numpy`, `_numpy`, `_pandas_column`, `_raw_bytes`.

**Tests:** `tests/test_conversion_precision.py` (42).

**Numeric precision acceptance.** The exactness rules must not reject supported input. All
of the following are accepted and arrive as the exact double of the input:
- Python float, int up to 2⁵³, negative int, ±inf;
- `Fraction(1, 2)` and `Fraction(3)`;
- NumPy float16, float32, float64, int64 and exact `longdouble`;
- float32 and float16 arrays;
- pandas float32 with NA and `Float64` with NA;
- float lists and mixed int/float lists.

Only inexact input is refused: `Fraction(1, 3)`, `Fraction(2, 7)`, 2⁵³ + 1, and a list
containing 2⁵³ + 1. Float32 and float16 widen exactly to double, so they are never
rejected.

## A4: Reproducibility and dependency management

- **Verified checksums for local restore.**
  - **Root cause:** `restore()` checked a local source's hash only if one was recorded.
  - **Fix:** `restore: "local"` entries now require a well-formed sha256 (64 lowercase
    hex characters). Missing, malformed or mismatched hashes raise
    `PackageVersionError` **before any build or install**, unless
    `allow_unverified=True`.
  - **Unchanged:** sources the user supplies explicitly via `local_sources`, for
    packages whose origin was never recorded, are still accepted as an explicit user
    decision. They are checked against a hash when one exists.
  - **Tests** (`tests/test_phase4.py`, 6 new): missing, invalid and uppercase hashes are
    refused with nothing installed; a modified archive is refused; a verified archive
    restores; unverified restore needs consent. Directory sources are covered by the
    existing `test_restore_reproduces_exact_versions_and_commits` and the tampered-
    directory test.
- **duckdb.**
  - **The problem:** 2.0.0.9000 was installed from `duckdb.r-universe.dev`, which now
    serves only 2.0.99.9000 (checked 2026-12-05), and `RemoteSha` held the version
    string.
  - **Candidate source (identified, not proven):** commit `ca768a989ad5554f5b643dd26e84dce8578660ba` of
    `duckdb/duckdb-r`. Its commit time equals the installed `Date/Publication`
    (2026-10-23 08:09:55 UTC) to the second, and its DESCRIPTION declares 2.0.0.9000.
    This identification is by version and timestamp, not a byte comparison with the
    binary. **Commit identification is not binary provenance.** The lockfile records it
    as a candidate (`verified: false`, `unverified: ["duckdb"]`).
  - **Lockfile:** `validation/validation.lock.json` pins duckdb to that commit (GitHub
    remote; restoring it builds from source).
  - **Binary artifact:** the exact installed binary is archived as an immutable
    artifact (`OMOPBridge-evidence/duckdb_2.0.0.9000_R4.5_aarch64-apple-darwin20_binary.tgz`,
    sha256 `0aa58770d87468779daab6c8e523d6c67b5ea56103600859ef99aeefd9251642`). It was
    **verified by extracting it into an empty library**: it loads only from there,
    reports version 2.0.0.9000 and engine v2.0.0, and a query works. This verifies the
    *artifact*, not its build provenance.
  - **Platform limits:** the artifact is a macOS arm64, R 4.5 binary and restores only
    there. On any other platform, duckdb must be built from the candidate commit, which
    has not been tested.
  - No other version was substituted.
- **Lockfile review:** duckdb was the only entry not from CRAN or with a development
  version. The other 111 are CRAN releases, which CRAN's archive keeps permanently.
- **Clean restore attempt:** the 16 lockfile packages that need no compilation (and
  whose dependencies don't either) were restored with `omopbridge.restore` into an
  empty isolated library in 13 s, **with versions exactly matching the lockfile**.
  - The other 96 contain compiled code and were not attempted: this machine's R
    toolchain cannot link shared libraries.
  - **Not verified:** a full clean restore.
  - Recommended on the 64 GB WSL2 machine.
- **Generic follow-up (A4 later):** `lock()` marks any `Repository` package as verified.
  Repositories that serve only their latest build (r-universe) should be flagged unless
  `RemoteSha` is a commit.
- No user or system R library was modified.

## A5: Test reliability and portability

- **Skip probes.**
  - **Root cause:** five probes treated any `Rscript` failure as "package not
    installed".
  - **Fix:** a shared `r_missing_packages()` in `tests/conftest.py`. Only a genuinely
    uninstalled package becomes a skip. These are errors instead:
    - missing `Rscript`;
    - R failing to start or crashing mid-probe;
    - an installed package that fails to load (dependency or installation problems);
    - a library path *you* configured (`R_LIBS*`, captured before the embedded R
      starts, so R's own defaults aren't mistaken for yours) that doesn't exist.
  - **Used by:** `test_omop_5a.py`, `test_benchmark_incidence_prevalence.py`,
    `test_benchmarks_phase5c.py`, `test_performance_framework.py` and
    `test_phase5c_framework.py`.
- **Hard-coded environment.** R 4.5.2 and `R-4.5-aarch64` in `test_phase3.py` are now
  derived from the R in use (`r_installation(default_r_home())`), with the assertions
  still exact. A **controlled architecture-mismatch test** was added. The invalid-version
  and nonexistent-home fixtures are kept.
- Linux x86-64 and WSL2 readiness: no macOS- or arm64-specific expectations remain in
  the assertions. **Not tested on Linux or Windows; no compatibility is claimed.**

## A6: New performance baseline

**Configuration:**
- **A:** GiBleed and synth_100k × interop, cohorts and incidence_prevalence; 10
  processes per side and dataset; 3 iterations per process.
- **B:** synth_1m × interop; 10 processes; 2 iterations.

Equivalence was gated on every run: all 7 dataset × workflow results are **exact**, with
consistent repetitions on both sides.

| Run | Code state | Source fingerprint (`omopbridge/` + `validation/`, 70 files) |
|---|---|---|
| `20261205T123636` (A, pre-fix) | before the deferred-release fix | `5badd0ad563cb8d5…` (taken at report time) |
| `20261205T125400` (B, pre-fix) | before the deferred-release fix | `4846a646a627806c…` (taken at report time) |
| `20261205T134757` (A2, post-fix) | final | `79261eef0607cd4c33e542712876cca92e8b815f9124f0e1dba848246bde04e8` (taken at run start) |
| `20261205T140515` (B2, post-fix) | final | same as A2 |

The two pre-fix fingerprints differ although `omopbridge/` was identical. The lockfile
(inside `validation/`) was edited while run B was in progress, and the fingerprint was
taken at report time. `performance.run()` now records it at run start. The final tree
still hashes to `79261eef…`. All four runs are kept in
`validation-results/baselines/performance/`.

**Post-fix results (OMOPBridge side, medians):**

| Dataset | Measure | Value |
|---|---|---|
| all | 1,000 R calls (round-trip overhead) | 0.706 s (≈ 0.71 ms per call; native R 0.10 ms per 1,000) |
| GiBleed | R → pandas / pandas → R | 32.5k / 82.7k rows/s |
| synth_100k | R → pandas / pandas → R | 35.2k / 150.3k rows/s |
| synth_1m | R → pandas / pandas → R | 28.19 s (35.5k rows/s) / 6.54 s (153k rows/s) |
| synth_1m | peak RSS | 815 MB (native R 557 MB) |
| all | runtime init | ≈ 1.0 s |
| cohorts, incidence | analytic steps vs native R | within 0–3% (e.g. incidence 2.098 s vs 2.094 s) |

**Pre-fix vs post-fix (same configuration):** 38 metrics compared by relative median
difference with a bootstrap 95% CI. All lie within −2.3% to +3.7%, and every CI includes
0, except `gibleed incidence convert_to_pandas`, at −0.5% with CI [−1.0%, −0.0%]. **No
statistically distinguishable regression was detected under the tested configurations**
(10 processes per side, these datasets and workflows, one machine); this does not prove
the absence of a smaller effect or of an effect elsewhere. No claim is made that OMOPBridge
is faster than R. Conversion remains the dominant overhead, which is the 5G optimisation
target.

## A7: Phase 5G contract refinements

`docs/phase5g-backend-abstraction-proposal.md` §2b adds:
- controlled execution of every helper call;
- the session and lock boundary from A2;
- bulk primitives `na_mask`, `numeric_buffer` and `strings`, with their measured share
  of the 1M-row cost;
- borrowed, read-only, session-scoped buffers with a single copy and no zero-copy escape;
- opaque handles;
- exact typed NA, NaN, NULL and missing semantics;
- a **two-step, separately measured** plan: the mechanical refactor (no change against
  this baseline), then the bulk-conversion optimisation (its own before/after).

Nothing is implemented.

## A8: Preserved scientific evidence

- **Archive:** `../OMOPBridge-evidence/pre5g-evidence-20261205.tar.gz` (58 MB; 421 MB
  uncompressed).
- **SHA-256:** `4b0ba2b439135329bde4fcf45ec23fff744146e89d7dae9b5ad7fc2a1ac9aaef`, in the
  `.sha256` file alongside.
- **Contents:**
  - the latest formal run of all 10 benchmarks;
  - Phase 5E performance run `20261205T101327` (`raw.json`, `report.json`,
    `config.json`, logs);
  - dataset manifests;
  - spec files, `perf.json`, `status.json` and the lockfile;
  - `MANIFEST.json` with run IDs, statuses, git HEAD and the source-tree fingerprint
    (`79d8f9cc…641e`, 70 files of `omopbridge/` and `validation/` at archive time).
- **Verified:** `shasum -c` OK; 11 reports present; the extracted `raw.json` is
  byte-identical to the original.
- The older runs (about 1.5 GB) are **not deleted**.

## Final regression and validation results

All runs are on the final source tree (fingerprint `79261eef…`), 2026-12-05:

| Check | Result |
|---|---|
| 10 package benchmarks | identical to the pre-fix runs: codelist 26 exact; cohort_characteristics 16 exact + 2 equivalent; cohort_survival 16; drug_utilisation 23; incidence_prevalence 19; omop_sketch 48 + 1 equivalent + 2 not validated; omop_study_builder 3; patient_profiles 11; treatment_patterns 21 + 1 + 1 not validated; vis_omop_results 20. **0 failed** |
| original suite | 43 passed |
| offline suite | 285 passed, 11 skipped (9 network opt-in, PostgreSQL unset, toolchain link) |
| network suite | 293 passed, 3 skipped (GitLab compiled fixture, PostgreSQL, toolchain) |
| runtime safety | 18 passed (4 consecutive runs) |
| conversion precision | 42 passed |
| 8 example notebooks | 0 cell errors (pre-fix chain; the post-fix change touches only release timing, and the suites cover the same paths) |
| performance baselines | A2/B2 all exact, no regression (A6) |

The "not validated" entries are the pre-existing, documented spec items and are
unchanged.

## Remaining limitations

- rpy2 objects obtained through `.rpy2` are released by rpy2 without a lock (upstream).
- A session that never exits retains handles destroyed while it holds the lock; the
  deferred queue has no fixed size limit. A handle can also stay queued while a raw rpy2
  call (outside OMOPBridge) holds the shared lock, until the next OMOPBridge session.
- duckdb provenance: the commit is a candidate, not proven. The binary artifact is
  verified for macOS arm64 / R 4.5 only.
- The full clean restore is untested: 96 compiled packages need a working toolchain.
- Linux, Windows and WSL2 are untested; no compatibility is claimed.
- PostgreSQL is not validated.
- `lock()` still trusts repository builds that r-universe may not keep (A4 follow-up).
- Parallel R work requires separate processes; there is no in-process parallelism.
- The CI workflows have not yet run on GitHub; the minimum-versions row is unverified.
- Conversion findings F-1 to F-7 (closeout, section 5) are recorded, not changed.

## Recommended checkpoint contents

One commit (not made; awaiting review) containing:
- the `omopbridge/` changes (A2, A3, A4 and the closeout runtime fixes);
- the `validation/` changes (fingerprint, lockfile, Phase 5E performance framework);
- the new and updated tests, including the conversion contract;
- the CI workflows (`.github/workflows/conversion.yml`, `extended.yml`);
- the documentation: README, ADRs, plans, proposal, `docs/conversion-compatibility.md`,
  `docs/reproducing.md`, this report and the audit;
- the eight re-executed notebooks, `benchmark.qmd` and `validation-report.qmd`.

Excluded:
- `validation-results/` (local evidence; archived in A8);
- the 1.5 GB of older runs;
- scratch files.

## Final closeout (after provisional approval)

### 1. Result-set counts, regenerated from the reports
Summed from `summary` in each benchmark's `report.json`, for every formal run:

| Runs | Exact | Equivalent | Not validated | Failed | Total |
|---|---|---|---|---|---|
| Phase 5C final (`20261205T02…`), pre-fix (`…T12…`), post-fix (`…T13…`) | 203 | 4 | 3 | 0 | 210 |
| Closeout (`20261205T15…`, final tree) | 202 | 5 | 3 | 0 | 210 |

Per benchmark: codelist 26; cohort_characteristics 16 + 2 equivalent; cohort_survival 16;
drug_utilisation 23; incidence_prevalence 19; omop_sketch 48 + 1 + 2 not validated;
omop_study_builder 3; patient_profiles 11; treatment_patterns 21 + 1 + 1 not validated;
vis_omop_results 20.

**The closeout difference:** `drug_utilisation`'s `utilisation` result was equivalent
(max relative difference 6.0e-15, within the justified 1e-12) instead of exact. Native R
compared with native R differs by the same magnitude (2.4e-15 in this run, and in 4 of the 6
runs on record). This is floating-point summation order inside R and DuckDB, not
OMOPBridge. The result moves between exact and equivalent from run to run (it was also
equivalent on 2026-12-04).

**The discrepancy:** no machine-readable report ever summed to 214. The figure "214
(197 exact, 14 equivalent, 3 not validated)" came from an arithmetic slip in a chat summary
written during Phase 5C. It was never written to any repository document (checked with a
full-text search), and `examples/validation-report.qmd` computes its totals from the
reports. The correct total is **210**.

### 2. Targeted runtime-safety checks
Two genuine defects were confirmed by tests that failed before the fix. Both are fixed:

- **A late deferral could wait for another session.** A handle deferred by another
  thread after the exit drain, but before the lock was released, stayed queued until some
  later session. **Fix:** after releasing the lock, the outermost session retries the
  drain while handles are queued and the lock is free (`Runtime._release_late_deferrals`).
  `RObject.__del__` calls the same retry after queueing. This closes the race either way:
  either the holder sees the handle after releasing the lock, or the finaliser finds the
  lock free. **Residual:** while raw rpy2 code outside OMOPBridge holds the shared lock, a
  handle stays queued until the next OMOPBridge session.
- **A fork from inside an active session could use R in the child.** The child inherited
  the forking thread's session depth, so nested sessions took the fast path and skipped
  the fork check. Inherited rpy2 objects were already never released. **Fix:** the at-fork
  hook marks the process as a forked child, and every session (nested or outermost)
  refuses with `RuntimeStateError`.
- **Shutdown:** a subprocess test forks inside a nested session. The child unwinds both
  sessions and shuts its interpreter down normally; the parent's preserved-object count
  is unchanged and the parent also shuts down cleanly (exit code 0).
- **Tests added** (`tests/test_runtime_safety.py`, now 22): the late-deferral window;
  forking at nesting depths 1 and 2; fork inside a session followed by normal shutdown of
  child and parent. All 22 passed in 4 consecutive runs.
- The deferred queue is **not** described as having a fixed bound (see A2).

### 3. Notebooks
All eight notebooks were re-executed from fresh kernels in the canonical ABI mode
(`RPY2_CFFI_MODE=ABI`) on the final implementation: **0 cell errors**. Optional sections
that ran in reduced form:
- 02: PostgreSQL skipped (`OMOPBRIDGE_POSTGRES_URL` not set);
- 07: network examples skipped (`OMOPBRIDGE_EXAMPLES_NETWORK` not set);
- 03: OmopSketch's CDM sampling not applied (GiBleed is under its 100,000-person
  threshold). This is R's own behaviour, not a skip.

A first fresh-kernel run without ABI mode stored rpy2's API-mode fallback warning, which
contains a home-directory path, in the outputs. The artefact scan in
`tests/test_reproducibility.py` caught it, and the notebooks were re-executed in ABI mode.

### 4. Documentation refinements
- Threading is described as tested, serialised multithreaded access under the
  documented runtime model, not thread safety of R (README, ADR 0003, A2).
- Performance: "no statistically distinguishable regression was detected under the
  tested configurations" replaces the categorical claim (A6).
- POSIXct: exact round trip of the R double, distinguished from preservation of
  arbitrary nanosecond inputs (README; contract case `posixct-round-trip`).
- NA/NaN and destination limits are listed in the README.
- `allow_unverified`: accepts a missing or malformed checksum for a local package; a
  recorded checksum that does not match is always refused. This is now also tested
  (`test_local_restore_refuses_a_modified_archive`).

### 5. Conversion compatibility contract and CI
- **Contract:** `tests/conversion_contract.py` declares 77 cases across 28 categories (the 25 required plus interfaces, ownership and unsupported inputs),
  each with an executable check. Statuses: 35 lossless, 25 supported with limitations,
  8 preserved as R objects, 7 explicitly unsupported, 2 not yet validated.
  `tests/test_conversion_contract.py` runs them, together with checks that the matrix
  covers every required category, that the contract uses only the public API, and that
  `docs/conversion-compatibility.md` is current.
- **Backend independence:** no rpy2 import and no `.rpy2`/`.native`. References are native
  R `identical()` or independent Python literals.
- **Fault injection** (in memory, scratch script): removing the NUL refusal, rounding
  inexact doubles, lifting the 2^53 limit and dropping unused factor levels each make the
  corresponding cases fail.
- **CI** (`.github/workflows/conversion.yml`): designed to run on pull requests and on
  pushes to main. **Automatic triggers are temporarily disabled** (manual dispatch only,
  until a separate approval). The workflow also runs the original universal core tests. Matrix: Ubuntu and macOS with Python 3.12 and current dependencies, plus
  a minimum-versions row (Python 3.9, rpy2 3.5, pandas 1.3, NumPy 1.21) that is reported but
  not required. It runs the contract, the conversion and precision suites, and the
  rpy2-specific runtime-safety suite as a separate step, and uploads JUnit XML and the
  compatibility report. R packages are installed in an earlier step, so the tests use no
  network. `extended.yml` (manual or weekly) runs the full offline suite.
  **Neither workflow has run on GitHub yet: no CI compatibility is claimed until it passes.**
- **New findings (reported, policy unchanged):**
  - F-1: the explicit converters drop difftime units; the README says difftime is not
    converted.
  - F-2: POSIXlt converts to its components.
  - F-3: native conversion of a classed list drops the class.
  - F-4: the error for a 1-D table mentions "more than two dimensions".
  - F-6: a Python list containing `None` becomes an R list.
  - F-7: a `Date` column returns from pandas as POSIXct.

  Each is recorded as current behaviour in the contract.

### 6. Final verification on the final tree
Source fingerprint `7ef5b164df631502c84a01cf1c3272dfe237a02ac662f3ff26c70c4fcb3a06b9`
(70 files of `omopbridge/` and `validation/`), identical at the start and end of the chain.

| Check | Result |
|---|---|
| 10 package benchmarks | 0 failed; 202 exact, 5 equivalent, 3 not validated (see section 1) |
| original suite | 43 passed |
| offline suite | 367 passed, 13 skipped (9 network opt-in, 2 contract cases declared not validated, PostgreSQL, toolchain) |
| network suite | 375 passed, 5 skipped (2 declared not validated, GitLab compiled fixture, PostgreSQL, toolchain) |
| runtime safety | 22 passed, 4 consecutive runs |
| conversion contract | 78 passed, 2 skipped (declared not yet validated) |
| 8 notebooks (fresh kernels, ABI) | 0 cell errors |
| baselines A3 `20261205T153018`, B3 `20261205T154733` | all 7 dataset × workflow results exact, repetitions consistent |

**Baselines on the final tree vs post-fix A2/B2** (OMOPBridge side, 38 metrics, relative
median difference, bootstrap 95% CI):
- 35 metrics have CIs that include 0.
- The per-call overhead (1,000 calls) changed by −0.0% (CI −1.2% to +1.0%).
- 1M-row conversion: no change detected.
- **Three CIs exclude 0:**
  - `synth_100k incidence generate_denominator`: +1.9% [+0.2%, +2.8%]; native R +0.2%,
    with a CI that includes 0;
  - `gibleed incidence convert_to_pandas`: +0.6% [+0.1%, +1.2%];
  - `synth_100k cohorts runtime_init`: −15.4% [−30.3%, −1.2%].

  The closeout change adds work only when an outermost session exits (one list check),
  not per element. With 38 comparisons at 95%, about two are expected to exclude 0 by
  chance. These two small slowdowns are therefore most plausibly noise, **but they are
  statistically distinguishable and are reported as such.** No claim of zero cost is made.

All six remediation baselines are kept in `validation-results/baselines/performance/`:
- pre-fix: `123636`, `125400`;
- post-fix: `134757`, `140515`;
- final: `153018`, `154733`.


### 7. Closeout evidence archive
- **File:** `../OMOPBridge-evidence/pre5g-closeout-evidence-20261205.tar.gz` (60 MB),
  SHA-256 `1d45cb455df1182f12a4f41410957256433fb81313172a47f1265edfc6ec5895`
  (in the `.sha256` file alongside; `shasum -c` OK).
- **The earlier archive** `pre5g-evidence-20261205.tar.gz` is unchanged (`shasum -c` OK).
- **Contents:**
  - the 10 final benchmark runs (`20261205T15…`);
  - all six remediation baselines with their fingerprints;
  - the three verification-chain logs (pre-fix, post-fix, final; home directory shown as
    `~`);
  - the notebook execution logs;
  - the conversion contract outcomes and compatibility report;
  - the lockfile;
  - `MANIFEST.json`: git HEAD, the final source fingerprint, run IDs and statuses,
    totals and regression summaries;
  - `source-diff-vs-HEAD.patch` (with its SHA-256) and `source-snapshot.tar.gz`, a
    snapshot of every non-ignored file (taken before this subsection was written).
- Benchmark and baseline artefacts are copied byte for byte. They contain local absolute
  paths, as the earlier archive does: the archive is local evidence, not for publication.

## Post-checkpoint conversion corrections (after commit `5c2f89c`)

These are recorded separately from the final remediation baseline. That baseline
(`20261205T153018` / `20261205T154733`, fingerprint `7ef5b164…`) is the committed
checkpoint tree and remains the reference. After this change, `omopbridge/` + `validation/`
hash to `f14a222cf96e12355d546abe55c0a3cd01c20ef44af40b8231ebb52414a99348`: the
`conversion.py` changes, plus two documentation strings in `validation/perf/perf.json` and
`validation/status.json` that now point to `docs/reproducing.md` §7. No performance
baseline was rerun: the change touches only difftime handling and classed values nested
in explicit native conversion.

| Finding | Decision | Change | Test (contract case) |
|---|---|---|---|
| F-1 difftime units lost | fix | `to_python()` (native, NumPy, pandas) and `to_pandas()` refuse difftime with guidance; nested difftime stays an `RObject`; automatic conversion already preserved it | `difftime` (now *preserved*) |
| F-2 POSIXlt components | retain | documented; `base["as.POSIXct"](x)` route tested | `posixlt` |
| F-3 class loss | fix (nested) | investigation: automatic conversion always preserved classed objects; explicit `to_python()` dropped classes at every level (e.g. an `lm` fit's nested `qr`). Top-level explicit conversion of a classed list still returns a dict (documented, intentional); nested classed values without built-in or registered conversion now stay `RObject`. Factor, Date, POSIXct, POSIXlt and integer64 keep their native conversions | `s3-s4-r6-extptr` |
| F-4 table message | fix | "one-dimensional arrays (such as a table of one factor) need converter='numpy'" | `table` |
| F-6 list with `None` | retain | documented; `r.vector(values, kind)` for typed NA | `missing-none-in-list` |
| F-7 Date via pandas | retain | documented; `Series.dt.date` guidance tested; no midnight inference | `date-column-pandas-guidance` (new) |

**Not-yet-validated contract cases:**
- `non-utf8-native-encoding`: every tested session runs in a UTF-8 locale. Validating it
  needs runs in a non-UTF-8 locale (an ISO-8859-1 locale, or Windows code pages) with
  latin1-marked and unmarked strings, compared with R's `enc2utf8()`.
- `postgresql-lazy-tables`: no PostgreSQL server is approved. Validating it needs a
  disposable server (`OMOPBRIDGE_POSTGRES_URL`).

**Verification** (fingerprint `f14a222c…`, the same at the start and end):

| Check | Result |
|---|---|
| 10 benchmarks | 0 failed; 203 exact, 4 equivalent, 3 not validated (210) |
| original suite | 43 passed |
| offline suite | 368 passed, 13 skipped |
| network suite | 376 passed, 5 skipped |
| runtime safety | 22 passed (2 further runs) |
| contract | 79 passed (76 cases + 3 checks on the contract itself), 2 declared not yet validated; 78 cases in all |

**CI:** both workflows are temporarily `workflow_dispatch` only (see `docs/reproducing.md`
§8). The checkpoint push could not trigger any workflow: the repository had none before,
and the pushed ones have no automatic triggers. No run has been dispatched, so no CI
result exists yet.

## Phase 5G readiness

**Ready to start after review and the checkpoint commit.**
- Every audit finding scheduled for this milestone is fixed or documented.
- The lock boundary, deferred release and fork safety are tested.
- Conversion is exact or refuses, and the acceptance cases pass.
- A post-fix baseline with a fingerprint exists to measure 5G's refactor (expected: no
  change) and its later bulk-conversion step against.

Requirements carried into Phase 5G (approved two-step plan):
- **5G.1:** a mechanical backend abstraction that genuinely isolates rpy2. The private
  rpy2 fork workaround (`_no_r_release_in_forked_child`, which replaces
  `_rinterface_capi._release`) moves inside the rpy2 backend, with a compatibility check
  that fails loudly if that rpy2 internal changes, and its regression tests. The higher
  modules keep no backend details.
- **5G.2:** the bulk-conversion optimisation, measured separately against the final
  baselines `20261205T153018` / `20261205T154733`.
- **Preserved throughout:** the runtime lock, ownership, typed missing values, exact
  integer64, timestamp precision and safe buffer lifetime. Also preserved: the public API
  and the execution of the original R algorithms. The conversion contract must pass
  unchanged; backend contract tests are added separately.
- **Separate follow-ups:** r-universe provenance in `lock()`, full compiled-package
  restore, PostgreSQL, and cross-platform validation.

Phase 5G has not been started.
