# Pythonic analytics extension: implementation report

Date: 2026-12-07. Base: Phase 5G.2, commit `a7ca1f8`. Decisions, evidence and limits:
[ADR 0012](../../decisions/0012-pythonic-analytics.md). **Not committed; awaiting checkpoint
approval.**

## Delivered
| Item | Form | Files |
|---|---|---|
| `RObject.pipe(fn, *args, **kwargs)` | generic method | `omopbridge/objects.py` |
| Safe value binding `r.expr(code, **values)` with `!!name` | `r.expr` extension + R helper `bind_expr` (31 helpers) | `omopbridge/runtime.py` |
| Reusable R language objects (`r.expr(obj)`, composition) | `r.expr` extension | `omopbridge/runtime.py` |
| Database-side materialisation in an explicit write schema | documented pattern (dbplyr `compute` + `in_schema`; CDMConnector route) | ADR 0012, README, notebook 09 |
| DBI batched retrieval | documented pattern (`dbSendQuery`/`dbFetch`/`dbClearResult`) | ADR 0012, README, notebook 09 |
| Demonstration | notebook | `examples/09_database_native_analytics.ipynb` |

## Verification
Source fingerprint `e9e91756…`, identical at the start and end.

- **`tests/test_pythonic_analytics.py`:** 15 tests; results compared with native R run
  separately (`Rscript`), plus generated SQL.
- **The 10 scientific benchmarks:** 0 failed; 210 result sets.
  CohortCharacteristics is back to 16 exact + 2 equivalent, consistent with the native-R
  variability recorded at 5G.2.
- **Offline suite:** **429 passed, 13 skipped, 0 failed** (includes the conversion
  contract, the backend isolation AST test and runtime safety).
- **9 notebooks:** 0 cell errors.
- **Network suite:** not rerun. No network or installer code changed; it last passed at
  5G.2 (422 passed).

## Limitations
See ADR 0012, "Measured limits":
- batching does not bound whole-process memory on in-process DuckDB;
- per-batch dtypes follow the pandas policy;
- the duckdb driver returns `BIGINT` as double unless `bigint = "integer64"`;
- the CDMConnector `compute()` route overwrites existing tables;
- PostgreSQL is not validated (next checkpoint).
