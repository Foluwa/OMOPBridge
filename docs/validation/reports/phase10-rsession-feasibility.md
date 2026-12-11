# Phase 10 CP1: RSession feasibility

Date: 2026-12-10. Code: `c44768c` plus the uncommitted prototype in
`validation/feasibility/rsession/` (`proto.py`, the prototype; `cp1.py`, the experiments X1–X6).
**The prototype is not part of the package**, and nothing in `omopbridge/` was changed for CP1.
This report is the evidence ADR 0014 asks for. **CP1 was accepted on 2026-12-10, and CP2
(production code) was authorised under the decisions recorded at the end of this report.**

- **Machine:** macOS arm64 (10 CPUs), R 4.5.2.
- **Two interpreters**, every experiment run on both:
  - Python 3.9.6 (`.venv`: numpy 2.0.2, pandas 2.3.3, rpy2 3.6.9);
  - Python 3.12.16 (`.venv-py312`: numpy 2.5.5, pandas 3.1.2, rpy2 3.6.9).

  Results agree unless stated.
- **Data:** synthetic only (generated R data, GiBleed via omock, toy packages).
- **PostgreSQL:** the disposable `postgres:17` container (17.12, pinned digest,
  `127.0.0.1:5433`), stopped afterwards.
- **Raw results:** `../OMOPBridge-evidence/phase10-cp1/x{1..6}_py{39,312}.json` (outside the
  repository).
- **Reproduce:** `python validation/feasibility/rsession/cp1.py x1 x2 x3 x4 x5 x6`
  (`OMB_CP1_TAG` names the output files; X5 needs `OMOPBRIDGE_POSTGRES_URL` for its
  PostgreSQL part).
- **Timings are indicative** (one machine, few repetitions; ADR 0010).

## Summary
The architecture in ADR 0014 is feasible as designed. Every hypothesis tested held, with
two corrections and three decisions, all since resolved (see "Accepted decisions"):

- **Corrected: the parent-death watchdog is required.** It is not just an optimisation:
  without it, a busy session outlives its killed parent (X4).
- **Corrected: an executor caveat to document.** A `ThreadPoolExecutor` worker running a
  session call delays interpreter exit until that call ends (X3i).
- **D1, Ctrl-C:** graceful R interruption is conditionally approved, subject to further
  tests.
- **D2, live output:** approved as bounded and best effort.
- **D3, log retrieval:** bounded by default.

## Hypotheses

| # | Hypothesis | Result | Evidence |
|---|---|---|---|
| H1 | A session starts without loading rpy2 or R in the parent, and is ready only when verified | **supported** | X1a: `parent_rpy2_loaded: false`; same `omopbridge` file and versions; startup median 1.96 s (3.9) and 1.95 s (3.12) |
| H2 | The session inherits the parent's effective R and Environment; conflicts are refused before launch | **supported** | X1b: same `R_HOME`; the Environment library is first in `.libPaths()`. X1c: conflicting and invalid `r_home` raise `RuntimeSelectionError`, with no process started |
| H3 | A failed start leaves no process behind | **supported** | X1d: SIGSEGV at startup → `RSessionError` (`SIGSEGV`, 0.48 s); a hang → `startup_timeout` at 5.03 s; a startup warning-as-error raises. In each case the child is gone and `cleanup_ok` is true. X1e: a mismatched Python environment is refused |
| H4 | Sessions are independent: two versions of one package at once, in parallel | **supported** | X1f: `ombtoy` 1.0 and 2.0, two 2 s calls in 2.03 s. X6c: 4 CPU-bound sessions give a 3.5× speedup |
| H5 | The notebook pattern works: create in one cell, use across cells, stop later | **supported** | X1g: a Jupyter kernel, 6 cells; GiBleed lazy-table counts; R messages relayed; after `stop()` the objects raise `RSessionError` |
| H6 | The same analytical behaviour as embedded (conversion contract) | **supported**, with the documented differences | X2a (below) |
| H7 | Ownership is explicit, never silent | **supported** | X1b: all five cross-runtime paths raise `InvalidHandleError`; pickling a proxy raises `TypeError` |
| H8 | `persistent_id`/`persistent_load` handle nested and repeated references without leaks | **supported** | X2b (below) |
| H9 | Bounded I/O: a blocked write or partial read cannot defeat `call_timeout` or `stop()` | **supported** | X3b (below) |
| H10 | `stop()`, `info()`, `is_running()` and `logs()` never wait for a running call | **supported** | X3a, X3h (below) |
| H11 | Parent death cleans up the session without a supervisor | **supported only with the watchdog** | X4 (below) |
| H12 | Killing a session leaves databases consistent | **supported** (DuckDB, PostgreSQL); server-side query continuation is a documented caveat | X5 (below) |
| H13 | Per-operation overhead is small relative to analytical work | **supported** (indicative) | X6 (below) |

No hypothesis was disproved. Two expectations from the design reviews were wrong in detail:
- the watchdog (H11) turned out to be necessary, not merely helpful;
- `call_timeout` and `stop()` interrupt **any** R state, including a busy loop, because the
  parent kills the process group. No R-level cooperation is needed.

## Mechanisms

**Worked:**
- **Child launch.**
  - The child is launched as `sys.executable -c <boot>` with `start_new_session=True`.
  - The protocol uses duplicated, non-inheritable copies of fds 0/1. The child's fds 0/1/2
    are then redirected (stdin to `/dev/null`, stdout and stderr to the session log), so
    native R output can never corrupt the protocol.
- **Framing.** Length-prefixed frames, each carrying a pickled header and a pickled payload
  (protocol 5).
- **Parent I/O.** Non-blocking fds with `select` on a 0.05 s tick. A monotonic deadline is
  checked on every tick for both writes and reads.
- **Locks.** A request lock serialises analytical calls. A separate state lock serves
  lifecycle operations.
- **Termination.** An idle session is first asked to exit normally, so R's exit finalisers
  run. Otherwise, and always afterwards, the existing `environment._kill_process_tree`
  SIGKILLs the whole group. `cleanup_ok` is confirmed with `killpg(pgid, 0)`.
- **Startup verification.** At `ready` the child reports its Python, omopbridge, rpy2,
  numpy and pandas versions, which are compared with the parent's.
- **Errors.** Error envelopes are rebuilt from an explicit list of OMOPBridge exceptions,
  each through its own constructor, plus `KeyError`, `IndexError`, `TypeError`,
  `ValueError` and `AttributeError`. Anything else becomes `RSessionError` carrying
  `remote_type` and `remote_traceback`.
- **Watchdog.** A daemon thread in the child polls `getppid()` every 0.5 s and SIGKILLs its
  own process group on re-parenting. It ran even while R was in a long evaluation.

**Failed or rejected:**
- **`PR_SET_PDEATHSIG`:** rejected before X4. It is Linux-only and thread-scoped (it fires
  when the parent *thread* exits), so it is unsafe with threaded callers.
- **Relying on EOF for parent death:** works only for an idle child (X4).
- **`r.eval` for warnings:** `r.eval` does not relay R warnings, in either mode. Package
  calls do. This matches embedded behaviour and is not a session issue.
- **Prototype bugs found and fixed during CP1:**
  - `PackageNotFoundError.name` and `PackageVerificationError.r_message` were dropped
    during reconstruction; attributes are now restored from the envelope;
  - after a crash mid-response, the exit status could be read before the process was
    reaped ("exit code None"); the parent now waits up to 2 s for it.

## Conversion (X2a)
The full conversion contract (`tests/conversion_contract.py`: 81 cases, 79 validated, 2
declared not validated) was run unchanged. Its `_om()` was pointed at an adapter that takes
`import_package` and `r` from a session and everything else from `omopbridge`.

| Run | Pass | Fail |
|---|---|---|
| embedded | 79 | 0 |
| session, contract unmodified (raw) | 68 | 11 |
| session-aware interpretation: `isinstance(x, RObject)` judged as "is a session object" | **78** | **1** (intentional converter refusal) |

**The unmodified contract does not pass completely through a session.** The raw run has 11
failures. The session-aware interpretation is an adjustment made in the adapter; the
embedded contract's assertions are unchanged.

- **10 of the 11 failures** are `isinstance(x, om.RObject)` assertions. Proxies are not
  `RObject` subclasses, as the design accepted.
- **The remaining failure** is `interface-register-converter`: a parent-registered `Decimal`
  converter is refused instead of silently ignored, by design (below).
- **Identical on both interpreters.**

Other conversion results:
- **Large frame (an interoperability stress test, not the recommended analytical
  model).** 1M rows × 6 columns: `Int32`, `float64`, `object` strings with NA,
  dates from 1890, `category`, `Int64` from integer64. Converted in the session, the frame
  is **exactly equal** (`assert_frame_equal(check_exact=True)`) to the embedded result, with
  identical dtypes.
- **Nested references.**
  - A tibble list column of `lm` fits → pandas `object` column of session proxies, each
    usable in later calls.
  - `to_python()` of a list → dict, with nested `lm` and formula proxies.
  - A NumPy object array of proxies as an argument works.
  - A pandas object column of proxies as an argument → `ConversionError`, the same as
    embedded (parity).
- **Exceptions, the same type and attributes as embedded:**
  - `RExecutionError` (`r_message`, `r_call`, `r_classes`, `function`);
  - `KeyError`, `IndexError`;
  - `PackageNotFoundError` (`name`);
  - `PackageVerificationError` (`outcome`, `r_message`, `name`) from a failing `verify=`
    smoke test;
  - `ConversionError` on `to_pandas()` of a lazy table.

  An unknown child exception → `RSessionError` with `remote_type="proto.CustomChildError"`.
- **Pre-existing, not session-specific:** errors raised inside `r.eval(text)` keep only
  their console text: no classes, no call, no parent. This happens **in embedded mode too**.
  Recorded separately in `docs/audits/r-eval-condition-capture.md`; it is not part of
  Phase 10.

**Converter refusal (amendment B).** The precise variant was tested against the
conservative one ("refuse every call while any converter is registered").

| | Precise (prototype) | Conservative |
|---|---|---|
| A Python value whose type has a registered converter | refused at parent serialisation (`ConversionError`) | refused |
| A call not involving those types or classes | **works** (`base.paste("ok")` with an `lm` converter registered) | refused |
| A conversion that would reach a registered R class | refused in the child, by temporary sentinel converters installed for the request with the existing public `register_converter`, and removed afterwards (child registry empty after: `[]`) | refused |
| Changes to the conversion core | none | none |

Embedded behaviour with an `lm` converter:
- automatic results (`r.eval("lm(...)")`) stay `RObject`s, so the converter is not applied;
- `to_python()` applies it.

The session matches the first and refuses the second. **Recommendation: the precise
variant.** It is small (about 20 lines), needs no core change, and never silently differs.

## Ownership and registry (X2b)
- **Repeated references.** The same R environment twice in one message → two proxies,
  `identical()` true in R. Across messages, the same holds. Each transmission gets its own
  id, and each is released independently.
- **R6 mutation through aliases.** After `inc()` twice through one alias, the other alias
  and the original both see `n == 2`. After the aliases are released, the original still
  sees 2.
- **Release.**
  - Registry 8 → 208 while 200 proxies are held → 8 after release.
  - Parent live proxies match: 8.
- **Failed transfers leave nothing behind:**
  - child-side serialisation failure (a result containing a lock): `TypeError`, registry
    delta 0;
  - parent-side deserialisation failure (a class only the child can import):
    `ModuleNotFoundError`, and the ids it never made are queued for release, so registry
    delta 0;
  - warning-as-error on a call returning an `lm`: `RWarning` raised, registry delta 0, and
    the next call is in sync.
- **Idle retention (documented, not a leak).**
  - A released proxy is removed from the child on the **next** request, which carries the
    release list.
  - `info()` reports `live_proxies` (parent), `pending_releases` and `child_registry` (as
    of the last response).
  - No `release()` method is needed.
- **Package and function proxies are cached** on their package proxy, as embedded
  attributes are. This explained an apparent "+1" in the first warning test.

## Cancellation and timeout (X3)
All figures are Python 3.9 / 3.12.

| Case | Result |
|---|---|
| `stop()` from another thread during `Sys.sleep(30)`, an R `repeat {}`, a 10¹⁰-iteration R loop | `stop()` returned in 0.003–0.014 s; the blocked caller got `RSessionError(cause="stopped")` within the same interval; the process group was empty; `cleanup_ok` true |
| Three queued callers, then `stop()` | all three released within 0.01 s (one "stopped while running", two "session is stopping") |
| Idle `stop()` | graceful (R exit finalisers run), 0.19 s, exit code 0; a second `stop()` returns true |
| `call_timeout=2` on `Sys.sleep(30)` | `RSessionError(cause="call_timeout")` at 2.04–2.05 s; session terminated; the next call raises |
| `call_timeout` scope | a queued caller (3 s limit) waiting 2 s for the lock, then running 2 s, **succeeded** at 3.9 s: the wait for the lock is not charged |
| Child stops reading; 240 MB request blocked in `write()` | `call_timeout=3` fires at 3.04 s; `stop()` from another thread releases the writer in 0.003–0.008 s |
| Child sends a partial frame, then hangs | timeout at 3.05 s |
| Child sends a partial frame, then crashes | `RSessionError(cause="process_exit")`, "exit code -11, SIGSEGV", 0.12 s |
| Timeout during a slow 10 MB response | timeout at 2.03 s |
| SIGINT (Ctrl-C) in the parent during a call | `KeyboardInterrupt` at 1.02 s; session terminated (`cause="interrupted"`) |
| SIGINT sent to the child during `Sys.sleep` (informative) | R is interrupted: `RExecutionError` with an empty message; **the session stays usable** |
| `mclapply` with 4 forked workers | 5 processes in the group; `stop()` 0.003–0.005 s; group empty afterwards |
| Two sessions × 100 MB of console output | no slowdown (0.39 s vs 0.37 s quiet); the log files hold the full 100 MB; `info()`/`is_running()` max 0.02 ms meanwhile |
| `info()` / `is_running()` / `logs()` while busy | max 0.03–0.06 ms / 0.04–0.05 ms / 2–16 ms (`logs()` reads the file) |
| Five concurrent `stop()` | all return true |
| Two sessions in a `ThreadPoolExecutor` | 3 s calls in 3.03 s; one session from two threads is serialised (3.0 s for 2 × 1.5 s) |

**Interpreter exit (X3i):**
- **Normal exit or `del s`:** no child left (atexit and `__del__`).
- **A daemon thread mid-call:** exit after about 3 s; the child is killed by atexit cleanup.
  The thread prints the `RSessionError` it received.
- **A `ThreadPoolExecutor` worker mid-call:** exit took **17.4 s for a 15 s call**.
  `concurrent.futures` joins its workers *before* `atexit` handlers run, so cleanup cannot
  start earlier. Documented: call `stop()` (or use `with`) before leaving work in an
  executor. Changing this would require daemon threads or patching `concurrent.futures`,
  neither of which is justified.

**Cancellation policy (amendment I).**
- A busy session is cancelled by SIGKILL to its process group; the prototype never waits
  for the running operation.
- An idle session gets a graceful shutdown request, bounded at 2 s for the write and 5 s for
  the exit, before the same SIGKILL.
- Measured: busy `stop()` 0.003–0.014 s; idle `stop()` 0.19 s.
- There is **no fixed time guarantee**: the policy is "kill immediately, then reap". Its
  duration is the operating system's process-exit time.
- *Consequence:* a busy session gets no R-level cleanup (`on.exit` handlers, finalisers),
  which is why database rollback is the server's job (X5).

## Parent death (X4)
The parent was SIGKILLed 2.5 s after starting a call. The measure is the time until the
session's whole process group is gone, observed for up to 20 s.

| Child state | With watchdog | Without watchdog |
|---|---|---|
| idle (blocked reading) | 0.09 / 0.10 s | 0.08 / 0.07 s (EOF) |
| `Sys.sleep(120)` | 0.32 / 0.44 s | **still alive at 20 s** |
| R loop | 0.60 / 0.26 s | **still alive at 20 s** |
| `mclapply`, 4 workers | 0.41 / 0.45 s (all 5) | **all 5 still alive at 20 s** |

- **Conclusion:** the watchdog is required, and should always be on, not a parameter.
- **Scope:** best effort only. A SIGKILLed or frozen child cannot run it, and nothing outlives
  a host reboot.
- **macOS only.** Linux (including JVM-using packages, ADR 0013) is untested. It can be
  added to the manual-only CI later if wanted.

## Databases (X5)
**DuckDB:**
- In-memory databases are per session (3 vs 5 rows).
- Two sessions can read one file `read_only = TRUE` (1000 rows each).
- A second writer, or a reader while a writer holds the file, is refused with DuckDB's
  "Could not set lock" error as `RExecutionError`.
- **After the writer's session is stopped, the lock is released** and the other session can
  open the file read-write.
- Lazy tables stay lazy: classes `tbl_duckdb_connection … tbl_lazy`; `to_pandas()` is
  refused; `dplyr.collect()` works.

**PostgreSQL 17.12** (a session killed during `select pg_sleep(20)`, inside an open
transaction holding an uncommitted insert and a temp table):

| | Default settings | `client_connection_check_interval = '1s'` |
|---|---|---|
| Server backend gone after | **18.6 s**: the query ran on until it ended | **1.06 / 1.10 s** |
| Uncommitted rows visible afterwards | 0 (rolled back) | 0 |
| Temp table afterwards | dropped | dropped |
| Table writable afterwards | yes | yes |

`statement_timeout = '2s'` cancels a query server-side at 2.02 s, and the session stays
usable. **Documentation:**
- a terminated session's uncommitted work is rolled back and its temp tables are dropped;
- a running query may continue on the server until it ends, unless
  `client_connection_check_interval` or `statement_timeout` is set.

The `call_timeout` error message already says "database work it started may continue on the
server".

## Overhead (X6, indicative; Python 3.9 / 3.12)

| Measure | Embedded | Session |
|---|---|---|
| Startup | — | 1.96 / 1.95 s median of 5 |
| Child memory after first call (RSS) | — | 103–105 / 109–111 MB |
| Small call (`base.identity(1)`), median | 0.88 / 0.60 ms | 0.95 / 0.65 ms |
| Preserve an object and release it | 0.12 / 0.08 ms | 0.71 / 0.51 ms |
| `to_pandas` 1M rows × 3 | 219 / 178 ms | 345 / 264 ms (1.5–1.6×) |
| pandas → R 1M rows × 3 | 679 / 505 ms | 843 / 604 ms (1.2×) |
| 1M × 6 frame: parent peak RSS growth / frame size | 1.81–1.87× | 1.92–2.05× |
| 1M × 6 frame: child peak RSS growth | — | 307–327 MB for an 81–89 MB frame |
| 4 CPU-bound tasks in 4 sessions vs 1 task | — | 3.46 / 3.5× speedup |

These figures are **indicative measurements on one machine**, not guarantees.

**Measured:**
- the per-call difference was below 0.1 ms;
- explicit large conversions took 1.2–1.6× as long as embedded;
- peak memory grew more in both processes.

**Not established:**
- how many copies a transfer makes (the cause of the extra memory was not determined);
- the footprint of a fully loaded OMOP workload (the 103–111 MB figure is a session after
  start-up only);
- startup time, cancellation time or parallel speedup on other hosts.

Formal performance evaluation stays on the workstation roadmap.

**Data movement.** The large-frame figures measure *explicitly requested* conversions only.
The recommended model stays database-native and R-first:
- lazy tables stay lazy, and database connections stay inside their owning runtime;
- filtering, joins and aggregation run in the database;
- intermediate results can be persisted to authorised schemas;
- only what the researcher converts reaches the parent;
- nothing is collected automatically (X5 confirms `to_pandas()` of a lazy table is refused
  in a session, as embedded);
- in-memory R packages keep their native behaviour.

## Researcher experience (acceptance criteria for CP2)
These criteria were observed in X1g (Jupyter) and X3, and are proposed as CP2 acceptance
tests:
- **`omb = RSession()` in one cell.** Later cells use `omb.import_package` and `omb.r`, and
  state persists. Several sessions coexist.
- **`omb.stop()` is idempotent.** Afterwards every object of the session raises
  `RSessionError` saying the session is stopped and why.
- **No `with` block is needed.** Interpreter shutdown and garbage collection stop forgotten
  sessions (X3i). The `with` form is shown second in the documentation.
- **R messages reach the notebook while a call runs** (X1g), as best effort (D2).

## Limitations
- **Platforms.** macOS arm64 only. Linux and the JVM inside sessions are untested. Windows
  is out of scope: the design uses POSIX process groups and `select` on pipes.
- **Transport trust.** Pickle requires mutually trusted processes; this is not a sandbox
  (ADR 0014).
- **Executor exit delay** (X3i), documented above.
- **Server-side continuation** of database queries after termination (X5), documented above.
- **Timings** come from one machine; the memory figures are peak-RSS deltas.
- **Unmeasured:** very long-lived sessions (hours), memory exhaustion, and many (>4)
  concurrent sessions.

## Accepted decisions (2026-12-10)

**D1. Ctrl-C / Interrupt kernel: conditionally approved.**
CP1 showed graceful interruption only during `Sys.sleep`. Before it becomes the default,
CP2 must test it against:
- CPU-bound R;
- R interrupt and error handlers;
- parallel descendants;
- a database operation;
- persistent-state mutation;
- interrupts during request and response transmission;
- an interrupt near completion;
- a second interrupt.

Behaviour:
1. If a request is executing and the protocol state permits, forward SIGINT to the child.
2. Wait about 2 s.
3. Keep the session only if a complete, correctly matched response arrives and the protocol
   is known to be synchronised.
4. Raise `KeyboardInterrupt` in the parent either way.
5. Otherwise, terminate the session with the existing cleanup.

Limits:
- An empty `RExecutionError` is not proof of an interrupt.
- Keeping the session does not roll the operation back. Partial effects (mutations,
  database writes, changed options) can remain.
- If this cannot be made safe simply, terminate-on-interrupt stays.
- `stop()` and `call_timeout` always terminate.

**D2. Live output: approved, bounded and best effort.**
- A bounded catch-up after each response, if it is simple.
- Execution, timeouts and the protocol never depend on presentation.
- Parent memory stays bounded.
- The captured log is preserved, and redaction conventions apply.
- Documented as possibly late. There is no progress estimation and no public relay
  configuration.

**D3. Log retrieval: bounded by default.**
- `logs()` returns the most recent part, about 10 MiB, with an explicit truncation marker.
  It reads only the tail.
- `logs(max_bytes=None)` returns the full log; a positive value chooses another bound. This
  is the only API addition.
- Logs stay readable after `stop()` and after failures, for a documented retention period.
  Diagnostic files have a clear clean-up policy.
- Bounding retrieval does not bound disk use. There is no rotation.

**Also accepted:**
- the always-on internal watchdog (best effort);
- the documented executor limitation;
- the precise converter refusal;
- reporting of the conversion contract as above.

## API changes
- **One approved addition:** `logs(max_bytes=...)` (D3). Nothing else changes in the public API.
- The prototype's `relay=` and `watchdog=` arguments are experiment switches and will not
  exist in production: the watchdog is always on, and relay follows D2.
- **`stop()`** keeps its internal bounds for the graceful idle path; no new public argument.
- **`RSessionError` attributes:** `stage`, `cause`, `exit_code`, `signal`, `log_tail`,
  `cleanup_ok`, `remote_type`, `remote_traceback`.

## Smallest production implementation (approved for CP2)
**Code:**
- **`omopbridge/session.py`** (parent: `RSession`, the four private proxy classes,
  transport, `_rebuild`) and **`omopbridge/_session_child.py`** (the child loop). About
  700 lines, from the 919-line prototype without its experiment hooks.
- **`RSessionError`** in `exceptions.py`.
- **A lazy `RSession` export** from `omopbridge/__init__.py`, so that importing omopbridge
  still does not load rpy2.
- **No changes** to `conversion.py`, `objects.py`, `package.py` or `runtime.py`. Existing
  private helpers are reused: `_kill_process_tree`, `_signal_name`, `redact`, the
  `__omopbridge_sexp__` hook and the `_R_CONVERTERS`/`_PY_CONVERTERS` registries.
- **Fault injection** only through a private environment variable read by the child, as in
  the prototype; not documented as API.

**Tests:**
- **`tests/test_rsession.py`**, ported from X1–X5: startup, ownership, faults, timeouts,
  `stop()`, registry, exceptions, converter refusal, DuckDB locking, the notebook pattern.
- **The conversion contract through a session** via the adapter (78 of 79, plus the
  expected refusal).
- PostgreSQL cases only with `OMOPBRIDGE_POSTGRES_URL`, as today.

**Docs:**
- a README section (plain `omb = RSession()` first, `with` second);
- ADR 0014 updated with these results;
- a later course notebook.

**Not included:** restart, jobs, pools, resource limits, a remote backend, Windows support.
