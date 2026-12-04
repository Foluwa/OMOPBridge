# ADR 0004 — Flat module layout and minimal public API

Status: accepted (phase 0) · Date: 2026-12-04

## Decision
Follow the plan's §16.2 flat file set: `runtime.py`, `package.py`,
`introspection.py`, `conversion.py`, `objects.py`, `exceptions.py`, `__init__.py`.
The package sits at the repository root (`omopbridge/`) rather than under `src/`:
the existing editable install already resolves it, and moving to `src/` later is
a packaging-only change. The original single-file prototype was split along these
responsibilities and removed (no flat module retained beside the package).

Public API for 0.1: `configure`, `diagnostics`, `import_package`, `Runtime`,
`Package`, `RFunction`, `RObject`, `r` (`vector`, `na`, `formula`, `expr`, `eval`,
`missing`), `register_converter`, typed errors. `Environment`, `install_package`,
`datasets` (OMOP), `artifacts`, `applications`, `reports` are not exposed until
implemented.

Naming: `pkg.fn` resolves an exact export, else a unique snake_case alias
(`t.test`→`t_test`, `readRDS`→`read_rds`); ambiguous aliases raise
`AmbiguousNameError`; `pkg["exact.name"]` accepts only exact names. Exact names win
over aliases. Keyword arguments accept exact names, unique aliases of formals, and
unique aliases of S3 method formals for generics; anything else goes to `...` if
present, otherwise `ArgumentError`. Execution options use `fn.invoke(..., convert=)`
so they never collide with R argument names.
