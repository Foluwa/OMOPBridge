# ADR 0003 — Object ownership and preservation

Status: accepted (phase 2) · Date: 2026-12-04

## Decision
- `RObject` is the single generic handle for native R values. It stores the rpy2
  object and the owning `Runtime`; passing it to another runtime raises
  `InvalidHandleError`.
- Unknown S3/S4 classes, models, formulas, environments and attributed values are
  never converted implicitly; they round-trip unchanged through compatible R functions.
- Metadata (`classes` = explicit `oldClass`, `r_class`, `typeof`, `names`, `dim`,
  `attr()`, `slot()`) is read without converting the value.
- `native` (Phase 5G.1, ADR 0011) returns the backend's object for the handle (under
  rpy2, the rpy2 object). `rpy2` is kept as an alias for backwards compatibility. Both
  are escape hatches outside the API stability guarantees and outside OMOPBridge's
  locking.
- `rpy2` exposes the underlying rpy2 object as an escape hatch; raw rpy2 objects are
  also accepted as arguments.
- Specialised handles (CDMReference, LazyTable, …) are later subclasses/adapters
  registered on top of this mechanism, not a second object model.

## Threading, lifetime and fork safety (pre-5G remediation, 2026-12-05)
- **One lock for R.** Every R interaction through OMOPBridge runs inside
  `Runtime.session()`, which holds rpy2's process-wide re-entrant lock
  (`openrlib.rlock`): calls, result conversion, element access, vector construction and
  buffer reads. Nested sessions on the same thread only count depth. This closes the
  audit finding that conversion read R memory after the lock was released.
- **Lifetime.** An `RObject` keeps its R object alive. When it is finalised it releases
  the handle under the lock; if another thread holds the lock, the handle is queued and
  released when that thread's outermost session exits (or by the finaliser itself if the
  lock became free meanwhile). A handle stays queued only while the lock is held, for
  example by a session that has not ended; the queue has no fixed size limit.
- **Upstream limit.** rpy2 releases its own objects (`R_ReleaseObject`) without a lock,
  on whatever thread drops the last reference, so raw rpy2 objects from `.rpy2` are not
  covered. The guarantee is tested, serialised multithreaded access under this runtime
  model, not thread safety of R; parallel R work belongs in separate processes.
- **Fork.** A forked child raises `RuntimeStateError` on any R interaction, including
  from a session that was active in the parent when it forked, and never releases
  inherited R objects (rpy2's release is disabled in the child by an at-fork hook).

## Consequences
R garbage collection follows Python references. Worker isolation and explicit
invalidation arrive with production workers (phase 10).
