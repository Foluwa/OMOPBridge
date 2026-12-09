# ADR 0010: Performance and scalability methodology (Phase 5E)

Status: accepted (2026-12-05)

## Context

Users need to know what OMOPBridge costs compared with native R, and how both scale
with database size. Performance numbers can mislead in several ways:

- single runs;
- different work on the two sides;
- a warm cache presented as cold;
- comparing results that are not equivalent;
- confusing database time with interoperability overhead.

## Decision

**1. Outside the library.** All benchmarking code lives in `validation/`:

| File | Purpose |
|---|---|
| `validation/performance.py` | the runner and statistics |
| `validation/perf_recorder.py` | the OMOPBridge-side recorder |
| `validation/R/omb_perf.R` | the native-R-side recorder |
| `validation/perf/generate.R` | dataset generation |
| `validation/perf/perf.json` | the configuration |
| `validation/perf/workflows/` | the workflows |

`omopbridge/` is unchanged, and native R behaviour and database driver defaults are
not modified.

**2. Same work on both sides.** Each workflow has a `reference.R` and a `bridge.py`
with the same calls, parameters, seeds, dataset file and DuckDB thread count. Setup
(cohort generation used by later steps) is timed as a phase, separately from the
analytical steps.

**3. Fresh processes and alternation.** Every repetition starts a fresh process per
side, on a fresh copy of the dataset file. The copy is made outside the timing. The
order alternates: odd repetitions run native R first, even ones OMOPBridge first.
Steps repeat `iterations` times within a process. Iteration 1 is the first call in a
cold process; the median of the rest is the warm-session value. The **process** is the
unit of replication, so within-process repeats never inflate the sample size.

**4. What is measured:**
- *Process:* wall time and peak RSS, from `os.wait4` in the parent. This is the same
  method for both sides, and covers the R interpreter that `Rscript` execs. Memory is
  not measured on native Windows, where launcher processes would make the numbers
  wrong.
- *Peak memory on Linux (amended 2026-12-09).* Linux carries the old memory image's
  high-water mark into a process across `execve`, and Python's `subprocess` starts children
  with `vfork`. So `ru_maxrss` from `wait4` in the parent includes the **parent's** peak: an
  empty `Rscript` started from a 500 MB pytest process reported about 500 MB in CI.
  - *Method:* on Linux the measured command is started by a minimal launcher
    (`python -I -S`). The launcher starts the command with `posix_spawn`, collects the
    command's own `rusage` with `wait4`, and reports `ru_maxrss` and the command's wall time.
    The command can inherit only the launcher's footprint (about 9 MB).
  - *Accuracy:* `ru_maxrss` is the kernel's high-water mark, not a sample, so short-lived
    peaks released before exit are counted. The reported value is the maximum of that small
    inherited floor and the command's own peak, so real analysis peaks are never
    understated. A command smaller than about 9 MB would read as the floor.
  - *Validation:* in a Linux container (Python 3.12, 1 GiB parent), the direct method
    reported 1,039 MB for an empty child and for a child with a transient 600 MB peak; the
    launcher reported 9 MB and 608 MB. `tests/test_performance_framework.py` repeats this
    on every platform with R: a 1 GiB parent, an empty R session (< 400 MB), and an 800 MB
    peak freed before exit (> 700 MB).
  - *Platforms:* macOS reports bytes and showed no inheritance in the same tests, so it is
    measured directly. Peak RSS counts resident memory only (not swapped-out pages or
    memory-mapped files that were never touched). It is per process: memory used by other
    processes, e.g. a database server, is not included.
- *In-process:* phases (`runtime_init`, OMOPBridge only; `load_packages`; `connect`;
  `setup_cohorts`) and steps, timed with `Sys.time()` in R and `time.perf_counter()`
  in Python. The OMOPBridge timings include the Python-to-R call path, which is what
  users experience.
- *Startup:* process wall time minus in-process time.
- *Collection and conversion:* `collect` on both sides; `to_pandas` and pandas→R only
  on the OMOPBridge side, reported as OMOPBridge-only costs.
- *Interoperability microbenchmark:* 1,000 trivial calls in an R loop vs a Python loop
  through OMOPBridge.

**5. Equivalence gate.** The first repetition records each workflow's outputs on both
sides. They are compared with `validation.compare`, using the ADR 0009 rules
(`numeric_text`, tolerances with justification). If they are not exact or
equivalent, the workflow's timings are marked *not interpretable*. They are excluded
from scalability, and the runner exits non-zero.

**6. Statistics:**
- per metric and side: n, median, Q1/Q3, IQR, min, max, mean, SD and CV;
- OMOPBridge minus native R: the difference of medians, with a percentile bootstrap
  95% interval that resamples each side's processes independently (seeded);
- a difference is reported as distinguishable only when the interval excludes 0;
- with fewer than 2 processes on a side, no difference is computed;
- scalability: the median warm time per size and the least-squares slope of log(time)
  on log(persons), for 3 or more sizes.

**7. Reported categories, kept separate:**
- scientific equivalence (the gate);
- startup, loading and interoperability overhead;
- analytical and database time;
- query building;
- collection;
- conversion;
- scalability;
- experimental limitations.

**8. Datasets.** GiBleed is copied into DuckDB. The synthetic sizes come from omock's
generators at fixed seeds, in chunks with re-keyed identifiers. Manifests record:
- the generator, parameters and seeds;
- versions;
- rows per table and an order-independent content hash per table (a DuckDB row-hash
  sum);
- file size and sha256, re-verified before every run;
- generation time and peak memory;
- the concepts the workflows use, chosen by a fixed rule (most frequent).

Datasets are never downloaded.

**9. Cache conditions are stated, not assumed.** The OS page cache is warm, because
the copy reads the file just before each run. The DuckDB buffer cache is cold at each
process start. Cold-OS-cache runs need admin rights and are not performed or claimed.

**10. Consistency across repetitions and overhead accounting.** After the timed work,
each process fingerprints its outputs (a sha256 of the canonical encoding). The runner
checks that every repetition of a side matches the first, so a nondeterministic or
corrupted repetition can't hide in the timing distribution. Each process also reports
when its measured work started and ended. The parent then separates:
- **startup:** spawn to the first measured instruction;
- **shutdown:** results written to exit;
- **unaccounted in-process time:** in-process time minus the timed phases and steps.

These are kept apart, so startup cost is not confused with output recording or
teardown.

**11. Datasets are portable.** A dataset is the DuckDB file plus its manifest.
`--import-dataset` accepts it on another machine only when the sha256 matches, so
results from several machines can be tied to identical data.

**12. Claims.** Reports never say OMOPBridge is faster or slower than native R beyond
what the intervals show, and never generalise beyond the recorded host and datasets.

## Consequences

- Benchmarks take time: about an hour for GiBleed to 1M on a 16 GB laptop with the
  default repetitions. Larger sizes, including the optional 10M, are meant for bigger
  machines (`docs/reproducing.md` §7).
- Every performance number comes with the evidence that the analysis gave the same
  answer.
- A real CDM may behave differently from synthetic data. That is listed as a
  limitation, not hidden.
