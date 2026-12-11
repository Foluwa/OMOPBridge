# Independent CI validation (GitHub Actions)

The repository is public, so standard GitHub-hosted runners are free. All workflows are
**manual-only** (`workflow_dispatch`) and use standard runners only (`ubuntu-latest`,
`ubuntu-24.04`, `macos-latest`), with job timeouts and artifact retention of 14 days (30 for
experiment 8a). No secrets are used. Logs and artifacts contain runner paths only.

| Workflow | What it runs |
|---|---|
| `conversion.yml` | Ubuntu and macOS (Python 3.12, current dependencies) and the minimum supported configuration (Ubuntu 24.04, Python 3.9, pandas 2.0, NumPy 1.21, rpy2 3.5). Suites: core, the conversion contract, conversion and precision, runtime safety (rpy2), package reliability, non-interactive R, artifacts, interop corrections |
| `extended.yml` | Ubuntu: the full offline suite |
| `validation.yml` | Independent scientific validation (below): Ubuntu with a PostgreSQL 17 service container, and macOS, with a shared, cached setup (`.github/actions/omop-setup`); optional clean lockfile restoration |
| `experiment-8a.yml` | Ubuntu 24.04: Java-based OHDSI packages and reticulate through OMOPBridge vs native R (`docs/feasibility/linux-experiment-8a.md`) |
| `rsession.yml` | Ubuntu 24.04 with PostgreSQL 17 and Java: Phase 10 `RSession` acceptance. The full suite (RSession tests and the embedded regression), Java-based OHDSI analysis in a session vs native R (`stage2.py --rsession`), four benchmarks executed in sessions (`validation.runner --rsession`), notebook 12 (`docs/feasibility/phase10-rsession-acceptance.md`) |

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

## Independent scientific validation (2026-12-09)
**Run:** https://github.com/Foluwa/OMOPBridge/actions/runs/48321292157, commit `5e8deeb`
(evidence artifacts `validation-ubuntu` and `validation-macos`: JUnit XML, every benchmark's
native-R and OMOPBridge records and report, executed notebooks, package versions, the GiBleed
checksum).

**Environment:** R 4.6.2, Python 3.12, rpy2 3.6.9, NumPy 2.5.5, pandas 3.1.2, scikit-learn
1.9.1, and the 125 R packages of `.github/r-packages.txt` as current binaries, with the full
version list in the artifact. GiBleed SHA-256 `ab5cf8a9…`, equal to the pinned value on both
platforms.

| Job | Suite | Notebooks 01–10 | Demonstrations | Duration |
|---|---|---|---|---|
| Ubuntu 24.04 + PostgreSQL 17 (service container) | **491 passed, 0 failed**, 12 skipped | **10/10**; artefact scan 14 passed | sparse and incremental learning on DuckDB and PostgreSQL: pass | 54 min |
| macOS (arm64) | **474 passed, 0 failed**, 29 skipped | **10/10**; artefact scan 14 passed | – | 40 min |

**Scientific benchmarks:** native R and OMOPBridge run in independent processes on the same
runner, under the existing tolerance policy.

| Benchmark | Ubuntu | macOS |
|---|---|---|
| codelist_generator | 26 exact | 26 exact |
| cohort_characteristics | 18 exact | 16 exact, 2 equivalent |
| cohort_constructor | 17 exact | 17 exact |
| cohort_survival | 16 exact | 16 exact |
| drug_utilisation | 23 exact | 22 exact, 1 equivalent |
| incidence_prevalence | 19 exact | 19 exact |
| omop_sketch | 48 exact, 1 equivalent, 2 not validated | the same |
| omop_study_builder | 3 exact | 3 exact |
| patient_profiles | 11 exact | 11 exact |
| treatment_patterns | 22 exact, 1 not validated | 21 exact, 1 equivalent, 1 not validated |
| vis_omop_results | 20 exact | 20 exact |

**No result set failed.** "Not validated" are the documented `KNOWN_NOT_VALIDATED` cases.
"Equivalent" means within the declared floating-point tolerance.

**Other results:**
- **PostgreSQL integration:** 17 PostgreSQL-parametrised tests passed against the disposable
  service container. They cover connectivity, lazy SQL, cohort generation and equivalence
  with native R, integer64 precision, transactions and rollback, schema isolation, DBI
  streaming, nullable schemas and cleanup. One more is skipped by declaration: the
  conversion contract's server case, which those tests validate.
- **Clinical prediction demo:** the test ran and passed on both platforms.
- **Demonstrations:** sparse round trip exact and `identical()`. Incremental learning used
  1,800 rows with at most 500 held, a stable schema, AUC 0.574 on both engines, and 0
  schemas left afterwards.
- **Notebooks:** all 10 ran from fresh kernels in non-interactive R, and the artefact scan of
  the executed notebooks passed (no credentials, no home paths).
- **Clean restoration (`restore-linux`, run 48299449728, R 4.5.2):** 112 of 112 packages
  restored into an empty library in 42 min. 111 are at exactly the locked version. duckdb is
  at exactly the locked GitHub commit `ca768a98…`, but its origin is unverified in the lock,
  so it was restored only with `allow_unverified=True`. No version was substituted.

**Skips** (every one states a reason):
- 9 network tests (opt-in);
- 2 conversion-contract cases declared not yet validated (non-UTF-8 locales; the server case
  validated by the PostgreSQL tests);
- 1 interoperability test that needs the stage-1 feasibility packages (fable and others),
  which this workflow does not install;
- macOS also skips its 17 PostgreSQL variants, because GitHub has no service containers on
  macOS.

**Found and fixed by these runs:**
- `758859f`: **a genuine OMOPBridge defect on Linux.** After embedded R started, R's library
  path put system folders before Python's own, so Python subprocesses started afterwards
  (`verify=` probes, snapshots, user subprocesses) could load the system's libpython. It was
  seen on Ubuntu 24.04, whose system Python is also 3.12.
- `c52376b`: the validation framework's R-side date encoding now pads years below 1000 on
  Linux. omop_study_builder uses a wide console on both sides, so messages that contain paths
  of different lengths wrap identically.
- `efbbcb3`, `5e8deeb`: missing CI dependencies (graphics libraries; patchwork) and the
  dataset location.
- The demonstrations reported Linux peak memory in the wrong unit (`ru_maxrss` is in KiB on
  Linux).

No assertion, tolerance or skip was loosened.

**Limits of this evidence:**
- Run times on shared runners are not performance evidence.
- Benchmarks use current package versions, the same on both sides; exact locked versions are
  covered by the restoration job.
- reticulate-based workflows are unsupported (experiment 8a).
- Formal performance, large-scale memory, the 5M/10M-patient runs, controlled timing
  comparisons and database scalability remain on dedicated hardware.

## Shiny applications (Phases 7 and 8, 2026-12-10)
`validation.yml` also validates the Shiny mechanism and the three scientific applications on
both platforms. Details are in `docs/feasibility/phase7-8-shiny-acceptance.md`.

**What runs:**
- `tests/test_shiny_apps.py`: the generic `ShinyApp`, 14 tests;
- `tests/test_shiny_scientific.py`: OmopViewer static and dynamic, PhenotypeR,
  CohortDiagnostics, and all three at once, each compared with native R in headless Chrome;
- notebook 11.

**Setup step (Shiny prerequisites):**
- The R packages come from `.github/r-packages.txt`: OmopViewer, PhenotypeR, chromote,
  CohortGenerator and the apps' UI dependencies.
- CohortDiagnostics (`fc4ad94e47`) and OhdsiShinyModules (`adaaafebee`) are installed from
  GitHub at pinned commits. The workflow's own read-only `github.token` is used, only to
  avoid anonymous API rate limits.
- GiBleed is downloaded as DuckDB via `eunomiaDir`, located through `OMB_GIBLEED_DUCKDB`.
- The feasibility step runs whenever setup succeeded (`always()`), so a failure in an earlier
  step does not hide its results.

**Runs:**

| Run | Commit | Ubuntu | macOS | Notes |
|---|---|---|---|---|
| 48527671531 | `5513c4a` | Shiny prerequisites failed | Shiny prerequisites failed | HTTP 401 from anonymous GitHub installs; the skipped feasibility step left parsnip missing; missing UI packages. All fixed in `ad11a08` |
| 48533907575 | `ad11a08` | 508 passed, 2 failed | 491 passed, 2 failed | notebook 11 and every Ubuntu Shiny test passed. The failures: scikit-learn 1.9.1 removed `LogisticRegression(penalty=...)` (notebook 10 and its test); on macOS, one browser page-load timeout |
| 48555363319 | `d98a6f9` | running at closeout | **passed** | fixes: `C=np.inf` for unpenalised models on all scikit-learn versions; the browser helper polls `document.readyState` and navigates again once |

**Causes worth recording:**
- **scikit-learn drift:** CI installs current versions, so the removal of `penalty` in 1.9
  surfaced there first. Local environments on Python 3.9 stop at scikit-learn 1.6, so they
  could not show it.
- **Page-load race:** the browser helper waited for the load event only after starting
  navigation, so on a fast page the event could fire before the wait began. Polling the
  page state removes the race.

## What else could move to GitHub Actions
Standard runners suit **functional and scientific equivalence**, not timing. Each candidate
reuses existing validation code:

| Candidate | Reuses | Feasibility on standard runners | Recommendation |
|---|---|---|---|
| 11 scientific benchmarks on Ubuntu and macOS | `python -m validation.runner`; benchmark tests | the OMOP R stack installs as Linux binaries (P3M; about 15–25 min); GiBleed through omock with its checksum | **done** (`validation.yml`) |
| PostgreSQL integration | `tests/db_backends.py`, `OMOPBRIDGE_POSTGRES_URL`; the digest-pinned `postgres:17` image | GitHub service containers on Ubuntu | **done**: integration tests on a service container. The benchmarks themselves still run on DuckDB; benchmarks on PostgreSQL remain open (workstation item 3a) |
| Notebook execution | `examples/*.ipynb`, the artefact scan | needs the OMOP stack and Jupyter | **done** |
| Clean environment restoration (workstation item 7) | `omopbridge.restore` with `validation/validation.lock.json` | Linux runners can compile; rebuilding about 110 packages takes long | **done** (`restore-linux`) |
| Sparse and incremental-learning demonstrations | `validation/demos/*.py` | small; scikit-learn and SciPy needed | **done** |
| More Python (3.10, 3.11, 3.13) and R (oldrel, devel) | `conversion.yml` matrix | cheap | yes, a few rows |
| Phase 5G performance acceptance, large CDM (1M/10M), memory scaling | `validation/performance.py` | shared, variable runners; 10M needs about 48 GB | **no**: keep on dedicated hardware with controlled conditions |

Implemented items are marked done. Python 3.10, 3.11 and 3.13 rows, R oldrel/devel and benchmarks on PostgreSQL remain proposals.
