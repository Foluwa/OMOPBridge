# OMOPBridge user guide

Practical detail beyond the [README](../README.md). Each function's own documentation (`help()`, or the
website's reference) gives its parameters; the [example notebooks](../examples/) show it in use. How it works
inside is in [architecture.md](architecture.md).

## Installation and configuration

### What you need, in order

| | Needed? | Notes |
|---|---|---|
| **R** 4 or later (4.5 or later with rpy2 3.6.7+) | always, **before** installing OMOPBridge | On Linux, `pip` builds rpy2 against R, so installing without R fails (`rpy2 in API mode cannot be built without R`). Install R from [CRAN](https://cran.r-project.org) or your system's packages |
| **Python** 3.9 or later | always | same processor type as R (`omopbridge doctor` checks this) |
| **rpy2** | installed with OMOPBridge | the bridge between Python and R |
| **pandas, NumPy** | optional: `omopbridge[numpy]` (NumPy only) or `omopbridge[pandas]` (both) | for `.to_pandas()` and arrays; core install works without them |
| **R packages** you analyse with | install those you use | base R works without any. OMOPBridge never installs one unless asked: `install_package("omock")` (see *Installing R packages* below) |
| **Compilers and system libraries** | only to build R packages from source | e.g. `gcc`, `gfortran`, and libraries such as libcurl, libssl, libxml2. macOS and Windows get ready-built R packages from CRAN; on Linux OMOPBridge uses Posit Package Manager's ready-built packages where they exist |

### Installing the development version from GitHub

```bash
pip install "omopbridge[pandas] @ git+https://github.com/Foluwa/OMOPBridge.git"
omopbridge doctor
```

For a fixed version, name a commit (recommended for a study):

```bash
pip install "omopbridge[pandas] @ git+https://github.com/Foluwa/OMOPBridge.git@3cedee2"
```

Both were tested on 11 December 2026 in fresh environments outside the repository, on macOS (Python 3.9,
3.12, 3.13) and Linux (Python 3.10-3.13, R 4.6.2). These were short checks (R calls, conversion,
warnings, errors, environments, `RSession`), not the full test suite.

For working on OMOPBridge itself, clone the repository and use `pip install -e ".[test]"`.

### Google Colab

A test on 11 December 2026 (Python 3.13.18, R 4.6.2, rpy2 3.5.17 already installed) needed **no set-up**
beyond the `pip` line above (`%pip install ...` in a cell). All 16 checks passed: R calls, conversion (exact
64-bit integers, missing dates, factors), installing R packages, an OMOP database in DuckDB, cohorts, a
plot, `RSession` and its time limit, errors and warnings. Colab changes its image regularly, so this may
not hold for later versions.

Notes from that test:

- Install R packages with `install_package(...)`. In Colab (Ubuntu), it uses Posit Package Manager's
  ready-built packages, as described under *Installing R packages*. That test set Posit up by hand in R;
  `install_package` has done it since 11 December 2026, which has not yet been re-tested in Colab.
- `renv` is not installed, so `lock` and `restore` need `install.packages("renv")` first.
- When R starts, rpy2 3.5 warns that R redefined `LD_LIBRARY_PATH` and `PWD`. This is harmless.

### Without R (not recommended)

`RPY2_CFFI_MODE=ABI pip install ...` installs without R. OMOPBridge then imports, `omopbridge doctor`
reports that no R installation was found, and the first R call raises `RuntimeUnavailableError`.

### Requirements and settings in detail


- R ≥ 4.x on `PATH` (or `R_HOME` set). Validated with R 4.5.2 on macOS arm64, and in CI
  with R 4.6.2 on Ubuntu (x86_64) and macOS (arm64): all 11 scientific benchmarks, PostgreSQL
  17 integration, the example notebooks of the time, and a clean restoration of the validation lockfile on R 4.5.2
  (`docs/validation/ci-validation.md`).
- Python ≥ 3.9 and rpy2 ≥ 3.5. rpy2 3.6.7 and later need R 4.5 or later; with an older R use
  `rpy2<3.6` (see *Tested R and rpy2 versions* in the README). Validated with Python 3.9.6 and rpy2 3.6.9 locally; in CI
  with Python 3.12 (rpy2 3.6.9) and the minimum configuration (Python 3.9, rpy2 3.5.17).
- Optional: `numpy` (≥ 1.21) and `pandas` (≥ 2.0), needed only for `convert="numpy"` and
  `convert="pandas"`. Scalars, vectors, missing values, dates and integer64 convert without them;
  with an rpy2 build that lacks its compiled buffer helper this uses a slower, exact path (see
  *Without NumPy or pandas* in the README).
  Tested at the minimum (pandas 2.0.3, NumPy 1.21.6), with pandas 2.3.3, and in CI with
  pandas 3.1.2. pandas 1.x is not supported: dates outside 1677–2262 need pandas 2's
  non-nanosecond resolution. `bit64` (R) for arithmetic on integer64 values.
- Optional R tooling for installation: `remotes` (specific versions, GitHub/GitLab,
  dependency resolution for local sources), `pak` (alternative backend), `BiocManager`
  (Bioconductor). None of them is required for already-installed packages.

```bash
python -m pip install -e ".[test]"
omopbridge doctor                # or: python -m omopbridge doctor [--json] [--r-home DIR] [--network]
```

**`RPY2_CFFI_MODE`.** Leave it unset: rpy2 tries its API mode and falls back to ABI mode
by itself. Set `RPY2_CFFI_MODE=ABI` before starting Python only if R fails to start and
`omopbridge doctor` recommends it. When rpy2 falls back by itself, it prints a harmless
"Error importing in API mode" note that includes your environment's path; setting the
variable removes it. This is the canonical guidance; the other documents refer here.

**Linux: `LD_LIBRARY_PATH`.** rpy2's ABI mode loads `libR.so` at run time. When R is installed
outside the system library folders (for example under `/opt/R`, as in CI images or rig), R's
own packages then fail with `libR.so: cannot open shared object file`. Add R's library folder
before starting Python:

```bash
export LD_LIBRARY_PATH="$(R RHOME)/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
```

`omopbridge doctor` suggests this on Linux when R does not start. The CI workflows set it the
same way.

More generally, native `R`/`Rscript` sources R's `etc/ldpaths` at start-up, which also adds
the JVM's library folder for rJava (after `R CMD javareconf`). Embedded R bypasses that
script, so on Linux rJava fails with `.onLoad failed` unless the same path is added before
Python starts. **Append** it rather than replacing `LD_LIBRARY_PATH`: `ldpaths` lists system
library folders that may contain a different `libpython`, which would break a Python that
links its own (seen in CI):

```bash
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:+$LD_LIBRARY_PATH:}$(R_HOME=$(R RHOME) sh -c 'LD_LIBRARY_PATH=; . "$R_HOME/etc/ldpaths"; echo "$LD_LIBRARY_PATH"')"
```

`omopbridge doctor` checks Python, rpy2, the R installations it can find, the selected R
and whether its architecture matches Python, library paths, R installer tooling, a real
C compile-and-link probe, git/make, and that rpy2 can start R. It prints a fix for each
problem and exits with code 1 on errors.

**R console output.** R's `message()`, warnings and `cat()` output (for example,
package progress messages) are written verbatim to Python's `sys.stderr` and
`sys.stdout`. They are not suppressed, and rpy2's "R callback write-console:"
logging prefix is not added. To get rpy2's default handling back, set
`OMOPBRIDGE_R_CONSOLE=rpy2` or call `configure().set_console("rpy2")`.


### Selecting R and handling version conflicts

```python
import omopbridge
omopbridge.find_r_installations()                 # discovered R homes, versions and architectures
omopbridge.configure(r_version=">= 4.4")          # or r_home="/opt/R/4.4.1/lib/R"; before R starts
omopbridge.configure(environment=Environment("study", r_version="4.5"))
```

The R selection is checked in a subprocess before rpy2 starts R. A request for a missing R
version or a wrong architecture raises `RuntimeSelectionError`, and R is not started. Once
R is running it cannot be switched: a different `r_home`/`r_version` raises
`RuntimeStateError`. Requesting a package version different from one already loaded
raises `VersionConflictError`. In both cases, run the other R or package version in a
separate Python process (for example its own `Environment`).

### Interactive and non-interactive execution

OMOPBridge initialises R in **non-interactive mode by default**, consistent with the behaviour
of `Rscript`. This makes it suitable for automated analytical workflows, Jupyter notebooks,
scheduled jobs and backend applications where no user may be available to respond to R
prompts: an unattended study must never stop and wait, silently, for an answer nobody will
give. Some packages also print differently without a console (for example, cli progress
messages go to stderr), which is R's own behaviour. A real example: in an interactive
session, recent duckdb versions **ask for consent** before creating `~/.duckdb`, but
non-interactively they choose a location and print a one-time notice instead. Configure it
with duckdb's own `DUCKDB_R_HOME` environment variable or `duckdb.home` option.

#### Default behaviour

No additional configuration is required:

```python
from omopbridge import import_package

dplyr = import_package("dplyr")
```

When an R operation requires interactive input, its original non-interactive behaviour is
preserved. OMOPBridge adds guidance to the error where possible (when R's message means
"input was needed") without replacing the original R message (`r_message`) or condition
classes (`r_classes`).

#### Handling interactive operations

| R operation | Non-interactive behaviour |
|---|---|
| `menu()` | Raises an error |
| `readline()` | Returns an empty string |
| `askYesNo()` | Returns its specified or effective `default` |
| `rlang::check_installed()` | Raises an error reporting the missing required packages |
| `install.packages()` without a configured repository | Raises a configuration error |
| `ggsave()` with a missing output directory | Raises an error unless directory creation is enabled (`create.dir`) |

OMOPBridge does not automatically accept arbitrary confirmation prompts or override native R
behaviour.

#### Preparing unattended workflows

Explicitly configure operations that might otherwise require interactive confirmation.

For example, allow ggplot2 to create a missing output directory. OMOPBridge maps the Python
keyword `create_dir` to R's `create.dir`:

```python
ggplot2.ggsave(
    filename="results/plots/survival.png",
    plot=plot,
    create_dir=True
)
```

Alternatively, prepare the required directory before execution:

```python
from pathlib import Path

Path("results/plots").mkdir(parents=True, exist_ok=True)
```

Missing required R dependencies can be installed through OMOPBridge's existing installation
policies. Installation needs a target library, such as an active Environment or `lib=`;
OMOPBridge never installs into R's default libraries implicitly:

```python
from omopbridge import Environment, import_package

cohort_constructor = import_package("CohortConstructor", install="if_missing",
                                    environment=Environment("study"))
```

For R functions that expose confirmation, overwrite or directory-creation arguments, specify
the intended behaviour explicitly. For example, R's `file.copy` keeps an existing target only
when told to (`from` is a Python keyword, so it is written `from_`):

```python
base = import_package("base")
base.file_copy(from_="draft.csv", to="results/final.csv", overwrite=False)   # False if it exists
```

#### Native R confirmation defaults

Non-interactive execution does not necessarily mean that every confirmation is rejected. For
example, R's `askYesNo()` returns its specified or effective default in a non-interactive
session:

```r
askYesNo("Continue?", default = TRUE)
# TRUE

askYesNo("Continue?", default = FALSE)
# FALSE
```

This is native R behaviour, not an automatic response supplied by OMOPBridge. Configure
confirmation defaults explicitly when they affect important operations, such as overwriting
files or modifying analytical environments.

#### Enabling interactive execution

Interactive R execution can be explicitly enabled when required:

```python
from omopbridge import configure, import_package

configure(interactive=True)

utils = import_package("utils")
```

This configuration must be applied before OMOPBridge initialises the R runtime, that is,
before the first OMOPBridge call that starts R. Once R has started, its interactive mode
cannot be switched through OMOPBridge, and attempting to change it raises
`RuntimeStateError`.

If R was initialised externally (for example by plain rpy2), OMOPBridge preserves and reports
the existing mode (`configure().interactive`) rather than attempting to override it. A
conflicting request produces a warning.

#### Limitations

Non-interactive execution prevents common R prompts from blocking unattended workflows, but it
does not guarantee that arbitrary R code cannot hang, crash, or go ahead using a potentially
destructive native default (such as an overwrite or a confirmation that defaults to TRUE).
Package-specific behaviour, native runtime crashes, external processes and long-running
operations may still require additional safeguards; `import_package(..., verify=True)` can
detect crashes, timeouts and shutdown hangs while *loading* a package.

OMOPBridge preserves original R semantics and provides actionable diagnostics where possible.
Study-level checkpointing, retries, notifications, execution timeouts and recovery belong to
the calling application (for OMOPBridge's own roadmap, OMOPComposer).

## Core interoperability



```python
from omopbridge import import_package, r
import pandas as pd

stats = import_package("stats")
test = stats.t_test(x=[23, 25, 28, 30], y=[20, 22, 24, 26])   # R t.test
print(test)                                                     # R's own print output
test["p.value"].to_python()                                     # 0.1356...

df = pd.DataFrame({"age": [25, 35, 45, 55], "weight": [65, 72, 80, 85]})
model = stats.lm(formula=r.formula("weight ~ age"), data=df)    # native 'lm' object
stats.coef(model).to_python()                                   # [48.3, 0.68]
stats.predict(model, newdata=pd.DataFrame({"age": [60]}))       # model passed back to R

stats.list_functions(); stats.describe("sd"); help(stats.sd)    # discovery, metadata, Rd help
stats["t.test"]                                                  # exact R name
import_package("mypkg", lib_loc=["/path/to/library"])           # any installed package
```

The plan's universal-loader acceptance contract is covered by `tests/test_universal.py`. For a
guided tour, start with [`examples/01_getting_started.ipynb`](../examples/README.md).

### Names and arguments
- `pkg.fn` resolves an exact export or its unique snake_case alias (`t.test` → `t_test`,
  `as.data.frame` → `as_data_frame`, `readRDS` → `read_rds`). If an alias matches several
  exports, `AmbiguousNameError` is raised and you must use the exact name. `pkg["exact.name"]`
  accepts only exact names. Attributes of the proxy itself (`name`, `version`, `describe`,
  …) take precedence, so use `pkg["version"]` for an R export with the same name.
- Keyword arguments can be exact R names, unique aliases (`na_rm` → `na.rm`, including
  arguments of S3 methods such as `t.test.default`'s `conf.level`), or `**{"exact.name": v}`.
  Unknown keywords raise `ArgumentError` unless the function has `...`.
- An omitted argument stays omitted, so R evaluates its default lazily. `r.missing` leaves a
  positional gap (`f(1, r.missing, 3)` is R `f(1, , 3)`). `None` is R `NULL`.
- `r.expr("x > 1")` splices unevaluated R code into a call for non-standard/tidy evaluation:
  `dplyr.filter(df, r.expr("x > 1"))`. `r.eval(code)` evaluates R code. Both execute R code,
  so use them only with trusted input.
- `fn.invoke(args, kwargs, convert="preserve" | "native" | "numpy" | "pandas")` sets
  execution options without colliding with R argument names.
- R errors raise `RExecutionError` and keep the original message, call and condition
  classes. R warnings become Python `RWarning`s,
  from package calls and `r.eval` alike, when the call ends. R's own `options(warn = )` still decides:
  `-1` hides them and `2` makes them errors. Warnings while a package loads do not follow it yet.

### Running whole scripts or native R in a separate process
OMOPBridge has no job-execution API: a complete study script is an ordinary Python
program. Select R and the library **inside the script**, write results to an explicit
folder, and run it in its own process:

```python
# study.py
from omopbridge import Environment, OutputDirectory, configure, import_package
configure(environment=Environment("study-2026"))
out = OutputDirectory("results/run-01", create=True)
...   # analysis; write files with out.path("table.csv") and similar
```

`subprocess.run(..., timeout=...)` kills **only the direct child** when the timeout
expires. Processes that child started, such as a JVM or `Rscript`, keep running, and with
captured output `run` can even wait for them. To stop the whole process tree, start the
script in its own process group and signal the group (POSIX):

```python
import os, signal, subprocess, sys

with open("study.log", "wb") as log:                       # a file, not a pipe: no deadlock
    proc = subprocess.Popen([sys.executable, "study.py"], stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        proc.wait(timeout=6 * 3600)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGTERM)                 # the script and its descendants
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
print("exit code:", proc.returncode)                        # negative: ended by that signal
```

A descendant that starts its own session (`setsid`) leaves the group and is not reached.
Containers or a scheduler are the right tools for anything stronger: resource limits,
retries, queues or multiple users. OMOPComposer will use those, not OMOPBridge.

**Native R** works the same way: run `Rscript script.R` with the R installation and library
of an `Environment`, for example with `env.r.home` (its `bin/Rscript`) and
`R_LIBS=str(env.library)`. Exchange data through files or a database. This is the
documented route for Java-based packages on macOS arm64 (ADR 0013). `validation/demos/cohortdiagnostics_results.R`
generates CohortDiagnostics results this way. OMOPBridge adds nothing for a purely R
script, so it provides no wrapper for one.

## R objects and conversion

### Conversion
Python → R: `None`→`NULL`, scalars→length-one vectors, homogeneous lists→typed vectors,
mixed lists→lists, `dict`→named list, `date`/`datetime`→`Date`/`POSIXct` (naive datetimes
are UTC), NumPy arrays→vectors/matrices, pandas DataFrame/Series→`data.frame`/vector
(missing values→NA). Python integers outside R's exact range are rejected, never rounded.
Use `r.vector(values, "integer64")` for exact 64-bit integers, and
`r.vector(values, kind)` / `r.na(kind)` for typed vectors and typed NA.

Exactness rules for text, numbers and timestamps:
- NumPy byte strings (`S` dtype) are decoded as strict UTF-8; invalid bytes raise
  `ConversionError`. Python `bytes` objects are not converted.
- Strings containing a NUL character raise `ConversionError` (R would silently truncate
  them).
- Numbers a double cannot hold exactly, such as `Fraction(1, 3)` or a wider
  `longdouble`, raise `ConversionError` instead of being rounded.
- R POSIXct is a double (about 0.24 µs resolution at current dates). NumPy and pandas
  timestamps become the nearest double; finer units are no longer truncated to µs.
- R → pandas/NumPy gives the exact value of the R double, to the nanosecond, within
  1677–2262 (µs outside), and converting that back gives the identical double. This is an
  exact round trip of the **R double**, not preservation of an arbitrary original
  nanosecond timestamp: a pandas/NumPy value that falls between two doubles comes back as
  the nearest one.
- R → Python `datetime` rounds to the nearest µs, because Python's `datetime` resolution
  is µs.
- Fractional R Dates are floored, as R's own `format()` does.

Missing values and representation limits that remain by design:
- NumPy and pandas `float64` hold no NA: R `NA_real_` and `NaN` both become `NaN`. The
  native converter keeps them apart (`None` / `nan`).
- NumPy complex arrays have no NA: complex NA becomes `nan+nanj`.
- NumPy integer, logical and integer64 arrays cannot hold NA: conversion raises; use the
  pandas converter (nullable `Int32`, `boolean`, `Int64`).
- A Python list that contains `None` is heterogeneous and becomes an R list. Use
  `r.vector(values, kind)`, `r.na(kind)` or a nullable pandas Series for typed NA.
- pandas has no date dtype: a `Date` column returns from pandas to R as POSIXct at UTC
  midnight. Convert it explicitly with `series.dt.date` (Python `date` objects become
  `Date`). Midnight timestamps are never guessed to be dates.
- Character vectors marked with R's `"bytes"` encoding cannot be translated to text.
  Explicit conversion raises `ConversionError`, and automatic return values stay
  `RObject` (until 5G.2 they aborted the process). Convert them in R first (`iconv()`,
  `Encoding<-`).
- difftime: explicit conversion raises `ConversionError` rather than returning numbers
  without their units. Keep the `RObject` (`obj.attr("units")`), or convert in R, for example
  `base.as_numeric(x, units="secs")`. A difftime nested in a list or data frame stays an
  `RObject`.
- POSIXlt converts to its components (`sec`, `min`, `hour`, ...). For timestamps, call
  `base["as.POSIXct"](x)` first.
- Classed objects: automatic conversion always keeps them as `RObject`. Explicit
  `to_python()` of a top-level classed list (an S3 object such as an `htest`) returns a dict
  without the class, by design. Classed values nested inside it stay `RObject`.
- Every tested conversion, with its status, guarantees and test, is listed in
  [docs/validation/conversion-compatibility.md](validation/conversion-compatibility.md), generated from the
  executable contract in `tests/conversion_contract.py`.

R → Python: call results that are plain, NA-free, attribute-free vectors become Python
values. Everything else stays an `RObject`. `obj.to_python()` converts explicitly:
`native` (NA→`None`, NaN stays `nan`, exact integer64, dates, aware datetimes),
`numpy` or `pandas` (nullable dtypes, categoricals, time zones, row-name index;
`to_pandas(nullable=True)` always uses `Int32`/`boolean` for R integer/logical columns,
for schemas that do not depend on missing values). Custom
rules can be added with `register_converter`. The full policy is in
[ADR 0002](decisions/0002-conversion-policy.md).

`RObject` exposes `classes`, `r_class`, `typeof`, `names`, `dim`, `attr()`, `slot()`,
`obj["name"]` / `obj[i]` (0-based) element access, `len()`, `str()` (R's printed form),
`np.asarray(obj)`, and `native` (the backend's own object; under rpy2, the rpy2 object).
An `RObject` holding an R function (a closure, builtin or special, including R6 methods and
constructors) is callable like a package function: `learner["train"](task)`,
`generator["new"](...)`, or `obj.invoke(args, kwargs, convert="preserve")`. It uses the same
argument conversion, error and warning handling, and result conversion. The
older `rpy2` property is kept as an alias. Both are escape hatches: their type is
backend-specific and outside OMOPBridge's API stability guarantees, and they are not
covered by OMOPBridge's locking.

**Architecture.** OMOPBridge reaches R only through its own internal backend contract
(`omopbridge/backend.py`, [ADR 0011](decisions/0011-backend-contract.md)).
`omopbridge/_rpy2_backend.py` is the only module that imports rpy2; the conversion
policy, the R helpers, the runtime lock and ownership rules are OMOPBridge's own. rpy2 is
the only production backend.

### Data frames, tibbles and lazy tables

`obj.to_python()` converts a data frame to `{column: list}`, which is the default
`native` converter. `obj.to_pandas()` returns a pandas DataFrame for any in-memory R
data frame, including tibbles and subclasses such as `omop_table`, `cohort_table` and
`summarised_result`. Lazy database tables (`obj.is_lazy_table`, e.g. dbplyr or
CDMConnector) are never collected implicitly. Summarise them in the database, then
collect explicitly: `dplyr.collect(dplyr.count(tbl)).to_pandas()`. Phase 5 validation
status and plan: [docs/archive/phase5-plan.md](archive/phase5-plan.md).

## R package management

### Installing R packages

```python
from omopbridge import install_package

install_package("omock")                                   # into the managed library
install_package("omock", version=">= 0.5")                 # a version constraint
install_package("omock", repos="https://cloud.r-project.org")   # CRAN itself, on Linux too
```

Without `lib=` or `environment=`, and with no Environment active:

- **Where:** OMOPBridge's managed library, `~/.omopbridge/library/R-<version>-<processor>` (moved with
  `OMOPBRIDGE_HOME`). Never R's system library, never your own R library.
- **Skipped when present:** if R can already load the package from any of its libraries, in a version that
  meets `version=`, nothing is installed and the result's `status` is `"already-installed"`. Nothing is
  upgraded unless `update=True`.
- **Imports find it:** when R starts without an Environment, the managed library is added to R's search
  path after your own libraries and before R's site and system libraries. A copy you installed
  yourself therefore wins over the managed one, and the managed one wins over the site and system copies.
- **Recorded:** the version, source and repository of every installation are written beside it, as for
  Environments.

With `lib=` or `environment=` (or an active Environment), everything is as before: the package goes into
that library even if R has it elsewhere, so an Environment lists everything its lockfile needs.

**Linux.** With no repository given, OMOPBridge uses Posit Package Manager's CRAN repository for Ubuntu
(focal, jammy, noble), Debian (bullseye, bookworm) and Red Hat-family releases 8 and 9. The installer tells
Posit its R version and platform, and Posit sends a ready-built package when one matches, the source
otherwise. Other Linux releases, macOS and Windows use CRAN as before. A newly released CRAN version can
take a little time to reach Posit; name CRAN (`repos="https://cloud.r-project.org"`) when you need it at
once. Lockfiles record the repository used, and `restore` uses the repositories in the lockfile.

### Installing packages, versions and environments

Installation is always explicit. It runs in a separate R process using R's own tools,
and writes only to a library you name. R's system library is refused. A package already
in that library is replaced only with `update=True`, and dependencies that are already
installed are never upgraded.

```python
from omopbridge import Environment, install_package, import_package

env = Environment("study")                      # ~/.omopbridge/environments/study (OMOPBRIDGE_HOME)
env.install("CDMConnector", version="2.8.1")    # exact archived CRAN version (remotes/pak)
env.install("praise", source="github", repository="rladies/praise", ref="v1.0.0")
env.install(source="local", path="/projects/MyPackage")           # directory or .tar.gz
env.install("brio", source="r-universe", repository="r-lib")
env.install("BiocVersion", source="bioconductor")
env.install("pkg", source="repository", repos=["https://my.repo/cran"])
install_package("osmapiR", source="gitlab", repository="jmaspons/osmapir", lib="/tmp/lib")
env.install("mypkg", source="git", repository="https://git.example.org/mypkg.git", ref="<commit>")

cdm_connector = import_package("CDMConnector", environment=env, version=">= 2.8, < 3")
# or, installing on demand into the environment if no satisfying copy exists:
# cdm_connector = import_package("CDMConnector", environment=env, version="2.8.1", install=True)
```

- Sources: `cran` (default), `repository` (custom CRAN-like `repos`), `r-universe`,
  `github` / `gitlab` (`repository="owner/repo"`, `ref` = branch, tag or commit, `subdir`,
  `host`), `git` (any Git URL, `ref`, `subdir`; package `name` required), `bioconductor`,
  and `local` (source directory or archive).
- Provenance: an installed copy is reused only if it matches the requested *origin*, not
  just the version. Git requests must match the repository and commit. Local requests must
  match the sha256 of the source the copy was built from. Otherwise `PackageInstallError`
  asks for `update=True`. `import_package("pkg", ref="<sha>", lib_loc=[...])` checks the
  same way. OMOPBridge records each installation in `<library>/.omopbridge-provenance.json`.
- Versions: exact (`"2.8.1"`) or R-style constraints (`">= 2.8, < 3"`). A version is checked
  before loading, local sources are checked before installing, and results are verified
  after installing. A mismatch raises `PackageVersionError` showing which versions were
  found where. Git installs record the resolved commit in `InstallResult.remote["remote_sha"]`.
- `import_package(..., install=)`: `False`/`"never"` (default), `True`/`"if_missing"`
  (install only when no installed copy satisfies the request), or `"update"`.
- Environments: the library lives at `<path>/library/R-<major.minor>-<arch>`.
  `isolated=True` (default) hides your user library, so dependencies are installed into
  the environment. `env.installed()`, `env.info()` and `Environment.list()` inspect them.
- Credentials: R reads `GITHUB_PAT`/`GITLAB_PAT` or gitcreds itself. Tokens never pass
  through Python and are redacted from logs. Use `auth="none"` to install public
  repositories anonymously, for example when a configured token is invalid.
- Backends: `backend="auto"` picks utils, remotes, pak or BiocManager as described in
  [ADR 0006](decisions/0006-package-acquisition-and-runtime-selection.md). A specific
  backend can be forced.

**Dependency checks before loading.** `import_package()` checks the requested package's
required dependencies before loading it: recursive `Depends`/`Imports`, their version
constraints, and the required R version. It reads the installed DESCRIPTION files.
- **Missing or too old:** it raises `PackageDependencyError` (an `ImportError`). The error
  names each failing dependency, its dependency path (`dA -> dB -> dC`), the installed and
  required versions, and a resolution.
- **Installing:** with `install=True` and an Environment, missing *required* dependencies are
  installed with the same installer. Installed packages are never upgraded implicitly, and
  a library restored from a lockfile is never changed.
- **Optional and build-time:** missing `Suggests` and `LinkingTo` packages never block loading.
  `pkg.package_info()["dependencies"]` lists them.
- **System requirements:** `SystemRequirements` are reported verbatim with the status
  `"unknown"` (`package_info()["dependencies"]["system_requirement_status"]`). OMOPBridge has no
  reliable general check, so it never reports one as satisfied, and never as missing either
  unless a check establishes that.
- **Load failures:** a failed load raises `PackageLoadError` with the original R message,
  `r_classes`, the confirmed cause when R names one, and declared system requirements as
  *unverified* suspected causes. R warnings are `RWarning` instances with `r_classes`.
- **Caching:** successful checks are cached until something on the search path changes: a
  library directory, the DESCRIPTION file of any package in the closure (in-place upgrades),
  the search path itself (another Environment) or the R version.
- **Restored libraries:** `import_package(..., install=...)` never installs into a library
  restored from a lockfile, neither the package nor its dependencies.
- **Loaded namespaces:** the check describes what is installed. A package (or dependency)
  already loaded in this R session stays at its loaded version: R cannot unload and reload
  most namespaces safely. After installing or upgrading packages that are already loaded,
  start a **fresh Python process** (a fresh embedded R) to use the new versions. A conflict
  with an already-loaded version is reported as such.

Measured cost on this Mac:
- 30–160 ms the first time a package that isn't loaded yet is imported;
- under 1 ms when cached;
- unchanged (about 5 ms) for repeat imports.

**Verified imports (optional).** `import_package("pkg", verify=True)` first loads the package
in a fresh, isolated OMOPBridge process: same R, Environment and libraries, with stdin closed.
- **Outcome:** only if that succeeds is the package loaded into your session. Otherwise
  `PackageVerificationError` says what happened (`.outcome`):
  - `"error"`: an ordinary R error;
  - `"crashed"`: killed by a signal, e.g. a native crash, which would also have killed your process;
  - `"timeout"`;
  - `"shutdown_hang"`: the package loaded, but the process could not exit.
- **Smoke test:** pass R code to run after loading, e.g. `verify="rJava::.jinit()"`, or
  `verify={"smoke": ..., "timeout": 300, "shutdown_timeout": 30}`.
- **Diagnostics:** crash reports such as JVM `hs_err_pid*.log` are summarised in the error,
  and output is redacted.
- **Cost:** ordinary imports never start a subprocess. A verified import costs one extra R
  start, a few seconds, and is remembered until the package's dependency closure changes.
- **Command line:** `omopbridge doctor --package rJava --environment feasibility --not-isolated
  --smoke "rJava::.jinit()"` reports the same probe together with the dependency check and the
  declared system requirements.

A pass means the package **loads** (and the smoke test runs) in this environment. It does not
mean every function is safe or scientifically validated. On macOS arm64, for example, rJava
*loads* in embedded R but `.jinit()` crashes the JVM, and reticulate works but hangs at
shutdown (`docs/validation/reports/analytical-feasibility-stage2.md`).

**Java-based OHDSI packages and reticulate (validated on Linux, 2026-12-09).** On Linux, rJava,
SqlRender, DatabaseConnector, FeatureExtraction and PatientLevelPrediction's R models work
through OMOPBridge with results equal to native R on the same machine. This needs the
`LD_LIBRARY_PATH` setting above. On macOS arm64 the JVM cannot start inside embedded R.
**reticulate is not supported in embedded R on either platform.** It works during a session
but the process cannot exit, and PatientLevelPrediction's Python classifiers did not finish
through it. Run those in native R, or use the Python libraries directly from Python. Details:
`docs/validation/reports/linux-experiment-8a.md`.

**Package reliability: what is and is not covered.**
- External system requirements (Java, shared libraries, compilers, Python) cannot generally be
  checked; they are reported as declared, with status `"unknown"`.
- A package that loads (verified or not) may still fail, crash or hang in a particular
  function; loading is not functional or scientific validation.
- `verify=` protects this process only during the probe. Later R calls run in this process as
  usual; put risky work in a separate process.
- Non-interactive execution stops prompts from blocking, but it cannot make every R function
  safe to run unattended (see [Interactive and non-interactive execution](#interactive-and-non-interactive-execution)).

### Metadata for applications

```python
cdm_connector = import_package("CDMConnector")
meta = cdm_connector.function_metadata("generateConceptCohortSet")   # schema 1.0
cdm_connector.export_metadata("CDMConnector.json")                   # package + every function

from omopbridge import validate_arguments, annotate
validate_arguments(meta, {"cdm": ..., "concept_set": ...})  # names only; no R needed
annotate("CDMConnector", "generateConceptCohortSet", "limit", type="character",
         choices=["first", "all"], note="from the reference manual")   # source: curated
```

Each parameter gives its R name, Python alias, position, `required` (no default),
`variadic`, `keyword_only`, the default as unevaluated R text, Rd documentation text and a
`type` whose `source` is `reflection`, `documentation`, `inferred` (with its `basis`),
`curated` or `unknown`. Types are never guessed: `{"value": null, "source": "unknown"}` is
the common, honest answer. Package metadata adds DESCRIPTION fields and installation
provenance. `describe()` keeps its original shape. CLI: `omopbridge metadata PKG --lib LIB
-o out.json`. See [ADR 0007](decisions/0007-metadata-schema-and-compatibility.md).

### Compatibility between versions

```python
from omopbridge import compatibility, compare
old = compatibility.snapshot("CDMConnector", lib_loc=["/libs/old"])   # separate process
new = compatibility.snapshot("CDMConnector", lib_loc=["/libs/new"])
report = compare(old, new)
print(report.to_markdown())       # or report.to_dict() / report.to_json()
compatibility.check(cdm, "baseline.json", policy="warn")   # report (default) | warn | strict
```

Reports list added and removed functions, exports and parameters, changed defaults, newly
required arguments, reordering and `...` changes, each with a severity. Renames are only
suggested (`possible_renames`, `applied: false`). Nothing is translated: you always call the
installed version's signature. Matching signatures are never taken as scientific
equivalence. CLI: `omopbridge compare old.json new.json [--json] [--strict]`.

## Environments and reproducibility

### Lockfiles and restore

```python
from omopbridge import lock, restore
env.lock("study.lock.json")                          # or lock("/path/to/library", "study.lock.json")
restore("study.lock.json", Environment("study-copy")) # verified exact versions and commits
```

The lockfile embeds a standard renv lockfile. Alongside it, it records the R version and
architecture, the Python/OMOPBridge versions and a provenance verdict for each package. A
restore:

- refuses R's system, site and user libraries;
- rebuilds local packages only from sources whose sha256 matches;
- refuses packages of unknown origin unless you pass `allow_unverified=True` or
  `local_sources=`. For a lockfile-designated local package, `allow_unverified=True`
  accepts a **missing or malformed** checksum only; a recorded checksum that does not match
  the source is always refused, with or without `allow_unverified`;
- then compares every version and Git commit with the lock and raises
  `PackageVersionError` on any difference.

Credentials are never written. renv runs with a private cache, so your renv cache and
libraries are not touched. CLI: `omopbridge lock LIB OUT`, `omopbridge restore LOCK LIB`. See
[ADR 0008](decisions/0008-provenance-lockfiles-restore.md).

## Database and OMOP workflows

### Database-native analytics from Python

Build queries with the original R packages, chain them, bind Python values safely, persist
results in the database, and retrieve explicitly ([ADR 0012](decisions/0012-pythonic-analytics.md);
notebook `examples/02_working_with_databases.ipynb`):

```python
q = (cdm["person"]
       .pipe(dplyr.filter, r.expr("year_of_birth > !!y", y=1950))      # value bound safely, not formatted
       .pipe(dplyr.count, r.expr("gender_concept_id")))                  # still lazy: SQL, not rows
print(base.as_character(dbplyr.sql_render(q)))                          # inspect the SQL
dplyr.compute(q, name=dbplyr.in_schema("analysis", "counts"), temporary=False)   # persist (no overwrite)
dplyr.collect(q).to_pandas()                                             # explicit retrieval
```

- `RObject.pipe(fn, ...)` chains any function.
- `r.expr(code, **values)` injects converted values at `!!name` (rlang), composes
  expressions, and reuses R language objects.
- **Batches:** `DBI.dbSendQuery`, a `DBI.dbFetch(res, n=...)` loop, then `DBI.dbClearResult`
  in `finally`. On in-process DuckDB this bounds the Python-side copies, not the whole
  process's memory.
- **Exact 64-bit IDs:** connect DuckDB with `bigint = "integer64"`.
- **PostgreSQL 17** (disposable container): validated, including cohort equivalence with
  native R. `dbFetch` batches stream with bounded client memory. For stable ML schemas,
  convert each batch with `.to_pandas(nullable=True)`; otherwise NULL-free batches use
  NumPy `int32`/`bool`. Details: `docs/validation/reports/postgresql-validation.md`.

**End-to-end clinical prediction** (`validation/demos/clinical_prediction.py`;
`docs/validation/reports/clinical-prediction-demo.md`). It combines these pieces:
- cohorts and features are built in the database with CDMConnector and PatientProfiles;
- tidymodels and mlr3 models are fitted through OMOPBridge;
- a scikit-learn model is fitted on DBI batches.

Results equal native R on DuckDB and PostgreSQL 17. This shows computational equivalence,
not clinical predictive validity. The batches bound retrieval; the model is fitted once on
the concatenated data, not incrementally. This is a demonstration, not a replacement for
PatientLevelPrediction. scikit-learn is needed only for the demonstration.
- Other databases: not validated.

### Database workflows (DuckDB, PostgreSQL)

Connections, CDM references and lazy tables are native R handles. Pass them between
DBI, dplyr, dbplyr, CDMConnector and omopgenerics as you would in R. Queries run in
the database. Only what you `collect` explicitly comes into Python:

```python
from omopbridge import import_package, r
DBI = import_package("DBI")
duckdb = import_package("duckdb")
dplyr = import_package("dplyr")
cdm_connector = import_package("CDMConnector")
con = DBI.dbConnect(duckdb.duckdb(), dbdir="study.duckdb")
cdm = cdm_connector.cdmFromCon(con, cdmSchema="main", writeSchema="results")
q = dplyr.count(dplyr.filter(cdm["person"], r.expr("year_of_birth >= 1950")),
                r.expr("gender_concept_id"))
q.is_lazy_table                     # True: nothing has run yet
dplyr.collect(q).to_pandas()        # runs once in the database; a few rows cross over
```

R functions can be passed as arguments, for example `base.lapply(df, base["class"])`.
Note that omopgenerics turns `arrange()` on lazy CDM tables into a window order
without an SQL `ORDER BY`. This is upstream behaviour: sort after collecting if order
matters.

## Independent R sessions

### Independent R sessions (RSession)
`RSession` starts an **independent, persistent R session in its own process**, with the
same analytical API as embedded OMOPBridge. Embedded execution stays the default.

Use a session to:
- keep your Python process alive if an R package crashes;
- stop a long call without restarting Python;
- run work in parallel;
- use two versions of a package, or two Environments, at the same time.

```python
from omopbridge import RSession

omb = RSession()                                   # returns when the session's R is ready
omock = omb.import_package("omock")
dplyr = omb.import_package("dplyr")
cdm = omock.mockCdmFromDataset(datasetName="GiBleed")
result = dplyr.count(cdm["person"], omb.r.expr("gender_concept_id"))
df = dplyr.collect(result).to_pandas()            # an explicit conversion into Python
...                                                # later notebook cells keep using omb
omb.stop()                                         # idempotent; True when everything ended
```

A `with RSession() as s:` block is an optional convenience with identical behaviour.
[Notebook 7](../examples/07_independent_r_sessions.ipynb) shows sessions in use.

**What runs where.**
- R packages, database connections and lazy tables live **in the session**.
- Filtering, joins and aggregation run in the database, as with embedded R.
- Only what you explicitly convert (`collect()`, `.to_pandas()`, `.to_python()`) reaches
  your process. Nothing is collected automatically.

Results come back as the same Python values as with embedded R. R objects come back as
session-owned objects with the public operations of `RObject`, `Package` and
`RFunction`, but `isinstance(x, RObject)` is false for them.

**Choosing R and Environment.**
- `RSession(environment=None, *, r_home=None, call_timeout=None, startup_timeout=120.0)`.
- By default a session uses the R installation and Environment that this process's
  embedded R uses, if it is running; otherwise the defaults of a fresh `configure()`.
  Pass `environment=` or `r_home=` to choose. Conflicting choices raise before anything
  starts.
- Several sessions can use different Environments, or the same one: they share its
  installed library on disk, and their loaded state is independent.
- Never inherited: options, the random-number state, loaded packages, objects, and
  converters registered with `register_converter`.

**Ownership.**
- An object belongs to the runtime that created it. Passing a session's object to the
  embedded R or to another session, or an embedded object to a session, raises
  `InvalidHandleError`. Objects never move or copy themselves between runtimes.
- A session's objects cannot be pickled.
- After `stop()`, a session's objects raise `RSessionError`.

**Custom converters.**
- Converters you registered in your process do not run inside a session.
- Instead of converting differently, a session **refuses**, with `ConversionError`:
  - a Python value of a type with a registered converter;
  - a conversion that would reach an R class with a registered converter.
- Other calls are unaffected. Convert such values yourself before or after the call.

**Timeouts, stopping and crashes.**
- `call_timeout` (seconds) bounds each call. It counts from when the call starts in the
  session to the complete reply; time spent waiting behind another thread's call is not
  counted. A call that exceeds it **ends the session**. `startup_timeout` bounds startup.
- `stop()` never waits for a running call. It ends the session and its whole process
  group, including R's own worker processes (for example `parallel::mclapply`), and
  waiting callers get `RSessionError`.
- If R crashes, the session ends and `RSessionError` reports the exit code or signal and
  the end of the log. Your Python process continues.
- An `RSessionError` reports what was observed (`cause`, `exit_code`, `signal`,
  `cleanup_ok`). A `SIGKILL` is reported as such, without guessing who sent it.
- A session is never restarted automatically: create a new one.

**Ctrl-C and *Interrupt kernel*** (compared with embedded R in *Interrupting R*, above).
- During a call in the main thread, Ctrl-C interrupts R.
- If R stops within about two seconds and the session's reply arrives intact, the session
  **and its objects are kept**. Otherwise, for example when R code ignores interrupts or
  native code does not check for them, the session is ended. `KeyboardInterrupt` is
  raised either way.
- The interrupted operation is **not rolled back**. Partial effects remain: changed R
  objects or options, files, and database writes. Check, or roll back, an open database
  transaction before continuing.
- `call_timeout` and `stop()` always end the session.

**Output and logs.**
- R's console output (`cat`, `message`, warnings printed by packages) is shown in your
  process while a call runs. This is best effort: it can arrive late, and very large
  output is skipped with a note.
- `omb.logs()` returns the most recent 10 MiB of the session's log, after a line saying
  how much was omitted. `omb.logs(max_bytes=None)` returns all of it, and
  `max_bytes=1_000_000` chooses another bound.
- Logs stay readable after `stop()` and after a failure. They are deleted when the
  `RSession` object is garbage-collected or Python exits.
- Bounding what `logs()` returns does not bound the log file on disk.
- Logs are redacted like other OMOPBridge logs (URL credentials and known token
  variables). R code can still print other sensitive values.
- `omb.info()` and `omb.is_running()` are instant and never wait for a call.

**Parallel work.** Each session runs one call at a time; calls from several threads take
turns. For parallel work, use several sessions with ordinary threads or
`concurrent.futures`:

```python
from concurrent.futures import ThreadPoolExecutor

sessions = [RSession(), RSession()]
try:
    with ThreadPoolExecutor(len(sessions)) as pool:
        results = list(pool.map(lambda s: s.r.eval("Sys.getpid()"), sessions))
finally:
    for s in sessions:
        s.stop()
```

Executors and sessions are separate things:
- **Cancelling:** `Future.cancel()` only cancels calls that have not started. To abandon a
  running call, call `stop()` on its session.
- **Timeouts:** `Future.result(timeout=...)` stops *waiting* for a call; the call keeps
  running. `call_timeout` ends the session when a call takes too long.
- **Shutting down:** an executor waits for its running calls when it shuts down, including
  at interpreter exit. So stop sessions with long calls before leaving the executor's
  `with` block. With nested `with` blocks, put the sessions *inside* the executor so they
  are stopped first.

**Cleanup.**
- Sessions still running when Python exits normally are stopped.
- If your process is killed, each session notices (it checks every half second) and
  ends its process group. This is best effort, not a guarantee: a session that is itself
  frozen or killed cannot do it.

**Databases.**
- A terminated session's connections close when its process ends.
- On PostgreSQL, the server rolls back uncommitted work and drops temporary tables when it
  notices the disconnection. Committed work stays committed.
- A query that was running can continue on the server until it finishes. Server settings
  such as `statement_timeout` and `client_connection_check_interval` control that.
  OMOPBridge never changes server settings.
- DuckDB's file lock is released when the process holding it ends.

**Limits.**
- RSession isolates runtime state and ordinary failures (R errors, crashes, termination).
  It is **not a security sandbox**: the two processes exchange pickled data and must
  trust each other.
- Sessions share the host's memory and CPU. Memory exhaustion in one can affect others.
  OMOPBridge sets no memory or CPU limits.
- Each session has its own R, so memory use grows with the number of sessions.
- Tested on macOS arm64 (Python 3.9 and 3.12) and Ubuntu 24.04 x86_64 (Python 3.12). POSIX
  only: Windows is not supported.
- Design and evidence: ADR 0014 and
  [docs/validation/reports/phase10-rsession-feasibility.md](validation/reports/phase10-rsession-feasibility.md).

## Scientific applications

### Plots, tables, widgets and reports (output files)

R packages write their own files: `ggsave` (PNG, SVG, PDF), `htmlwidgets::saveWidget`
(plotly, reactable, DT), `gt::gtsave`, flextable's `save_as_*`, `rmarkdown::render` and
`quarto::quarto_render`. Through OMOPBridge these produce the same files as in native R
(`docs/validation/reports/phase6-visualisation-artefacts.md`). To keep outputs in one explicitly
designated folder and know exactly what was produced, use `OutputDirectory`:

```python
from omopbridge import OutputDirectory

out = OutputDirectory("results/figures", create=True)          # created only when asked
ggplot2.ggsave(filename=out.path("survival.png"), plot=plot, width=7, height=4)
htmlwidgets.saveWidget(widget, file=out.path("widgets/km.html"), selfcontained=False, libdir="lib")
out.manifest()["files"]   # new/changed files: relative path, kind, media type, bytes, sha256, HTML assets
```

- **Paths:** `out.path(name)` stays inside the folder. It refuses `..`, absolute names and
  symlinks, and refuses existing names unless `overwrite=True`, because R functions overwrite
  silently.
- **Manifest:** `manifest()` lists only files that are new or changed since the folder was
  opened, never pre-existing ones (unless `include_existing=True`). It records the local
  assets each HTML file needs (e.g. an htmlwidget's `lib/` folder) and never contains
  absolute paths. Nothing is ever deleted.
- **Scope:** `OutputDirectory` is not a storage system, renderer or report engine. The R
  packages remain responsible for the content.
- **Path protection is not a sandbox:** `OutputDirectory` checks the names *you* pass through
  `out.path()`. It does not confine R: an R function can still write wherever its own
  arguments, defaults or code tell it to (temporary files, caches, other paths). Run
  untrusted R code in a separate, restricted process.

**Rendering notes:**
- Write files explicitly (`ggsave`, a `png()`/`dev.off()` pair), and close devices in
  `finally:` after errors.
- Pass `xlab=`/`ylab=` to base graphics. Default labels come from the argument expression,
  which differs when OMOPBridge passes values.
- Self-contained widgets, R Markdown and Quarto need Pandoc (and the Quarto CLI).

### Shiny applications

`ShinyApp` runs any existing R Shiny application in its **own native R process**
(`Rscript`), separate from the embedded R used for analysis. The R packages provide the
application; OMOPBridge starts it, reports its URL, and stops it. No Python dependency is
added. Notebook: `examples/04_results_plots_shiny.ipynb`.

```python
from omopbridge import Environment, ShinyApp

env = Environment("study", isolated=False)
with ShinyApp("results/app", environment=env) as app:           # a directory with app.R (or ui.R + server.R)
    print(app.url)                                               # http://127.0.0.1:<free port>/

app = ShinyApp(expression="OmopViewer::launchDynamicApp()", environment=env).start()   # an R expression
app.logs(); app.check(); app.stop()
```

**Launch patterns:**
- A **directory**, e.g. one written by a package's own generator with `open = FALSE`:
  `OmopViewer::exportStaticApp()` or `PhenotypeR::shinyDiagnostics()`.
- An **expression** that returns a Shiny app object (`shiny::shinyApp(...)`,
  `OmopViewer::launchDynamicApp()`).
- An **expression that starts the app itself**, e.g.
  `CohortDiagnostics::launchDiagnosticsExplorer(sqliteDbPath = ...)`. OMOPBridge sets
  `options(shiny.host, shiny.port, shiny.launch.browser = FALSE)` first, and the expression
  can use `.omb_host` and `.omb_port`.

**Data** reach the app as files the analytical session wrote: exported summarised results,
generated app directories, SQLite or RDS. Live R objects and connections are never passed
between processes.

**R and packages:**
- `environment=` (or `r_home=`) selects the R installation and library; otherwise the
  active runtime's Environment is used.
- Launching never installs anything. A missing package is an error that names it.

**Lifecycle:**
- **Readiness:** `start()` returns when the app's own process is alive, Shiny reports
  listening on exactly this host and port, and the URL answers. Another server on the same
  port is never mistaken for the app.
- **Running apps:** `check()` detects an unexpected exit, and `logs()` returns the redacted
  R output.
- **Stopping:** `stop()` and the `with` block end the whole process group, and apps still
  running at interpreter exit are stopped. `ShinyApp.running()` lists this session's apps.
- **Several apps** (e.g. OmopViewer, PhenotypeR and CohortDiagnostics together) each have
  their own process, port, URL, logs and lifecycle; stopping one does not affect the others.

**Errors.** `ShinyAppError` states what failed, the identifiable cause, host and port, exit
code or signal, the original R error, a suggestion, and whether cleanup succeeded
(`cleanup_ok`). For example:

```
Shiny app at 127.0.0.1:61234: the R process exited before the app was ready (exit code 1).
Cause: R package 'OmopViewer' is not installed in the selected R library.
R error:
Error in loadNamespace(x) : there is no package called 'OmopViewer'
Suggestion: install it into the Environment you pass (environment=...), e.g. Environment(...).install('OmopViewer'); OMOPBridge never installs packages when launching an app.
Cleanup: all processes stopped.
```

A port you request that is busy is refused (`port N on 127.0.0.1 is not available`), never
silently replaced. A free port is retried at most three times. Ports below 1024 usually need
administrator rights. Apps whose files are found with `here::here()` (e.g. PhenotypeR's)
look for the nearest project root: inside another project or Git repository, add an empty
`.here` file to the app folder.

**Customising and regenerating apps.** Generated apps are ordinary R Shiny code:
1. Use the generator's own arguments first, which survive regeneration. For example,
   `OmopViewer::exportStaticApp(title=, theme=, logo=, panelDetails=, ...)` and
   `PhenotypeR::shinyDiagnostics(minCellCount=, expectationsDir=, ...)`;
   `inspect.signature(pkg.fn)` lists them.
2. Regenerate when results or settings change, **into a new directory**. Generators replace
   existing files without asking, including your edits.
3. To edit a static app, copy its directory and change `ui.R`, `server.R`, `global.R` or CSS
   in `www/`, or write your own `app.R`. Then run it with `ShinyApp`.

Dynamic apps (`OmopViewer::launchDynamicApp()`) are built in memory: customise them through
their arguments or in-app controls; there are no files to edit. CohortDiagnostics runs from
the installed package unless `makePublishable = TRUE` writes an editable copy to
`publishDir`. To apply edits, stop the app and start it again; there is no automatic reload.

**Network access is yours to decide.** OMOPBridge behaves like any local application
server:
- **Default binding:** `127.0.0.1` (this machine only) and a free port; the browser is never
  opened.
- **Remote notebooks:** in JupyterHub, Colab or a cloud VM, `app.url` refers to the machine
  where R runs, not necessarily your browser. Use SSH port forwarding
  (`ssh -L 8050:127.0.0.1:<port> host`), Colab's own port forwarding, an institutional proxy
  or other approved infrastructure. OMOPBridge does not configure tunnels or proxies, and it
  cannot tell whether your browser can reach the app.
- **Other hosts:** `host="0.0.0.0", allow_remote=True` only makes the app listen on all
  interfaces. It does **not** make it publicly reachable, and it adds **no authentication or
  encryption**. Deploying to remote users (authentication, TLS, access control) belongs to
  your infrastructure.
- **Permissions:** an app runs native R code with your permissions; `ShinyApp` is not a
  sandbox.
- **Data:** use authorised, summarised results (minimum cell counts applied). Running an app
  locally does not make its data suitable for external exposure.

## Troubleshooting and limitations

### Interrupting R (Ctrl-C and *Interrupt kernel*)
Ctrl-C during an R call, or a notebook's *Interrupt kernel*, stops R and raises
`KeyboardInterrupt`. Your Python session, loaded packages and R objects stay, and you can carry
on.

**The interrupted work is not rolled back.** Changed R objects and options, files and database
writes can remain, perhaps half done. Check them, and roll back any open database transaction,
before continuing.

| | Embedded R (the default) | `RSession` |
|---|---|---|
| **Ctrl-C** | R stops; Python and R continue | R stops and the session is kept, if R responds within about 2 seconds; otherwise the session ends |
| **R code that cannot be interrupted** | Ctrl-C takes effect when the R call finishes | the session ends, and Python continues |
| **`stop()`** | – | ends the session, even during a call |
| **`call_timeout`** | – | ends the session when a call takes too long |

`KeyboardInterrupt` cancels one call. `stop()` and `call_timeout` always end the whole session,
and its objects are lost.

**Limits for embedded R:**
- **R must check for interrupts.** R loops and `Sys.sleep` do. Some compiled code does not, and
  cannot be stopped early. Use an `RSession` for long calls like that.
- **Only calls from the main thread are interrupted.** R running in another thread carries on.
- **Do not press Ctrl-C while R sleeps or waits in another thread.** R itself handles the signal
  on the wrong thread, and Python can **crash or lock up**, losing everything. Taking turns safely
  (which OMOPBridge ensures) is not the same as being safe to interrupt. Python warns once when R
  first runs outside the main thread; run background R work in an `RSession` instead.
- **Custom signal handlers are respected.** If your program sets its own SIGINT handler,
  OMOPBridge leaves it alone, so Ctrl-C may not stop a busy R call. This includes notebook cells
  that use `await`: for long R work in those, use an `RSession`. Ordinary notebook cells work.
- R code can catch the interrupt itself (`tryCatch(interrupt = ...)`); the call then returns
  normally.

Tested in scripts and Jupyter (ipykernel 6 and 7) on macOS.

### Behaviour that follows R: common surprises

OMOPBridge returns what R returns. It never "corrects" a result into something native
R wouldn't produce, because that would break the equivalence with native R that the
validation framework checks (ADR 0009). Some R behaviour surprises Python users. Each
case below gives the reason, where OMOPBridge handles it, and what to do.

**1. Database counts and 64-bit integers arrive as doubles (`2694.0`).**
- *Why:* SQL `COUNT(*)` and other `BIGINT` columns are 64-bit integers, but R's own
  `integer` type is 32-bit. Each R database driver decides how to represent `BIGINT`.
  DuckDB's R driver defaults to `bigint = "numeric"`, a double. Native R gets the same
  double: `DBI::dbGetQuery(con, "SELECT COUNT(*) AS n")` returns `n: num`.
- *In OMOPBridge:* conversion keeps the type R chose. An R double becomes a Python
  `float` or pandas `float64`. `bit64::integer64` converts exactly, to Python `int` in
  `_int64_values` and to pandas `Int64` in `_pandas_column`
  ([conversion.py](../omopbridge/conversion.py#L458)). Doubles are exact up to 2^53, so
  everyday counts are not affected.
- *What to do:* connect with `bigint="integer64"` when values must be exact 64-bit
  integers (identifiers, very large counts):
  `DBI.dbConnect(duckdb.duckdb(), dbdir=..., bigint="integer64")`. RPostgres has the
  same argument.

**2. A Python `int` becomes an R `integer`, but R's literal `1` is a double.**
- *Why:* in R, `1` is a double and `1L` is an integer. Some packages store an argument
  as given, so a result column can be `integer` from Python but `numeric` from R. Phase
  5C found this with TreatmentPatterns' `analysisId`.
- *In OMOPBridge:* `_integers` maps Python ints to R integers when they fit in 32 bits,
  and to exact doubles otherwise ([conversion.py](../omopbridge/conversion.py#L195)).
  Integers beyond 2^53 are rejected with `IntegerOverflowError` rather than rounded
  (`_overflow`, [conversion.py](../omopbridge/conversion.py#L102)).
- *What to do:* pass `1.0` where R code writes `1`, and use `r.vector(values,
  "integer64")` for 64-bit integers.

**3. Some results stay R objects instead of becoming Python values.**
- *Why:* results with attributes (names, classes, dimensions) or with NA have no
  lossless plain-Python form. Examples are `quantile()` output, `t.test(...)["p.value"]`
  and factors.
- *In OMOPBridge:* `from_r` converts a call result automatically only if it is a plain,
  attribute-free, NA-free vector ([conversion.py](../omopbridge/conversion.py#L436)).
  Everything else is returned as an `RObject`.
- *What to do:* call `.to_python()` or `.to_pandas()` explicitly.

**4. Keyword arguments that reach R's `...` are passed unchanged.**
- *Why:* R functions such as `data.frame(..., check.names = TRUE)` treat any unmatched
  name in `...` as data. Through `...`, `check_names=False` creates a column called
  `check_names` instead of setting `check.names`.
- *In OMOPBridge:* `RFunction._resolve_keyword` maps snake_case keywords to formal
  arguments and S3-method arguments. It deliberately forwards unknown names through
  `...` unchanged, as R would ([package.py](../omopbridge/package.py#L267), line 295).
- *What to do:* pass dotted R names exactly: `**{"check.names": False}`.

**5. Lazy database tables are never collected implicitly.**
- *Why:* a `tbl_lazy` is a query, not data. Collecting it implicitly could pull a
  whole table out of the database.
- *In OMOPBridge:* `RObject.is_lazy_table` ([objects.py](../omopbridge/objects.py#L129)),
  and `to_pandas()` / `to_python()` raise `ConversionError` for lazy tables
  ([conversion.py](../omopbridge/conversion.py#L698)).
- *What to do:* reduce the query in the database first, then
  `dplyr.collect(query).to_pandas()`.

**6. Package datasets are not exports.**
- *Why:* R packages ship example data (`mtcars`, `GiBleed` files) as *lazy data*, not
  functions. So `datasets.mtcars` raises `ExportNotFoundError`.
- *In OMOPBridge:* `Package.list_datasets()` and `Package.dataset(name)` load them
  without attaching anything ([package.py](../omopbridge/package.py#L152)).
- *What to do:* `import_package("datasets").dataset("mtcars")`.

**7. Dates outside pandas' nanosecond range use second precision.**
- *Why:* pandas' default `datetime64[ns]` covers only the years 1677 to 2262. OMOP data
  and mocks can contain earlier or later dates, for example year 1 in DrugUtilisation's
  mock.
- *In OMOPBridge:* `_datetime_unit` keeps `datetime64[ns]` when every value fits, and
  otherwise switches the whole column to `datetime64[s]`, exactly, with no overflow
  ([conversion.py](../omopbridge/conversion.py#L612)).
- *What to do:* nothing. Expect `datetime64[s]` columns when such dates occur.

**8. An empty Python list becomes an R `list()`, not a typed vector.**
- *Why:* an empty Python list has no element type to infer.
- *In OMOPBridge:* `_sequence` returns `list()` for `[]`
  ([conversion.py](../omopbridge/conversion.py#L205)).
- *What to do:* `r.vector([], "character")`, or another kind, when R expects a typed
  empty vector.

**9. Lists of vectors need an R list, not a vector.**
- *Why:* arguments such as `strata = list("sex")` expect an R list. A Python list of
  strings becomes a character vector, as `_sequence` maps homogeneous lists to typed
  vectors.
- *What to do:* `r.vector(["sex"], "list")`.

**10. R syntax without a Python equivalent yet.**
- `cdm$x <- value`: use `cdm = base["[[<-"](cdm, "x", value)`.
- `plot + layer`: use `base["+"](plot, layer)`.
- Calling an anonymous R function created with `r.eval("function(...) ...")`.

These are generic gaps, recorded in the
[roadmap](archive/phase5-plan.md#future-generic-interoperability-improvements).

### Known limitations


- Installation limits: specific CRAN versions are built from source, so packages with
  compiled code need a working toolchain (check `build_tools` in the doctor). pak always
  needs that toolchain, even for pure-R packages. GitLab subgroups and private hosts work
  through `host=` but are not tested. R installations are only discovered, never
  installed or managed.
- **Threading and processes.** There is one embedded R per process.
  - Every R interaction through OMOPBridge runs under one process-wide re-entrant lock,
    shared with rpy2: calls, result conversion, element access and vector construction.
  - Threads are therefore **serialised, not parallel**. The guarantee is tested,
    serialised multithreaded access under this runtime model. It is not thread safety of R
    itself, and it covers only interactions made through OMOPBridge's API.
  - `RObject` handles are released under that lock, or deferred until the lock is free.
  - Raw rpy2 objects obtained through `.rpy2` are not covered, because rpy2 releases
    them on any thread.
  - Do not fork after R has started. A forked child gets `RuntimeStateError`, even when it
    forked from inside an active session, and never releases inherited R objects.
  - For parallel work, or different R or package versions, use `RSession` (above), or
    separate processes (`multiprocessing` with `spawn`).
- Not converted automatically: sparse matrices (they stay as `Matrix` objects), difftime
  (explicit conversion refuses), timedelta and complex nested structures. Unsupported
  conversions raise `ConversionError`.
- Restore needs the original sources (repositories, Git remotes, local archives) to be
  reachable. Content republished under the same version by a repository cannot be
  detected. Packages installed outside OMOPBridge from local files have unknown origin
  until they are reinstalled through it or given as `local_sources`.
- Time zones: fixed-offset Python time zones keep the instant but are labelled UTC in R.
  NumPy `datetime64` values are treated as UTC.
- Compatibility is per function and per package and is not guaranteed in general. A
  successful import is not scientific validation.

## Running the tests


```bash
source .venv/bin/activate
python -m pytest -v        # RPY2_CFFI_MODE: see "Prerequisites and install"
```

Network integration tests download from CRAN, GitHub, GitLab, R-universe and
Bioconductor into temporary libraries. They are skipped by default; run them with:

```bash
OMOPBRIDGE_NETWORK_TESTS=1 python -m pytest -v -m network
```

Phase 5 OMOP tests (markers `omop`, `database`, `equivalence`) compare OMOPBridge with
native R. They need the OMOP R packages and the GiBleed dataset, cached in
`~/.omopbridge/data` or `$OMOPBRIDGE_OMOP_DATA`, or downloaded when
`OMOPBRIDGE_NETWORK_TESTS=1`. When they can't run, they skip and say why. On a
mismatch, both outputs are kept in `validation-results/` (ADR 0009).

Formal native-R comparisons use the validation framework in `validation/`. Run them
with `python -m validation.runner <benchmark>`, and render the results with
`examples/validation-report.qmd`. It also explains how to add a package benchmark
(`validation/README.md`). Statuses are exact, equivalent, failed, skipped or not
validated. Datasets are verified against pinned checksums.

Performance and scalability benchmarks (Phase 5E) use the same framework and are
never part of the library: `python -m validation.performance --quick --generate`.
They compare native R and OMOPBridge in fresh processes on identical generated DuckDB
datasets, from GiBleed up to 1M persons (10M optional). Timings are reported only for
workflows whose outputs pass the equivalence gate, as medians with IQRs and bootstrap
intervals. See [ADR 0010](decisions/0010-performance-methodology.md), and
[docs/validation/reproducing.md §7](validation/reproducing.md) for larger machines and WSL2.

PostgreSQL tests run only against a disposable server you start and name explicitly.
They are never installed or started automatically:

```bash
docker run --rm -d --name omb-pg -e POSTGRES_PASSWORD=omb -p 55432:5432 postgres:16
OMOPBRIDGE_POSTGRES_URL=postgresql://postgres:omb@localhost:55432/postgres \
  python -m pytest -v tests/test_omop_5b.py -k postgres
docker stop omb-pg            # removes the container (--rm)
```

The tests create uniquely named `omb_*` schemas and drop them. Credentials are passed
through libpq `PG*` variables and never written to logs or reports. Without the
variable, the test reports PostgreSQL as **not validated**.

All installation tests use temporary libraries, and a guard checks that the user's and
the system's R libraries are unchanged. The suite compares results with native R (`Rscript`). It installs an unregistered
fixture package (S3/S4, variadic arguments, alias collisions) into a temporary library, and
runs the first-release workflow in a subprocess where no OMOP package is installed. It also
covers base/stats/utils, dplyr, tibble, survival, Matrix, ggplot2 and bit64. Those
packages must be installed in R for their tests.
