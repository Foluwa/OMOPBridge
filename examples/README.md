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
| R packages | listed in each notebook's *Prerequisites* cell; never installed automatically | versions in the [validation report](validation-report.qmd) |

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

R packages used across the notebooks:

- **Data and connections:** omock, omopgenerics, CDMConnector, DBI, duckdb, dplyr,
  dbplyr. RPostgres is optional.
- **Analysis:** OmopSketch, CodelistGenerator, CohortConstructor, PatientProfiles, CohortCharacteristics,
  IncidencePrevalence, CohortSurvival, DrugUtilisation, TreatmentPatterns,
  OmopStudyBuilder.
- **Visualisation and reporting:** visOmopResults, ggplot2, gt, flextable, reactable,
  plotly, htmlwidgets.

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
| 01 | [Getting started](01_getting_started.ipynb) | importing R packages, function discovery, parameter introspection, metadata, calling R, converting to Python and pandas, errors and warnings | base R only |
| 02 | [Database connectivity](02_database_connectivity.ipynb) | in-memory omock, DuckDB and optional PostgreSQL behind one shared workflow; read/write schemas, lazy queries, SQL, explicit collection; your own tables and prefixes | GiBleed |
| 03 | [Database characterisation](03_database_characterisation.ipynb) | OmopSketch: snapshot, demographics, observation periods, clinical records, missing data, concept use, trends; gt tables, plots, widgets; empty results explained | GiBleed (DuckDB) |
| 04 | [Cohort design](04_cohort_design.ipynb) | CodelistGenerator, CDMConnector, CohortConstructor (eligible study populations step by step with `RObject.pipe`: age, prior observation, indication, exclusion, first eligible exposure; attrition), omopgenerics, PatientProfiles, CohortCharacteristics | GiBleed (DuckDB) |
| 05 | [Refining cohorts](05_refining_cohorts.ipynb) | CohortConstructor: treatment periods, follow-up, combining, stratifying and matching cohorts; immortal time | GiBleed (DuckDB) |
| 06 | [Checking phenotypes](06_checking_phenotypes.ipynb) | PhenotypeR: whether the database, codes, people and rates are what we expect | GiBleed (DuckDB) |
| 07 | [Patient information](07_patient_information.ipynb) | PatientProfiles: demographics, observation time, flags, counts, dates and days; time windows | GiBleed (DuckDB) |
| 08 | [Epidemiological analysis](08_epidemiological_analysis.ipynb) | IncidencePrevalence, CohortSurvival (including competing risks), DrugUtilisation (including stopping, restarting and switching), TreatmentPatterns | package synthetic data, GiBleed |
| 09 | [Visualisation and reporting](09_visualisation_and_reporting.ipynb) | ggplot2 from Python, visOmopResults tables (gt, flextable, reactable), plots, plotly widgets, exporting and importing results; collecting outputs with `OutputDirectory` (safe paths, manifest with widget assets) | mock results, GiBleed |
| 10 | [End-to-end research](10_end_to_end_research.ipynb) | a full study, from characterisation, codelists and cohorts to incidence, survival, export and OmopStudyBuilder scaffolding | GiBleed (DuckDB) |
| 11 | [Database-native analytics](11_database_native_analytics.ipynb) | `RObject.pipe`, `r.expr` value binding, SQL inspection, `compute()` into a write schema, DBI batches | GiBleed (DuckDB) |
| 12 | [Clinical prediction](12_clinical_prediction.ipynb) | cohorts and features in the database (CDMConnector, PatientProfiles); tidymodels and mlr3 models; a scikit-learn model on DBI batches; compared with native R. Needs scikit-learn (demonstration only) | GiBleed (DuckDB) |
| 13 | [Shiny applications](13_shiny_applications.ipynb) | `ShinyApp`: run existing R Shiny apps in their own R processes (URL, logs, errors, cleanup); OmopViewer static and dynamic, PhenotypeR Shiny Diagnostics, CohortDiagnostics Diagnostics Explorer; several apps side by side; local vs remote access | GiBleed (DuckDB) |
| 14 | [Advanced interoperability](14_advanced_interoperability.ipynb) | R installations, isolated environments, custom R packages, version requirements, lockfiles and restore, compatibility reports, CRAN/GitHub/r-universe/Bioconductor sources | temporary environment |
| 15 | [Independent R sessions](15_independent_r_sessions.ipynb) | `RSession`: a persistent R session in its own process; database-first analysis in it, explicit conversion, ownership, parallel sessions with `concurrent.futures`, logs, interruption and stopping | GiBleed (DuckDB) |

**Recommended order:** work through 01 to 10 as one path, from a first call to a complete
study. 11 to 15 are advanced topics to read when you need them. Notebooks were renumbered
in December 2026, so older documents may use the previous numbers.

## Data and database requirements

- **GiBleed:** a 2,694-person synthetic OMOP CDM. It comes with `omock`, or is
  downloaded once into omock's data folder (`OMOP_DATA_FOLDER`). The validation
  framework pins its checksum (`validation/datasets.py`).
- **Package synthetic data:** `mockIncidencePrevalence`, `mockMGUS2cdm`,
  `mockDrugUtilisation` and `mockSummarisedResult` are used where GiBleed has too few
  events for a meaningful analysis. Seeds are fixed in the notebooks.
- **DuckDB:** the default database, either in memory or as a temporary file. No server
  is needed.
- **PostgreSQL (optional, notebook 02):** set
  `OMOPBRIDGE_POSTGRES_URL=postgresql://user:pass@host:port/db` for a **disposable**
  database you control. The notebook creates and drops its own `omb_example_*`
  schemas. Credentials are passed to the driver through `PG*` variables and are never
  printed.
- **Network installs (optional, notebook 14):** set `OMOPBRIDGE_EXAMPLES_NETWORK=1`.
  Installs go only into a temporary isolated environment.

## Reports

| Document | Purpose | Render |
|---|---|---|
| [`benchmark.qmd`](benchmark.qmd) | **Exploratory demonstration:** native R and OMOPBridge side by side in one process (loading, tables, patient identity, a DuckDB workflow, IncidencePrevalence, illustrative timing) | `quarto render examples/benchmark.qmd --output-dir /tmp/omb-report` |
| [`validation-report.qmd`](validation-report.qmd) | **Formal equivalence evidence:** reads the machine-readable results of the validation framework (`validation/`), where native R and OMOPBridge run in separate processes | `python -m validation.runner`, then `quarto render examples/validation-report.qmd --output-dir /tmp/omb-report` |

Only the validation report is scientific equivalence evidence. Each claim in the
notebooks' *Validation status* sections links to its benchmark in
[`validation/benchmarks/`](../validation/benchmarks/). Areas that are not validated are
listed in [`validation/status.json`](../validation/status.json) and the
[Phase 5C record](../docs/phase5-plan.md#5c-record-verified-2026-12-04). Formal
performance and scalability benchmarking (Phase 5E) is complete. Its method is in
[ADR 0010](../docs/decisions/0010-performance-methodology.md), its results are in the
[5E record](../docs/phase5-plan.md#5e-record-verified-2026-12-05) and the validation
report, and the commands are in [`validation/README.md`](../validation/README.md).

## Current limitations

Some results look different from what a Python user might expect because they follow
R exactly: database counts as doubles, R integer vs double, results kept as R objects,
`...` keywords, lazy tables, package datasets, and dates far in the past. These are
explained, with the OMOPBridge code that handles each, in the main README:
[Behaviour that follows R](../README.md#behaviour-that-follows-r-common-surprises).


- **PostgreSQL** is supported but not validated (no disposable server configured).
- **Visual output:** plots, gt tables and widgets are validated by class and data,
  not by appearance (Phase 6).
- **Shiny and OmopViewer:** not yet integrated. Notebooks 03, 09 and 10 will get
  these sections in that phase.
- **Python machine learning:** converted results are ordinary pandas and NumPy
  objects, so scikit-learn, statsmodels and similar libraries can use them directly.
  OMOPBridge has no dedicated ML integration, and none is needed for this. Notebook 10
  stops at the feature table only to avoid an extra dependency.
- **TreatmentPatterns:** concept-based cohorts only. CIRCE definitions need CirceR,
  which needs Java. `counts_age` is not reproducible in native R itself.
- **OmopStudyBuilder:** only `initStudy` and `reviewStudy` are validated. Docker,
  GitHub and renv workflows are not run.
- **Bioconductor installs** need `BiocManager`, which isn't installed here.
- **Packages with compiled code** need a working R build toolchain to install from
  source.
- **R syntax without a Python equivalent yet** (generic improvements on the
  [roadmap](../docs/phase5-plan.md#future-generic-interoperability-improvements)):
  - `cdm$x <- value`: use `base["[[<-"](cdm, "x", value)`.
  - `+` between ggplot layers: use `base["+"](plot, layer)`.
  - An anonymous R function created with `r.eval("function(...) ...")` can't be
    called from Python yet; use package functions instead.

## Earlier examples

The earlier exploratory examples (a sample notebook, the universal loader script, the
OmopSketch and IncidencePrevalence notebooks, and `examples.qmd`) were consolidated
into these notebooks and `benchmark.qmd`, then removed (2026-12-05).
`sample.ipynb` and `universal_loader.py` remain in the Git history (commit `d36e68f`).
The others were never committed.
