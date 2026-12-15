# OMOPBridge <img src="website/images/logo.svg" align="right" height="139" alt="OMOPBridge logo" />

OMOPBridge lets researchers use R packages from Python, including the packages for studies on the OMOP
Common Data Model. It runs the **original** R functions in your own R installation, so the results come
from the packages the research community already trusts and maintains. Nothing is rewritten in Python.

- **Any installed R package**, with no wrapper code: import it and call its functions.
- **R objects stay R objects** (models, cohorts, database tables) until you ask for Python values.
- **Databases stay databases**: queries run in the database, and only the results you collect reach
  Python.
- **Reproducible environments**: private R libraries, package versions and lockfiles.
- **Independent R sessions**, in their own processes, for long or parallel work.
- **Validated**: results are compared with native R for eleven OMOP analytical packages.

OMOPBridge is in active development. There is no stable release yet.

## Installation

Install **R first** ([CRAN](https://cran.r-project.org)): on Linux, installing OMOPBridge builds the
rpy2 bridge against R. Then install the development version from GitHub:

```bash
pip install "omopbridge[pandas] @ git+https://github.com/Foluwa/OMOPBridge.git"
omopbridge doctor        # checks that Python can find and start R
```

### Tested R and rpy2 versions

rpy2 3.6.7 and later need **R 4.5 or later**: they use R functions (such as `R_getVar`) that older R
does not have. `pip` does not check this. With an older R, install rpy2 3.5 first, then OMOPBridge:

```bash
pip install "rpy2<3.6"
pip install "omopbridge[pandas] @ git+https://github.com/Foluwa/OMOPBridge.git"
```

| R | rpy2 3.5.17 | rpy2 3.6.9 |
|---|---|---|
| 4.6.2 (Ubuntu 24.04, x86_64) | works | works |
| 4.5.2 (macOS arm64) | works (without its compiled buffer helper; see below) | works |
| 4.3.3 (Ubuntu 24.04's own R) | works | does not start: `R_getVar` missing |

Tested on 14–15 December 2026. Other combinations have not been tested. If R cannot start, the error
and `omopbridge doctor` name the cause: an R function missing for this rpy2, a shared library that
cannot be loaded, an R without its shared library, or an R and Python for different processors.

On macOS, rpy2 may print `Error importing in API mode ... Trying to import in ABI mode.` when its
ready-built module was compiled for another R version. This message comes from rpy2, which then
uses its ABI mode; OMOPBridge works the same in both modes.

For a study, pin a commit: `...OMOPBridge.git@<commit>`. Requirements: R 4 or later, Python 3.9 or
later; `[pandas]` adds pandas and NumPy for data frames.

### Without NumPy or pandas

NumPy and pandas are optional. Without them, `r.eval`, package functions, `RSession`, and conversion
of scalars, vectors, missing values (NA, NaN), infinities, signed zero, dates and integer64 all work,
and R objects can be kept and passed back to R. `convert="numpy"` and `convert="pandas"` need them,
and say what to install when they are missing. Choose what to install:

```bash
pip install "omopbridge @ git+https://github.com/Foluwa/OMOPBridge.git"                # core only
pip install "omopbridge[numpy] @ git+https://github.com/Foluwa/OMOPBridge.git"         # + NumPy
pip install "omopbridge[pandas] @ git+https://github.com/Foluwa/OMOPBridge.git"        # + pandas and NumPy
pip install "omopbridge[numpy,pandas] @ git+https://github.com/Foluwa/OMOPBridge.git"  # both extras
```

Some rpy2 builds (rpy2 3.5.17 on macOS in our tests) lack rpy2's compiled buffer helper and would
use NumPy to read R's memory. Without NumPy, OMOPBridge then reads the values one by one, with the
same exact results (checked byte for byte against R) but more slowly: in exploratory timings on
1 million values, about 2× slower for numbers, about 29× for integer64 and about 8× for long
character vectors; scalars are unaffected. Install NumPy for full speed with such builds. Tested
with rpy2 3.5.17 and 3.6.9 on macOS arm64 and Linux x86_64 only.

You do not need every OMOP R package. Base R works straight away; install the R packages you use:

```python
from omopbridge import install_package

install_package("omock")              # skipped if R already has it
```

Packages go into OMOPBridge's own library (`~/.omopbridge/library`), never into R's system library, and
`import_package` finds them. R searches your own library first, then OMOPBridge's, then R's
site and system libraries, so a copy you installed yourself wins over the managed one. For a study, use a private library instead (see *Reproducibility* below).

### R packages on Linux

On Linux, R normally builds packages from source, which can take an hour for the OMOP packages. Where it
can (Ubuntu, Debian and Red Hat-family releases), OMOPBridge installs from
[Posit Package Manager](https://packagemanager.posit.co), which distributes CRAN packages with ready-built
Linux copies. Limits:

- A new CRAN release can take a little time to reach Posit.
- Not every package has a ready-built copy; those are still built from source, and some need system
  libraries (for example `libcurl`, `libssl`, `libxml2`).

To install from CRAN itself, name it: `install_package("omock", repos="https://cloud.r-project.org")`.
Any repository you give always takes precedence. macOS and Windows already get ready-built packages from
CRAN and are unchanged.

Tested on macOS, Linux and Google Colab (where R is already installed). Windows has not been tested. The
[user guide](docs/user-guide.md#installation-and-configuration) covers Colab, compilers and system libraries, and choosing
an R installation.

## Quick start

```python
from omopbridge import import_package, r

stats = import_package("stats")
model = stats.lm(r.formula("dist ~ speed"), data=r.eval("cars"))
stats.coef(model).to_python()         # [-17.58, 3.93]

help(stats.lm)                        # R's own documentation
```

R function and argument names are kept: R's `t.test` is `stats.t_test` (or `stats["t.test"]`), and
`na.rm = TRUE` is `na_rm=True`.

## Working with OMOP databases

```python
from omopbridge import import_package, r

omock = import_package("omock")
dplyr = import_package("dplyr")
cohort_constructor = import_package("CohortConstructor")

cdm = omock.mockCdmFromDataset(datasetName="GiBleed", source="duckdb")   # synthetic data

people = dplyr.filter(cdm["person"], r.expr("year_of_birth >= 1950"))
counts = dplyr.count(people, r.expr("gender_concept_id"))
counts.is_lazy_table                  # True: still a query; nothing has been read
dplyr.collect(counts).to_pandas()     # run it, and bring back only the answer

sinusitis = cohort_constructor.conceptCohort(cdm, conceptSet={"viral_sinusitis": 40481087},
                                             name="sinusitis")
```

`r.expr` passes R code where R expects column names; `r.expr("year_of_birth >= !!year", year=1950)`
inserts a Python value safely. Large tables are never converted to pandas by accident:
`.to_pandas()` on a database table is refused until you `collect` it.

## Independent R sessions

```python
from omopbridge import RSession

omb = RSession()                      # R in its own process
dplyr = omb.import_package("dplyr")
...                                   # used exactly like the examples above
omb.stop()
```

Use a session to stop long work (`call_timeout=`), survive an R crash, run analyses at the same time, or
run R in the background. Objects stay in the session that made them.

## Reproducibility

```python
from omopbridge import Environment, lock

study = Environment("my-study")       # a private R library; your other R packages are untouched
study.install("CohortConstructor")
cohort_constructor = study.import_package("CohortConstructor")
lock(study, "study.lock.json")        # record exact versions and origins; restore() rebuilds them
```

## Documentation

- **Example notebooks**, each runnable on its own: [examples/](examples/README.md), from *Getting
  started* to a complete case study.
- **Website** with the full reference, built locally with `make docs` and opened with
  `make docs-preview` (once beforehand: `make docs-setup`, and install [Quarto](https://quarto.org)). It is
  not published yet. `make help` lists all commands.
- **User guide**: [docs/user-guide.md](docs/user-guide.md), the practical detail behind this page.
- **R packages' own documentation**: `help(dplyr.filter)` shows R's help for any function.
- Design decisions, architecture, roadmap and validation reports: [docs/](docs/README.md).

## Scientific validation

Native R and OMOPBridge run the same analyses in separate processes, on the same data and package
versions, and every result is compared: exact, equivalent within a stated tolerance, failed, or not
validated. Eleven OMOP packages are covered (CodelistGenerator, CohortCharacteristics,
CohortConstructor, CohortSurvival, DrugUtilisation, IncidencePrevalence, OmopSketch,
OmopStudyBuilder, PatientProfiles, TreatmentPatterns, visOmopResults), on DuckDB, with PostgreSQL for
selected workflows. Selected functions are tested, not every one.

```bash
make validate BENCHMARKS="cohort_constructor"   # or `make validate` for all
make validate-report
```

See [docs/validation/](docs/validation/README.md) for the method, [reproducing.md](docs/validation/reproducing.md) for
reproducing every result from a fresh checkout, and
[validation/status.json](validation/status.json) for what is **not** validated.

## Important limitations

- **One R per Python process**, with one version of each package. Use `RSession` for another R or another
  version.
- **R runs one call at a time.** Threads take turns. Pressing Ctrl-C while embedded R runs **in a
  background thread** can crash Python; use `RSession` for background work. Ctrl-C works on the main
  thread, but not in notebook cells that use `await`.
- **R packages are installed only when you ask** (`install_package`). On Linux, packages without a
  ready-built copy are built from source, which can be slow and need system libraries.
- **Java-based R packages** (DatabaseConnector, FeatureExtraction) cannot start Java inside embedded R on
  macOS; run them in R directly or on Linux ([ADR 0013](docs/decisions/0013-jvm-and-reticulate-boundaries.md)).
- **A session is not a security boundary**, and `ShinyApp` runs apps locally; it is not a deployment.
- **Some values stay R objects** (sparse matrices, durations, complex nested values). The
  [conversion table](docs/validation/conversion-compatibility.md) lists every case.
- **Untested:** Windows, databases other than DuckDB and PostgreSQL, real patient data, populations
  above one million people.

The [user guide](docs/user-guide.md#known-limitations) has the full list.

## Contributing and tests

Before changing anything, read [docs/AGENTS.md](docs/AGENTS.md): the project's principles, constraints and
approval rules, for people and coding agents alike.

```bash
git clone https://github.com/Foluwa/OMOPBridge && cd OMOPBridge
python -m venv .venv && source .venv/bin/activate
pip install -e ".[test]"
python -m pytest
```

Tests that need OMOP R packages, a database or the network skip with a reason when these are missing. How
to write documentation is in [docs/documentation-standard.md](docs/documentation-standard.md); current work is
in [docs/roadmap.md](docs/roadmap.md). Please report problems at
[GitHub issues](https://github.com/Foluwa/OMOPBridge/issues).

There is no licence yet.
