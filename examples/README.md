# OMOPBridge examples

These notebooks show OMOPBridge as a **Python interface to the established R and OMOP
analytical ecosystem**, not a reimplementation of it. Every estimate, table and plot is
produced by the original R package. OMOPBridge calls it and converts the results to
Python.

## Prerequisites and setup

| Requirement | Declared minimum | Formally tested |
|---|---|---|
| Python | ≥ 3.9 (`pyproject.toml`) | 3.9.6 |
| rpy2 | ≥ 3.5 (`pyproject.toml`) | 3.6.9 |
| pandas / NumPy (optional extra) | ≥ 2.0 / ≥ 1.21 | pandas 2.0.3 + NumPy 1.21.6 (minimum, locally and in CI), 2.3.3, and 3.1.2 (CI) |
| R | 4.x, same architecture as Python (`omopbridge doctor` checks this) | 4.5.2 |
| Platform | any platform rpy2 supports | macOS arm64 |
| R packages | listed below; never installed automatically | versions in the [validation report](validation-report.qmd) |

Combinations within the declared minimums should work but are not tested. You also
need Jupyter, or an editor that runs notebooks (VS Code, JupyterLab).

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[test]"
omopbridge doctor              # checks R, rpy2, architecture and library paths
```

rpy2 chooses its working mode automatically, falling back from API to ABI mode. Leave
`RPY2_CFFI_MODE` unset unless R fails to start and `omopbridge doctor` recommends
`RPY2_CFFI_MODE=ABI`. If you need it, set it before starting Jupyter. When rpy2 falls
back by itself, it prints `Error importing in API mode ... Trying to import in ABI mode`.
The message is harmless, but it includes your Python environment's path. Setting
`RPY2_CFFI_MODE=ABI` removes it.

R packages used across the notebooks: omock, omopgenerics, CDMConnector, DBI, duckdb, dplyr, dbplyr,
OmopSketch, CodelistGenerator, CohortConstructor, PatientProfiles, CohortCharacteristics,
IncidencePrevalence, visOmopResults, OmopViewer, ggplot2, gt, plotly, htmlwidgets and bit64.

## Running the notebooks

The committed outputs were produced in R's default **non-interactive** mode (see the main
README), with `DUCKDB_R_HOME` set to the usual `~/.duckdb`. Without it, duckdb prints a
one-time notice with your home folder's path when it stores extensions. Progress messages
from the cli package appear as stderr output; that is R's behaviour without a console.

Open a notebook with the `.venv` kernel, then **Restart kernel and run all**. Each
notebook is self-contained: it creates its own data or database connection and cleans
it up at the end. No notebook depends on another notebook.

Plots, tables, widgets and CSVs are written to `examples/outputs/<notebook>/`, which
git ignores. Temporary databases and environments go to the system temp folder and
are deleted at the end.

## Notebooks

| # | Notebook | What it covers | Data |
|---|---|---|---|
| 1 | [Getting started](01_getting_started.ipynb) | calling R packages, converting results, help, errors and warnings | base R only |
| 2 | [Working with databases](02_working_with_databases.ipynb) | connecting, queries that stay in the database, collecting, saved tables, batches | GiBleed |
| 3 | [Using OMOP R packages](03_using_omop_r_packages.ipynb) | six OMOP packages in one analysis | GiBleed |
| 4 | [Results, plots and Shiny apps](04_results_plots_shiny.ipynb) | tables, plots, interactive plots, exports, an OmopViewer app | GiBleed |
| 5 | [R and Python together](05_r_and_python_together.ipynb) | moving data between R and pandas; one model in both | GiBleed |
| 6 | [Environments and reproducibility](06_environments_reproducibility.ipynb) | private libraries, versions, lockfiles, checking an upgrade | temporary environment |
| 7 | [Independent R sessions](07_independent_r_sessions.ipynb) | `RSession`: separate processes, parallel work, stopping long calls | GiBleed |
| 8 | [Case study: antibiotic utilisation](08_case_study_antibiotics.ipynb) | a complete workflow, from codes to saved results | GiBleed |

Read them in order, or start anywhere. They replaced an earlier set of 15 in December 2026, which stays
in the Git history (commit `8797d17`); older documents use those numbers.

## Data and database requirements

- **GiBleed:** a 2,694-person synthetic OMOP CDM. It comes with `omock`, or is
  downloaded once into omock's data folder (`OMOP_DATA_FOLDER`). The validation
  framework pins its checksum (`validation/datasets.py`).
- **DuckDB:** the default database, either in memory or as a temporary file. No server
  is needed.
- **PostgreSQL (optional):** notebook 2 shows how to connect; it does not need a server.

## Reports

| Document | Purpose | Render |
|---|---|---|
| [`benchmark.qmd`](benchmark.qmd) | **Exploratory demonstration:** native R and OMOPBridge side by side in one process (loading, whole tables, a DuckDB workflow, antibiotic utilisation, errors and warnings, illustrative timing) | `quarto render examples/benchmark.qmd --output-dir /tmp/omb-report` |
| [`validation-report.qmd`](validation-report.qmd) | **Formal equivalence evidence:** reads the machine-readable results of the validation framework (`validation/`), where native R and OMOPBridge run in separate processes | `python -m validation.runner`, then `quarto render examples/validation-report.qmd --output-dir /tmp/omb-report` |

Only the validation report is scientific equivalence evidence. The benchmarks are in
[`validation/benchmarks/`](../validation/benchmarks/). Areas that are not validated are
listed in [`validation/status.json`](../validation/status.json) and the
[Phase 5C record](../docs/archive/phase5-plan.md#5c-record-verified-2026-12-04). Formal
performance and scalability benchmarking (Phase 5E) is complete. Its method is in
[ADR 0010](../docs/decisions/0010-performance-methodology.md), its results are in the
[5E record](../docs/archive/phase5-plan.md#5e-record-verified-2026-12-05) and the validation
report, and the commands are in [`validation/README.md`](../validation/README.md).

## Current limitations

Some results look different from what a Python user might expect because they follow
R exactly: database counts as doubles, R integer vs double, results kept as R objects,
`...` keywords, lazy tables, package datasets, and dates far in the past. These are
explained, with the OMOPBridge code that handles each, in the main README:
[Behaviour that follows R](../docs/user-guide.md#behaviour-that-follows-r-common-surprises).


- **PostgreSQL** is validated for selected workflows (see the main README), not in these notebooks.
- **Visual output:** plots, gt tables and widgets are validated by class and data,
  not by appearance (Phase 6).
- **Python machine learning:** converted results are ordinary pandas and NumPy objects, so any
  Python library can use them. OMOPBridge has no dedicated integration, and none is needed.
- **TreatmentPatterns:** concept-based cohorts only. CIRCE definitions need CirceR,
  which needs Java. `counts_age` is not reproducible in native R itself.
- **OmopStudyBuilder:** only `initStudy` and `reviewStudy` are validated. Docker,
  GitHub and renv workflows are not run.
- **Bioconductor installs** need `BiocManager`, which isn't installed here.
- **Packages with compiled code** need a working R build toolchain to install from
  source.
- **R syntax without a Python equivalent yet** (generic improvements on the
  [roadmap](../docs/archive/phase5-plan.md#future-generic-interoperability-improvements)):
  - `cdm$x <- value`: use `base["[[<-"](cdm, "x", value)`.
  - `+` between ggplot layers: use `base["+"](plot, layer)`.

## Earlier examples

The earlier exploratory examples (a sample notebook, the universal loader script, the
OmopSketch and IncidencePrevalence notebooks, and `examples.qmd`) were consolidated
into these notebooks and `benchmark.qmd`, then removed (2026-12-05).
`sample.ipynb` and `universal_loader.py` remain in the Git history (commit `d36e68f`).
The others were never committed.
