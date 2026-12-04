# ADR 0002 — Conversion policy

Status: accepted (phase 2) · Date: 2026-12-04

## Decision
All conversion lives in `omopbridge/conversion.py` (one registry, one engine).
Precedence: user-registered converters (`register_converter`), then built-in rules,
then a preserved `RObject`. Values that cannot be represented exactly are rejected
(`ConversionError` / `IntegerOverflowError`), never rounded.

### Python → R
| Python | R |
|---|---|
| `None` | `NULL` (omitted argument: `r.missing`; typed NA: `r.na(kind)`) |
| bool / int / float / complex / str | length-one logical / integer* / double / complex / character |
| homogeneous list, tuple, range | typed atomic vector; mixed → unnamed list; empty → `list()` |
| dict with str keys | named list |
| `datetime.date` / `datetime.datetime` | `Date` / `POSIXct` (zone key kept as `tzone`; naive = UTC; fixed offsets keep the instant, shown in UTC) |
| NumPy array | vector, or matrix/array with `dim` (column-major) |
| pandas DataFrame / Series | `data.frame` (non-default index → row names) / vector (index → names) |
| `RObject` | the original object, if owned by this runtime |

\* ints within ±(2³¹−1) become integer; up to 2⁵³ in magnitude an exact double;
beyond that an error (use `r.vector(values, "integer64")`). −2³¹ is R's NA_integer_
and is therefore sent as a double. pandas missing values (None/NaN/NaT/pd.NA)
become NA, except NumPy-backed float NaN, which stays NaN.

### R → Python, automatic (function results)
Only attribute-free, NA-free, non-empty logical/integer/double/character vectors
become Python scalars (length one) or lists. NULL becomes None. Everything else —
classes, names, dims, NA, factors, dates, data frames, models, S4 — stays an
`RObject`. Element access on an `RObject` also returns preserved values.

### R → Python, explicit (`RObject.to_python(converter=...)`)
- `native`: NA → None, NaN → nan, Date → `date`, POSIXct → aware `datetime`,
  factor → labels, integer64 → exact `int`, data.frame → `{column: list}`,
  named list → dict (duplicate/empty names raise), matrices → list of rows.
  Names of atomic vectors are dropped (available as `.names`). Unconvertible nested
  values (functions, environments, language, S4) remain `RObject`.
- `numpy`: arrays with shape; NA in integer/logical/integer64 raises; double NA → NaN.
- `pandas`: DataFrame/Series with nullable dtypes (Int32/Int64/boolean),
  categoricals, tz-aware timestamps, row names as index.

Attributes are set with R's `attr<-` so classed vectors get R's OBJECT bit
(needed for dispatch by primitive generics such as `as.character`).

## Consequences
integer64 is exact in both directions (bit patterns copied, not via doubles).
Deferred: sparse matrices to SciPy, Arrow, timedelta/difftime, specialised OMOP
classes (phases 5/9).
