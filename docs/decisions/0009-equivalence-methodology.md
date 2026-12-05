# ADR 0009: Native R versus OMOPBridge equivalence methodology

Status: accepted (phase 5B); extended in phases 5C and 5D · Date: 2026-12-04 (5C extension 2026-12-05)

## Context
Phase 5 must *show* that running the original R packages through OMOPBridge gives
the same results as native R. Running the same code is not, on its own, evidence of
the same results.

## Decision
- **Two sides.**
  - Side A (the reference) is native R in its own `Rscript` process, running a
    workflow written in R (`tests/r/*.R`).
  - Side B makes the same calls through OMOPBridge's Python proxies. It does not
    source the R file, because that would test nothing of the Python API.
  - Each side uses its own database, built from the same checksummed dataset files.
  - Both use the same R, packages, parameters and seeds.
- **Canonical encoding** (identical rules in R `canon()` and Python `canon_frame()`):
  - integer64 becomes a decimal string, exact beyond 2^53;
  - Date becomes `YYYY-MM-DD`;
  - POSIXct becomes epoch seconds, so results do not depend on the time zone;
  - NA becomes null.
  Column classes are compared separately, so encoding never hides a type change.
- **Comparison** (`tests/equivalence.py`):
  - Discrete values are compared exactly: identifiers, counts, dates, strings,
    classes, SQL text.
  - Floats use `|a−b| ≤ atol + rtol·|b|` with `rtol = 1e-12, atol = 0`, fixed in
    advance. The same code runs on the same machine, so only differences in
    summation order are allowed. A larger tolerance needs a written justification per
    metric before evaluation.
- **Row order** is taken from the workflow. Where upstream leaves it undefined, both
  sides are sorted by full row content, which keeps duplicates. Such results are
  listed explicitly (`UNORDERED`), and a test records the upstream cause:
  omopgenerics' `arrange.cdm_table` maps `arrange()` on lazy tables to
  `dbplyr::window_order()`, so no `ORDER BY` is emitted.
- **Run-dependent values** such as `summary(cdm)`'s snapshot date are first checked to
  be today's date, then masked. They are never just dropped.
- **Failures** write both outputs and the list of differences to
  `validation-results/<label>-<time>/` and fail the test. Scientific comparisons are
  never skipped. Environmental skips state their reason; PostgreSQL without a URL is
  reported as "not validated".
- **Scope.** This establishes *computational* equivalence. It says nothing about the
  clinical or methodological correctness of the analyses themselves.

## Related core change
R function proxies can now be passed as arguments (`base.lapply(df, base["class"])`),
through `RFunction.__omopbridge_sexp__` in central conversion. This is generic, with
no package-specific code.


## Phase 5D extension: the reusable framework

The comparison utilities moved out of the tests into `validation/`, a research
package at the repository root. It is not part of `omopbridge`. `tests/equivalence.py`
was retired, and the 5B DuckDB/PostgreSQL workflow now uses the same encoders and
comparator.

- **Canonical table.** Every recorded output is `{columns, classes, nrow, data}`.
  Vectors are one-column tables named `value`.
  - integer64 becomes a decimal string.
  - Date becomes `YYYY-MM-DD`.
  - POSIXct becomes epoch seconds, compared exactly.
  - Doubles are written with `%.17g` in R and `repr` in Python; both round-trip
    exactly. `NaN`, `Inf` and `-Inf` are written as those strings.
  - NA becomes null. The Python encoder asks R for NaN positions, because pandas
    merges NA and NaN.
  - Factors become labels; their class is recorded.
  A test feeds one data frame containing every special value through both encoders,
  and they must agree exactly.
- **Floats.** `|a−b| ≤ atol + rtol·|b|` with b the reference.
  - The defaults are rtol 1e-12 and atol 0, so a reference value of exactly 0 must be
    matched exactly.
  - NaN only matches NaN, ±Inf only the same infinity, and NA only NA.
  - Every result records its tolerance and its maximum absolute and relative
    differences.
  - A per-result tolerance needs a `justification`, or the runner refuses it.
  - Values are never rounded to manufacture equality.
- **Unordered results.** Rows are matched as multisets on all exactly-compared
  columns. Missing, additional and multiplicity differences are reported separately.
  Floats are then compared within each matched group.
- **Statuses.** `exact`; `equivalent` (only float differences, all within tolerance);
  `failed`; `skipped`; `not_validated`. `validation/status.json` lists areas without a
  passing comparison, and every report shows it.
- **Execution.** `validation/runner.py` runs `reference.R` (Rscript) and `bridge.py`
  (Python), each in a fresh process with the same parameters, `TZ`, `LC_ALL`, seed
  and dataset folder. It keeps both outputs, the redacted logs, `report.json` and
  `report.md` under `validation-results/<benchmark>/<run-id>/`. It records both
  environments (R and package versions, RNG kind, TZ, locale), the host and the
  OMOPBridge git commit, with `+uncommitted` when the tree has changes.
- **Dataset integrity** (`validation/datasets.py`).
  - Datasets are pinned by sha256 and size.
  - A missing file raises `DatasetMissingError`; nothing is downloaded implicitly.
  - A mismatch raises `DatasetIntegrityError`, and the file is left in place for
    inspection.
  - By default the full hash is cached and keyed by size and mtime, then recomputed
    when either changes. GiBleed takes about 0.02 s to hash; the 0.8–1.4 GB datasets
    take seconds. `OMOPBRIDGE_DATASET_VERIFY=always` re-hashes on every use and should
    be used for formal runs.
  - All OMOP tests verify GiBleed before use.
- **The comparator is itself tested.**
  - 11 deliberate corruptions of synthetic tables (missing, additional and duplicated
    rows; dates; NA; NaN; Inf; out-of-tolerance and near-zero changes; identifiers)
    must fail in both ordered and unordered mode.
  - So must structural, class, integer64 and metadata changes.
  - 12 corruptions of the *real* IncidencePrevalence outputs must fail, each in
    exactly the result that was corrupted.
  - Reordered rows and float noise within tolerance must pass.
- **Reporting.** `examples/validation-report.qmd` (Quarto) only reads the framework's
  JSON and contains no comparison logic. `examples/benchmark.qmd` remains the
  interactive mixed-language demonstration.

## Phase 5C extension: empty results, lists, numeric text, exclusions, native reproducibility

Added generically to the framework while validating nine packages. No change
loosens an existing check.

- **Kind and object class.** Every canonical table records `kind` (`NULL`, `vector`,
  `data.frame`, `list`) and `object_class` (the R class vector, e.g.
  `summarised_result`, `codelist`). Both are compared exactly, before any values.
- **Lists of atomic vectors** (codelists, named lists) are encoded as rows of
  `(name, position, value)`. An empty element becomes one row with position 0 and
  value NA, so it cannot disappear. Element classes are compared like columns.
- **Empty results.** NULL, empty vectors, zero-row data frames with a schema and
  empty specialised objects are encoded and compared structurally (kind, classes,
  columns, dimensions). If both sides are empty, the result is `not_validated` with
  the reason "not evidence of scientific equivalence", unless `spec.json` declares
  `expected_empty` with a reason. A declared-empty result that has rows in native R
  fails. Different empty structures (NULL against a zero-row frame, or a different
  column type) fail. Benchmarks use non-empty fixtures wherever possible.
- **`numeric_text`.** `summarised_result` stores numbers as text. With
  `{"column", "type_column", "types"}`, values whose type is listed (for example
  `numeric` or `percentage`) are compared as doubles under the result's tolerance.
  All others (integer, date, character) stay exact text, and the type column itself
  is compared exactly.
- **`exclude_columns`** maps a column to a mandatory, non-empty reason. It is used
  only for outputs that are not reproducible in native R itself (wall-clock time
  stamps, row-order surrogate keys). Exclusions are listed in every report. All other
  columns are still compared.
- **`reference_repeats: 2`** runs native R a second time in a fresh process. The
  report's `native_reproducibility` gives the R-vs-R comparison, which is the
  baseline any tolerance is justified against.

  If a result also fails R-vs-R, `compare.apply_native_reproducibility`:
  1. finds the columns native R does not reproduce;
  2. compares OMOPBridge with native R on the remaining stable columns. A
     difference there keeps the result `failed`. Agreement gives `not_validated`,
     never a pass, with the stable comparison recorded.

  If native R also changes *which rows exist* (different row counts, or rows
  missing, added or duplicated between its runs), row counts are not reproducible.
  The stable columns are then compared as sets of distinct rows, and the report
  records `compared_as: distinct rows`. A changed stable value still fails. All
  differences are always kept.

  This refinement came from a real case. In one network-suite run, two native R runs
  happened to give TreatmentPatterns `counts_age` the same row count (88 and 88), but
  with different rows. Constant columns then made the row count look "stable", and
  the earlier rule wrongly reported the OMOPBridge run's 87 rows as a discrepancy.
- **Scope.** Each result is `full`, meaning every column was compared, or
  `partial`, meaning it was compared after documented exclusions or on stable
  columns only. Reports show exact full equality separately from equality after
  exclusions. Where a surrogate key is excluded, the benchmark also records a
  canonical representation keyed by a stable identifier (for example
  TreatmentPatterns histories by CDM `subject_id`) and compares it in full.
- **Input equivalence.** Benchmarks record their input tables as `input_*`
  results (`Recorder.record_inputs` / `omb_record_inputs`). The report's `inputs`
  field states whether every input matched.

**Discrepancy origins** used in reports:

- OMOPBridge conversion: fixed in the core with a regression test.
- Validation encoder: fixed in `validation/` with a test.
- Benchmark script mismatch, such as Python `int` against R double `1`: the script
  is fixed.
- Native-R nondeterminism: shown by `reference_repeats`.
- Floating-point summation order: within the justified tolerance.

**Strict spec validation** (`validation/spec.py`, standard library only). The runner
validates each `spec.json` before it starts native R or OMOPBridge. The validator
rejects:

- unknown or duplicate keys at any level;
- missing required fields;
- wrong types (booleans are not numbers, and strings are not coerced);
- `NaN` and `Infinity`;
- negative or non-finite tolerances;
- non-default tolerances without a justification;
- column exclusions and expected-empty results without a reason.

Every error names the file and the field path, and all errors are reported together.
Free-form benchmark inputs (`parameters`) are passed through unchanged, after the
duplicate-key check. This replaces the runner's earlier ad-hoc justification check.
`compare_outputs` keeps its own reason checks for specs passed as Python dicts.
