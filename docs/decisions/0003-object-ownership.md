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
- `rpy2` exposes the underlying rpy2 object as an escape hatch; raw rpy2 objects are
  also accepted as arguments.
- Specialised handles (CDMReference, LazyTable, …) are later subclasses/adapters
  registered on top of this mechanism, not a second object model.

## Consequences
R garbage collection follows Python references. Worker isolation and explicit
invalidation arrive with production workers (phase 10).
