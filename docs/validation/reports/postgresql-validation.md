# PostgreSQL validation and streaming findings

Date: 2026-12-07. Code: commit `53787dc` (Pythonic analytics checkpoint) plus the test
changes listed below. Data: GiBleed and synthetic tables only. **Not committed; awaiting
review.** The PostgreSQL and streaming parts are separate checkpoints.

## Environment (disposable, local only)

| Item | Value |
|---|---|
| Image | official `postgres:17`, **PostgreSQL 17.12** (Debian 17.12-1.pgdg13+1), linux/arm64 |
| Digest (pinned) | `postgres@sha256:97fb53376be3e4fb1a8a61421daa69dcc3bf2fa39bda3259f5245f9a455af1a9` |
| Container | `docker run --rm --name omb-pg17 --memory 2g --memory-swap 2g --cpus 2 -p 127.0.0.1:5433:5432 --env-file <local env file> <digest>` |
| Network | bound to `127.0.0.1:5433` only |
| Credentials | random password in a local env file outside the repository (mode 600); passed to tests as `OMOPBRIDGE_POSTGRES_URL`; never printed or committed |
| Docker | Docker Desktop 29.10.1 (already installed); CLI called by full path; no system installation was needed |
| R driver | RPostgres 1.4.10, DBI 1.3.0, connections with `bigint = "integer64"` |

## Part A: functional and scientific validation (PostgreSQL checkpoint)

**1. Existing 5B database workflow** (`tests/test_omop_5b.py::test_database_workflow_equivalence[postgres]`):
OMOPBridge vs native R run separately (`Rscript`), each on its own schemas in the same
PostgreSQL. **20 of 20 result sets exact:**
- CDM classes and tables;
- person classes, count, IDs and types;
- NA counts;
- join and aggregate (observation periods by gender);
- generated SQL;
- a persisted `compute()` table;
- cohort generation (classes, members, counts, attrition, settings);
- `summary()`;
- exact `BIGINT` (`9007199254740993`) with a rolled-back insert absent;
- the write-schema tables;
- validity after disconnect.

The other 5B tests (lazy inspection runs no query, only reduced results cross into
Python, connection lifecycle and transactions) also pass.

**2. Pythonic analytics** (`tests/test_pythonic_analytics.py`, now parametrised over the
engines in `tests/db_backends.py`). On PostgreSQL, **14 tests pass**:
- `pipe` chaining keeps queries lazy, with SQL identical to nested calls;
- bound values (numbers, quoted strings, Dates, vectors, NA, column/value collision)
  give results equal to native R; the SQL is checked;
- integer64 binding is exact; a hostile string stays a literal;
- expressions are reusable and composable;
- `compute()` targets only the explicit write schema and refuses to overwrite without
  `overwrite=True`;
- the DBI batch pattern (types, cleanup, early termination, exception) works;
- `BIGINT` beyond 2⁵³, `DATE`, `TIMESTAMP`/`TIMESTAMPTZ` with µs, NULLs and an all-NULL
  column, all created by SQL in the database.

**Timestamps:** microseconds arrive as the nearest R POSIXct double, within 1 ns and
exact after rounding to µs. This is the documented inherent R limit, the same on DuckDB.

Test changes:
- `tests/db_backends.py` (new): engine configuration only;
- `tests/test_pythonic_analytics.py`: parametrised fixture; dialect-neutral SQL check
  (PostgreSQL quotes identifiers); the types test.

**Not covered on PostgreSQL:** the 10 package benchmarks (`validation/`) run on DuckDB
only. PostgreSQL scientific equivalence rests on the 5B workflow above (including cohort
generation). Running all 10 on PostgreSQL is a workstation item.

## Part B: streaming (streaming checkpoint)
Synthetic tables of 1M, 2M and 4M rows (`BIGINT` IDs up to 1.2e16, `DATE`, integer with
NULLs, text). Batch size fixed at 50,000. Each mode ran in a fresh process; client =
whole embedded Python/R process (peak RSS above its post-connect baseline); server =
container memory (`docker stats`), sampled separately.

| Rows | `dbFetch(50k)`, all | `dbFetch`, stop after 2 | server cursor `FETCH 50000`, all | server peak |
|---|---|---|---|---|
| 1M | +89 MB | +58 MB | +90 MB | 132–147 MiB |
| 2M | +100 MB | +54 MB | +94 MB | 130–153 MiB |
| 4M | +92 MB | +52 MB | +96 MB | 144–156 MiB |
| 1M, single `dbGetQuery` | +267 MB | | | |

**Findings:**
- **RPostgres `dbFetch(n)` genuinely streams.** Client memory stays flat while the table
  grows fourfold with a fixed batch size; a whole-table query costs about 3× more already
  at 1M rows.
- **Server-side cursors** (`DECLARE … CURSOR` / `FETCH n` inside a transaction) are
  correct but bring **no further benefit**; plain `dbFetch` is sufficient.
- **Exact IDs:** `BIGINT` up to 1.2e16 is exact in every batch (`integer64` → `Int64`).
- **Cleanup:** `dbClearResult` in `finally` on completion, early termination and a Python
  exception; the connection stays usable afterwards.
- **Not tested:** an R-level interrupt (Ctrl-C) while the driver is inside `dbFetch`.
- **Server memory** is about 130–156 MiB regardless of table size (2 GB limit).
- **Contrast with in-process DuckDB** (ADR 0012): there, the engine shares the process and
  batching did not bound memory.

**Datatype stability across batches:**
- R column types are stable in every batch, including all-NULL batches (`integer`,
  `logical`, `integer64`, `numeric`, `character`, `Date`).
- The pandas conversion is stable for `integer64` (`Int64`), double, text and dates.
- **It drifts for integer (`int32` ↔ `Int32`) and logical (`bool` ↔ `boolean`)**: the NumPy
  type is used in a NULL-free batch, the nullable type otherwise. This is the existing
  pandas policy applied per batch.

  **Resolved (approved follow-up):** `to_pandas(nullable=True)` /
  `to_python(converter="pandas", nullable=True)` always uses `Int32`/`boolean` for R
  integer/logical columns. Batches with no NULLs, partial NULLs or all NULLs, and
  zero-row results, then share one schema (tested on DuckDB and PostgreSQL). The default
  is unchanged.

**Suitability for incremental ML:** suitable on PostgreSQL. Bounded client memory and
exact IDs make `dbFetch` batches usable for `partial_fit` and DataLoader-style
iteration, with the dtype normalisation above.

**Decision:** no batch-retrieval helper. The existing DBI pattern is sufficient on
PostgreSQL. It is documented, with the dtype caveat.

## Future enhancement (recorded, not implemented)
A single validation runner that executes the database tests on every configured engine.
`tests/db_backends.py` already separates engine configuration from the analytical tests,
so the runner only needs to set each engine's environment (e.g.
`OMOPBRIDGE_POSTGRES_URL`) and call pytest.

## Remaining limitations
- PostgreSQL 17.12 on macOS arm64 via Docker only. Other PostgreSQL versions, SQL
  Server, Oracle and Linux are not validated.
- The 10 package benchmarks are not yet run on PostgreSQL.
- Streaming was measured up to 4M rows. Larger scales and server-side tuning are
  workstation items.
- The CDMConnector `compute()` route overwrites (ADR 0012); the dtype drift above.
