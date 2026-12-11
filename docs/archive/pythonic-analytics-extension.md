# Proposal: minimal Pythonic analytics extension

Status: **implemented for review (2026-12-07)**; decisions and measured evidence in
[ADR 0012](../decisions/0012-pythonic-analytics.md), demonstration in
`examples/09_database_native_analytics.ipynb`. Items 1–3 are implemented; items 4–5 are
documented patterns with measured limits (batched retrieval is **not** bounded-memory on
in-process DuckDB). Follows master
plan §8a. Focused feasibility experiments start after Phase 5G.1 is accepted, and
implementation follows only if they succeed. No Ibis, no new dependencies, no
package-specific wrappers, no new architectural layer.

## Existing functionality (verified)
- Every dplyr, dbplyr, rlang, DBI and CDMConnector function is callable through package
  proxies.
- `r.expr("...")` splices unevaluated R expressions (non-standard evaluation).
- Lazy tables stay lazy; inspection runs no query; implicit `to_pandas()` is refused.
- SQL inspection (`dbplyr.sql_render`), in-database materialisation
  (`dplyr.compute(..., temporary=False)`, verified on DuckDB) and explicit retrieval
  (`collect().to_pandas()`, exact integer64 and NULLs).

## Proposed, in priority order

### 1. `RObject.pipe(fn, *args, **kwargs)`
Generic method chaining for any R function. `x.pipe(f, a, k=v)` is `f(x, a, k=v)`:

```python
(cdm["person"]
   .pipe(dplyr.filter, r.expr("year_of_birth >= 1950"))
   .pipe(dplyr.count, r.expr("gender_concept_id"))
   .pipe(dplyr.compute, name="person_counts", temporary=False))
```

**Experiment:** chaining keeps laziness, results and ownership exactly as nested calls
do (compared with native R).

### 2. Safe value binding in expressions
Python values are converted by the conversion policy and injected with rlang, never
formatted into strings:

```python
r.expr("year_of_birth >= cutoff & gender_concept_id %in% genders",
       cutoff=1950, genders=[8507, 8532])
```

**Experiment:**
- which rlang mechanism works through the `call` helper (`!!`/`rlang::inject`, or
  `.env` binding);
- SQL translation of bound values (dates, integer64, strings with quotes, NULL);
- no string interpolation anywhere.

### 3. Reusable R language objects
Allow an existing R language object (e.g. from `rlang::expr`, or a previous `r.expr`)
to be spliced as an expression, so expressions can be built once and reused.

**Experiment:** splicing through the `call` helper without evaluation, with identical
SQL.

### 4. Batched retrieval through existing DBI functions (pattern first)
`dbSendQuery` / `dbFetch(res, n)` / `dbHasCompleted` / `dbClearResult`, called through
OMOPBridge. **`dbFetch(n)` is not assumed to stream with bounded memory.** The experiment
must verify, per driver (DuckDB first; PostgreSQL once validated):
- **Driver-level memory:** peak RSS of the R process across batches, compared with a full
  collect. Does the driver buffer the whole result?
- **Exact datatype preservation per batch:** integer64/BIGINT, dates and time zones,
  NULLs, and the same types in every batch (no per-batch type drift, e.g. all-NULL
  batches).
- **Resource cleanup:** `dbClearResult` on normal completion, on Python exceptions and on
  interruption; no leaked result sets.
- **Early termination:** stopping after k batches releases the result and the connection
  stays usable.
- **Transaction behaviour:** fetching inside and outside transactions; concurrent
  statements on one connection.

A small generic helper is considered only after this, with an ADR.

### 5. Explicit write-schema targeting
Persistent analytical tables must explicitly target the authorised write schema
(`dbplyr::in_schema`, `DBI::Id`, or the CDM reference's write schema). They must never
rely on a connection's default schema, never write to CDM or vocabulary schemas, and
never overwrite without explicit permission.

**Experiment:** the target schema is confirmed for `compute()` and the CDMConnector
helpers on DuckDB, then PostgreSQL.

## Deferred, not ruled out
**Python-native expression construction:** a lightweight builder that produces *original R
expressions* with existing rlang capabilities (no SQL compiler). It is considered only
after 1–3 have been evaluated in use.
