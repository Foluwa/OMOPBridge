# Errors raised inside `r.eval`: recorded limitation, now fixed

**Fixed 2026-12-10** (see "Fix" at the end). The original record, made during Phase 10 CP1, is
kept below. The limitation affected **embedded** execution and, because the same code
runs in the child, RSession too.

## Observation (embedded, R 4.5.2, rpy2 3.6.9)

| Call | `RExecutionError` message | `r_classes` | `r_call` | `r_cause` |
|---|---|---|---|---|
| `r.eval("stop('plain')")` | `Error in eval(parse(...), globalenv()) : \n  plain` | `()` | `''` | `None` |
| `r.eval("rlang::abort('outer')")` | `Error:` (the message line is lost) | `()` | `''` | `None` |
| `r.eval("rlang::abort('outer', parent = simpleError('inner cause'))")` | `Error: \nCaused by error:\n! inner cause` | `()` | `''` | `None` |
| `r.eval("stop(<classed condition 'myError'>)")` | `Error: m` | `()` | `''` | `None` |
| `rlang.abort("outer", parent=base.simpleError("inner cause"))` (package call) | `R error in eval(cl, env): outer\nCaused by error:\n! inner cause` | `('rlang_error', 'error', 'condition')` | `eval(cl, env)` | `{'message': 'inner cause', 'classes': [...]}` |

R also prints the error, and for rlang the backtrace, to the console.

Errors from **package function calls** are fully structured. Those from `r.eval(text)` keep
only the console text: no condition classes, no call, and no parent condition.

## Impact
- Code that branches on `r_classes` (for example, to recognise a classed rlang error) works
  for package calls, but not for `r.eval`.
- The message is still shown to the user, though for rlang errors the main message line can
  be missing from `str(exc)`.

## Workaround
Call package functions through `import_package`. Alternatively, wrap the expression with
`r.expr(...)` and evaluate it through a package call (`base.eval(r.expr("..."))`), which
uses the structured path.

## Fix (2026-12-10)
`r.eval` now captures errors with the record that package calls already used
(`h$error_record`), so `RExecutionError` carries `r_message`, `r_classes`, `r_call` and
`r_cause`. RSession needs no change of its own. Tests: `tests/test_r_eval_errors.py`.

**Intended changes in how errors look:**
- `str(exc)` starts with `R error: ...` or `R error in <call>: ...`, as for package calls.
- `r_message` is R's own message, without the `Error in ... :` prefix.
- `r_call` is empty when the only call is OMOPBridge's own `eval(parse(...))`.
- R no longer prints the error, or an rlang backtrace, on the console. Other output is
  unchanged.
- As with package calls, the error is caught, so `options(error=)` and
  `globalCallingHandlers()` error handlers do not run, and R's `traceback()` is not updated.

## R warnings (fixed separately, 2026-12-11)
Comparing native R, package calls and `r.eval` under each `options(warn = )` found two defects:

| `options(warn)` | Native R | Package calls before | `r.eval` before | Both now |
|---|---|---|---|---|
| `-1` | hidden | **shown** | hidden | hidden |
| `0` | shown after the call | Python `RWarning` | **withheld**, then shown beside a later error | `RWarning` |
| `1` | shown at once | `RWarning` | console text | `RWarning`, when the call ends |
| `2` | **error** | **returned a value** | error | error |

Package calls and `r.eval` now share one capture (`h$capture`). It steps aside wherever R's own
settings decide (`warn < 0`, `warn >= 2`, `warning.expression`), and never changes them. Tests:
`tests/test_r_warnings.py`, with native R as the reference.

**Differences from native R that remain:**
- at `warn = 1`, warnings arrive when the call ends, not as they happen;
- R's `last.warning` / `warnings()` is not updated, because the warnings go to Python;
- `globalCallingHandlers()` warning handlers do not see captured warnings.

These already applied to package calls. Warnings raised while a package **loads** use separate code,
which still ignores `options(warn = )`.
