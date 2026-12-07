# ADR 0012 — Pythonic analytics on R's own machinery

Status: accepted for review (2026-12-07) · Proposal:
[`docs/proposals/pythonic-analytics-extension.md`](../proposals/pythonic-analytics-extension.md)
· Principles: master plan §8a.

## Context
Python users need to express database analytics (filter, join, aggregate, persist,
retrieve) without writing R in Python strings, and without OMOPBridge becoming a second
query engine. dplyr, dbplyr, rlang and DBI already compile and run these operations in
the database.

## Decision
Three small, generic capabilities. Everything else is existing R functionality, used as
documented patterns.

1. **`RObject.pipe(fn, *args, **kwargs)`** is `fn(obj, *args, **kwargs)`. Method chaining
   with any function (any R package's function proxy, or any Python callable). No
   evaluation or collection beyond what `fn` does, so lazy tables stay lazy. The SQL is
   identical to nested calls (tested).
2. **Safe value binding:** `r.expr(code, **values)`.
   - Values are converted by the conversion policy and injected where the expression says
     `!!name`, by rlang quasiquotation in the OMOPBridge R helper `bind_expr`. **No string
     interpolation.**
   - `!!` makes a bound value unambiguous next to a column of the same name.
   - Every bound value must be referenced; an unresolved `!!name` fails immediately.
   - rlang is needed only when binding (it is a dplyr dependency).
3. **Reusable language objects:** `r.expr(obj)` accepts an existing R language object
   (a previous `r.expr`, or `r.eval("quote(...)", convert="preserve")`). Bound expressions
   compose (`r.expr("!!a & !!b", a=e1, b=e2)`). Inspect with `str(expr)`.

**Patterns, no new code:**
- **Materialisation:** `dplyr.compute(q, name=dbplyr.in_schema(write_schema, name),
  temporary=False)`, which refuses to overwrite unless `overwrite=True`. Or `compute()` on
  a CDM table, which targets the CDM's write schema (`cdmFromCon(..., writeSchema=...)`)
  but **overwrites silently** (upstream behaviour).
- **Batched retrieval:** `dbSendQuery`, a `dbFetch(res, n)` loop, then `dbClearResult` in
  `finally`.

## Evidence (DuckDB; tests in `tests/test_pythonic_analytics.py`)
- **Binding:** numbers, quoted strings (`'O''Brien'`, and a hostile `x') OR (1 = 1` kept as
  a literal), Dates (`'2015-01-01'::date` / date literal), integer64 (exact
  `9007199254740993` in SQL), vectors (`IN (...)`), NA (`= NULL`, like R) and a
  column/value name collision. Results equal **native R run separately** (`Rscript`);
  generated SQL checked.
- **Materialisation:** the table appears only in the named schema, not the default one;
  overwrite is refused by default on the dbplyr route.
- **Batches:** types consistent per the pandas policy; integer64 exact; cleanup on normal
  completion, on an exception and on early termination; the connection stays usable; a
  transaction is honoured.
- **Demonstration:** `examples/09_database_native_analytics.ipynb`. Its aggregate equals
  native R.

## Measured limits (recorded, not hidden)
- **Batching memory:** on in-process DuckDB, whole-process peak RSS for 1M rows was
  471 MB for a full collect and 343–365 MB in 50k batches. Early stop after 100k rows still
  cost +120–144 MB: the duckdb driver materialises results, and the engine shares the
  process. Keyset pagination did not bound it either. **`dbFetch(n)` is not bounded-memory
  streaming here.** Client–server databases: workstation experiment 6.
- **Per-batch dtypes** follow the pandas policy: an integer column is `Int32` in a batch
  with NA and `int32` in one without; `pd.concat` restores `Int32`. integer64 is always
  `Int64`.
- **R-side precision:** the duckdb R driver returns `BIGINT` as double unless the
  connection uses `bigint = "integer64"`. IDs above 2⁵³ then lose precision inside R,
  before OMOPBridge. omock's GiBleed connection uses the default (counts arrive as
  doubles).
- **The CDMConnector `compute()` route overwrites** existing tables in the write schema.
- **PostgreSQL** (2026-12-07, `docs/audits/postgresql-validation.md`): validated on 17.12
  in a disposable container. RPostgres `dbFetch(n)` **does stream with bounded client
  memory** (flat from 1M to 4M rows); server-side cursors add nothing. Per-batch pandas
  dtypes drift for integer and logical columns (NumPy vs nullable) by default;
  `to_pandas(nullable=True)` gives one schema for every batch (tested on DuckDB and
  PostgreSQL, including all-NULL and zero-row batches).
  Other databases: not validated.

## Deferred
- A Python-native expression builder that constructs original R expressions with rlang
  (no SQL compiler): reconsider after `pipe` and binding have been used in practice.
- A batch-retrieval helper: only if the workstation experiments show a pattern worth
  encapsulating.
