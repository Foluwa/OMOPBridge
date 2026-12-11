# Architecture

How OMOPBridge works today. The [decision records](decisions/) give the reasons; the docstrings give each
function's exact behaviour.

## Scope

OMOPBridge is a **universal** Python interface to R: any installed R package is used through one loader,
with no wrapper and no registry. OMOP research is the first application domain and the main subject of
validation, but nothing in the core depends on OMOP packages. OMOPComposer, a separate future project,
will build applications on OMOPBridge's public API; orchestration, user management, authentication,
hosting and disclosure policy belong there, not here.

Three rules shape everything:

1. **Run the original.** R functions are called as they are, with their own names, arguments and
   defaults. No analytical method is reimplemented.
2. **Keep R objects in R.** Results stay R objects (`RObject`) unless they convert losslessly or the user
   asks for a conversion.
3. **Keep data where it is.** Database tables are lazy queries; nothing is collected unless asked.

## Module map

| Module | Role |
|---|---|
| `runtime.py` | the embedded R: start-up and R selection (`configure`), one process-wide lock, calls into R, error and warning capture, Ctrl-C; `import_package`, the `r` helpers |
| `package.py` | `Package` and `RFunction`: dynamic proxies for an R package's exports, argument matching |
| `objects.py` | `RObject`: a handle to any R value, with inspection, element access, `pipe`, explicit conversion |
| `conversion.py` | the single conversion engine, both directions; `register_converter` |
| `introspection.py` | signatures, R help, machine-readable metadata (schema 1.0), argument checks |
| `backend.py`, `_rpy2_backend.py` | the backend contract and its one implementation, rpy2 (the only module that imports rpy2) |
| `environment.py` | R installations, version constraints, isolated libraries (`Environment`), installation, lockfiles, restore, provenance |
| `compatibility.py` | metadata snapshots and version-to-version interface reports |
| `session.py`, `_session_child.py` | `RSession`: OMOPBridge in a child process, reached through proxies |
| `applications.py` | `ShinyApp`: an R Shiny app in its own `Rscript` process |
| `artifacts.py` | `OutputDirectory`: safe output paths and a manifest of generated files |
| `exceptions.py` | the error and warning classes |
| `cli.py` | `omopbridge doctor`, `metadata`, `compare`, `lock`, `restore` |

## How a call flows

`import_package("dplyr")` starts R if needed (`configure`), checks that the package and its dependencies
are installed (and, if asked, its version, origin or a trial load in a separate process), loads its
namespace and returns a `Package`. Attribute access returns an `RFunction` for an export; R names with dots
also have snake_case aliases (`t.test` → `t_test`). Calling it converts each argument centrally (Python
values to R, `r.expr` spliced unevaluated, `r.missing` omitted), calls the R function inside a shared R
helper that captures its value, error and warnings in one record, and converts the result: plain lossless
values become Python, everything else an `RObject`. ([ADR 0001](decisions/0001-runtime-selection.md),
[0004](decisions/0004-layout-and-public-api.md))

- **Errors** become `RExecutionError` with R's message, call, condition classes and parent condition.
- **Warnings** become Python `RWarning`s, following R's `options(warn=)`, also while a package loads.
- **Ctrl-C** on the main thread interrupts R and raises `KeyboardInterrupt`.

## Objects and conversion

`RObject` keeps R's classes, attributes and S3/S4 semantics; passing it back to R loses nothing. Conversion
happens automatically only when lossless (plain atomic values without attributes or NA), otherwise only on
request: `to_python()`, `to_pandas()`, or `invoke(..., convert=...)`. Dates, missing values, 64-bit
integers and factors have defined mappings; anything without a faithful equivalent stays an `RObject` or is
refused with `ConversionError`. The full contract, and its test for every case, is in
[validation/conversion-compatibility.md](validation/conversion-compatibility.md).
([ADR 0002](decisions/0002-conversion-policy.md), [0003](decisions/0003-object-ownership.md))

## The backend and the runtime

All R access goes through a small backend contract with one implementation, rpy2; no other module imports
rpy2, and a test enforces this ([ADR 0011](decisions/0011-backend-contract.md)). There is **one embedded R
per process**: its installation and interactive mode are chosen before it starts and cannot be switched.
Every R interaction takes one re-entrant lock, so threads are serialised, not parallel. Forked children
refuse to use the parent's R. R starts non-interactive, so prompts cannot block unattended work.

## Packages, environments and reproducibility

An `Environment` is a named private R library for one R minor version and processor type, optionally
hiding the user's library. Installation always runs in a separate R process, from CRAN, archives, GitHub,
GitLab, r-universe, Bioconductor or local sources, never into R's system library, and never unless asked.
Without an Environment, `install_package` uses a managed library that imports find, skips packages R
already has, and on supported Linux releases takes Posit Package Manager's ready-built packages
([ADR 0015](decisions/0015-managed-library-and-linux-binaries.md)).
`lock` records a library as a renv lockfile plus OMOPBridge's provenance verdict per package; `restore`
rebuilds it and verifies versions and commits exactly. `compatibility` compares two versions' interfaces
(never their results). ([ADR 0006](decisions/0006-package-acquisition-and-runtime-selection.md),
[0007](decisions/0007-metadata-schema-and-compatibility.md), [0008](decisions/0008-provenance-lockfiles-restore.md))

## Databases

R's own database packages (DBI, dbplyr, CDMConnector) do the work. A database table is an `RObject` for
which `is_lazy_table` is true; dplyr verbs build SQL, `compute` stores a result in a write schema, and
`collect` brings rows into R before any conversion. `to_pandas()` refuses a lazy table. `r.expr` binds
Python values into queries safely. Large retrievals use DBI batches. DuckDB is the main tested backend;
PostgreSQL 17 is validated for selected workflows. ([ADR 0012](decisions/0012-pythonic-analytics.md))

## Independent R sessions

`RSession` starts a child Python process that runs ordinary OMOPBridge with its own embedded R, and
returns proxies with the same API. Arguments and results travel as pickles over private pipes; R objects
stay in the child and are referenced by identifier. Each object belongs to one runtime, and using it
elsewhere raises `InvalidHandleError`. Sessions add timeouts, stopping, crash isolation, parallel work and
safe background use. A session is not a security boundary. ([ADR 0014](decisions/0014-rsession.md))

## Applications and output files

`ShinyApp` runs any R Shiny application (a folder or an R expression) in its own `Rscript` process,
bound to localhost unless remote binding is explicitly allowed; it manages start, readiness, logs and
stopping, and data reach it only through files. `OutputDirectory` gives R functions safe paths inside one
folder and lists what they wrote. OMOPBridge renders nothing itself.

## Java and reticulate

Java-based R packages need the JVM inside R; on macOS it cannot start in embedded R, so those run in native
R or on Linux. Using reticulate inside embedded R is not supported.
([ADR 0013](decisions/0013-jvm-and-reticulate-boundaries.md))

## Main limitations

One R and one version of each package per process; serialised threads; Ctrl-C unsafe while R runs in a
background thread; async notebook cells cannot interrupt R; Windows untested. The full list is in the
[user guide](user-guide.md#known-limitations).
