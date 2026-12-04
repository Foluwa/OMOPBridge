# OMOPBridge

Universal Python access to installed R packages through rpy2. Import any compatible
installed R package, with no wrapper or registry entry. Call its functions with
ordinary Python values, and keep R objects (models, S3/S4 classes, formulas) as native
handles that other R functions accept. The core has no OMOP dependency. OMOP support
is a later specialisation built on the same loader.

Status: release 0.1 scope (plan phases 0–2). See
[docs/decisions](docs/decisions) for the architecture decisions.

## Prerequisites and install

- R ≥ 4.x on `PATH` (or `R_HOME` set). Validated with R 4.5.2 on macOS arm64.
- Python ≥ 3.9 and rpy2 ≥ 3.5. Validated with Python 3.9.6 and rpy2 3.6.9.
- Optional: `numpy` and `pandas` for array and data-frame conversion. `bit64` (R)
  for arithmetic on integer64 values.

```bash
python -m pip install -e ".[test]"
export RPY2_CFFI_MODE=ABI        # use rpy2's ABI mode if API mode is unavailable
python -c "import omopbridge; print(omopbridge.diagnostics())"
```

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

## Tests

```bash
source .venv/bin/activate
export RPY2_CFFI_MODE=ABI
python -m pytest -v
```

The suite compares results with native R (`Rscript`). It installs an unregistered
fixture package (S3/S4, variadic arguments, alias collisions) into a temporary library, and
runs the first-release workflow in a subprocess where no OMOP package is installed. It also
covers base/stats/utils, dplyr, tibble, survival, Matrix, ggplot2 and bit64. Those
packages must be installed in R for their tests.

## Scope and known limitations (0.1)

- Included: runtime discovery and diagnostics, installed-package loading (with `lib_loc`),
  export and function discovery, signatures, Rd help, package datasets, alias and argument
  resolution, direct dispatch, central conversion, generic object preservation.
- Deferred to later phases: package installation and version selection (phase 3); metadata
  caching and stubs (phase 4); OMOP specialisations (phase 5); plot, widget and file artefacts
  (phase 6); Shiny and reports (phases 7–9); workers (phase 10); `omopbridge doctor` CLI;
  SciPy/Arrow interchange.
- One embedded R per process. Calls are serialised, not parallel. Do not fork after
  initialisation. Use separate processes for different R or package versions.
- Not converted automatically: sparse matrices (they stay as `Matrix` objects), difftime,
  timedelta and complex nested structures. Unsupported conversions raise `ConversionError`.
- Time zones: fixed-offset Python time zones keep the instant but are labelled UTC in R.
  NumPy `datetime64` values are treated as UTC.
- Compatibility is per function and per package and is not guaranteed in general. A
  successful import is not scientific validation.
- The licence is still to be decided (proposed Apache-2.0, pending review).
