# Roadmap

The current state of the work. Update this page as work progresses; the [archive](archive/README.md)
holds the historical phase plans.

## Completed

| Capability | Evidence |
|---|---|
| Loading any installed R package; calls, aliases, R help, metadata | test suite; `tests/test_universal.py` |
| Conversion contract (dates, NA, 64-bit integers, factors, data frames, NumPy, pandas) | [conversion-compatibility.md](validation/conversion-compatibility.md) |
| Installation from CRAN, archives, GitHub, GitLab, r-universe, Bioconductor, local; versions; environments | test suite (network tests on request) |
| Metadata schema 1.0, interface compatibility reports, lockfiles with exact restore | ADR 0007-0008; restore tested in CI |
| Equivalence with native R for 11 OMOP packages on DuckDB; PostgreSQL 17 for selected workflows | [validation/](validation/README.md) |
| Performance framework; measurements up to 1M synthetic persons on one machine | ADR 0010; `validation-results/performance` |
| Database-native analytics, DBI batches, write schemas | ADR 0012 |
| Output files, Shiny applications (OmopViewer, PhenotypeR, CohortDiagnostics) | phase 6-8 reports |
| Independent R sessions (`RSession`) | ADR 0014; Linux acceptance for `c819963` |
| Reliability corrections (structured errors, warnings, Ctrl-C, background threads, package loading) | Linux and macOS run `48866879158` on `3cedee2`: 762 and 744 passed, 0 failed |
| Eight example notebooks, NumPy docstrings, local documentation website | all notebooks ran in CI on `3cedee2` |

## Current: development testing

- Installation from GitHub in fresh environments: works on macOS (Python 3.9, 3.12, 3.13) and Linux
  (Python 3.10-3.13). Without R, installation fails on Linux because rpy2 is built against R.
- Google Colab: all 16 checks passed on 11 December 2026 (Python 3.13, R 4.6.2, rpy2 3.5.17).
- GitHub Codespace (Ubuntu 24.04, 2 CPUs): R installation, OMOP R packages built from source, edge cases.
- Uncommitted local corrections awaiting review: the `R_HOME` spelling given to R (it broke rpy2 3.5 on
  macOS); clearer errors when R cannot start; portable validation results and `make validate*`; the
  documentation reorganisation.
- Simpler installation (ADR 0015): `install_package("omock")` into a managed library, skipping what R
  already has, with Posit's ready-built packages on Linux. Tested on macOS; the Linux path needs a Colab run.
- Edge-case discovery. Known: activating an isolated `Environment` part-way through a session hides the
  R packages installed elsewhere (documented behaviour).

## Pending

- PostgreSQL: the remaining scientific benchmarks, and database edge cases (locks, permissions,
  interrupted operations).
- CohortDiagnostics generated in embedded R on Linux.
- Python 3.10, 3.11 and 3.13 in the full test suite (only short checks so far).
- More R packages beyond the validated set; a shortlist to be proposed first.
- Windows: untested.
- Installation documentation for Linux without ready-built R packages (system libraries, time).

## Deferred: needs a separate decision

- Publishing the website (GitHub Pages), choosing a licence, PyPI, release preparation.
- Formal large-scale performance and scalability experiments: 5M and 10M persons, the 64 GB workstation
  ([workstation-validation.md](validation/workstation-validation.md)).
- Phase 11, Composer readiness: confirming that OMOPComposer can be built on the public API alone, adding
  API only for a demonstrated gap.
- OMOPComposer integration.
- Python interchange beyond pandas and NumPy (sparse matrices without densifying, Arrow), only for a
  demonstrated need.

## Open decisions

Licence; supported Python, R and platform versions for a first release; managed R installation; production
hosting (an OMOPComposer concern).
