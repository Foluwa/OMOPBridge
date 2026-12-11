# ADR 0014 — RSession: independent, persistent R sessions (Phase 10)

Status: **accepted (2026-12-10).** CP1 feasibility accepted
(`docs/feasibility/phase10-rsession-feasibility.md`); CP2 production implementation
authorised under the decisions below.

## Context
Each Python process has one embedded R (ADR 0001, ADR 0011: "one R per process"). In
consequence:
- calls into it are serialised;
- a native crash in R ends the Python process;
- only one version of a package can be loaded;
- a long call blocks its caller.

The `Runtime` docstring already directs parallel R work to separate processes. ADR 0003
deferred "worker isolation and explicit invalidation" to Phase 10.

## Decision
**A public `RSession`:** an independent, persistent R session in its own process, with
the same analytical API as embedded OMOPBridge. Embedded execution stays the default and is
unchanged.

```python
from omopbridge import RSession

omb = RSession()                                   # starts a ready, persistent session
omock = omb.import_package("omock")
dplyr = omb.import_package("dplyr")
cdm = omock.mockCdmFromDataset(datasetName="GiBleed")
result = dplyr.count(cdm["person"], omb.r.expr("gender_concept_id"))
df = dplyr.collect(result).to_pandas()
omb.stop()                                          # idempotent; objects from omb now raise
```

This is the primary pattern: one notebook cell creates the session, later cells use it,
and state persists between cells. A `with RSession() as s:` block is an optional cleanup
convenience with identical functionality. Several sessions can coexist independently.

### Public API (complete)
```python
RSession(environment=None, *, r_home=None, call_timeout=None, startup_timeout=120.0)
session.import_package(...)   # the arguments of omopbridge.import_package, except environment=
session.r                     # the helpers of omopbridge.r, owned by the session
session.info()                # local, never a remote call: state, pid, versions, paths, counts
session.logs(max_bytes=...)   # the recent part of the session log (default ~10 MiB, marked if truncated);
                              # max_bytes=None for all of it; redacted; readable after stop()
session.is_running()
session.stop()                # idempotent; returns True if termination and cleanup were confirmed
# context manager; RSessionError (the one new exception class)
```

**Not provided:** `check`, `running`, `restart`, `submit`/jobs/futures, pools, memory or
CPU limits, a global execution switch, whole-job or generic `Rscript` execution APIs, an
abstract base class shared with `RObject`.

### Established decisions
- **Same analytical API, different object types.** A package, function or object proxy
  exposes the public operations of `Package`, `RFunction` and `RObject`. Proxies are
  **composition-based private classes**, not subclasses. `isinstance(x, RObject)` is false
  for session objects (documented).
- **Complete public operations run in the child,** on the real OMOPBridge objects, through
  the existing code: argument matching, conversion policy, R error and warning capture. It
  is not a remote `RBackend`. `RObject.pipe` and Python-side composition run in the parent.
- **Explicit ownership.** A session object passed to embedded R, or to another session, is
  refused with `InvalidHandleError`. On the embedded side this uses the existing
  `__omopbridge_sexp__` hook (`conversion.py`); on the session side, the serialisation
  layer refuses it before anything is sent. Objects of a stopped session raise
  `RSessionError`. Objects never migrate between runtimes.
- **`session.r`** builds session-owned expressions. The parent's embedded R is never
  started for them.
- **Eager startup.** The constructor returns only after the child has started R, applied
  the Environment, evaluated R code and reported matching interpreter and package
  versions. Otherwise it raises `RSessionError` and leaves no process behind.
- **Configuration:** `RSession()` uses the parent's effective R installation and
  Environment if the parent's embedded R is running; otherwise the defaults a fresh
  `configure()` would choose. Explicit `environment=` and `r_home=` override these.
  Conflicting selections raise before launch. Never inherited: interactive mode (sessions
  are non-interactive), `options()`, the random-number state, loaded packages, objects, and
  converters registered with `register_converter`. Sessions with the same Environment
  share its installed library on disk; their loaded state is independent.
  Process environment variables are inherited from `os.environ` when the session starts.
- **Standard concurrency.** One analytical call at a time per session. Parallel work uses
  several sessions with `concurrent.futures` or threads. No job API.
- **Lifecycle control is separate from analytical requests.** `stop()`, `info()`,
  `is_running()` and `logs()` never wait for a running call. `stop()` during a call
  terminates the session; waiting callers receive `RSessionError`.
- **Timeouts and cancellation terminate the session,** including its process group. There
  is no automatic restart or state recovery.
- **Transport:** anonymous pipes inherited by the child, carrying length-prefixed pickle
  frames. Both processes must be **mutually trusted**: RSession is **not a security
  sandbox**, neither direction is a security boundary, the protocol is not a public or
  network interface, and untrusted execution is out of scope.
- **Errors:** structured envelopes, rebuilt as an explicit set of OMOPBridge and built-in
  exception types, keeping R's message, call, classes and parent condition. Anything else
  becomes `RSessionError` with the original type, message and remote traceback as text.
  Local tracebacks and live causes are not reconstructed.
- **Output:** console and native output of the child go to a session log file, never to
  the protocol channel.
- **Isolation claim:** independent runtime state, and isolation from ordinary failures of
  the child process (errors, crashes, deliberate termination), **subject to shared system
  resources.** Memory exhaustion can still affect the host and other processes.
- **No new mandatory dependencies; no Composer-specific concepts.**

### Confirmed by CP1, and decided (2026-12-10)
- **Bounded I/O.** Non-blocking pipes polled with `select` against a monotonic deadline.
  CP1 showed that a stalled reader, a partial frame, a slow response and a crash
  mid-response cannot defeat `call_timeout` or `stop()`.
- **`call_timeout` scope.** It runs from acquiring the request lock to receiving the
  complete response. It excludes the wait for the lock and the parent's own serialisation
  of arguments.
- **References.** `persistent_id`/`persistent_load`, one id per transmission. Releases
  travel with the next request (idle retention is documented). Failed transfers in
  either direction release what they registered.
- **Converters.** Precise refusal:
  - a Python value of a type with a parent-registered converter is refused before it is
    sent;
  - conversions that would reach a parent-registered R class are refused in the child,
    through temporary sentinel registrations;
  - unrelated calls work.
- **Parent death.** An always-on internal watchdog: the child polls `getppid()` and kills
  its own process group. EOF alone was shown insufficient during active calls. This is best
  effort, not an orphan-prevention guarantee.
- **Ctrl-C (D1, conditional).** Forward an interrupt to R and wait about 2 s. Keep the
  session only if a complete, matched response arrives with the protocol synchronised;
  otherwise terminate. `KeyboardInterrupt` is raised either way. The interrupted
  operation is not rolled back. Without proof that this is safe, the behaviour falls back
  to terminate-on-interrupt. `stop()` and `call_timeout` always terminate.
- **Live output (D2).** Best effort and bounded, possibly late. It never affects
  execution, timeouts or the protocol. The log file is the complete record.
- **Logs (D3).** Bounded retrieval by default, full retrieval on request. Disk use is not
  bounded, and there is no rotation.
- **Executors.** A `concurrent.futures` worker running a session call delays interpreter
  exit until the call ends. Stop sessions explicitly; `concurrent.futures` is not patched.
- **Data movement.** Database-native and R-first. Lazy tables stay lazy inside their
  session; only explicitly requested conversions reach the parent.

## Implementation (CP2, 2026-12-10)
- **Code.**
  - `omopbridge/session.py`: the parent side (`RSession`, private proxies, bounded I/O,
    error reconstruction, live output).
  - `omopbridge/_session_child.py`: the child loop, run as `python -c`.
  - `RSessionError` in `exceptions.py`.
  - `conversion.py`, `objects.py`, `package.py` and `runtime.py` are unchanged. The backend contract gains one
    operation, `set_interrupt_pending` (`backend.py`, `_rpy2_backend.py`), so rpy2 stays isolated.
- **Ctrl-C.** The parent replaces Python's default SIGINT handler only while a request
  runs in the main thread. It counts interrupts; it never raises inside a read or write.
  Requests and replies carry sequence numbers, and a reply must match its request. In the
  child, SIGINT sets R's own `R_interrupts_pending` flag, and only while a request is
  being evaluated; otherwise the signal is only recorded. The flag is cleared at every
  request boundary.
  - Raising `KeyboardInterrupt` instead proved unreliable. It can land in rpy2's callback
    wrapper and be lost, so CPU-bound R loops could not be interrupted. Embedded mode was also
    affected; it was corrected separately, after Phase 10 (`runtime._Interruptible`).
- **Fault injection** is reachable only through private module attributes that the tests
  set. It is never read from the environment.
- **Validation:** `tests/test_rsession.py`; `validation.runner --rsession` and
  `stage2.py --rsession`, which run the unmodified benchmark and Java comparison scripts
  in a session; the Linux workflow `rsession.yml`. Results:
  `docs/feasibility/phase10-rsession-acceptance.md`.

## Consequences
- Researchers move a workflow into a session by changing where `import_package` and `r`
  come from. Remaining differences are documented: object types, a per-operation round
  trip, transfer copies on conversion, refusal of parent converters, and no `.native`.
- Composer runs scheduled studies as ordinary embedded OMOPBridge inside its own
  containers. `RSession` is optional there, for the same reasons as on a laptop.
- The JVM and reticulate limits of ADR 0013 apply inside sessions too.
