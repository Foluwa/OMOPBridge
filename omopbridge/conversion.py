"""Central conversion between Python values and R objects.

This module is the single conversion engine. Policy (see docs/decisions/0002):

* Python -> R: explicit user converters first, then the built-in table
  (scalars and homogeneous sequences become typed atomic vectors, dicts become
  named lists, date/datetime become Date/POSIXct, NumPy/pandas are converted
  column-wise with range checks). Values that cannot be represented exactly are
  rejected, never rounded.
* R -> Python (automatic, for call results): only plain, attribute-free,
  NA-free logical/integer/double/character vectors are converted (length one
  becomes a scalar). Everything else stays a runtime-owned RObject.
* R -> Python (explicit, RObject.to_python): 'native', 'numpy' or 'pandas',
  with the lossiness rules documented on each function.
"""
from __future__ import annotations

import array
import datetime as _dt
import math
import numbers
from collections.abc import Mapping
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import functools

from .exceptions import ConversionError, IntegerOverflowError, RExecutionError
from .objects import RObject


def _locked(fn: Callable) -> Callable:
    """Run a conversion entry point inside the runtime's session (the R lock).

    Conversion constructs R vectors and reads R-owned memory (iteration, indexing,
    buffers), so it must never run outside the lock. Sessions are re-entrant: recursive
    calls on the same thread only count depth."""
    @functools.wraps(fn)
    def wrapper(value: Any, rt: Any, *args: Any, **kwargs: Any) -> Any:
        with rt.session():
            return fn(value, rt, *args, **kwargs)
    return wrapper

INT32_MAX = 2**31 - 1          # R integer range; -2**31 is NA_integer_
DOUBLE_EXACT = 2**53           # largest magnitude where every integer is an exact double
INT64_MAX = 2**63 - 1          # bit64::integer64 range; -2**63 is NA_integer64_
INT64_NA = -(2**63)
_EPOCH_DATE = _dt.date(1970, 1, 1)
_EPOCH_UTC = _dt.datetime(1970, 1, 1, tzinfo=_dt.timezone.utc)
_ATOMIC = ("logical", "integer", "double", "character", "complex")


class _Missing:
    """Sentinel for an omitted argument, distinct from None (R NULL)."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "r.missing"

    def __bool__(self) -> bool:
        return False


missing = _Missing()

# -- registry -------------------------------------------------------------------
_PY_CONVERTERS: List[Tuple[type, Callable[[Any], Any]]] = []
_R_CONVERTERS: Dict[str, Callable[[RObject], Any]] = {}


def register_converter(*, python_type: Optional[type] = None, to_r: Optional[Callable] = None,
                       r_class: Optional[str] = None,
                       to_python: Optional[Callable] = None) -> Callable[[], None]:
    """Register a conversion rule and return a function that removes it.

    User rules take precedence over built-in rules; the newest rule wins. Give either the first
    pair of parameters or the second.

    Parameters
    ----------
    python_type : type, optional
        A Python type to send to R.
    to_r : callable, optional
        ``f(value)`` returns any value OMOPBridge can convert (for example an RObject from
        ``r.vector``).
    r_class : str, optional
        An R class to bring to Python.
    to_python : callable, optional
        ``g(robject)`` is used by ``RObject.to_python()`` (native mode) for objects inheriting from
        ``r_class``.

    Returns
    -------
    callable
        Call it to remove the rule.

    Raises
    ------
    TypeError
        If the parameters are not one complete pair.

    Notes
    -----
    Rules apply to embedded R in this process. An ``RSession`` refuses the values they cover, rather
    than converting them differently.

    Examples
    --------
    >>> from pathlib import PurePosixPath
    >>> from omopbridge import register_converter
    >>> remove = register_converter(python_type=PurePosixPath, to_r=str)
    >>> remove()
    """
    if python_type is not None and callable(to_r) and r_class is None and to_python is None:
        entry = (python_type, to_r)
        _PY_CONVERTERS.insert(0, entry)
        return lambda: _PY_CONVERTERS.remove(entry) if entry in _PY_CONVERTERS else None
    if r_class is not None and callable(to_python) and python_type is None and to_r is None:
        previous = _R_CONVERTERS.get(r_class)
        _R_CONVERTERS[r_class] = to_python

        def unregister() -> None:
            if previous is None:
                _R_CONVERTERS.pop(r_class, None)
            else:
                _R_CONVERTERS[r_class] = previous
        return unregister
    raise TypeError("pass either python_type= and to_r=, or r_class= and to_python=")


# -- helpers ----------------------------------------------------------------------
def _is_bool(x: Any) -> bool:
    return isinstance(x, bool) or (type(x).__name__ == "bool_" and type(x).__module__ == "numpy")


def _is_int(x: Any) -> bool:
    return isinstance(x, numbers.Integral) and not _is_bool(x)


def _is_real(x: Any) -> bool:
    return isinstance(x, numbers.Real) and not _is_bool(x)


def _overflow(value: int, target: str = "R numeric") -> IntegerOverflowError:
    return IntegerOverflowError(
        f"Python integer {value} cannot be represented exactly as {target} "
        f"(R integers hold |x| <= 2**31-1, doubles are exact for |x| <= 2**53). "
        f"Use r.vector(values, 'integer64') for 64-bit integers or r.vector(values, 'character').")


def _set_attr(vec: Any, name: str, value: Any, rt: Any) -> Any:
    # R's `attr<-` (not a backend's S4 slot setter) so that setting "class" also sets
    # the OBJECT bit used by primitive dispatch.
    return rt.run("set_attr", vec, _chr(rt, [name]), value)


def _chr(rt: Any, values: List[str]) -> Any:
    """An NA-free character vector (attribute names and values)."""
    return rt.backend.vector("character", values, has_na=False)


def _strings(vals: List[Any]) -> List[Any]:
    """R character vectors cannot hold NUL: reject it instead of letting R truncate the
    string silently at the NUL."""
    for i, v in enumerate(vals):
        if isinstance(v, str) and "\x00" in v:
            raise ConversionError(f"string at position {i} contains a NUL character, which R "
                                  "character vectors cannot hold")
    return vals


def _exact_double(v: Any) -> float:
    """float(v), refusing values that a double cannot represent exactly (e.g. Fraction(1, 3),
    NumPy longdouble beyond double precision): conversion never rounds silently."""
    f = float(v)
    if not isinstance(v, (float, int)) and not math.isnan(f) and f != v:
        raise ConversionError(f"{v!r} cannot be represented exactly as an R double; convert it "
                              "explicitly (e.g. float(value)) if rounding is intended")
    return f


def _posixct_ns(sexp: Any, na: Any, be: Any) -> Optional[Any]:
    """Nanoseconds since the epoch for R POSIXct doubles, exactly rounded to the nearest
    nanosecond (whole seconds and the exact fractional part are combined separately).
    The result converts back to the identical double. None if any value lies outside
    datetime64[ns] (about 1677-2262); callers then use microseconds."""
    import numpy as np
    secs = _copy_array(sexp, be, np.float64)
    missing = np.asarray(na, dtype=bool) | np.isnan(secs)
    whole = np.floor(np.where(missing, 0.0, secs))
    if whole.size and (whole.min() < -9.2e9 or whole.max() > 9.2e9):
        return None
    ns = whole.astype(np.int64) * 1_000_000_000 + np.rint((np.where(missing, 0.0, secs) - whole) * 1e9).astype(np.int64)
    out = ns.view("datetime64[ns]").copy()
    out[missing] = np.datetime64("NaT", "ns")
    return out


def _datetime_seconds(x: _dt.datetime) -> float:
    if x.tzinfo is None or x.utcoffset() is None:
        x = x.replace(tzinfo=_dt.timezone.utc)  # naive datetimes are UTC (documented)
    delta = x - _EPOCH_UTC
    return delta.days * 86400 + delta.seconds + delta.microseconds / 1e6


def _tz_name(x: _dt.datetime) -> str:
    if x.tzinfo is None or x.utcoffset() is None:
        return "UTC"
    key = getattr(x.tzinfo, "key", None) or getattr(x.tzinfo, "zone", None)
    if isinstance(key, str) and key:
        return key
    return "UTC"  # fixed offsets have no Olson name: keep the instant, display in UTC


# -- Python -> R ------------------------------------------------------------------
def vector(values: Sequence[Any], kind: str, rt: Any) -> Any:
    with rt.session():   # constructs R vectors: under the R lock
        return _vector(values, kind, rt)


def _vector(values: Sequence[Any], kind: str, rt: Any) -> Any:
    """Build a typed R vector. ``None`` elements become the kind's NA."""
    be = rt.backend
    vals = list(values)
    if kind == "logical":
        if not all(v is None or _is_bool(v) for v in vals):
            raise ConversionError("logical vectors accept bool or None")
        return be.vector("logical", vals, bool)
    if kind == "integer":
        if not all(v is None or _is_int(v) for v in vals):
            raise ConversionError("integer vectors accept int or None")
        for v in vals:
            if v is not None and not -INT32_MAX <= int(v) <= INT32_MAX:
                raise _overflow(int(v), "an R integer")
        return be.vector("integer", vals, int)
    if kind == "double":
        if not all(v is None or _is_real(v) for v in vals):
            raise ConversionError("double vectors accept real numbers or None")
        for v in vals:
            if _is_int(v) and abs(int(v)) > DOUBLE_EXACT:
                raise _overflow(int(v), "an R double")
        return be.vector("double", vals, _exact_double)
    if kind == "character":
        if not all(v is None or isinstance(v, str) for v in vals):
            raise ConversionError("character vectors accept str or None")
        return be.vector("character", _strings(vals))
    if kind == "complex":
        if not all(v is None or isinstance(v, numbers.Complex) for v in vals):
            raise ConversionError("complex vectors accept numbers or None")
        return be.vector("complex", vals, complex)
    if kind == "list":
        return be.vector("list", [to_r(v, rt) for v in vals])
    if kind == "integer64":
        ints = []
        for v in vals:
            if v is None:
                ints.append(INT64_NA)
            elif not _is_int(v):
                raise ConversionError("integer64 vectors accept int or None")
            elif not -INT64_MAX <= int(v) <= INT64_MAX:
                raise _overflow(int(v), "bit64 integer64")
            else:
                ints.append(int(v))
        raw = memoryview(array.array("q", ints)).cast("B").cast("d")
        vec = be.double_from_bytes(raw)  # copies the exact bit patterns
        return _set_attr(vec, "class", _chr(rt, ["integer64"]), rt)
    if kind == "date":
        if not all(v is None or (isinstance(v, _dt.date) and not isinstance(v, _dt.datetime))
                   for v in vals):
            raise ConversionError("date vectors accept datetime.date or None")
        vec = be.vector("double", vals, lambda v: float((v - _EPOCH_DATE).days))
        return _set_attr(vec, "class", _chr(rt, ["Date"]), rt)
    if kind == "datetime":
        if not all(v is None or isinstance(v, _dt.datetime) for v in vals):
            raise ConversionError("datetime vectors accept datetime.datetime or None")
        zones = {_tz_name(v) for v in vals if v is not None}
        vec = be.vector("double", vals, _datetime_seconds)
        vec = _set_attr(vec, "class", _chr(rt, ["POSIXct", "POSIXt"]), rt)
        return _set_attr(vec, "tzone", _chr(rt, [zones.pop() if len(zones) == 1 else "UTC"]), rt)
    raise ValueError("kind must be one of logical, integer, double, character, complex, "
                     "list, integer64, date, datetime")


def _integers(vals: List[Any], rt: Any) -> Any:
    ints = [int(v) for v in vals]
    if all(-INT32_MAX <= v <= INT32_MAX for v in ints):
        return rt.backend.vector("integer", ints, has_na=False)
    for v in ints:
        if abs(v) > DOUBLE_EXACT:
            raise _overflow(v)
    return rt.backend.vector("double", ints, float, has_na=False)


def _sequence(vals: List[Any], rt: Any) -> Any:
    if not vals:
        return rt.backend.vector("list", [])  # empty: R list() (use r.vector([], kind) for a typed vector)
    if all(_is_bool(v) for v in vals):
        return vector(vals, "logical", rt)
    if all(_is_int(v) for v in vals):
        return _integers(vals, rt)
    if all(_is_real(v) for v in vals):
        return vector(vals, "double", rt)
    if all(isinstance(v, str) for v in vals):
        return vector(vals, "character", rt)
    if all(isinstance(v, _dt.datetime) for v in vals):
        return vector(vals, "datetime", rt)
    if all(isinstance(v, _dt.date) and not isinstance(v, _dt.datetime) for v in vals):
        return vector(vals, "date", rt)
    if all(isinstance(v, numbers.Complex) and not _is_bool(v) for v in vals):
        return vector(vals, "complex", rt)
    return rt.backend.vector("list", [to_r(v, rt) for v in vals])  # mixed: unnamed R list


def _named_list(mapping: Mapping, rt: Any) -> Any:
    keys = list(mapping.keys())
    if not all(isinstance(k, str) for k in keys):
        raise ConversionError("dict keys must be str to become R list names")
    lst = rt.backend.vector("list", [to_r(mapping[k], rt) for k in keys])
    return _set_attr(lst, "names", _chr(rt, keys), rt)


@_locked
def to_r(value: Any, rt: Any) -> Any:
    """Convert a Python value to an R object (a backend handle) for the given runtime."""
    be = rt.backend
    if isinstance(value, RObject):
        return rt.check_owned(value)
    if be.is_handle(value):   # a backend object passed directly (e.g. from the .native escape hatch)
        return value
    native = getattr(value, "__omopbridge_sexp__", None)
    if native is not None:  # an R function proxy passed as an argument (e.g. lapply(x, fn))
        return native(rt)
    if value is missing:
        raise ConversionError("r.missing can only be used directly as a function argument")
    for typ, fn in _PY_CONVERTERS:
        if isinstance(value, typ):
            out = fn(value)
            if type(out) is type(value):
                raise ConversionError(f"converter for {typ.__name__} returned the same type")
            return to_r(out, rt)
    if value is None:
        return be.null()
    if _is_bool(value):
        return vector([value], "logical", rt)
    module = type(value).__module__.split(".")[0]
    if module == "pandas":
        return _from_pandas(value, rt)
    if module == "numpy" and hasattr(value, "dtype"):
        return _from_numpy(value, rt)
    if _is_int(value):
        return _integers([value], rt)
    if isinstance(value, numbers.Real):
        return vector([value], "double", rt)
    if isinstance(value, numbers.Complex):
        return vector([value], "complex", rt)
    if isinstance(value, str):
        return vector([value], "character", rt)
    if isinstance(value, _dt.datetime):
        return vector([value], "datetime", rt)
    if isinstance(value, _dt.date):
        return vector([value], "date", rt)
    if isinstance(value, Mapping):
        return _named_list(value, rt)
    if isinstance(value, (list, tuple, range)):
        return _sequence(list(value), rt)
    raise ConversionError(
        f"No conversion from Python {type(value).__name__} to R. Use r.vector(), r.eval(), "
        f"or register_converter(python_type={type(value).__name__}, to_r=...).")


def _from_numpy(arr: Any, rt: Any) -> Any:
    import numpy as np
    be = rt.backend
    arr = np.asarray(arr)
    flat = np.ravel(arr, order="F")
    kind = arr.dtype.kind
    if kind == "b":
        vec = be.vector_from_array("logical", flat.astype(np.int32))
    elif kind in "iu":
        if flat.size and (int(flat.min()) < -INT32_MAX or int(flat.max()) > INT32_MAX):
            worst = int(flat.min()) if abs(int(flat.min())) > abs(int(flat.max())) else int(flat.max())
            if abs(worst) > DOUBLE_EXACT:
                raise _overflow(worst)
            vec = be.vector_from_array("double", np.ascontiguousarray(flat, dtype=np.float64))
        else:
            vec = be.vector_from_array("integer", np.ascontiguousarray(flat, dtype=np.int32))
    elif kind == "f":
        as64 = np.ascontiguousarray(flat, dtype=np.float64)
        if flat.dtype.itemsize > 8 and not np.array_equal(as64.astype(flat.dtype), flat, equal_nan=True):
            raise ConversionError(f"NumPy {flat.dtype} values cannot be represented exactly as R "
                                  "doubles; convert explicitly (e.g. .astype(float)) if rounding is intended")
        vec = be.vector_from_array("double", as64)
    elif kind == "c":
        vec = be.vector("complex", flat, complex, has_na=False)
    elif kind == "U":
        vec = be.vector("character", _strings([str(v) for v in flat]), has_na=False)
    elif kind == "S":                      # bytes: decoded as UTF-8 (R's text encoding), strictly
        vals = []
        for i, v in enumerate(flat):
            try:
                vals.append(bytes(v).decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise ConversionError(f"NumPy bytes element {i} is not valid UTF-8 ({exc.reason} at "
                                      f"byte {exc.start}); decode it explicitly before passing it to R") from None
        vec = be.vector("character", _strings(vals), has_na=False)
    elif kind == "M":
        unit = np.datetime_data(arr.dtype)[0]
        if unit in ("Y", "M", "W", "D"):
            days = flat.astype("datetime64[D]")
            vals = [None if np.isnat(d) else _EPOCH_DATE + _dt.timedelta(days=int(d.astype(np.int64)))
                    for d in days]
            vec = vector(vals, "date", rt)
        else:
            # seconds from each value's own unit (nearest double; R POSIXct is a double):
            # sub-microsecond units are no longer truncated to microseconds
            unit, count = np.datetime_data(flat.dtype)
            nat = np.isnat(flat)
            ticks = flat.view(np.int64) * count
            per_second = int(round(np.timedelta64(1, "s") / np.timedelta64(1, unit)))
            # whole seconds stay exact integers; only the fraction is divided, so the sum is
            # the nearest double (int64 -> float conversion above 2**53 would round twice)
            whole, frac = np.divmod(ticks, per_second) if per_second >= 1 else (ticks, ticks * 0)
            secs = whole.astype(np.float64) + frac / per_second if per_second >= 1 else \
                ticks * (np.timedelta64(1, unit) / np.timedelta64(1, "s"))
            vec = be.vector("double", secs, float, mask=nat)
            vec = _set_attr(vec, "class", _chr(rt, ["POSIXct", "POSIXt"]), rt)
            vec = _set_attr(vec, "tzone", _chr(rt, ["UTC"]), rt)
    elif kind == "O":
        vec = _sequence(flat.tolist(), rt)
        if arr.ndim > 1 and be.typeof(vec) == "list":
            raise ConversionError("object arrays with more than one dimension must be homogeneous")
    else:
        raise ConversionError(f"NumPy dtype {arr.dtype} has no R equivalent")
    if arr.ndim > 1:
        vec = _set_attr(vec, "dim", be.vector("integer", list(arr.shape), has_na=False), rt)
    return vec


def _pandas_values(series: Any, rt: Any) -> Any:
    """Convert one pandas Series/column to an R vector. pandas missing values become NA."""
    import numpy as np
    import pandas as pd
    be = rt.backend
    dtype = series.dtype
    mask = series.isna().to_numpy()
    if isinstance(dtype, pd.CategoricalDtype):
        codes = series.cat.codes.to_numpy().astype(np.int64)
        vec = be.vector_from_array("integer", codes + 1, na=codes < 0)
        vec = _set_attr(vec, "levels", _chr(rt, _strings([str(c) for c in dtype.categories])), rt)
        return _set_attr(vec, "class", _chr(rt, ["ordered", "factor"] if dtype.ordered else ["factor"]), rt)
    if pd.api.types.is_datetime64_any_dtype(dtype):
        tz = getattr(dtype, "tz", None)
        ns = series.to_numpy(dtype="datetime64[ns]") if tz is None else \
            series.dt.tz_convert("UTC").dt.tz_localize(None).to_numpy(dtype="datetime64[ns]")
        secs = ns.astype(np.int64) / 1e9
        vec = be.vector_from_array("double", secs, na=mask)
        vec = _set_attr(vec, "class", _chr(rt, ["POSIXct", "POSIXt"]), rt)
        name = getattr(tz, "key", None) or getattr(tz, "zone", None) or "UTC"
        return _set_attr(vec, "tzone", _chr(rt, [name if isinstance(name, str) else "UTC"]), rt)
    fast = _pandas_numeric_bulk(series, dtype, mask, rt)
    if fast is not None:
        return fast
    values = series.tolist()
    vals = [None if m else v for v, m in zip(values, mask)]
    present = [v for v in vals if v is not None]
    if pd.api.types.is_bool_dtype(dtype) or (present and all(_is_bool(v) for v in present)):
        return vector(vals, "logical", rt)
    if pd.api.types.is_integer_dtype(dtype) or (present and all(_is_int(v) for v in present)):
        ints = [int(v) for v in present]
        if all(-INT32_MAX <= v <= INT32_MAX for v in ints):
            return vector([None if v is None else int(v) for v in vals], "integer", rt)
        return vector([None if v is None else int(v) for v in vals], "double", rt)
    if pd.api.types.is_float_dtype(dtype):
        # NumPy-backed floats keep NaN as NaN; nullable Float64 pd.NA becomes NA.
        if isinstance(dtype, np.dtype):
            return be.vector("double", values, float, has_na=False)
        return vector([None if v is None else float(v) for v in vals], "double", rt)
    if not present:
        return vector(vals, "logical", rt)  # all missing: logical NA, as in R
    for kind, test in (("character", lambda v: isinstance(v, str)),
                       ("datetime", lambda v: isinstance(v, _dt.datetime)),
                       ("date", lambda v: isinstance(v, _dt.date) and not isinstance(v, _dt.datetime)),
                       ("double", _is_real)):
        if all(test(v) for v in present):
            return vector(vals, kind, rt)
    raise ConversionError(f"column {series.name!r} has dtype {dtype} with mixed or unsupported values; "
                          "convert it explicitly before passing it to R")


def _pandas_numeric_bulk(series: Any, dtype: Any, mask: Any, rt: Any) -> Any:
    """Bulk pandas -> R for NumPy-backed and nullable bool/int/float columns, with exactly
    the element-wise rules: bool -> logical; ints within the R integer range -> integer,
    otherwise exact doubles (|x| <= 2**53) or IntegerOverflowError for the first offending
    value; NumPy floats keep NaN; nullable missing values become typed NA. Returns None for
    every other column (object, string, uint64 beyond int64...), which keeps the
    element-wise path."""
    import numpy as np
    import pandas as pd
    be = rt.backend
    kind = getattr(dtype, "kind", None)
    nullable = isinstance(dtype, pd.api.extensions.ExtensionDtype)
    if pd.api.types.is_bool_dtype(dtype) and (kind == "b" or str(dtype) == "boolean"):
        data = series.to_numpy(dtype=bool, na_value=False) if nullable else series.to_numpy()
        return be.vector_from_array("logical", data.astype(np.int32), na=mask if mask.any() else None)
    if pd.api.types.is_integer_dtype(dtype) and str(dtype) not in ("UInt64", "uint64"):
        data = series.to_numpy(dtype=np.int64, na_value=0) if nullable else series.to_numpy().astype(np.int64)
        valid = data[~mask]
        if valid.size == 0 or (valid.min() >= -INT32_MAX and valid.max() <= INT32_MAX):
            return be.vector_from_array("integer", data, na=mask if mask.any() else None)
        over = ~mask & (np.abs(data) > DOUBLE_EXACT)
        if over.any():
            raise _overflow(int(data[np.argmax(over)]), "an R double")
        return be.vector_from_array("double", data.astype(np.float64), na=mask if mask.any() else None)
    if pd.api.types.is_float_dtype(dtype):
        if not nullable:                       # NumPy-backed floats keep NaN as NaN
            return be.vector_from_array("double", series.to_numpy().astype(np.float64))
        data = series.to_numpy(dtype=np.float64, na_value=np.nan)
        return be.vector_from_array("double", data, na=mask if mask.any() else None)   # pd.NA -> NA
    return None


def _from_pandas(value: Any, rt: Any) -> Any:
    import pandas as pd
    be = rt.backend
    if isinstance(value, pd.DataFrame):
        names = [str(c) for c in value.columns]
        if len(set(names)) != len(names):
            raise ConversionError("DataFrame column names must be unique for an R data.frame")
        cols = be.vector("list", [_pandas_values(value.iloc[:, i], rt) for i in range(value.shape[1])])
        default_index = isinstance(value.index, pd.RangeIndex) and value.index.start == 0 \
            and value.index.step == 1
        row_names = be.null()
        if not default_index:
            labels = [str(i) for i in value.index]
            if len(set(labels)) != len(labels):
                raise ConversionError("DataFrame index must be unique to become R row names")
            row_names = _chr(rt, labels)
        return rt.run("make_data_frame", cols, _chr(rt, names),   # via run: error translation
                      be.vector("integer", [len(value)], has_na=False), row_names)
    if isinstance(value, pd.Series):
        vec = _pandas_values(value, rt)
        if not (isinstance(value.index, pd.RangeIndex) and value.index.start == 0
                and value.index.step == 1):
            vec = _set_attr(vec, "names", _chr(rt, [str(i) for i in value.index]), rt)
        return vec
    if isinstance(value, pd.Categorical):
        return _pandas_values(pd.Series(value), rt)
    if isinstance(value, pd.Timestamp):
        return vector([value.to_pydatetime()], "datetime", rt)
    if value is pd.NA or value is pd.NaT:
        return vector([None], "logical", rt)
    raise ConversionError(f"No conversion from pandas {type(value).__name__} to R")


# -- R -> Python ------------------------------------------------------------------
def _listify(value: Any) -> List[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def inspect(sexp: Any, rt: Any) -> Dict[str, Any]:
    """R's own description of a value (the ``inspect`` helper). The NA mask is read in bulk
    from R's logical buffer (0/1 ints, standard library only), not element by element."""
    from .runtime import _plain, record
    with rt.session():
        be = rt.backend
        fields = record(be, rt.run("inspect", sexp))
        info = {k: _plain(v, be) for k, v in fields.items() if k != "na"}
        na = fields.get("na")
        info["na"] = [] if na is None or be.is_null(na) or be.length(na) == 0 else \
            memoryview(_raw_bytes(na, be)).cast("i").tolist()
    for key in ("classes", "attrs", "levels", "rownames"):
        info[key] = _listify(info.get(key))
    for key in ("names", "dim"):
        info[key] = None if info.get(key) is None else _listify(info[key])
    return info


# Character vectors at least this long are transferred in bulk (one UTF-8 buffer) rather
# than element by element; shorter ones are not worth the extra R helper call.
_BULK_STRINGS_MIN = 1000


def _character_values(sexp: Any, info: Dict[str, Any], rt: Any) -> List[Optional[str]]:
    """R character vector -> Python strings (NA -> None). Long vectors use the bulk
    ``utf8_pack`` helper; the per-element path is used for short vectors, and as an exact
    fallback whenever R cannot build the buffer or a string is not valid UTF-8."""
    be = rt.backend
    if info.get("bytes_encoded"):
        raise ConversionError(
            "R character vector contains strings with Encoding \"bytes\", which R cannot "
            "translate to text; keep the RObject, or convert in R first (e.g. iconv(x, from = "
            "\"latin1\", to = \"UTF-8\") or Encoding(x) <- \"UTF-8\" if the bytes are UTF-8)")
    if info["type"] != "character" or info["length"] < _BULK_STRINGS_MIN:
        return _atomic_values(sexp, info, be)
    from .runtime import record
    try:
        with rt.session():
            f = record(be, rt.run("utf8_pack", sexp))
            nbytes = int(be.values(f["nbytes"])[0])
            data = _raw_bytes(f["data"], be)[:nbytes]
            lens = memoryview(_raw_bytes(f["n"], be)).cast("i").tolist() if info["length"] else []
        na, out, pos = info["na"], [], 0
        for i, n in enumerate(lens):
            out.append(None if na[i] else data[pos:pos + n].decode("utf-8"))
            pos += n
        return out
    except (RExecutionError, UnicodeDecodeError):
        return _atomic_values(sexp, info, be)


def _atomic_values(sexp: Any, info: Dict[str, Any], be: Any) -> List[Any]:
    conv = {"logical": bool, "integer": int, "double": float, "character": str,
            "complex": complex}[info["type"]]
    na = info["na"]
    return [None if na[i] else conv(v) for i, v in enumerate(be.iter_values(sexp))]


@_locked
def from_r(sexp: Any, rt: Any) -> Any:
    """Automatic conversion of a call result (lossless cases only)."""
    if rt.backend.is_null(sexp):
        return None
    info = inspect(sexp, rt)
    if (info["type"] in ("logical", "integer", "double", "character") and info["length"] > 0
            and not info["attrs"] and not any(info["na"]) and not info.get("bytes_encoded")):
        values = _character_values(sexp, info, rt)
        return values[0] if len(values) == 1 else values
    return RObject(sexp, rt)


def wrap(sexp: Any, rt: Any) -> Any:
    """Preserve any R value as an RObject (NULL becomes None)."""
    return None if rt.backend.is_null(sexp) else RObject(sexp, rt)


def _raw_bytes(sexp: Any, be: Any) -> bytes:
    """A copy of the vector's memory in R's (column-major) order, whatever buffer shape the
    backend exposes (the borrowed view never escapes)."""
    if be.length(sexp) == 0:      # no buffer can be exposed for a zero-length vector
        return b""
    try:
        return memoryview(be.buffer(sexp)).tobytes(order="A")
    except ModuleNotFoundError as exc:
        # rpy2 builds without their compiled buffer helper (e.g. 3.5.x from source) fall back
        # to NumPy for the view; without NumPy, rebuild the same bytes from the values.
        if exc.name != "numpy":
            raise
        return _bytes_from_values(sexp, be)


_INT_NA = -2 ** 31                # R's NA_integer_ and NA (logical) in memory: INT_MIN


def _require_modules(mode: str) -> None:
    """A clear error when the numpy/pandas converter is asked for but the module is absent
    (an installed but broken module still raises its own import error)."""
    import importlib.util
    for needed in ("numpy",) if mode == "numpy" else ("numpy", "pandas"):
        if importlib.util.find_spec(needed) is None:
            raise ConversionError(
                f"converter={mode!r} needs {needed}, which is not installed: "
                + ("pip install numpy" if mode == "numpy" else 'pip install "omopbridge[pandas]"')
                + "; or use convert='native' or 'preserve'")


def _bytes_from_values(sexp: Any, be: Any) -> bytes:
    """The vector's memory, rebuilt value by value with the standard library: the same bytes
    as the buffer, in R's (column-major) storage order. A compatibility path, not a fast one."""
    kind = be.typeof(sexp)
    if kind == "double":           # floats as stored: NA's payload, NaN, -0 and integer64 bits kept
        out = array.array("d", be.iter_values(sexp))
    elif kind in ("integer", "logical"):   # backend maps NA (by identity) to None; others must be ints
        out = array.array("i", [_INT_NA if v is None else v for v in be.values(sexp, coerce=int)])
    elif kind == "raw":
        return bytes(b[0] if isinstance(b, (bytes, bytearray)) else b for b in be.iter_values(sexp))
    else:
        raise ConversionError(f"cannot read an R {kind} vector's memory without NumPy; "
                              "install numpy (pip install numpy)")
    if out.itemsize != {"d": 8, "i": 4}[out.typecode]:
        raise ConversionError("this platform's C int/double sizes differ from R's; install numpy")
    return out.tobytes()


def _copy_array(sexp: Any, be: Any, dtype: Any) -> Any:
    """One copy of a vector's memory into a new NumPy array (Phase 5G.2). The borrowed
    buffer view is used only inside this call (the caller holds the session); matrices
    and non-contiguous views take the two-step byte copy, as before."""
    import numpy as np
    if be.length(sexp) == 0:
        return np.zeros(0, dtype=dtype)
    view = memoryview(be.buffer(sexp))
    if view.ndim <= 1 and view.c_contiguous:
        return np.frombuffer(view, dtype=dtype).copy()
    return np.frombuffer(view.tobytes(order="A"), dtype=dtype).copy()


def _int64_values(sexp: Any, info: Dict[str, Any], be: Any) -> List[Optional[int]]:
    ints = memoryview(_raw_bytes(sexp, be)).cast("q").tolist()
    return [None if v == INT64_NA else v for v in ints]


def _factor_labels(sexp: Any, info: Dict[str, Any], be: Any) -> List[Optional[str]]:
    levels = info["levels"]
    return [None if info["na"][i] else levels[int(c) - 1] for i, c in enumerate(be.iter_values(sexp))]


# Python's date range in days since 1970-01-01 (date(1, 1, 1) .. date(9999, 12, 31)).
_DATE_MIN_DAYS = (_dt.date(1, 1, 1) - _dt.date(1970, 1, 1)).days
_DATE_MAX_DAYS = (_dt.date(9999, 12, 31) - _dt.date(1970, 1, 1)).days


def _date_days(sexp: Any, info: Dict[str, Any], be: Any) -> Any:
    """R Date -> numpy datetime64[D] in bulk: the same semantics as _date_values (NA and NaN
    -> NaT, fractional days floored, the same error for the first value outside Python's
    date range)."""
    import numpy as np
    d = _copy_array(sexp, be, np.float64)
    missing = np.asarray(info["na"], dtype=bool) | np.isnan(d) if d.size else np.zeros(0, dtype=bool)
    with np.errstate(invalid="ignore"):
        floored = np.floor(np.where(missing, 0.0, d))
    bad = ~missing & ~((floored >= _DATE_MIN_DAYS) & (floored <= _DATE_MAX_DAYS))
    if bad.any():
        raise ConversionError(f"R Date value {float(d[np.argmax(bad)])} is outside Python's date range")
    out = floored.astype(np.int64).astype("datetime64[D]")
    out[missing] = np.datetime64("NaT", "D")
    return out


def _date_values(sexp: Any, info: Dict[str, Any], be: Any) -> List[Optional[_dt.date]]:
    out: List[Optional[_dt.date]] = []
    for i, d in enumerate(be.iter_values(sexp)):
        if info["na"][i] or math.isnan(d):
            out.append(None)
            continue
        try:
            out.append(_EPOCH_DATE + _dt.timedelta(days=math.floor(d)))
        except (OverflowError, ValueError):
            raise ConversionError(f"R Date value {d} is outside Python's date range") from None
    return out


def _pandas_zone(tz: Optional[_dt.tzinfo]) -> Any:
    """The zone for pandas by *name*, so every supported pandas version resolves it with its
    own time-zone library (pandas < 2 cannot use zoneinfo objects)."""
    if tz is None:
        return None
    if tz is _dt.timezone.utc:
        return "UTC"
    return getattr(tz, "key", None) or tz


def _zone(name: Optional[str], rt: Any) -> Optional[_dt.tzinfo]:
    if not name:
        name = getattr(rt, "_local_tz", None)
        if name is None:
            from .runtime import plain
            name = rt._local_tz = plain(rt.run("timezone")) or ""
    if not name:
        return None
    if name in ("UTC", "GMT"):
        return _dt.timezone.utc
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return None


def _posixct_values(sexp: Any, info: Dict[str, Any], rt: Any) -> List[Optional[_dt.datetime]]:
    tz = _zone(info.get("tzone"), rt)
    out: List[Optional[_dt.datetime]] = []
    for i, s in enumerate(rt.backend.iter_values(sexp)):
        if info["na"][i] or math.isnan(s):
            out.append(None)
            continue
        try:
            value = _EPOCH_UTC + _dt.timedelta(seconds=s)
        except (OverflowError, ValueError):
            raise ConversionError(f"R POSIXct value {s} is outside Python's datetime range") from None
        out.append(value.astimezone(tz) if tz is not None else value.astimezone())
    return out


def _refuse_difftime(info: Dict[str, Any]) -> None:
    """difftime values are only meaningful with their units: never return bare numbers."""
    if "difftime" in info["classes"]:
        raise ConversionError(
            "R difftime has no faithful Python conversion yet (its units would be lost); keep "
            "the RObject, or convert explicitly in R, e.g. as.numeric(x, units = \"secs\")")


def _special_values(sexp: Any, info: Dict[str, Any], rt: Any) -> Optional[List[Any]]:
    classes = info["classes"]
    if "integer64" in classes:
        return _int64_values(sexp, info, rt.backend)
    if "factor" in classes:
        return _factor_labels(sexp, info, rt.backend)
    if "Date" in classes:
        return _date_values(sexp, info, rt.backend)
    if "POSIXct" in classes:
        return _posixct_values(sexp, info, rt)
    return None


# Classes the native converter represents faithfully (or by documented convention:
# POSIXlt as its components). Any other class nested inside an explicitly converted value
# is kept as an RObject instead of being silently reduced to its underlying list/vector.
_NATIVE_CLASSES = frozenset({"factor", "ordered", "Date", "POSIXct", "POSIXlt", "POSIXt", "integer64"})


def _native(sexp: Any, rt: Any, *, scalar: bool, top: bool) -> Any:
    if rt.backend.is_null(sexp):
        return None
    info = inspect(sexp, rt)
    for cls in info["classes"]:
        if cls in _R_CONVERTERS:
            return _R_CONVERTERS[cls](RObject(sexp, rt))
    t = info["type"]
    if info["data_frame"]:
        names = info["names"] or []
        if len(set(names)) != len(names):
            raise ConversionError("data.frame has duplicate column names; use converter='pandas'")
        return {n: _native(rt.backend.item(sexp, i), rt, scalar=False, top=False) for i, n in enumerate(names)}
    if (not top and info["classes"] and not info["data_frame"]
            and not set(info["classes"]) <= _NATIVE_CLASSES | {"difftime"}):
        return RObject(sexp, rt)                  # nested specialised object: preserved
    if "difftime" in info["classes"]:
        if top:
            _refuse_difftime(info)
        return RObject(sexp, rt)                  # nested: preserved with its units
    values = _special_values(sexp, info, rt)
    if values is None:
        if info["s4"] or t not in _ATOMIC + ("list", "raw"):
            if top:
                raise ConversionError(
                    f"R {t} object (class {info['classes'] or [t]}) has no Python equivalent; "
                    "keep using the RObject with R functions")
            return RObject(sexp, rt)
        if t == "raw":
            return bytes(int(b) for b in rt.backend.iter_values(sexp))
        if t == "list":
            items = [_native(rt.backend.item(sexp, i), rt, scalar=True, top=False) for i in range(info["length"])]
            names = info["names"]
            if names is None or not any(names):
                return items
            if all(names) and len(set(names)) == len(names):
                return dict(zip(names, items))
            raise ConversionError("R list has duplicate or empty names, which a dict cannot hold; "
                                  "index the RObject instead (obj.names, obj[i])")
        values = _character_values(sexp, info, rt)
    dim = info["dim"]
    if dim:
        if len(dim) != 2:
            if top:
                what = ("one-dimensional arrays (such as a table of one factor)" if len(dim) == 1
                        else "arrays with more than two dimensions")
                raise ConversionError(f"{what} need converter='numpy' (or as.vector() / "
                                      "as.data.frame() in R)")
            return RObject(sexp, rt)
        nrow, ncol = dim
        return [[values[i + j * nrow] for j in range(ncol)] for i in range(nrow)]
    if scalar and len(values) == 1:
        return values[0]
    return values


def _numpy(sexp: Any, info: Dict[str, Any], rt: Any) -> Any:
    import numpy as np
    t, classes, na = info["type"], info["classes"], info["na"]
    _refuse_difftime(info)
    if info["data_frame"] or info["s4"] or t not in _ATOMIC:
        raise ConversionError("converter='numpy' supports atomic vectors, matrices and arrays; "
                              "use converter='pandas' for data frames")
    if "integer64" in classes:
        arr = np.frombuffer(_raw_bytes(sexp, rt.backend), dtype=np.int64).copy()
        if (arr == INT64_NA).any():
            raise ConversionError("integer64 vector contains NA; use converter='pandas' (Int64)")
    elif "factor" in classes:
        arr = np.array(_factor_labels(sexp, info, rt.backend), dtype=object)
    elif "Date" in classes:
        arr = _date_days(sexp, info, rt.backend)
    elif "POSIXct" in classes:
        arr = _posixct_ns(sexp, info["na"], rt.backend)   # exact to the nanosecond within datetime64[ns]
        if arr is None:                       # outside 1677-2262: microseconds (documented)
            arr = np.array([np.datetime64("NaT") if d is None else
                            np.datetime64(d.astimezone(_dt.timezone.utc).replace(tzinfo=None), "us")
                            for d in _posixct_values(sexp, info, rt)], dtype="datetime64[us]")
    elif t in ("logical", "integer"):
        if any(na):
            raise ConversionError(f"{t} vector contains NA, which NumPy {t} arrays cannot hold; "
                                  "use converter='pandas' for nullable dtypes")
        arr = np.frombuffer(_raw_bytes(sexp, rt.backend), dtype=np.int32).copy()
        if t == "logical":
            arr = arr.astype(bool)
    elif t == "double":
        arr = np.frombuffer(_raw_bytes(sexp, rt.backend), dtype=np.float64).copy()
    elif t == "character":
        arr = np.array(_character_values(sexp, info, rt), dtype=object)
    else:   # complex: NumPy has no complex NA; NA becomes nan+nanj, as double NA becomes NaN
        arr = np.array([complex(math.nan, math.nan) if v is None else v
                        for v in _atomic_values(sexp, info, rt.backend)], dtype=complex)
    if info["dim"]:
        arr = arr.reshape(info["dim"], order="F")
    return arr


# pandas' default datetime64[ns] covers only 1677-09-21 to 2262-04-11. R Dates and
# POSIXct values outside it (e.g. year 1 placeholders in OMOP data) are kept exactly
# at a coarser unit instead of overflowing. In-range values keep nanoseconds.
def _datetime_unit(arr: Any, coarse: str) -> str:
    import numpy as np
    import pandas as pd
    valid = arr[~np.isnat(arr)]
    if not valid.size:
        return "datetime64[ns]"
    # Whole days strictly inside the ns range, converted up to the array's own unit
    # (converting the ns bounds down, or mixing units, overflows silently in NumPy).
    lo = np.datetime64("1677-09-22", "D").astype(arr.dtype)
    hi = np.datetime64("2262-04-10", "D").astype(arr.dtype)
    fits = bool(valid.min() >= lo) and bool(valid.max() < hi)
    return "datetime64[ns]" if fits else f"datetime64[{coarse}]"


def _pandas_column(sexp: Any, info: Dict[str, Any], rt: Any, nullable: bool = False) -> Any:
    import numpy as np
    import pandas as pd
    t, classes, na = info["type"], info["classes"], info["na"]
    _refuse_difftime(info)
    if "integer64" in classes:
        return pd.array(_int64_values(sexp, info, rt.backend), dtype="Int64")
    if "factor" in classes:
        mask = np.asarray(na, dtype=bool)
        codes = _copy_array(sexp, rt.backend, np.int32).astype(np.int64) - 1
        codes[mask] = -1
        return pd.Categorical.from_codes(codes, categories=info["levels"], ordered="ordered" in classes)
    if "Date" in classes:
        days = _date_days(sexp, info, rt.backend)
        return pd.array(days.astype(_datetime_unit(days, "s")))
    if "POSIXct" in classes:
        tz = _pandas_zone(_zone(info.get("tzone"), rt))
        ns = _posixct_ns(sexp, info["na"], rt.backend)    # exact to the nanosecond within datetime64[ns]
        if ns is not None:
            utc = pd.DatetimeIndex(ns).tz_localize("UTC")
            return (utc.tz_convert(tz) if tz is not None else utc).array
        values = _posixct_values(sexp, info, rt)   # outside 1677-2262: microseconds (documented)
        us = np.array([np.datetime64("NaT") if v is None else
                       np.datetime64(v.astimezone(_dt.timezone.utc).replace(tzinfo=None), "us")
                       for v in values], dtype="datetime64[us]")
        utc = pd.DatetimeIndex(us.astype(_datetime_unit(us, "us"))).tz_localize("UTC")
        return (utc.tz_convert(tz) if tz is not None else utc).array
    if info["data_frame"] or info["s4"] or t not in _ATOMIC + ("list",) or info["dim"]:
        raise ConversionError(f"cannot convert R {t} (class {classes}) column to pandas")
    if t == "list":
        # Built element by element: elements may stay preserved RObjects (e.g. S3 objects such
        # as fable's distributions), which pandas must never try to turn into arrays.
        out = np.empty(info["length"], dtype=object)
        for i in range(info["length"]):
            out[i] = _native(rt.backend.item(sexp, i), rt, scalar=True, top=False)
        return pd.array(out, dtype=object)
    if t in ("logical", "integer", "double"):       # bulk: one copy out of R memory
        mask = np.asarray(na, dtype=bool)
        dtype = np.float64 if t == "double" else np.int32
        arr = _copy_array(sexp, rt.backend, dtype)
        if t == "double":
            arr[mask] = math.nan                    # R NA -> NaN (as before); NaN stays NaN
            return arr
        if t == "logical":
            arr = arr.astype(bool)
            return pd.arrays.BooleanArray(arr, mask) if (nullable or mask.any()) else arr
        return pd.arrays.IntegerArray(arr, mask) if (nullable or mask.any()) else arr
    return np.array(_character_values(sexp, info, rt), dtype=object)   # character (and complex)


def _pandas(sexp: Any, info: Dict[str, Any], rt: Any, nullable: bool = False) -> Any:
    import pandas as pd
    if info["data_frame"]:
        names = info["names"] or []
        cols = [_pandas_column(rt.backend.item(sexp, i), inspect(rt.backend.item(sexp, i), rt), rt, nullable)
                for i in range(len(names))]
        index = None if info["auto_rownames"] else pd.Index(info["rownames"])
        # Character columns are object arrays with None for NA (the conversion contract). Wrap
        # them as object Series so pandas >= 3 does not re-infer its string dtype (NaN for NA).
        # (each wrapped column carries the frame's own index: no alignment against row names)
        frame = pd.DataFrame({i: _keep_object(c, pd, index=index) for i, c in enumerate(cols)},
                             index=index)
        if index is None:
            frame.index = pd.RangeIndex(len(frame))
        frame.columns = names
        return frame
    column = _pandas_column(sexp, info, rt, nullable)
    return _keep_object(column, pd, index=info["names"])


def _keep_object(column: Any, pd: Any, index: Any = None) -> Any:
    """A Series that keeps an object ndarray as object dtype (pandas >= 3 would otherwise
    infer its string dtype, turning None into NaN); other columns pass through unchanged."""
    import numpy as np
    if isinstance(column, np.ndarray) and column.dtype == object:
        return pd.Series(column, index=index, dtype=object, copy=False)
    return pd.Series(column, index=index) if index is not None else (
        column if isinstance(column, pd.Series) else pd.Series(column))


def to_python(obj: RObject, converter: Optional[str] = None, nullable: bool = False) -> Any:
    """Explicit conversion of a preserved R object (see :func:`_to_python`).

    Runs under the R lock: conversion reads R-owned memory."""
    with obj._runtime.session():
        return _to_python(obj, converter, nullable)


def _to_python(obj: RObject, converter: Optional[str] = None, nullable: bool = False) -> Any:
    """Explicit conversion of a preserved R object.

    ``native`` (default): Python scalars/lists/dicts; NA -> None, NaN -> nan,
    Date -> date, POSIXct -> aware datetime, factor -> labels, integer64 -> exact
    int, data.frame -> {column: list}. Names of atomic vectors are dropped (see
    ``RObject.names``); unrepresentable nested values stay RObject.
    ``numpy``: arrays (matrices keep shape); NA in integer/logical/integer64 raises,
    double NA becomes NaN. ``pandas``: DataFrame/Series with nullable dtypes,
    categoricals, tz-aware timestamps and row names as the index. By default an
    integer/logical column is NumPy ``int32``/``bool`` when it has no NA and nullable
    ``Int32``/``boolean`` when it has; ``nullable=True`` (pandas only) always uses the
    nullable dtypes, so schemas do not depend on the data (e.g. across batches).
    """
    rt = obj._runtime
    sexp = rt.check_owned(obj)
    mode = converter or "native"
    if mode == "native":
        return _native(sexp, rt, scalar=True, top=True)
    if nullable and mode != "pandas":
        raise ValueError("nullable=True applies to converter='pandas' only")
    if mode in ("numpy", "pandas"):
        if rt.backend.is_null(sexp):
            return None
        info = inspect(sexp, rt)
        if "tbl_lazy" in (info.get("classes") or ()):
            raise ConversionError("lazy database tables are not collected implicitly; collect "
                                  "explicitly in R (e.g. dplyr::collect) and convert the result")
        _require_modules(mode)
        return _numpy(sexp, info, rt) if mode == "numpy" else _pandas(sexp, info, rt, nullable)
    raise ValueError("converter must be None, 'native', 'numpy' or 'pandas'")
