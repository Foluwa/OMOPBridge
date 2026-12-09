# Independent CI validation (GitHub Actions)

The repository is public, so standard GitHub-hosted runners are free. All workflows are
**manual-only** (`workflow_dispatch`) and use standard runners only (`ubuntu-latest`,
`ubuntu-24.04`, `macos-latest`), with job timeouts and artifact retention of 14 days (30 for
experiment 8a). No secrets are used. Logs and artifacts contain runner paths only.

| Workflow | What it runs |
|---|---|
| `conversion.yml` | Ubuntu and macOS (Python 3.12, current dependencies) and the minimum supported configuration (Ubuntu 24.04, Python 3.9, pandas 2.0, NumPy 1.21, rpy2 3.5). Suites: core, the conversion contract, conversion and precision, runtime safety (rpy2), package reliability, non-interactive R, artifacts, interop corrections |
| `extended.yml` | Ubuntu: the full offline suite |
| `experiment-8a.yml` | Ubuntu 24.04: Java-based OHDSI packages and reticulate through OMOPBridge vs native R (`docs/feasibility/linux-experiment-8a.md`) |

## Baseline (2026-12-09, commit `dfbcb63`)
| Job | Python and libraries | R | Result | Duration |
|---|---|---|---|---|
| conversion · ubuntu-latest | 3.12.16; NumPy 2.5.5, pandas 3.1.2, rpy2 3.6.9 | 4.6.2 | 222 passed, 3 skipped | 3m48s |
| conversion · macos-latest | the same | 4.6.2 | 222 passed, 3 skipped | 4m36s |
| conversion · ubuntu-24.04 (minimum) | 3.9.25; NumPy 1.21.6, pandas 2.0.3, rpy2 3.5.17 | 4.6.2 | 222 passed, 3 skipped | 3m28s |
| extended · ubuntu-latest | 3.12.16; as above | 4.6.2 | **435 passed, 0 failed**, 68 skipped | 4m41s |

Runs: conversion https://github.com/Foluwa/OMOPBridge/actions/runs/48278975223 · extended
https://github.com/Foluwa/OMOPBridge/actions/runs/48278979374 (JUnit XML artifacts).

**Skips.** Every skip states a reason; none hides a failure:
- **OMOP R packages are not installed on the CI image.** This covers the 11 package
  benchmarks (2 tests each) and the OMOP workflow tests: omock, CDMConnector,
  IncidencePrevalence, CodelistGenerator and so on.
- **PostgreSQL is not configured** (`OMOPBRIDGE_POSTGRES_URL` is unset): 17 tests.
- **Network tests** are opt-in (`OMOPBRIDGE_NETWORK_TESTS=1`).
- **Demonstration-only dependencies are absent:** scikit-learn, and the feasibility
  environment.
- **The GiBleed cache is absent:** one dataset-verification test.
- **The conversion contract declares two cases not yet validated:** non-UTF-8 locales, and
  server-backed lazy tables (validated separately on PostgreSQL).

**Defects and issues found by the first independent runs, all fixed:**

| Finding | Kind | Fix |
|---|---|---|
| pandas 3 turned missing text into NaN instead of None | OMOPBridge defect | `18956ec` |
| pandas 1.3 could not use zoneinfo time zones; dates outside 1677–2262 cannot exist in pandas 1.x | defect, and an unsupported version | `4bdc0f0`; minimum raised to pandas 2.0 (`3f95aa4`) |
| NumPy 1.x passed `longdouble` buffers with format "g" (arm64 macOS, Windows) | OMOPBridge defect | `3f95aa4` |
| Linux peak RSS included the parent's peak (exec-inherited high-water mark) | measurement defect | `542e1cd`; ADR 0010 |
| Canonical dates lost zero padding for years < 1000 on Linux (strftime) | validation-framework defect | `5815844` |
| `libR.so` not found on Linux in rpy2 ABI mode | platform configuration | `LD_LIBRARY_PATH`; README; doctor hint (`7116d56`) |
| Missing remotes, pak and renv; missing skips; a Linux-unsafe memory probe | CI dependencies and test assumptions | `08093ab`, `5815844` |

## Experiment 8a on Linux (2026-12-09, run 10, commit `d2694cd`)
https://github.com/Foluwa/OMOPBridge/actions/runs/48294956312. Full table:
`docs/feasibility/linux-experiment-8a.md`.

Through OMOPBridge, **equal to native R on the same runner:**
- embedded R;
- rJava and the JVM;
- SqlRender and DatabaseConnector;
- FeatureExtraction;
- PatientLevelPrediction with the R model.

**Not supported:**
- reticulate: it works, then hangs at shutdown, as on macOS;
- PatientLevelPrediction's Python classifier: no result within 600 s through OMOPBridge;
  native R completes.

## What else could move to GitHub Actions
Standard runners suit **functional and scientific equivalence**, not timing. Each candidate
reuses existing validation code:

| Candidate | Reuses | Feasibility on standard runners | Recommendation |
|---|---|---|---|
| 11 scientific benchmarks on Ubuntu and macOS | `python -m validation.runner`; benchmark tests | the OMOP R stack installs as Linux binaries (P3M; about 15–25 min); GiBleed through omock with its checksum | **yes**: a separate manual workflow; it gives cross-platform scientific equivalence |
| PostgreSQL integration | `tests/db_backends.py`, `OMOPBRIDGE_POSTGRES_URL`; the digest-pinned `postgres:17` image | GitHub service containers on Ubuntu | **yes**: add to extended or the benchmark workflow (disposable server; credentials generated per run, never secrets) |
| Notebook execution | `examples/*.ipynb`, the artefact scan | needs the OMOP stack and Jupyter | yes, together with the benchmarks |
| Clean environment restoration (workstation item 7) | `omopbridge.restore` with `validation/validation.lock.json` | Linux runners can compile; rebuilding about 110 packages takes long | yes, occasional; it removes a workstation item |
| Sparse and incremental-learning demonstrations | `validation/demos/*.py` | small; scikit-learn and SciPy needed | yes, cheap; it is a demonstration, not a performance claim |
| More Python (3.10, 3.11, 3.13) and R (oldrel, devel) | `conversion.yml` matrix | cheap | yes, a few rows |
| Phase 5G performance acceptance, large CDM (1M/10M), memory scaling | `validation/performance.py` | shared, variable runners; 10M needs about 48 GB | **no**: keep on dedicated hardware with controlled conditions |

None of these is implemented yet. They are proposals for separate approval.
