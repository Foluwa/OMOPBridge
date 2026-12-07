# ADR 0001 — Runtime selection: embedded R through rpy2

Status: accepted (phase 0) · Date: 2026-12-04

## Context
OMOPBridge must run original R implementations from Python. The proof of concept
(a raw-rpy2 GiBleed/PostgreSQL experiment, not in this repository) showed rpy2 can
drive CDMConnector, but also exposed integer64 and Date conversion faults.

## Decision
- One embedded R per Python process via rpy2 (`rpy2>=3.5`; validated with 3.6.9,
  R 4.5.2, Python 3.9, `RPY2_CFFI_MODE=ABI`). `configure()` initialises it lazily.
- Every R interaction is serialised by a process-wide re-entrant lock and runs in a
  scoped rpy2 conversion context containing only rpy2's neutral `default_converter`.
  The global rpy2 converter is never modified, and rpy2's pandas/numpy converters
  are not used (they silently turn int64 overflow into strings, -2^31 into NA and
  `datetime.date` columns into ordinal numbers).
- Functions are called through one R helper that binds arguments to symbols in a
  fresh environment (child of the global environment) and evaluates
  `pkg::name(arg = arg, ...)`. This gives readable `match.call()`/`substitute()`
  results, avoids deparsing inlined data in errors, preserves promise/default
  semantics and lets `r.expr()` splice code for non-standard evaluation.
- Internal helper calls quote language/symbol arguments, because rpy2 inlines values
  into the evaluated call and would otherwise evaluate them.
- R errors become `RExecutionError` with the original message, call and condition
  classes; R warnings are re-issued as Python `RWarning`s.
- The runtime records its PID; use after `fork()` raises `RuntimeStateError`.

- Phase 5G.1 (ADR 0011): every rpy2 use moved behind OMOPBridge's backend contract;
  `omopbridge/_rpy2_backend.py` is the only production module that imports rpy2. The
  decisions above (one embedded R, the neutral converter context, the `call` helper,
  argument quoting, error capture, the fork guard) are unchanged and now live in
  `Runtime` (OMOPBridge's) or `Rpy2Backend` (rpy2-specific).

## Consequences
Thread-safe in the sense of serialised, not parallel. Multiple R versions or
conflicting package versions need separate processes (phase 10 workers). Phase 3
added explicit R selection before initialisation and `omopbridge doctor`
(see ADR 0006).
