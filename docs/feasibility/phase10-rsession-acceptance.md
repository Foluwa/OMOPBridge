# Phase 10 CP2: RSession acceptance

Date: 2026-12-10. Design: ADR 0014. Feasibility: `phase10-rsession-feasibility.md` (CP1,
accepted). **Status: accepted. macOS and
Linux validation complete for commit `c819963`. Phase 10 is closed.**

Throughout, *established* means observed in the runs below, and *expected* means designed
but not observed.

## Production files
| File | Change |
|---|---|
| `omopbridge/session.py` | new: `RSession`, private proxies, bounded I/O, Ctrl-C handling, live output, logs |
| `omopbridge/_session_child.py` | new: the child loop, references, converter refusal, interrupt window, watchdog, private test hooks |
| `omopbridge/exceptions.py` | `RSessionError` added |
| `omopbridge/backend.py`, `_rpy2_backend.py` | one new contract operation, `set_interrupt_pending` (keeps rpy2 isolated in its backend) |
| `omopbridge/__init__.py` | exports `RSession` and `RSessionError` (importing still does not load rpy2) |
| `conversion.py`, `objects.py`, `package.py`, `runtime.py` | **unchanged** |
| `tests/test_rsession.py` | new: 61 tests |
| `validation/rsession_bridge.py`, `validation/runner.py --rsession`, `validation/feasibility/stage2.py --rsession` | validation only: run the unmodified benchmark and Java scripts in a session |
| `examples/12_independent_r_sessions.ipynb` | new |
| `.github/workflows/rsession.yml` | new, manual only |
| README, ADR 0014, CI doc, master plan, `docs/audits/r-eval-condition-capture.md` | documentation |

## Final public API
```python
RSession(environment=None, *, r_home=None, call_timeout=None, startup_timeout=120.0)
session.import_package(...); session.r; session.info(); session.is_running()
session.logs(max_bytes=10 MiB)      # the one approved addition (D3)
session.stop()                      # idempotent; True when the process group is gone
# context manager (optional); RSessionError
```

## D1: Ctrl-C and *Interrupt kernel* (established)
**Mechanism.**
- In the parent, a counting SIGINT handler is installed only during a request, in the
  main thread, and only over Python's default handler.
- Each request carries a sequence number, and a reply must match it.
- In the child, SIGINT sets R's `R_interrupts_pending` flag, only within the evaluation
  window. Outside it, the signal is recorded.
- The grace period is 2 s.

**Finding.** Raising `KeyboardInterrupt` in the child, as rpy2 itself does, did **not**
interrupt CPU-bound R loops. The exception lands in rpy2's callback wrapper and is lost.
The same happens in embedded mode, which is unchanged (recorded for a later decision).

Every scenario ran in a disposable process with a real SIGINT, on Python 3.9 and 3.12;
both agree.

| Scenario | Result | Notes |
|---|---|---|
| `Sys.sleep` | kept, in sync | |
| CPU-bound R loop | kept, in sync | needs the R-flag mechanism |
| R `tryCatch(interrupt=)` returns | kept, in sync | |
| `on.exit` handler | kept, in sync | the handler ran |
| R code that ignores interrupts | **ended** after the grace period (≈3.1 s) | |
| second interrupt during the grace period | **ended** (≈2.1 s) | |
| `parallel::mclapply`, 4 workers | kept, in sync | workers stopped (group back to 1 process) |
| DuckDB long query | kept, in sync | the connection is still usable |
| R6 mutation + `options()` | kept, in sync | **partial effects remain** (`n == 1`, option set): no rollback |
| during argument serialisation (nothing sent) | kept, in sync | |
| during request transmission | kept, in sync | |
| child not reading (request stuck) | **ended** | |
| during a 1.2 GB response | **ended** | conversion and transfer exceeded the grace period |
| near completion (8 fixed offsets; 24 random) | always kept and in sync, or ended | never desynchronised |
| Jupyter *Interrupt kernel*, CPU-bound loop | kept | R state and an `lm` object survived |

**Supported behaviour:**
- R is interrupted.
- The session is kept only if a complete, matching reply arrives within about 2 s.
  Otherwise it is ended.
- `KeyboardInterrupt` is raised either way.
- There is no rollback.
- `stop()` and `call_timeout` always end the session.

## D2: output (established)
- Best-effort relay of new log lines to `sys.stdout` during a call (64 KiB per tick, whole
  lines), plus one catch-up of at most 1 MiB after each reply.
- If the relay falls more than 1 MiB behind, it skips ahead with a marker.
- Output is redacted, and it is shown once (tested).
- The relay never raises and never affects the call.

## D3: logs (established)
- `logs()` returns the last 10 MiB, starting at a whole line, after a marker line stating
  how many bytes were omitted. It seeks to the tail rather than reading the whole file.
- `max_bytes=None` returns the whole log; a positive value chooses another bound; invalid
  values raise `ValueError`.
- Logs stay readable after `stop()`. The directory is removed when the object is
  garbage-collected or Python exits (tested).
- Disk use is not bounded, and there is no rotation.

## Conversion contract (established, macOS, both interpreters)
| Run | Passed | Failed |
|---|---|---|
| embedded (`tests/test_conversion_contract.py`, unchanged) | 79 | 0 |
| session, contract unmodified (raw) | 68 | 11 |
| session, session-aware expectations | 78 | 1, the intentional converter refusal |

`test_conversion_contract_through_a_session` asserts this exact split:
- the 10 raw failures are `isinstance(x, RObject)` assertions;
- the remaining failure is `interface-register-converter`, refused with the documented
  message.

The embedded assertions are not weakened. The 2 not-validated cases stay declared as such.

## Scientific equivalence (established, macOS)
The same benchmark scripts, executed in an RSession (`validation.runner --rsession`), were
compared with independent native R:

| Benchmark | Covers | Result |
|---|---|---|
| cohort_constructor | cohort operations | 17 exact |
| incidence_prevalence | database-native analytics, summarised results | 19 exact |
| cohort_characteristics | summarised results | 16 exact, 2 equivalent (identical to embedded, existing tolerances) |
| patient_profiles | conversion of scientific outputs | 11 exact |

In each run:
- the parent never started R or loaded rpy2;
- the session stopped cleanly.

These benchmarks run database-native, and only results are converted.

## macOS validation (Python 3.9.6 and 3.12.16, R 4.5.2)
- **`tests/test_rsession.py`** (61 tests), with the disposable PostgreSQL 17.12, plus the
  backend isolation, core and rpy2 backend tests: 117 passed, 0 failed, on each interpreter.
- **Full suite, Python 3.9** (regression of the embedded API): 572 passed, 12 skipped,
  **1 failed**. The failure, `test_peak_memory_excludes_the_parent_and_includes_short_lived_peaks`,
  measures resident memory and does not involve RSession. It passed 5 of 5 times when run
  again, as did its whole file (14 tests). The cause is not established. The reruns are
  recorded separately and do not replace the original result.
- **Benchmarks (embedded):** 11 run, no failures.
- **Notebooks 01–12:** all ran without errors.

## Linux validation (run 48665268609, commit `c819963`)
Ubuntu 24.04 x86_64, R 4.6.2, Python 3.12.16, rpy2 3.6.9, NumPy 2.5.5, pandas 3.1.2, Temurin
JDK 21.0.13.1, PostgreSQL 17 service container. This validates `c819963` only, not later changes.

| Stage | Result |
|---|---|
| Full suite (embedded regression and RSession) | 571 passed, 14 skipped, **0 failed** |
| of which `tests/test_rsession.py`, with PostgreSQL | 61 passed |
| Java: FeatureExtraction on GiBleed in a session, vs native R | agrees: 4,844 rows, 1,844 subjects, 54 covariates, same checksum (relative tolerance 1e-12) |
| Java: SqlRender translation and a DatabaseConnector query, vs native R | identical |
| Benchmarks in sessions, vs native R | cohort_constructor 17 exact, incidence_prevalence 19, cohort_characteristics 18, patient_profiles 11; none equivalent, failed or not validated |
| RSession notebook (15), fresh kernel | 8 code cells, no errors |

In the Java runs the parent never started R, and each session stopped cleanly. The suite covers
startup, conversion, crash isolation, stop, timeout, the watchdog, process groups, concurrent
sessions, DuckDB and PostgreSQL.

**Not covered by this run:**
- JDBC drivers: DatabaseConnector reaches DuckDB through DBI, so Java here means SqlRender;
- CohortDiagnostics (not installed: 2 tests skipped), network tests (9), one test needing a
  further feasibility package, and the 2 cases declared not validated;
- other Linux distributions, architectures and Python versions.

## Crash, timeout, cancellation, parent death (established, macOS)
- **Startup failures** (crash, hang, a warning raised as an error), an environment
  mismatch and invalid runtime selection all raise before or at startup and leave no
  process behind.
- **Mid-response crash:** `SIGSEGV` is reported with its exit code.
- **Protocol faults:** a stalled reader, a partial frame that then hangs, and a slow
  response cannot defeat `call_timeout`. `stop()` releases a writer blocked on the pipe.
- **`stop()`** during a sleep, an R loop or `mclapply` releases all callers, and the
  process group is empty afterwards.
- **`call_timeout`** excludes waiting for the request lock.
- **Parent `SIGKILL`** while idle, busy, running `mclapply` or still starting: the
  session group is gone (bound asserted: 15 s; observed under 1 s in CP1). This is
  best effort.
- **Interpreter exit:** normal exit, `del` plus GC, and a daemon thread mid-call all leave
  no process behind. A `ThreadPoolExecutor` worker delays exit until its call ends
  (documented).

## Databases (established, macOS)
- **DuckDB:** in-memory databases are per session; a second writer is refused; the lock
  is released when the writer's session ends; lazy tables stay lazy.
- **PostgreSQL 17.12 (CP1, and the CP2 test):**
  - uncommitted work is rolled back and temporary tables are dropped once the server
    notices the disconnection;
  - with default settings, a running query continued until it ended;
  - with `client_connection_check_interval = '1s'` it ended within about 1 s;
  - previously committed work stays committed;
  - OMOPBridge changes no server settings.

## Notebook acceptance
- Notebook 12 runs from a fresh kernel (test).
- *Interrupt kernel* keeps the session (test).

## Remaining limitations
- POSIX only. Linux is validated on Ubuntu 24.04 x86_64 only.
- **Ctrl-C** cannot stop native code that never checks for interrupts; then the session
  is ended. Partial effects are never rolled back.
- **Long Python-side conversions** in the child can outlast the 2 s grace period, which
  ends the session.
- **Not a security sandbox:** the processes exchange pickles and must trust each other.
  Memory and CPU are shared, and no limits are set.
- **Executor shutdown** waits for running calls.
- **Parent-death cleanup** is best effort.
- **At `c819963`, before later corrections:** embedded Ctrl-C does not stop CPU-bound R loops,
  and `r.eval` errors are unstructured (`docs/audits/r-eval-condition-capture.md`). Both were
  corrected afterwards, outside Phase 10, and are not covered by the Linux run above.
- **Performance:** CP1 figures are indicative only.

## Independent review (before the first push)
Two read-only reviews found defects the tests had missed. All were fixed, and the serious
ones have regression tests:
- a forked copy of the parent could end the parent's session, or delete its log;
- an Environment's `r_version` and `repos` did not reach the session;
- Ctrl-C during `stop()` left the session impossible to stop;
- pipes could be closed while another thread was using them;
- `stop()` could return False while killed descendants waited to be reaped;
- `session.r.expr(..., name=value)` failed;
- a converter for a common type (e.g. `dict`) blocked every call;
- for Linux: the JVM library path, and pipelines that hid failures in `rsession.yml`.

## Commits and CI
- CP0 and CP1: `bee3242`.
- CP2: the commits following `bee3242`.
- CI: run 48665268609 on `c819963`, all stages passed.
