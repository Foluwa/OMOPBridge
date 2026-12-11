# Analytical feasibility study, stage 1

Date: 2026-12-07. Code: commit `23c481b`. **No production code was changed.**
Reproduce: `python validation/feasibility/stage1_install.py`, then
`python validation/feasibility/stage1.py`.

**Environment:**
- packages installed with OMOPBridge's own `Environment("feasibility", isolated=False)`;
  new packages go only into the environment library, and the system and user R
  libraries are untouched;
- CRAN binaries, R 4.5.2 (aarch64), no system dependencies;
- installed: tsibble 1.2.0, fabletools 0.8.0, fable 0.5.0, forecast 9.0.2, parsnip 1.7.0,
  recipes 1.4.0, rsample 1.3.2, workflows 1.3.0, yardstick 1.5.0, mlr3 1.8.0,
  mlr3learners 0.16.0, mlr3db 0.7.3 (plus missing dependencies);
- Andromeda 1.2.1 was already present.

**Method:** each workflow runs through OMOPBridge's universal loader, then the same code
runs in a fresh native R process (`Rscript`, same library paths and seed). Results are
compared numerically (tolerance 1e-10).

## Results

| Package(s) | Workflow through OMOPBridge | Specialised objects | Matches native R? |
|---|---|---|---|
| **forecast** | `auto.arima(AirPassengers)`, `forecast(h = 12)`, `accuracy`, `arimaorder` | `forecast_ARIMA`/`Arima`, `forecast`: preserved | **yes**: order (2,1,1)(0,1,0)[12], 12 forecast means, accuracy metrics |
| **fable / tsibble / fabletools** | tsibble from a **pandas** DataFrame (`as_tsibble(df, index = r.expr("day"))`); `model(ets = r.expr("fable::ETS(value)"))`; `forecast(h = 7)` | `tbl_ts`, `mdl_df` (mable), `fbl_ts` (fable): preserved | **yes**: 7 forecast means |
| **tidymodels** (rsample, recipes, parsnip, workflows, yardstick) | `initial_split` (seeded) on pandas data, `step_normalize` recipe, `linear_reg` + `lm` workflow, `fit`, `predict`, `rmse_vec` | `mc_split`, `workflow`, fitted workflow: preserved | **yes**: predictions and RMSE (3.5267) |
| **mlr3** (+ mlr3learners) | `as_task_regr`, `lrn("regr.lm")`, `$train`, `$predict`, `$score`, `resample(rsmp("cv", folds = 3))` (seeded) | **R6** objects (`TaskRegr`, `LearnerRegrLM`, `ResampleResult`): preserved and usable | **yes**: training RMSE (2.1469) and CV aggregate |
| **mlr3db** | DuckDB table, then mlr3db `DataBackendDplyr$new(data = tbl, primary_key = "row_id")` (an R6 class generator), task, train, score | `R6ClassGenerator`, `DataBackendDplyr` | **yes**: score identical to the in-memory native R workflow |
| **Andromeda** | `andromeda(cars = mtcars)`, lazy `group_by`/`summarise` on the disk-backed table, `collect`, `batchApply(tbl, <R function>, batchSize = 10)` | `Andromeda` (disk-backed DuckDB); tables lazy | **yes**: aggregated values; batches 10/10/10/2 |

## Database- and disk-backed data (no unnecessary materialisation)
- **Andromeda:** the table stays lazy (`is_lazy_table`); aggregation runs in its DuckDB;
  only the summary crosses into Python.
- **mlr3db:** the task is backed by a lazy DuckDB table. mlr3db fetches the rows and
  columns a learner needs **into R** at training time; nothing passes through Python.
- **fable, tidymodels and mlr3** (in-memory R packages) operate on R data. Data from pandas
  is converted once (pandas → `data.frame`) through the conversion policy.

## Genuine generic gaps (demonstrated)

| # | Gap | Evidence | Minimal generic change |
|---|---|---|---|
| G1 | **pandas conversion of a list (or list-column) whose elements stay preserved R objects fails** (e.g. fable's `distribution` column; any `list(<S3>, <S3>)`) | `to_pandas()` raises from `RObject.__array__`: `pd.array([...])` asks each element for a NumPy array | In `conversion._pandas_column`'s list path, build the object column with `np.empty(n, dtype=object)` and assign elements, so pandas never inspects them. **A conversion defect, not a feature.** Workaround today: drop or summarise such columns in R first (as done for fable) |
| G2 | **R function handles (closures, including R6 methods and `$new`) are not callable from Python** | `learner["train"]` is a `closure` `RObject`; `callable(...)` is False; works only via `base.do_call(fn, base.list(...))` | Make `RObject` callable when its type is closure/builtin/special, routed through the existing `Runtime.call(fun = handle)` path (same argument conversion, R-level error and warning capture, and result conversion as package functions). Generic: any R function value, not R6-specific |
| G3 | **Python functions cannot be passed as R callbacks** (e.g. `Andromeda::batchApply(tbl, <python fn>)`) | `ConversionError: No conversion from Python function to R` | Not minimal: it would need backend support for calling back into Python from R, with locking and exception semantics. **Recommend deferring.** Workaround: write the callback in R (`r.eval("function(batch) ...")`), or iterate batches in Python (DBI pattern) |

**Not gaps:**
- An S3 generic exported by another package (`as_data_backend` lives in **mlr3**, its
  method in mlr3db) produced a clear `ExportNotFoundError` with suggestions.
- Package-specific dispatch choices (mlr3db's DuckDB method expects a connection) are
  upstream behaviour.

## Stage 2: FeatureExtraction and PatientLevelPrediction (investigated, not installed)
From CRAN metadata:
- FeatureExtraction 3.15.0 depends on DatabaseConnector and Andromeda, and imports
  rJava, SqlRender and RSQLite.
- PatientLevelPrediction 6.7.1 imports FeatureExtraction, DatabaseConnector, Cyclops and
  Andromeda.
- DatabaseConnector 8.0.0 and SqlRender 1.20.0 import **rJava**.

**Blocker:** **a Java runtime** (none installed; `java_home` finds none). It needs approval as
a system-level installation.

**Risks to test once Java is approved:**
1. a JVM loaded into the same process as embedded R and Python (signal handling,
   memory);
2. PatientLevelPrediction's Python classifiers use **reticulate**, i.e. Python embedded
   in R embedded in Python. This needs a focused check.

torch and libtorch: deferred, as instructed.

## Recommendation
- **G1** is a correctness defect in pandas conversion with a small, generic fix; it
  should be fixed (with contract tests).
- **G2** is a small, generic usability gap that removes the `base.do_call` workaround
  for R6 methods and R function values.
- **G3** should be deferred.
- **Stage 2** needs a decision on installing Java.
