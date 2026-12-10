# Known limitation: errors raised inside `r.eval` are not structured

Recorded 2026-12-10, during Phase 10 CP1. It occurs in **embedded** execution and is not an
RSession regression: RSession reproduces it exactly, because the same code runs in the
child. It is recorded here and **not** fixed in Phase 10.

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

## Status
Not scheduled. A fix belongs in the embedded runtime's `r.eval` error capture (`runtime.py`)
and needs its own review. It is out of scope for Phase 10.
