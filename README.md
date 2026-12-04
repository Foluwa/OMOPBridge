# OMOPBridge

Universal Python access to installed R packages through rpy2. Import any compatible
installed R package, with no wrapper or registry entry. Call its functions with
ordinary Python values, and keep R objects (models, S3/S4 classes, formulas) as native
handles that other R functions accept. The core has no OMOP dependency. OMOP support
is a later specialisation built on the same loader.

Status: plan phases 0–4 (universal loader, conversion and objects; package sources,
versions, isolated libraries and R selection; machine-readable metadata,
compatibility reports, provenance and lockfile restore). See [docs/decisions](docs/decisions)
for the architecture decisions.

## Prerequisites and install

- R ≥ 4.x on `PATH` (or `R_HOME` set). Validated with R 4.5.2 on macOS arm64.
- Python ≥ 3.9 and rpy2 ≥ 3.5. Validated with Python 3.9.6 and rpy2 3.6.9.
- Optional: `numpy` and `pandas` for array and data-frame conversion. `bit64` (R)
  for arithmetic on integer64 values.
- Optional R tooling for installation: `remotes` (specific versions, GitHub/GitLab,
  dependency resolution for local sources), `pak` (alternative backend), `BiocManager`
  (Bioconductor). None of them is required for already-installed packages.

```bash
python -m pip install -e ".[test]"
export RPY2_CFFI_MODE=ABI        # use rpy2's ABI mode if API mode is unavailable
omopbridge doctor                # or: python -m omopbridge doctor [--json] [--r-home DIR] [--network]
```

`omopbridge doctor` checks Python, rpy2, the R installations it can find, the selected R
and whether its architecture matches Python, library paths, R installer tooling, a real
C compile-and-link probe, git/make, and that rpy2 can start R. It prints a fix for each
problem and exits with code 1 on errors.

## Usage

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

Run the plan's acceptance contract with `python examples/universal_loader.py`.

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

cc = import_package("CDMConnector", environment=env, version=">= 2.8, < 3")
# or, installing on demand into the environment if no satisfying copy exists:
# cc = import_package("CDMConnector", environment=env, version="2.8.1", install=True)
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
  [ADR 0006](docs/decisions/0006-package-acquisition-and-runtime-selection.md). A specific
  backend can be forced.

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
  classes. R warnings become Python `RWarning`s.

### Conversion
Python → R: `None`→`NULL`, scalars→length-one vectors, homogeneous lists→typed vectors,
mixed lists→lists, `dict`→named list, `date`/`datetime`→`Date`/`POSIXct` (naive datetimes
are UTC), NumPy arrays→vectors/matrices, pandas DataFrame/Series→`data.frame`/vector
(missing values→NA). Python integers outside R's exact range are rejected, never rounded.
Use `r.vector(values, "integer64")` for exact 64-bit integers, and
`r.vector(values, kind)` / `r.na(kind)` for typed vectors and typed NA.

R → Python: call results that are plain, NA-free, attribute-free vectors become Python
values. Everything else stays an `RObject`. `obj.to_python()` converts explicitly:
`native` (NA→`None`, NaN stays `nan`, exact integer64, dates, aware datetimes),
`numpy` or `pandas` (nullable dtypes, categoricals, time zones, row-name index). Custom
rules can be added with `register_converter`. The full policy is in
[ADR 0002](docs/decisions/0002-conversion-policy.md).

`RObject` exposes `classes`, `r_class`, `typeof`, `names`, `dim`, `attr()`, `slot()`,
`obj["name"]` / `obj[i]` (0-based) element access, `len()`, `str()` (R's printed form),
`np.asarray(obj)`, and `rpy2` (the underlying rpy2 object).

### Metadata for applications

```python
cdm = import_package("CDMConnector")
meta = cdm.function_metadata("generateConceptCohortSet")   # schema 1.0
cdm.export_metadata("CDMConnector.json")                   # package + every function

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
-o out.json`. See [ADR 0007](docs/decisions/0007-metadata-schema-and-compatibility.md).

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
  `local_sources=`;
- then compares every version and Git commit with the lock and raises
  `PackageVersionError` on any difference.

Credentials are never written. renv runs with a private cache, so your renv cache and
libraries are not touched. CLI: `omopbridge lock LIB OUT`, `omopbridge restore LOCK LIB`. See
[ADR 0008](docs/decisions/0008-provenance-lockfiles-restore.md).

## Tests

```bash
source .venv/bin/activate
export RPY2_CFFI_MODE=ABI
python -m pytest -v
```

Network integration tests download from CRAN, GitHub, GitLab, R-universe and
Bioconductor into temporary libraries. They are skipped by default; run them with:

```bash
OMOPBRIDGE_NETWORK_TESTS=1 python -m pytest -v -m network
```

All installation tests use temporary libraries, and a guard checks that the user's and
the system's R libraries are unchanged. The suite compares results with native R (`Rscript`). It installs an unregistered
fixture package (S3/S4, variadic arguments, alias collisions) into a temporary library, and
runs the first-release workflow in a subprocess where no OMOP package is installed. It also
covers base/stats/utils, dplyr, tibble, survival, Matrix, ggplot2 and bit64. Those
packages must be installed in R for their tests.

## Scope and known limitations (0.1)

- Included: runtime discovery and diagnostics, installed-package loading (with `lib_loc`),
  export and function discovery, signatures, Rd help, package datasets, alias and argument
  resolution, direct dispatch, central conversion, generic object preservation (phases 0–2);
  explicit installation from CRAN, custom repositories, R-universe, GitHub, GitLab,
  Bioconductor, local directories and archives; version constraints; isolated
  environments; R selection; `omopbridge doctor` (phase 3); metadata schema 1.0 with
  provenance labels and JSON export, argument-name validation, snapshots and compatibility
  reports, origin-checked reuse of installed copies, renv lockfiles with exact restore
  (phase 4).
- Deferred to later phases: metadata caching and Python stub generation, return-class and
  output-capability metadata; OMOP specialisations (phase 5); plot, widget and file artefacts
  (phase 6); Shiny and reports (phases 7–9); worker processes for running several R or
  package versions at once (phase 10); SciPy/Arrow interchange.
- Installation limits: specific CRAN versions are built from source, so packages with
  compiled code need a working toolchain (check `build_tools` in the doctor). pak always
  needs that toolchain, even for pure-R packages. GitLab subgroups and private hosts work
  through `host=` but are not tested. R installations are only discovered, never
  installed or managed.
- One embedded R per process. Calls are serialised, not parallel. Do not fork after
  initialisation. Use separate processes for different R or package versions.
- Not converted automatically: sparse matrices (they stay as `Matrix` objects), difftime,
  timedelta and complex nested structures. Unsupported conversions raise `ConversionError`.
- Restore needs the original sources (repositories, Git remotes, local archives) to be
  reachable. Content republished under the same version by a repository cannot be
  detected. Packages installed outside OMOPBridge from local files have unknown origin
  until they are reinstalled through it or given as `local_sources`.
- Time zones: fixed-offset Python time zones keep the instant but are labelled UTC in R.
  NumPy `datetime64` values are treated as UTC.
- Compatibility is per function and per package and is not guaranteed in general. A
  successful import is not scientific validation.
- The licence is still to be decided (proposed Apache-2.0, pending review).
