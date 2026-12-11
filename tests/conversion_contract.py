"""OMOPBridge conversion compatibility contract: declarations with executable checks.

Each ``Case`` states one conversion OMOPBridge promises (or refuses), and carries the check
that proves it. ``tests/test_conversion_contract.py`` runs every check; this module also
renders ``docs/validation/conversion-compatibility.md`` and the machine-readable report, so the
documented matrix cannot drift from what is tested:

    python tests/conversion_contract.py --markdown docs/validation/conversion-compatibility.md
    python tests/conversion_contract.py --report conversion-compatibility.json --outcomes OUT.json

Rules for checks (the contract is backend independent):
* only OMOPBridge's public API (``r``, ``import_package``, ``RObject`` methods,
  ``register_converter``, ``missing``); never the backend library or its object attributes;
* expected values come from native R (``identical()`` against an R expression, which
  compares type, values, attributes and class) or from independently written Python
  literals, never from the backend's own conversion output;
* each direction is checked on its own; a round trip is an extra check, never the only one.
"""
import dataclasses
import datetime as dt
import json
import math
import sys
from fractions import Fraction
from typing import Callable, Dict, List, Optional, Sequence, Tuple

LOSSLESS = "lossless"
LIMITED = "supported with documented representation limitations"
PRESERVED = "preserved as a native R object"
UNSUPPORTED = "explicitly unsupported"
NOT_VALIDATED = "not yet validated"
STATUSES = (LOSSLESS, LIMITED, PRESERVED, UNSUPPORTED, NOT_VALIDATED)

TEST_FILE = "tests/test_conversion_contract.py"


@dataclasses.dataclass(frozen=True)
class Case:
    id: str
    category: str
    direction: str            # "R → Python", "Python → R", "R → Python → R", "Python → R → Python"
    source: str
    destination: str
    interface: str
    status: str
    check: Callable[[], None]
    precision: str = ""
    missing: str = ""
    roundtrip: str = ""
    limitations: str = ""
    requires: Tuple[str, ...] = ()       # optional R packages (skip only if not installed)
    also: Tuple[str, ...] = ()           # existing regression tests covering the same ground

    def __post_init__(self):
        assert self.status in STATUSES, self.status


# -- helpers (public API only) -----------------------------------------------------------------
def _om():
    import omopbridge
    return omopbridge


def _base():
    return _om().import_package("base")


def R(code: str):
    """A preserved R object computed by native R."""
    return _om().r.eval(code, convert="preserve")


def in_r(value, expr: str) -> bool:
    """Pass ``value`` to R as ``x`` (automatic argument conversion) and evaluate ``expr``
    there. ``in_r(v, 'identical(x, <native R expression>)')`` is the reference check."""
    base = _base()
    env = R("new.env()")
    base.assign("x", value, envir=env)
    out = base.eval(base.parse(text=expr), envir=env)
    return out is True


def same(got, expected) -> None:
    """Strict equality: types, NaN, signed zero, None; recursive for lists and dicts."""
    if isinstance(expected, float) and math.isnan(expected):
        assert isinstance(got, float) and math.isnan(got), (got, expected)
        return
    assert type(got) is type(expected), (type(got), type(expected), got, expected)
    if isinstance(expected, float) and expected == 0:
        assert math.copysign(1, got) == math.copysign(1, expected), (got, expected)
    if isinstance(expected, (list, tuple)):
        assert len(got) == len(expected), (got, expected)
        for g, e in zip(got, expected):
            same(g, e)
    elif isinstance(expected, dict):
        assert list(got) == list(expected), (list(got), list(expected))
        for k in expected:
            same(got[k], expected[k])
    else:
        assert got == expected, (got, expected)


def refuses(fn, exc_name="ConversionError", match: str = "") -> None:
    exc = getattr(_om(), exc_name)
    try:
        fn()
    except exc as e:
        assert match.lower() in str(e).lower(), str(e)
        return
    raise AssertionError(f"expected {exc_name}: the conversion must be refused, not performed")


def nat(converter, code):
    return R(code).to_python(converter=converter)


def series(values, dtype=None, **kw):
    import pandas as pd
    return pd.Series(values, dtype=dtype, **kw)


def assert_series(got, expected) -> None:
    import pandas as pd
    pd.testing.assert_series_equal(got, expected, check_dtype=True, check_index_type=True)


def assert_array(got, expected) -> None:
    import numpy as np
    assert isinstance(got, np.ndarray) and got.dtype == expected.dtype, (got, expected)
    assert got.shape == expected.shape, (got.shape, expected.shape)
    if got.dtype.kind in "mM":                       # NaT never equals itself: compare positions
        assert np.array_equal(np.isnat(got), np.isnat(expected)), (got, expected)
        assert np.array_equal(got[~np.isnat(got)], expected[~np.isnat(expected)]), (got, expected)
    else:
        assert np.array_equal(got, expected, equal_nan=got.dtype.kind in "fc"), (got, expected)


# -- checks -------------------------------------------------------------------------------------
# Each check is a small function; names match the case ids for readability.
def _np():
    import numpy as np
    return np


def _pd():
    import pandas as pd
    return pd


# logical
def logical_native():
    same(nat(None, "c(TRUE, FALSE, NA)"), [True, False, None])
    same(nat(None, "logical(0)"), [])
    same(_om().r.eval("TRUE"), True)                                 # automatic return value


def logical_pandas():
    pd, np = _pd(), _np()
    assert_series(nat("pandas", "c(TRUE, FALSE, NA)"), series([True, False, pd.NA], "boolean"))
    assert_series(nat("pandas", "c(TRUE, FALSE)"), series(np.array([True, False])))
    assert_series(nat("pandas", "c(NA, NA)"), series([pd.NA, pd.NA], "boolean"))  # all missing


def logical_numpy():
    np = _np()
    assert_array(nat("numpy", "c(TRUE, FALSE)"), np.array([True, False]))
    refuses(lambda: nat("numpy", "c(TRUE, NA)"), match="NA")


def logical_to_r():
    np, pd = _np(), _pd()
    assert in_r(True, "identical(x, TRUE)")
    assert in_r([True, False], "identical(x, c(TRUE, FALSE))")
    assert in_r(np.array([True, False]), "identical(x, c(TRUE, FALSE))")
    assert in_r(np.bool_(False), "identical(x, FALSE)")
    assert in_r(series([True, None], "boolean"), "identical(x, c(TRUE, NA))")
    assert in_r(_om().r.vector([True, None], "logical"), "identical(x, c(TRUE, NA))")


# integer
def integer_native():
    same(nat(None, "c(1L, NA, -2147483647L, 2147483647L)"), [1, None, -2147483647, 2147483647])
    same(_om().r.eval("5L"), 5)


def integer_pandas_numpy():
    np, pd = _np(), _pd()
    assert_series(nat("pandas", "c(1L, NA)"), series([1, pd.NA], "Int32"))
    assert_series(nat("pandas", "1:3"), series(np.array([1, 2, 3], dtype=np.int32)))
    assert_array(nat("numpy", "1:3"), np.array([1, 2, 3], dtype=np.int32))
    refuses(lambda: nat("numpy", "c(1L, NA)"), match="NA")


def integer_to_r():
    np, pd = _np(), _pd()
    assert in_r(7, "identical(x, 7L)")
    assert in_r(2**31 - 1, "identical(x, 2147483647L)")
    assert in_r(-(2**31), "identical(x, -2147483648)")          # R's INT_MIN is NA: exact double
    assert in_r([1, 2**40], "identical(x, c(1, 2^40))")
    for dtype in (np.int8, np.uint8, np.int16, np.int32, np.int64, np.uint32):
        assert in_r(np.array([1, 2], dtype=dtype), "identical(x, 1:2)"), dtype
    assert in_r(np.int64(7), "identical(x, 7L)")
    assert in_r(series([1, None], "Int64"), "identical(x, c(1L, NA))")
    assert in_r(series([1, 2**40], "Int64"), "identical(x, c(1, 2^40))")
    assert in_r(2**53, "identical(x, 2^53)")


def integer_overflow_refused():
    np = _np()
    for bad in (2**53 + 1, -(2**53) - 1, [1, 2**63], np.array([2**53 + 1]),
                np.array([2**64 - 1], dtype=np.uint64), series([2**53 + 1], "Int64")):
        refuses(lambda: _base().identity(bad), "IntegerOverflowError")
    refuses(lambda: _om().r.vector([2**31], "integer"), "IntegerOverflowError")


# integer64
I64 = 'bit64::as.integer64(c("9007199254740993", "-9223372036854775807", "9223372036854775807", "-1", "0", NA))'
I64_VALUES = [2**53 + 1, -(2**63 - 1), 2**63 - 1, -1, 0, None]


def integer64_native():
    same(nat(None, I64), I64_VALUES)


def integer64_pandas_numpy():
    np, pd = _np(), _pd()
    assert_series(nat("pandas", I64), series(I64_VALUES[:5] + [pd.NA], "Int64"))
    assert_array(nat("numpy", 'bit64::as.integer64(c("9007199254740993", "-1"))'),
                 np.array([2**53 + 1, -1], dtype=np.int64))
    refuses(lambda: nat("numpy", I64), match="NA")


def integer64_to_r():
    assert in_r(_om().r.vector(I64_VALUES, "integer64"), f"identical(x, {I64})")
    assert in_r(_om().r.na("integer64"), "identical(x, bit64::NA_integer64_)")
    refuses(lambda: _om().r.vector([2**63], "integer64"), "IntegerOverflowError")
    refuses(lambda: _om().r.vector([-(2**63)], "integer64"), "IntegerOverflowError")  # NA pattern


def integer64_round_trip():
    x = R(I64)
    assert in_r(_om().r.vector(x.to_python(), "integer64"), f"identical(x, {I64})")
    s = x.to_python(converter="pandas")
    assert in_r(_om().r.vector([None if v is _pd().NA else int(v) for v in s], "integer64"),
                f"identical(x, {I64})")


# double
def double_native():
    got = nat(None, "c(0.1, -0, Inf, -Inf, NA, NaN, 5e-324, .Machine$double.xmax, 2^53)")
    same(got, [0.1, -0.0, math.inf, -math.inf, None, math.nan, 5e-324, 1.7976931348623157e308,
               9007199254740992.0])


def double_numpy_pandas():
    np = _np()
    assert_array(nat("numpy", "c(0.1, -0, NA, NaN)"), np.array([0.1, -0.0, np.nan, np.nan]))
    assert math.copysign(1, nat("numpy", "-0")[0]) == -1
    assert_series(nat("pandas", "c(0.1, NA, NaN)"), series(np.array([0.1, np.nan, np.nan])))


def double_to_r():
    np, pd = _np(), _pd()
    assert in_r([0.1, -0.0, math.inf, -math.inf], "identical(x, c(0.1, -0, Inf, -Inf)) && identical(1/x[2], -Inf)")
    assert in_r(math.nan, "is.nan(x)")                                       # NaN stays NaN
    assert in_r(np.array([0.5, np.nan]), "identical(is.nan(x), c(FALSE, TRUE))")
    assert in_r(series([0.5, None], "Float64"), "identical(is.na(x) & !is.nan(x), c(FALSE, TRUE))")  # pd.NA -> NA
    assert in_r(series([0.5, np.nan]), "identical(is.nan(x), c(FALSE, TRUE))")  # NumPy-backed NaN -> NaN
    assert in_r(_om().r.vector([0.5, None], "double"), "identical(x, c(0.5, NA))")
    assert in_r(5e-324, "identical(x, 5e-324)")
    assert in_r(np.float32(0.1), f"identical(x, {float(np.float32(0.1))!r})")   # exact widening
    assert in_r(np.float16(0.1), f"identical(x, {float(np.float16(0.1))!r})")
    assert in_r(Fraction(1, 2), "identical(x, 0.5)")
    assert in_r(np.array([0.1], dtype=np.float32)[::1], f"identical(x, {float(np.float32(0.1))!r})")


def double_inexact_refused():
    np = _np()
    refuses(lambda: _base().identity(Fraction(1, 3)), match="exactly")
    ld = np.array([1], dtype=np.longdouble) / np.longdouble(3)
    if np.dtype(np.longdouble).itemsize > 8 and ld[0] != np.float64(ld[0]):
        refuses(lambda: _base().identity(ld), match="exactly")


def double_round_trip():
    values = [0.1, -0.0, math.inf, 1e-300, 2.0**-1074]
    back = _base().identity.invoke([values], {}, convert="native")
    same(back, values)
    x = R("c(0.1, -0, Inf, NaN, NA)")
    # via NumPy, NA and NaN are both nan: values and missingness survive, the NA/NaN distinction
    # is not guaranteed (R may still see the NA payload)
    assert in_r(x.to_python(converter="numpy"), "identical(x[1:3], c(0.1, -0, Inf)) && "
                "identical(1/x[2], -Inf) && all(is.na(x[4:5])) && is.nan(x[4])")


# complex
def complex_native():
    same(nat(None, "c(1+2i, NA, complex(real = NaN, imaginary = 0))")[:2], [1 + 2j, None])


def complex_numpy_pandas():
    np = _np()
    arr = nat("numpy", "c(1+2i, NA)")
    assert arr.dtype == np.complex128 and arr[0] == 1 + 2j and np.isnan(arr[1].real) and np.isnan(arr[1].imag)
    s = nat("pandas", "c(1+2i, NA)")
    assert s.dtype == object and s.tolist() == [1 + 2j, None]


def complex_to_r():
    np = _np()
    for v in ([1 + 2j, 3j], np.array([1 + 2j, 3j]), np.array([1 + 2j, 3j], dtype=np.complex64)):
        assert in_r(v, "identical(x, c(1+2i, 0+3i))"), v
    assert in_r(_om().r.vector([1j, None], "complex"), "identical(x, c(0+1i, NA_complex_))")


# character
TEXT = ["a", "", "été", "中文", "👍🏽", "Ünïcödé ✓"]
TEXT_R = 'c("a", "", "\\u00e9t\\u00e9", "\\u4e2d\\u6587", "\\U0001F44D\\U0001F3FD", "\\u00dcn\\u00efc\\u00f6d\\u00e9 \\u2713")'


def character_native():
    same(nat(None, TEXT_R[:-1] + ", NA)"), TEXT + [None])
    got = nat("numpy", TEXT_R[:-1] + ", NA)")
    assert got.dtype == object and got.tolist() == TEXT + [None]
    s = nat("pandas", TEXT_R[:-1] + ", NA)")
    assert s.dtype == object and s.tolist() == TEXT + [None]


def character_to_r():
    np = _np()
    ref = f"identical(x, {TEXT_R}) && all(Encoding(x[nchar(x, 'bytes') > nchar(x)]) == 'UTF-8')"
    assert in_r(TEXT, ref)
    assert in_r(np.array(TEXT), ref)
    assert in_r(np.array([t.encode("utf-8") for t in TEXT]), ref)
    assert in_r(series(TEXT), ref)
    assert in_r(series(TEXT + [None], "string"), f"identical(x, c({TEXT_R[2:-1]}, NA))")
    assert in_r(_om().r.vector(["a", None], "character"), 'identical(x, c("a", NA))')


def character_refused():
    np, pd = _np(), _pd()
    for bad in ("a\x00b", ["a\x00b"], np.array(["a\x00b"]), series(["a\x00b"]),
                pd.Series(pd.Categorical(["a\x00b"]))):
        refuses(lambda: _base().identity(bad), match="NUL")
    refuses(lambda: _base().identity(np.array([b"\xff\xfe"])), match="UTF-8")


def character_round_trip():
    same(_base().identity.invoke([_om().r.vector(TEXT + [None], "character")], {}, convert="native"),
         TEXT + [None])
    assert in_r(R(TEXT_R).to_python(), f"identical(x, {TEXT_R})")


def character_bytes_encoding_refused():
    # Strings marked Encoding "bytes" cannot be translated to text by R. Before Phase 5G.2,
    # reading them aborted the embedded R; now explicit conversion refuses and automatic
    # return values stay RObject (the runtime survives).
    code = 'local({x <- c("ok", "x"); x[2] <- rawToChar(as.raw(c(0x66, 0xff))); Encoding(x) <- "bytes"; x})'
    obj = _om().r.eval(code)
    assert isinstance(obj, _om().RObject)
    for conv in (None, "numpy", "pandas"):
        refuses(lambda: obj.to_python(converter=conv), match="bytes")
    assert _base().identity(1) == 1


# raw
def raw_native():
    same(nat(None, "as.raw(c(0, 1, 255))"), b"\x00\x01\xff")
    same(nat(None, "raw(0)"), b"")
    refuses(lambda: nat("numpy", "as.raw(1)"))
    refuses(lambda: nat("pandas", "as.raw(1)"))


def raw_to_r_refused():
    for v in (b"ab", bytearray(b"ab")):
        refuses(lambda: _base().identity(v), match="no conversion")


# missing values
def missing_null_and_missing_argument():
    om = _om()
    assert _base().is_null(None) is True
    assert om.r.eval("NULL") is None
    same(nat(None, "list(1, NULL)"), [1.0, None])
    m = _base().matrix([1, 2, 3, 4], nrow=om.missing)        # omitted argument: R default applies
    assert m.dim == [4, 1]
    refuses(lambda: _base().matrix([1, 2, 3, 4], nrow=None), "RExecutionError")  # NULL is not missing
    refuses(lambda: _base().identity([om.missing]), match="missing")


def missing_typed_na():
    om = _om()
    for kind, ref in (("logical", "NA"), ("integer", "NA_integer_"), ("double", "NA_real_"),
                      ("character", "NA_character_"), ("complex", "NA_complex_")):
        assert in_r(om.r.na(kind), f"identical(x, {ref})"), kind


def missing_python_sentinels():
    np, pd = _np(), _pd()
    assert in_r(pd.NA, "identical(x, NA)")
    assert in_r(pd.NaT, "identical(x, NA)")
    assert in_r(np.nan, "is.nan(x)")                                   # NaN is a value, not NA
    assert in_r(series([None, None], dtype=object), "identical(x, c(NA, NA))")  # all missing -> logical NA
    ts = series([pd.NaT, pd.Timestamp("2020-01-01", tz="UTC")])
    assert in_r(ts, 'identical(is.na(x), c(TRUE, FALSE)) && inherits(x, "POSIXct")')


def missing_none_in_python_list():
    # A Python list mixing values and None is heterogeneous: it becomes an R list, not a
    # vector with NA. Typed NA needs r.vector(values, kind) or a nullable pandas Series.
    assert in_r([1.0, None], "identical(x, list(1, NULL))")
    assert in_r([None, None], "identical(x, list(NULL, NULL))")
    assert in_r(_om().r.vector([1.0, None], "double"), "identical(x, c(1, NA))")


# dates
def date_native():
    same(nat(None, 'as.Date(c("2020-02-29", NA, "1970-01-01", "0001-01-01", "9999-12-31"))'),
         [dt.date(2020, 2, 29), None, dt.date(1970, 1, 1), dt.date(1, 1, 1), dt.date(9999, 12, 31)])
    same(nat(None, "as.Date(c(1.5, -0.5))"), [dt.date(1970, 1, 2), dt.date(1969, 12, 31)])  # floored, as format.Date
    refuses(lambda: nat(None, "as.Date(-800000)"), match="date range")


def date_pandas_numpy():
    np, pd = _np(), _pd()
    s = nat("pandas", 'as.Date(c("2020-02-29", NA))')
    assert str(s.dtype) == "datetime64[ns]" and s[0] == pd.Timestamp("2020-02-29") and pd.isna(s[1])
    old = nat("pandas", 'as.Date(c("0001-01-01", "2020-01-01"))')          # outside the ns range
    assert str(old.dtype) == "datetime64[s]" and str(old[0].date()) == "0001-01-01"
    assert_array(nat("numpy", 'as.Date(c("2020-02-29", NA))'),
                 np.array(["2020-02-29", "NaT"], dtype="datetime64[D]"))


def date_to_r():
    np, pd = _np(), _pd()
    ref = 'identical(x, as.Date(c("2020-02-29", "1969-12-31")))'
    assert in_r([dt.date(2020, 2, 29), dt.date(1969, 12, 31)], ref)
    assert in_r(np.array(["2020-02-29", "1969-12-31"], dtype="datetime64[D]"), ref)
    assert in_r(_om().r.vector([dt.date(2020, 2, 29), None], "date"), 'identical(x, as.Date(c("2020-02-29", NA)))')
    assert in_r(dt.date(1, 1, 1), 'identical(x, as.Date("0001-01-01"))')
    assert pd is not None


def date_round_trip():
    d = [dt.date(2020, 2, 29), None, dt.date(1, 1, 1)]
    same(_base().identity.invoke([_om().r.vector(d, "date")], {}, convert="native"), d)


# timestamps
def posixct_native():
    UTC = dt.timezone.utc
    got = nat(None, 'as.POSIXct(c("2020-01-01 12:00:00", NA), tz = "UTC") + c(0.25, 0)')
    same(got, [dt.datetime(2020, 1, 1, 12, 0, 0, 250000, tzinfo=UTC), None])
    rounded = nat(None, 'as.POSIXct(1700000000.1234567, origin = "1970-01-01", tz = "UTC")')
    same(rounded, dt.datetime(2023, 11, 14, 22, 13, 20, 123457, tzinfo=UTC))   # nearest µs
    from zoneinfo import ZoneInfo
    lon = nat(None, 'as.POSIXct("2021-07-01 12:00:00", tz = "Europe/London")')
    assert lon.tzinfo == ZoneInfo("Europe/London") and lon.utcoffset() == dt.timedelta(hours=1)


def posixct_pandas():
    pd = _pd()
    s = nat("pandas", 'as.POSIXct("2021-03-28 00:30:00", tz = "Europe/London") + c(0, 3600, NA)')
    assert str(s.dtype) == "datetime64[ns, Europe/London]"
    assert s[0] == pd.Timestamp("2021-03-28 00:30", tz="Europe/London")
    assert s[1] == pd.Timestamp("2021-03-28 02:30", tz="Europe/London")      # across the DST change
    assert s[1].utcoffset() == dt.timedelta(hours=1) and pd.isna(s[2])
    old = nat("pandas", 'as.POSIXct(c(-62135596800 + 0.25, 0), origin = "1970-01-01", tz = "UTC")')
    assert old[0].year == 1 and old[0].microsecond == 250000                   # outside ns range: µs


def posixct_numpy():
    np = _np()
    got = nat("numpy", 'as.POSIXct(c(0.5, NA), origin = "1970-01-01", tz = "Europe/London")')
    assert_array(got, np.array(["1970-01-01T00:00:00.5", "NaT"], dtype="datetime64[ns]"))  # UTC, naive


def posixct_to_r():
    np, pd = _np(), _pd()
    from zoneinfo import ZoneInfo
    assert in_r(dt.datetime(2020, 1, 1, 12, tzinfo=dt.timezone.utc),
                'identical(x, as.POSIXct("2020-01-01 12:00:00", tz = "UTC"))')
    assert in_r(dt.datetime(2020, 1, 1, 12), 'identical(x, as.POSIXct("2020-01-01 12:00:00", tz = "UTC"))')  # naive = UTC
    assert in_r(dt.datetime(2020, 7, 1, 12, tzinfo=ZoneInfo("Europe/London")),
                'identical(x, as.POSIXct("2020-07-01 12:00:00", tz = "Europe/London"))')
    assert in_r(dt.datetime(2020, 1, 1, 12, tzinfo=dt.timezone(dt.timedelta(hours=2))),   # fixed offset:
                'identical(x, as.POSIXct("2020-01-01 10:00:00", tz = "UTC"))')            # same instant, UTC
    s = series(pd.to_datetime(["2021-03-28 00:30", "2021-03-28 02:30"]).tz_localize("Europe/London"))
    assert in_r(s, 'identical(format(x, usetz = TRUE), c("2021-03-28 00:30:00 GMT", "2021-03-28 02:30:00 BST"))')
    ns = 1700000000123456789
    nearest = float(Fraction(ns, 10**9))                                        # independent reference
    for v in (np.array([ns], dtype="datetime64[ns]"), series(pd.to_datetime([ns], unit="ns"))):
        assert in_r(v, f'identical(unclass(x), {nearest!r}) || identical(as.numeric(x), {nearest!r})'), v


def posixct_round_trip():
    # Exact round trip of the double R holds; arbitrary nanosecond inputs are not preserved
    # (a POSIXct double resolves about 0.24 µs at current dates).
    x = R('as.POSIXct(c(1700000000.123456789, NA, 0.5), origin = "1970-01-01", tz = "UTC")')
    assert in_r(x.to_python(converter="pandas"), 'identical(unclass(x), unclass(as.POSIXct(c(1700000000.123456789, NA, 0.5), origin = "1970-01-01", tz = "UTC")))')
    np = _np()
    ns = np.array([1700000000123456789], dtype="datetime64[ns]")
    back = _base().identity.invoke([ns], {}, convert="numpy")
    assert back[0] != ns[0]                                       # documented: not preserved exactly
    assert abs(int(back.view("int64")[0]) - 1700000000123456789) < 250


def posixlt_current_behaviour():
    # POSIXlt is an R list of components; the native converter exposes those components by
    # documented convention (F-2, retained). For a timestamp, convert with as.POSIXct() in R.
    got = nat(None, 'as.POSIXlt("2020-01-01 10:00:00", tz = "UTC")')
    assert isinstance(got, dict) and got["hour"] == 10 and got["year"] == 120
    x = R('as.POSIXlt("2020-01-01 10:00:00", tz = "UTC")')
    assert x.classes == ("POSIXlt", "POSIXt")
    assert in_r(x, 'inherits(x, "POSIXlt")')                       # preserved handle stays POSIXlt
    ct = _base()["as.POSIXct"].invoke([x], {}, convert="native")       # the documented explicit route
    same(ct, dt.datetime(2020, 1, 1, 10, tzinfo=dt.timezone.utc))


# durations
def difftime_preserved():
    # F-1 (fixed): no explicit converter returns bare numbers without their units.
    code = 'as.difftime(c(1.5, NA), units = "hours")'
    for conv in (None, "numpy", "pandas"):
        refuses(lambda: nat(conv, code), match="units")
    refuses(lambda: R(f"data.frame(d = {code})").to_pandas(), match="units")
    x = _om().r.eval(code)                                              # automatic: preserved
    assert isinstance(x, _om().RObject) and x.attr("units").to_python() == "hours"
    nested = nat(None, f"list(d = {code})")["d"]                        # nested: preserved, units kept
    assert isinstance(nested, _om().RObject) and in_r(nested, f"identical(x, {code})")
    secs = _base().as_numeric.invoke([x], {"units": "secs"}, convert="native")   # explicit route in R
    same(secs, [5400.0, None])


def timedelta_to_r_refused():
    np, pd = _np(), _pd()
    refuses(lambda: _base().identity(dt.timedelta(hours=1)), match="no conversion")
    refuses(lambda: _base().identity(np.array([1], dtype="timedelta64[s]")))
    refuses(lambda: _base().identity(series(pd.to_timedelta([1], unit="s"))))


# factors
def factor_native_numpy():
    np = _np()
    same(nat(None, 'factor(c("b", NA, "a"), levels = c("b", "a", "unused"))'), ["b", None, "a"])
    got = nat("numpy", 'factor(c("b", NA))')
    assert got.dtype == object and got.tolist() == ["b", None]
    assert np is not None


def factor_pandas():
    pd = _pd()
    s = nat("pandas", 'factor(c("b", NA, "a"), levels = c("b", "a", "unused"))')
    exp = series(pd.Categorical(["b", None, "a"], categories=["b", "a", "unused"]))
    assert_series(s, exp)
    o = nat("pandas", 'factor(c("lo", "hi"), levels = c("lo", "hi"), ordered = TRUE)')
    assert o.cat.ordered and list(o.cat.categories) == ["lo", "hi"]


def factor_to_r():
    pd = _pd()
    c = series(pd.Categorical(["b", None, "a"], categories=["b", "a", "unused"]))
    assert in_r(c, 'identical(x, factor(c("b", NA, "a"), levels = c("b", "a", "unused")))')
    o = series(pd.Categorical(["lo", "hi"], categories=["lo", "hi"], ordered=True))
    assert in_r(o, 'identical(x, factor(c("lo", "hi"), levels = c("lo", "hi"), ordered = TRUE))')
    assert in_r(pd.Categorical(["x"]), 'identical(x, factor("x"))')


def factor_round_trip():
    code = 'factor(c("b", NA, "a"), levels = c("b", "a", "unused"), ordered = TRUE)'
    assert in_r(R(code).to_python(converter="pandas"), f"identical(x, {code})")


# named vectors and empties
def named_vector():
    pd, np = _pd(), _np()
    x = R("c(a = 1, b = 2)")
    same(x.to_python(), [1.0, 2.0])                                     # names dropped: see .names
    assert x.names == ["a", "b"]
    assert_series(x.to_python(converter="pandas"), series(np.array([1.0, 2.0]), index=["a", "b"]))
    assert isinstance(_om().r.eval("c(a = 1)"), _om().RObject)          # attributes: not auto-converted
    assert in_r(series([1.5, 2.5], index=["a", "b"]), "identical(x, c(a = 1.5, b = 2.5))")
    assert pd is not None


def empty_vectors():
    om = _om()
    same(nat(None, "integer(0)"), [])
    for kind, ref in (("logical", "logical(0)"), ("integer", "integer(0)"), ("double", "numeric(0)"),
                      ("character", "character(0)"), ("date", 'structure(numeric(0), class = "Date")')):
        assert in_r(om.r.vector([], kind), f"identical(x, {ref})"), kind
    assert in_r([], "identical(x, list())")
    assert in_r({}, "identical(x, structure(list(), names = character(0)))") or in_r({}, "identical(x, list())")
    np = _np()
    assert in_r(np.array([], dtype=np.float64), "identical(x, numeric(0))")


# lists
def list_native():
    same(nat(None, 'list(1, list(a = "x", b = list(TRUE)))'), [1.0, {"a": "x", "b": [True]}])
    same(nat(None, "list(a = 1L, b = c(1, 2))"), {"a": 1, "b": [1.0, 2.0]})
    refuses(lambda: nat(None, "list(a = 1, a = 2)"), match="duplicate")
    s = nat("pandas", 'list(1, "a")')
    assert s.dtype == object and s.tolist() == [1.0, "a"]


def list_to_r():
    assert in_r({"a": {"b": [1, 2]}, "c": "x"}, 'identical(x, list(a = list(b = 1:2), c = "x"))')
    assert in_r([1, "a", True], 'identical(x, list(1L, "a", TRUE))')
    assert in_r((1, 2), "identical(x, 1:2)")
    assert in_r(range(3), "identical(x, 0:2)")
    refuses(lambda: _base().identity({1: "a"}), match="keys")


def list_round_trip():
    v = {"a": [1, 2], "b": {"c": "x", "d": [True, False]}, "e": 1.5}
    same(_base().identity.invoke([v], {}, convert="native"), v)


# matrices and arrays
def matrix_from_r():
    np = _np()
    same(nat(None, "matrix(1:6, 2)"), [[1, 3, 5], [2, 4, 6]])
    assert_array(nat("numpy", "matrix(1:6, 2)"), np.array([[1, 3, 5], [2, 4, 6]], dtype=np.int32))
    m = R("matrix(1:4, 2, dimnames = list(c('a', 'b'), c('x', 'y')))")
    assert_array(m.to_python(converter="numpy"), np.array([[1, 3], [2, 4]], dtype=np.int32))
    assert m.attr("dimnames") is not None                                 # kept on the handle
    assert nat("numpy", "matrix(numeric(0), 0, 3)").shape == (0, 3)
    same(nat(None, "matrix(numeric(0), 0, 3)"), [])                        # native: shape lost
    refuses(lambda: nat("pandas", "matrix(1:4, 2)"))


def matrix_to_r():
    np = _np()
    a = np.arange(6).reshape(2, 3)
    ref = "identical(x, matrix(c(0L, 3L, 1L, 4L, 2L, 5L), nrow = 2))"
    assert in_r(a, ref)
    assert in_r(np.asfortranarray(a), ref)
    assert in_r(np.arange(12).reshape(3, 4)[:, ::2][:2, :].T.copy().T, "identical(x, matrix(c(0L, 4L, 2L, 6L), 2))")
    assert in_r(np.arange(12).reshape(3, 4)[:, ::2], "identical(x, matrix(c(0L, 4L, 8L, 2L, 6L, 10L), 3))")  # non-contiguous
    assert in_r(np.zeros((0, 3)), "identical(x, matrix(numeric(0), 0, 3))")


def array_nd():
    np = _np()
    got = nat("numpy", "array(1:24, c(2, 3, 4))")
    assert got.shape == (2, 3, 4) and got[1, 2, 3] == 24 and got[1, 0, 0] == 2 and got[0, 1, 0] == 3
    refuses(lambda: nat(None, "array(1:24, c(2, 3, 4))"), match="numpy")
    assert in_r(np.arange(24).reshape(2, 3, 4), "identical(x, aperm(array(0:23, c(4, 3, 2)), 3:1))")


def table_current_behaviour():
    np = _np()
    assert_array(nat("numpy", 'table(c("a", "b", "a"))'), np.array([2, 1], dtype=np.int32))
    assert_array(nat("numpy", 'table(c(1, 1, 2), c("x", "y", "y"))'), np.array([[1, 1], [0, 1]], dtype=np.int32))
    refuses(lambda: nat(None, 'table(c("a", "b", "a"))'), match="one-dimensional")   # F-4 (fixed)
    refuses(lambda: nat(None, "array(1:8, c(2, 2, 2))"), match="more than two dimensions")
    refuses(lambda: nat("pandas", 'table(c("a", "b", "a"))'))
    t = R('table(c("a", "b", "a"))')
    assert t.classes == ("table",) and _base().names(t) == ["a", "b"]   # labels via the handle
    df = R('as.data.frame(table(g = c("a", "b", "a")))').to_pandas()   # tabular route, in R
    assert df["g"].tolist() == ["a", "b"] and df["Freq"].tolist() == [2, 1]


# data frames
DF_R = ('data.frame(i = c(1L, NA), d = c(0.5, NA), s = c("é", NA), l = c(TRUE, NA), '
        'f = factor(c("b", NA), levels = c("a", "b")), dt = as.Date(c("2020-01-01", NA)), '
        'ts = as.POSIXct(c("2020-01-01 10:00:00", NA), tz = "UTC"), `a b` = 1:2, check.names = FALSE)')


def dataframe_to_pandas():
    pd, np = _pd(), _np()
    got = R(DF_R).to_pandas()
    assert list(got.columns) == ["i", "d", "s", "l", "f", "dt", "ts", "a b"]
    assert isinstance(got.index, pd.RangeIndex)
    assert str(got["i"].dtype) == "Int32" and got["i"].isna().tolist() == [False, True]
    assert got["d"].dtype == np.float64 and np.isnan(got["d"][1])
    assert got["s"].tolist() == ["é", None]
    assert str(got["l"].dtype) == "boolean"
    assert list(got["f"].cat.categories) == ["a", "b"] and pd.isna(got["f"][1])
    assert str(got["dt"].dtype) == "datetime64[ns]" and str(got["ts"].dtype) == "datetime64[ns, UTC]"
    assert got["a b"].dtype == np.int32
    rn = R("data.frame(a = 1:2, row.names = c('r1', 'r2'))").to_pandas()
    assert rn.index.tolist() == ["r1", "r2"]
    assert R("data.frame(a = 1, a = 2, check.names = FALSE)").to_pandas().columns.tolist() == ["a", "a"]


def dataframe_nullable_option():
    # to_pandas(nullable=True): integer/logical columns always use the nullable dtypes,
    # whatever the NA pattern (stable schemas); the default is unchanged; integer64 exact.
    pd = _pd()
    cases = {"none": "data.frame(i = 1:2, l = c(TRUE, FALSE))",
             "partial": "data.frame(i = c(1L, NA), l = c(NA, TRUE))",
             "all": "data.frame(i = c(NA_integer_, NA), l = c(NA, NA))",
             "zero": "data.frame(i = integer(0), l = logical(0))"}
    for label, code in cases.items():
        got = R(code).to_pandas(nullable=True)
        assert (str(got["i"].dtype), str(got["l"].dtype)) == ("Int32", "boolean"), label
    assert str(R(cases["none"]).to_pandas()["i"].dtype) == "int32"          # default unchanged
    assert R(cases["partial"]).to_pandas(nullable=True)["i"].tolist()[0] == 1
    assert pd.isna(R(cases["partial"]).to_pandas(nullable=True)["i"][1])
    big = R('data.frame(b = bit64::as.integer64("9007199254740993"), d = 0.5)').to_pandas(nullable=True)
    assert str(big["b"].dtype) == "Int64" and int(big["b"][0]) == 2**53 + 1 and str(big["d"].dtype) == "float64"
    try:
        R("1:2").to_python(converter="numpy", nullable=True)
        raise AssertionError("nullable accepted for numpy")
    except ValueError:
        pass


def dataframe_native():
    same(R("data.frame(a = 1:2, b = c('x', NA))").to_python(), {"a": [1, 2], "b": ["x", None]})
    refuses(lambda: R("data.frame(a = 1, a = 2, check.names = FALSE)").to_python(), match="duplicate")


def dataframe_to_r():
    pd, np = _pd(), _np()
    df = pd.DataFrame({"i": series([1, None], "Int64"), "d": [0.5, np.nan], "s": ["é", None],
                       "l": series([True, None], "boolean"),
                       "f": pd.Categorical(["b", None], categories=["a", "b"]),
                       "a b": [1, 2]})
    assert in_r(df, 'identical(x, data.frame(i = c(1L, NA), d = c(0.5, NaN), s = c("\\u00e9", NA), '
                    'l = c(TRUE, NA), f = factor(c("b", NA), levels = c("a", "b")), `a b` = 1:2, '
                    'check.names = FALSE))')
    assert in_r(pd.DataFrame({"a": [1, 2]}, index=["x", "y"]),
                'identical(x, data.frame(a = 1:2, row.names = c("x", "y")))')
    assert in_r(pd.DataFrame(), "identical(dim(x), c(0L, 0L)) && is.data.frame(x)")
    assert in_r(pd.DataFrame({"a": pd.Series([], dtype="int64")}), "identical(x, data.frame(a = integer(0)))")
    refuses(lambda: _base().identity(pd.DataFrame([[1, 2]], columns=["a", "a"])), match="unique")
    refuses(lambda: _base().identity(pd.DataFrame({"m": [1, "x"]})), match="mixed")


def dataframe_round_trip():
    code = DF_R
    back = _base().identity.invoke([R(code).to_pandas()], {}, convert="preserve")
    # Column by column against native R. Two documented representation limits: double NA
    # returns as NaN (pandas float64 has no NA), and a Date column returns as POSIXct at UTC
    # midnight (pandas has no date dtype; finding F-7).
    assert in_r(back, f"y <- {code}; is.data.frame(x) && identical(names(x), names(y)) && "
                "nrow(x) == nrow(y) && identical(rownames(x), rownames(y)) && "
                "all(vapply(setdiff(names(y), c('d', 'dt')), function(n) identical(x[[n]], y[[n]]), NA)) && "
                "identical(x$d, c(0.5, NaN)) && identical(x$dt, as.POSIXct(c('2020-01-01', NA), tz = 'UTC'))")
    pd = _pd()
    df = pd.DataFrame({"a": [1, 2], "b": ["x", None]})
    got = _base().identity.invoke([df], {}, convert="pandas")
    assert got["a"].tolist() == [1, 2] and got["b"].tolist() == ["x", None]


def date_column_explicit_guidance():
    # F-7: pandas has no date dtype. Convert Date columns explicitly to datetime.date objects
    # (Series.dt.date) to send them back as R Date; no midnight-based inference is made.
    pd = _pd()
    s = R('data.frame(d = as.Date(c("2020-01-01", NA)))').to_pandas()["d"]
    assert in_r(s, "inherits(x, 'POSIXct')")                            # the documented limitation
    explicit = s.dt.date.astype(object).where(s.notna(), None)
    assert in_r(explicit, 'identical(x, as.Date(c("2020-01-01", NA)))')
    assert in_r(pd.DataFrame({"d": explicit}), 'identical(x$d, as.Date(c("2020-01-01", NA)))')
    midnight = series(pd.to_datetime(["2020-01-01"]))                   # midnight timestamps stay POSIXct
    assert in_r(midnight, "inherits(x, 'POSIXct')")


def dataframe_empty_and_large():
    np, pd = _np(), _pd()
    e = R("data.frame(a = integer(0), b = character(0))").to_pandas()
    assert e.shape == (0, 2) and e["a"].dtype == np.int32
    n = 200_000
    big = R(f"data.frame(a = seq_len({n}), b = as.character(seq_len({n})), c = seq_len({n}) / 3)").to_pandas()
    assert big.shape == (n, 3) and big["a"].iloc[-1] == n and big["b"].iloc[-1] == str(n)
    assert big["c"].iloc[-1] == n / 3                                    # same IEEE division as R
    df = pd.DataFrame({"a": np.arange(n), "b": np.arange(n) / 3})
    assert in_r(df, f"identical(x$a, 0:{n - 1}) && identical(x$b, (0:{n - 1}) / 3)")


def tibble_and_data_table():
    t = R("tibble::tibble(a = 1:2, b = c('x', NA))").to_pandas()
    assert t["a"].tolist() == [1, 2] and t["b"].tolist() == ["x", None]
    d = R("data.table::data.table(a = 1:2, b = c('x', 'y'))").to_pandas()
    assert d["b"].tolist() == ["x", "y"]
    assert R("tibble::tibble(a = 1)").classes[0] == "tbl_df"            # class kept on the handle


def summarised_result():
    sr = R("omopgenerics::emptySummarisedResult()")
    df = sr.to_pandas()
    assert "summarised_result" in sr.classes and "estimate_value" in df.columns and len(df) == 0


# preserved native objects
def sparse_matrix():
    m = _om().r.eval("Matrix::Matrix(c(0, 1, 0, 0), 2, sparse = TRUE)")
    assert isinstance(m, _om().RObject) and m.is_s4
    refuses(lambda: m.to_python())
    refuses(lambda: m.to_python(converter="numpy"))
    assert in_r(m, "identical(as.matrix(x), matrix(c(0, 1, 0, 0), 2))")         # usable from R


def functions_preserved():
    om = _om()
    f = om.r.eval("function(x) x + 1")
    assert isinstance(f, om.RObject) and f.typeof == "closure"
    assert om.import_package("base").vapply([1, 2], f, 0.0) == [2.0, 3.0]  # passed to R functions
    assert om.r.eval("sum").typeof == "builtin" and om.r.eval("`if`").typeof == "special"
    refuses(lambda: f.to_python())
    assert callable(om.import_package("base").sum)                      # package functions: proxies
    assert f(1) == 2.0 and f.invoke([1], {}, convert="preserve").typeof == "double"   # R function values: callable
    assert om.r.eval("sum")(1, 2) == 3
    try:
        om.r.eval("1:3", convert="preserve")()
        raise AssertionError("a non-function RObject was called")
    except TypeError:
        pass


def list_of_preserved_objects_to_pandas():
    # Elements that stay RObject (classed objects) inside a list or list-column convert to an
    # object column of RObjects (fixed after the stage-1 feasibility study: fable distributions).
    om = _om()
    s = R("list(structure(list(a = 1), class = 'foo'), 2)").to_python(converter="pandas")
    assert s.dtype == object and isinstance(s[0], om.RObject) and s[0].classes == ("foo",) and s[1] == 2.0
    df = R("local({d <- data.frame(id = 1:2); d$o <- list(structure(1, class = 'foo'), structure(2, class = 'foo')); d})").to_pandas()
    assert all(isinstance(v, om.RObject) for v in df["o"]) and in_r(df["o"][1], "identical(x, structure(2, class = 'foo'))")


def language_preserved():
    om = _om()
    fo = om.r.formula("y ~ x")
    assert fo.classes == ("formula",) and om.import_package("base").deparse(fo) == "y ~ x"
    assert om.r.eval("quote(x)").typeof == "symbol"
    assert om.r.eval("expression(1 + 2)").typeof == "expression"
    assert in_r(fo, 'inherits(x, "formula")')


def environment_preserved():
    om = _om()
    e = om.r.eval("local({e <- new.env(); assign('v', 42L, e); e})")
    assert e.typeof == "environment"
    assert in_r(e, "identical(get('v', envir = x), 42L)")               # the same environment, not a copy
    refuses(lambda: e.to_python())


def s3_s4_r6_extptr():
    om = _om()
    s3 = om.r.eval("structure(list(a = 1), class = 'myS3')")
    assert s3.classes == ("myS3",) and in_r(s3, 'inherits(x, "myS3")')
    same(s3.to_python(), {"a": 1.0})            # explicit, top level: class intentionally not represented
    nested = om.r.eval("list(x = structure(list(a = 1), class = 'myS3'), y = structure(1:2, class = 'myV'))",
                       convert="preserve").to_python()
    assert isinstance(nested["x"], om.RObject) and nested["x"].classes == ("myS3",)   # F-3 (fixed): preserved
    assert isinstance(nested["y"], om.RObject) and in_r(nested["y"], "identical(x, structure(1:2, class = 'myV'))")
    assert isinstance(om.r.eval("list(structure(list(a = 1), class = 'myS3'))"), om.RObject)   # automatic
    s4 = om.r.eval("methods::setClass('OMBContractS4', representation(x = 'numeric')); "
                   "methods::new('OMBContractS4', x = 1)")
    assert s4.is_s4 and s4.slot("x").to_python() == 1.0 and in_r(s4, "methods::is(x, 'OMBContractS4')")
    r6 = om.r.eval("R6::R6Class('OMBContractR6', public = list(v = 3L))$new()")
    assert r6.classes == ("OMBContractR6", "R6") and r6["v"].to_python() == 3
    assert om.r.eval("methods::new('externalptr')").typeof == "externalptr"


def attributes_on_handles():
    om = _om()
    x = om.r.eval("structure(1:3, myattr = 'k')")
    assert isinstance(x, om.RObject) and x.attr("myattr").to_python() == "k"        # auto: kept as a handle
    same(x.to_python(), [1, 2, 3])                                      # native: attributes dropped
    assert in_r(x, "identical(x, structure(1:3, myattr = 'k'))")         # handle passes back intact


def database_objects():
    om = _om()
    con = om.r.eval("local({con <- DBI::dbConnect(duckdb::duckdb()); "
                    "DBI::dbWriteTable(con, 't', data.frame(a = 1:3)); con})")
    try:
        assert isinstance(con, om.RObject) and "duckdb_connection" in con.classes
        dplyr = om.import_package("dplyr")
        tbl = dplyr.tbl(con, "t")
        assert tbl.is_lazy_table
        refuses(lambda: tbl.to_pandas(), match="collect")
        refuses(lambda: tbl.to_python(converter="pandas"), match="collect")
        assert dplyr.collect(tbl).to_pandas()["a"].tolist() == [1, 2, 3]   # explicit collection
    finally:
        om.import_package("DBI").dbDisconnect(con, shutdown=True)


# interfaces
def interface_convert_modes():
    np, pd = _np(), _pd()
    f = _base().identity
    assert f.invoke([[1, 2]], {}, convert="auto") == [1, 2]
    p = f.invoke([[1, 2]], {}, convert="preserve")
    assert isinstance(p, _om().RObject) and in_r(p, "identical(x, 1:2)")
    same(f.invoke([[1.0, 2.0]], {}, convert="native"), [1.0, 2.0])
    assert_array(f.invoke([[1.0, 2.0]], {}, convert="numpy"), np.array([1.0, 2.0]))
    assert_series(f.invoke([[1.0, 2.0]], {}, convert="pandas"), series(np.array([1.0, 2.0])))
    assert pd is not None


def interface_r_vector_validation():
    om = _om()
    refuses(lambda: om.r.vector([1], "logical"), match="logical")
    refuses(lambda: om.r.vector(["1"], "integer"), match="integer")
    refuses(lambda: om.r.vector([dt.datetime(2020, 1, 1)], "date"), match="date")
    try:
        om.r.vector([1], "nonsense")
        raise AssertionError("unknown kind accepted")
    except ValueError:
        pass


def interface_register_converter():
    import decimal
    om = _om()
    refuses(lambda: _base().identity(decimal.Decimal("1.25")), match="no conversion")
    remove = om.register_converter(python_type=decimal.Decimal, to_r=lambda d: om.r.vector([str(d)], "character"))
    try:
        assert in_r(decimal.Decimal("1.25"), 'identical(x, "1.25")')
    finally:
        remove()
    refuses(lambda: _base().identity(decimal.Decimal("1.25")), match="no conversion")
    remove = om.register_converter(r_class="myS3", to_python=lambda o: ("myS3", o["a"].to_python()))
    try:
        assert om.r.eval("structure(list(a = 1), class = 'myS3')").to_python() == ("myS3", 1.0)
    finally:
        remove()


def interface_numpy_protocol():
    np = _np()
    assert_array(np.asarray(R("c(1.5, 2.5)")), np.array([1.5, 2.5]))


def object_lifetime_gc():
    import gc
    om = _om()
    objs = [om.r.vector(list(range(i, i + 50)), "integer") for i in range(200)]
    om.r.eval("invisible(gc())")
    gc.collect()
    om.r.eval("invisible(gc())")
    assert all(o.to_python() == list(range(i, i + 50)) for i, o in enumerate(objs))
    del objs
    gc.collect()
    assert om.r.eval("1L + 1L") == 2


def unsupported_python_inputs():
    for v in ({1, 2}, object(), b"raw", frozenset([1])):
        refuses(lambda: _base().identity(v), match="no conversion")


# -- the contract ---------------------------------------------------------------------------------
_P, _R_, _RPR, _PRP = "Python → R", "R → Python", "R → Python → R", "Python → R → Python"
NAT, NP, PD, AUTO, ARG, VEC = ("to_python()", "to_python(converter='numpy')",
                               "to_pandas() / to_python(converter='pandas')", "automatic return value",
                               "automatic argument conversion", "r.vector(values, kind)")

CASES: List[Case] = [
    # logical
    Case("logical-native", "Logical", _R_, "logical", "bool / None / list", f"{NAT}; {AUTO}", LOSSLESS, logical_native,
         missing="NA → None", also=("tests/test_conversion.py::test_na_nan_null_and_missing_are_distinct",)),
    Case("logical-pandas", "Logical", _R_, "logical", "pandas bool / boolean", PD, LOSSLESS, logical_pandas,
         missing="NA → pd.NA (nullable boolean); NA-free → NumPy bool; all-NA → boolean"),
    Case("logical-numpy", "Logical", _R_, "logical", "NumPy bool", NP, LIMITED, logical_numpy,
         missing="NA refused (NumPy bool has no NA)", limitations="use the pandas converter for NA"),
    Case("logical-to-r", "Logical", _P, "bool, NumPy bool, pandas boolean", "logical", f"{ARG}; {VEC}", LOSSLESS,
         logical_to_r, missing="None / pd.NA → NA"),
    # integer
    Case("integer-native", "Integer", _R_, "integer", "int / None", f"{NAT}; {AUTO}", LOSSLESS, integer_native,
         precision="exact (32-bit)", missing="NA → None", also=("tests/test_conversion.py::test_integer_boundaries",)),
    Case("integer-pandas-numpy", "Integer", _R_, "integer", "pandas Int32 / NumPy int32", f"{PD}; {NP}", LIMITED,
         integer_pandas_numpy, precision="exact", missing="pandas: pd.NA (Int32); NumPy: NA refused"),
    Case("integer-to-r", "Integer", _P, "int, NumPy integers, pandas Int64", "integer (or exact double)",
         ARG, LOSSLESS, integer_to_r, precision="exact; |x| > 2^31-1 (and -2^31, R's NA) become exact doubles",
         missing="pd.NA → NA", also=("tests/test_conversion.py::test_numpy_and_pandas_integers_are_range_checked",)),
    Case("integer-overflow-refused", "Integer", _P, "int beyond ±2^53, uint64", "—", f"{ARG}; {VEC}",
         UNSUPPORTED, integer_overflow_refused, precision="never rounded: IntegerOverflowError",
         limitations="use r.vector(values, 'integer64') for exact 64-bit integers"),
    # integer64
    Case("integer64-native", "Large integers", _R_, "bit64 integer64", "int / None", NAT, LOSSLESS,
         integer64_native, precision="exact 64-bit", missing="NA → None", requires=("bit64",),
         also=("tests/test_conversion.py::test_integer64_is_exact",)),
    Case("integer64-pandas-numpy", "Large integers", _R_, "bit64 integer64", "pandas Int64 / NumPy int64",
         f"{PD}; {NP}", LIMITED, integer64_pandas_numpy, precision="exact 64-bit",
         missing="pandas: pd.NA; NumPy: NA refused", requires=("bit64",)),
    Case("integer64-to-r", "Large integers", _P, "Python int", "bit64 integer64", VEC, LOSSLESS, integer64_to_r,
         precision="exact for |x| ≤ 2^63-1; -2^63 (the NA pattern) refused", missing="None → NA_integer64_",
         limitations="automatic argument conversion never produces integer64 (beyond 2^53 it is refused)",
         requires=("bit64",)),
    Case("integer64-round-trip", "Large integers", _RPR, "bit64 integer64", "int → integer64", f"{NAT}; {PD}; {VEC}",
         LOSSLESS, integer64_round_trip, roundtrip="identical()", requires=("bit64",)),
    # double
    Case("double-native", "Floating point", _R_, "double", "float / None", NAT, LOSSLESS, double_native,
         precision="bit-exact incl. -0, ±Inf, subnormals", missing="NA → None, NaN → nan (distinct)"),
    Case("double-numpy-pandas", "Floating point", _R_, "double", "NumPy / pandas float64", f"{NP}; {PD}", LIMITED,
         double_numpy_pandas, precision="bit-exact", missing="NA and NaN both become NaN (indistinguishable)"),
    Case("double-to-r", "Floating point", _P, "float, NumPy floats, pandas Float64, exact Fraction", "double",
         f"{ARG}; {VEC}", LOSSLESS, double_to_r, precision="exact; float16/float32 widen exactly",
         missing="pd.NA / None (r.vector) → NA; NaN → NaN",
         also=("tests/test_conversion_precision.py::test_supported_numeric_inputs_are_accepted_and_exact",)),
    Case("double-inexact-refused", "Floating point", _P, "inexact Fraction, wide longdouble", "—", ARG, UNSUPPORTED,
         double_inexact_refused, precision="never rounded: ConversionError",
         also=("tests/test_conversion_precision.py::test_inexact_numeric_inputs_are_rejected",)),
    Case("double-round-trip", "Floating point", _PRP, "float", "double → float", f"{ARG}; native", LOSSLESS,
         double_round_trip, roundtrip="bit-identical; via NumPy, NA/NaN distinction not guaranteed"),
    # complex
    Case("complex-native", "Complex", _R_, "complex", "complex / None", NAT, LOSSLESS, complex_native,
         missing="NA → None; NaN parts stay nan"),
    Case("complex-numpy-pandas", "Complex", _R_, "complex", "NumPy complex128 / pandas object", f"{NP}; {PD}",
         LIMITED, complex_numpy_pandas, missing="NumPy: NA → nan+nanj; pandas: NA → None",
         also=("tests/test_conversion_precision.py::test_complex_na_and_nan_through_numpy_follow_r_positions",)),
    Case("complex-to-r", "Complex", _P, "complex, NumPy complex64/128", "complex", f"{ARG}; {VEC}", LOSSLESS,
         complex_to_r, missing="None (r.vector) → NA"),
    # character
    Case("character-from-r", "Character", _R_, "character (UTF-8, emoji, empty)", "str / object arrays",
         f"{NAT}; {NP}; {PD}", LOSSLESS, character_native, missing="NA → None"),
    Case("character-to-r", "Character", _P, "str, NumPy U/S, pandas object/string", "character (UTF-8)",
         f"{ARG}; {VEC}", LOSSLESS, character_to_r, missing="None / pd.NA → NA",
         limitations="NumPy S (bytes) must be valid UTF-8"),
    Case("character-refused", "Character", _P, "text with NUL; invalid UTF-8 bytes", "—", ARG, UNSUPPORTED,
         character_refused, precision="refused instead of truncated/corrupted",
         also=("tests/test_conversion_precision.py::test_strings_with_nul_are_refused_instead_of_truncated",)),
    Case("character-bytes-encoding", "Character", _R_, 'strings with Encoding "bytes"', "—", f"{AUTO}; {NAT}; {NP}; {PD}",
         UNSUPPORTED, character_bytes_encoding_refused,
         limitations="R cannot translate them to text: refused (automatic: RObject); convert in R "
         "with iconv() or Encoding<- first. Previously aborted the process (fixed in 5G.2)"),
    Case("character-round-trip", "Character", _RPR, "character", "str → character", NAT, LOSSLESS,
         character_round_trip, roundtrip="identical()"),
    # raw
    Case("raw-from-r", "Binary", _R_, "raw", "bytes", NAT, LIMITED, raw_native,
         limitations="NumPy and pandas converters refuse raw vectors"),
    Case("raw-to-r", "Binary", _P, "bytes, bytearray", "—", ARG, UNSUPPORTED, raw_to_r_refused,
         limitations="no automatic bytes → raw; build raw vectors in R (e.g. as.raw())"),
    # missing values
    Case("missing-null-missing-arg", "Missing values", _P, "None, r.missing", "NULL, omitted argument", ARG, LOSSLESS,
         missing_null_and_missing_argument, missing="None → NULL; r.missing → R default applies",
         also=("tests/test_core.py::test_missing_versus_null_and_positional",)),
    Case("missing-typed-na", "Missing values", _P, "r.na(kind)", "typed NA", "r.na(kind)", LOSSLESS, missing_typed_na),
    Case("missing-python-sentinels", "Missing values", _P, "pd.NA, pd.NaT, np.nan", "NA / NaN", ARG, LOSSLESS,
         missing_python_sentinels, missing="pd.NA / pd.NaT → logical NA; np.nan → NaN (a value)"),
    Case("missing-none-in-list", "Missing values", _P, "Python list containing None", "R list", ARG, LIMITED,
         missing_none_in_python_list, missing="None stays NULL inside a list (finding F-6)",
         limitations="use r.vector(values, kind) or a nullable pandas Series for typed NA"),
    # dates
    Case("date-native", "Dates", _R_, "Date", "datetime.date / None", NAT, LIMITED, date_native,
         precision="whole days; fractional days floored (as format.Date)",
         missing="NA → None", limitations="years outside 1–9999 refused (Python date range)",
         also=("tests/test_conversion_precision.py::test_fractional_r_dates_match_rs_own_formatting",)),
    Case("date-pandas-numpy", "Dates", _R_, "Date", "pandas datetime64 / NumPy datetime64[D]", f"{PD}; {NP}", LIMITED,
         date_pandas_numpy, missing="NA → NaT",
         limitations="outside 1677–2262 pandas uses datetime64[s]; outside years 1–9999 refused"),
    Case("date-to-r", "Dates", _P, "date, NumPy datetime64[D]", "Date", f"{ARG}; {VEC}", LOSSLESS, date_to_r,
         missing="None (r.vector) → NA"),
    Case("date-round-trip", "Dates", _PRP, "date", "Date → date", f"{VEC}; native", LOSSLESS, date_round_trip),
    # timestamps
    Case("posixct-native", "Timestamps", _R_, "POSIXct", "aware datetime", NAT, LIMITED, posixct_native,
         precision="rounded to the nearest µs (datetime resolution)", missing="NA → None",
         limitations="time zone kept as zoneinfo; empty tzone uses R's session zone",
         also=("tests/test_conversion_precision.py::test_python_datetime_conversion_rounds_to_the_nearest_microsecond",)),
    Case("posixct-pandas", "Timestamps", _R_, "POSIXct", "pandas datetime64[ns, tz]", PD, LOSSLESS, posixct_pandas,
         precision="exact value of the R double, to the ns, within 1677–2262; µs outside",
         missing="NA → NaT", limitations="time zone preserved, incl. DST",
         also=("tests/test_conversion_precision.py::test_r_posixct_converts_at_nanosecond_precision_and_round_trips",)),
    Case("posixct-numpy", "Timestamps", _R_, "POSIXct", "NumPy datetime64[ns] (UTC, naive)", NP, LIMITED, posixct_numpy,
         precision="as pandas", missing="NA → NaT", limitations="time zone dropped (values are UTC)"),
    Case("posixct-to-r", "Timestamps", _P, "datetime, pandas Timestamp, NumPy datetime64", "POSIXct",
         f"{ARG}; {VEC}", LIMITED, posixct_to_r,
         precision="nearest double (≈0.24 µs resolution at current dates)",
         missing="NaT → NA", limitations="naive = UTC; fixed-offset zones become UTC (same instant)",
         also=("tests/test_conversion_precision.py::test_numpy_nanosecond_datetimes_become_the_nearest_r_double",)),
    Case("posixct-round-trip", "Timestamps", _RPR, "POSIXct double", "pandas → POSIXct", PD, LIMITED,
         posixct_round_trip, roundtrip="the R double round-trips identically; an arbitrary ns input "
         "returns as the nearest double, not the original ns"),
    Case("posixlt", "Timestamps", _R_, "POSIXlt", "dict of components", NAT, LIMITED, posixlt_current_behaviour,
         limitations="components by documented convention (F-2); for a timestamp call as.POSIXct() "
         "in R first (e.g. base['as.POSIXct'](x))"),
    # durations
    Case("difftime", "Durations", _R_, "difftime", "RObject (units kept)", f"{AUTO}; {NAT}; {NP}; {PD}", PRESERVED,
         difftime_preserved, limitations="explicit conversion refuses (units would be lost; F-1); nested "
         "difftime stays an RObject; convert in R, e.g. as.numeric(x, units = 'secs')"),
    Case("timedelta-to-r", "Durations", _P, "timedelta, NumPy timedelta64, pandas Timedelta", "—", ARG, UNSUPPORTED,
         timedelta_to_r_refused, limitations="build difftime in R (as.difftime)"),
    # factors
    Case("factor-native-numpy", "Categorical", _R_, "factor", "labels (str / None)", f"{NAT}; {NP}", LIMITED,
         factor_native_numpy, missing="NA → None", limitations="levels and order not represented"),
    Case("factor-pandas", "Categorical", _R_, "factor, ordered factor", "pandas Categorical", PD, LOSSLESS,
         factor_pandas, missing="NA → NaN category", limitations="unused levels and order kept"),
    Case("factor-to-r", "Categorical", _P, "pandas Categorical (ordered, unused levels)", "factor / ordered", ARG,
         LOSSLESS, factor_to_r, missing="NaN → NA"),
    Case("factor-round-trip", "Categorical", _RPR, "ordered factor", "Categorical → factor", PD, LOSSLESS,
         factor_round_trip, roundtrip="identical()"),
    # vectors
    Case("named-vector", "Vectors", "both", "named vector / Series with index", "list (names via .names) / Series",
         f"{NAT}; {PD}; {ARG}", LIMITED, named_vector,
         limitations="native drops names (read obj.names); pandas keeps them as the index"),
    Case("empty-vectors", "Vectors", "both", "zero-length vectors", "[] / typed zero-length", f"{NAT}; {VEC}; {ARG}",
         LOSSLESS, empty_vectors, limitations="Python [] / {} become list(): use r.vector([], kind) for a typed vector",
         also=("tests/test_conversion_precision.py::test_zero_length_vectors_convert_through_bulk_paths",)),
    # lists
    Case("list-from-r", "Lists", _R_, "unnamed, named, nested list", "list / dict", f"{NAT}; {PD}", LIMITED,
         list_native, limitations="duplicate or partial names refused (index the RObject instead)"),
    Case("list-to-r", "Lists", _P, "dict, list, tuple, range (nested, heterogeneous)", "list / vector", ARG, LOSSLESS,
         list_to_r, limitations="dict keys must be str"),
    Case("list-round-trip", "Lists", _PRP, "nested dict/list", "list → dict/list", f"{ARG}; native", LOSSLESS,
         list_round_trip),
    # matrices, arrays, tables
    Case("matrix-from-r", "Matrices", _R_, "matrix", "NumPy 2-D / nested list", f"{NP}; {NAT}", LIMITED, matrix_from_r,
         limitations="dimnames not carried (kept on the handle); native loses the shape of empty matrices; "
         "pandas converter refuses matrices"),
    Case("matrix-to-r", "Matrices", _P, "NumPy 2-D (C, F, non-contiguous)", "matrix", ARG, LOSSLESS, matrix_to_r,
         precision="column-major order respected"),
    Case("array-nd", "Arrays", "both", "R array / NumPy n-D", "NumPy n-D / array", f"{NP}; {ARG}", LIMITED, array_nd,
         limitations="native converter refuses >2 dimensions"),
    Case("table", "Tables", _R_, "table (1-D, 2-D)", "NumPy counts", NP, LIMITED, table_current_behaviour,
         limitations="dimnames dropped in NumPy; native and pandas refuse (finding F-4: misleading message); "
         "use as.data.frame(table) in R for a tabular result"),
    # data frames
    Case("dataframe-to-pandas", "Data frames", _R_, "data.frame", "pandas DataFrame", PD, LOSSLESS, dataframe_to_pandas,
         missing="nullable dtypes per column", limitations="row names → index; non-standard and duplicate names kept",
         also=("tests/test_conversion.py::test_pandas_round_trip",)),
    Case("dataframe-nullable-option", "Data frames", _R_, "data.frame integer/logical columns",
         "pandas Int32 / boolean (always)", "to_pandas(nullable=True); to_python(converter='pandas', nullable=True)",
         LOSSLESS, dataframe_nullable_option, missing="NA -> pd.NA; NA-free columns use the same nullable dtypes",
         limitations="pandas only (NumPy refuses); other dtypes unchanged; default behaviour unchanged"),
    Case("dataframe-native", "Data frames", _R_, "data.frame", "dict of lists", NAT, LIMITED, dataframe_native,
         limitations="duplicate column names refused"),
    Case("dataframe-to-r", "Data frames", _P, "pandas DataFrame", "data.frame", ARG, LOSSLESS, dataframe_to_r,
         missing="NA per column type", limitations="column names and index must be unique; mixed object columns refused"),
    Case("dataframe-round-trip", "Data frames", _RPR, "data.frame (all column types)", "DataFrame → data.frame",
         f"{PD}; {ARG}", LIMITED, dataframe_round_trip,
         roundtrip="identical() per column, except double NA → NaN and Date → POSIXct",
         limitations="finding F-7: a Date column returns as POSIXct (UTC midnight); pandas has no date dtype"),
    Case("date-column-pandas-guidance", "Dates", _RPR, "Date column via pandas", "datetime.date → Date",
         f"{PD}; {ARG}", LIMITED, date_column_explicit_guidance,
         limitations="F-7: a pandas datetime64 column returns as POSIXct; use Series.dt.date for Date. "
         "Midnight timestamps are never inferred to be dates"),
    Case("dataframe-empty-large", "Data frames", "both", "empty and 200,000-row frames", "DataFrame / data.frame",
         f"{PD}; {ARG}", LOSSLESS, dataframe_empty_and_large),
    Case("tibble-data-table", "Specialised tables", _R_, "tibble, data.table", "pandas DataFrame", PD, LIMITED,
         tibble_and_data_table, limitations="the R class is not carried to pandas (kept on the handle)",
         requires=("tibble", "data.table")),
    Case("summarised-result", "Specialised tables", _R_, "omopgenerics summarised_result", "pandas DataFrame", PD,
         LIMITED, summarised_result, limitations="settings attribute not carried", requires=("omopgenerics",)),
    # preserved objects
    Case("sparse-matrix", "Sparse matrices", _R_, "Matrix sparse (S4)", "RObject", AUTO, PRESERVED, sparse_matrix,
         limitations="no sparse Python representation; native/NumPy refuse", requires=("Matrix",)),
    Case("functions", "Functions", _R_, "closure, builtin, special", "callable RObject (usable as argument)",
         f"{AUTO}; RObject.__call__ / invoke", PRESERVED, functions_preserved,
         limitations="R function values (incl. R6 methods and $new) are callable like package functions "
         "(same argument conversion, errors and warnings); explicit to_python() refuses; Python functions "
         "cannot be passed to R as callbacks (deferred)"),
    Case("list-of-preserved-objects", "Lists", _R_, "list / list-column of classed R objects", "pandas object column of RObject",
         PD, PRESERVED, list_of_preserved_objects_to_pandas,
         limitations="elements without a Python equivalent stay RObject (previously the conversion failed)"),
    Case("language", "Language objects", _R_, "formula, symbol, expression", "RObject", f"{AUTO}; r.formula", PRESERVED,
         language_preserved),
    Case("environments", "Environments", _R_, "environment", "RObject (same environment)", AUTO, PRESERVED,
         environment_preserved),
    Case("s3-s4-r6-extptr", "Specialised objects", _R_, "S3, S4, R6, externalptr", "RObject", AUTO, PRESERVED,
         s3_s4_r6_extptr, limitations="automatic conversion preserves every classed object; explicit "
         "to_python() of a top-level classed list returns a dict without the class (intentional); "
         "nested classed values stay RObject (F-3)",
         requires=("R6",)),
    Case("attributes", "Specialised objects", "both", "vector with attributes", "RObject / list",
         f"{AUTO}; {NAT}", PRESERVED, attributes_on_handles,
         limitations="native conversion drops non-structural attributes; handles keep them"),
    Case("database-objects", "Database objects", _R_, "DBI connection, lazy tbl", "RObject (explicit collect)",
         f"{AUTO}; {PD}", PRESERVED, database_objects, limitations="lazy tables are never materialised implicitly",
         requires=("DBI", "duckdb", "dplyr", "dbplyr")),
    # interfaces
    Case("interface-convert-modes", "Interfaces", _PRP, "values", "auto / preserve / native / numpy / pandas",
         "fn.invoke(..., convert=...)", LOSSLESS, interface_convert_modes),
    Case("interface-r-vector", "Interfaces", _P, "wrong element types", "—", VEC, UNSUPPORTED,
         interface_r_vector_validation, limitations="ConversionError / ValueError, never coercion"),
    Case("interface-register-converter", "Interfaces", "both", "user types / R classes", "user-defined",
         "register_converter", LOSSLESS, interface_register_converter,
         also=("tests/test_conversion.py::test_custom_converters",)),
    Case("interface-array-protocol", "Interfaces", _R_, "double vector", "NumPy array", "np.asarray(obj)", LOSSLESS,
         interface_numpy_protocol),
    Case("object-lifetime", "Ownership", _R_, "preserved handles", "RObject", VEC, PRESERVED, object_lifetime_gc,
         limitations="handles survive Python and R GC; released under the R lock",
         also=("tests/test_runtime_safety.py",)),
    Case("unsupported-python", "Unsupported", _P, "set, frozenset, object, bytes", "—", ARG, UNSUPPORTED,
         unsupported_python_inputs, limitations="ConversionError names register_converter"),
    # declared, not yet validated
    Case("non-utf8-native-encoding", "Character", _R_, "latin1 / native-encoded strings", "str", NAT, NOT_VALIDATED,
         lambda: None, limitations="unvalidated: every tested R session runs in a UTF-8 locale, where R "
         "marks text UTF-8. Needs runs in a non-UTF-8 locale (e.g. LANG=en_US.ISO-8859-1, Windows "
         "code pages) with latin1-marked and unmarked strings, compared with native R's enc2utf8()"),
    Case("postgresql-lazy-tables", "Database objects", _R_, "PostgreSQL lazy tbl", "RObject", AUTO, NOT_VALIDATED,
         lambda: None, limitations="not run by this in-memory contract (needs a server). Validated "
         "separately on PostgreSQL 17.12 (2026-12-07) by tests/test_omop_5b.py and "
         "tests/test_pythonic_analytics.py when OMOPBRIDGE_POSTGRES_URL names a disposable server: lazy "
         "tables stay uncollected; results equal native R (docs/validation/reports/postgresql-validation.md)"),
]

assert len({c.id for c in CASES}) == len(CASES), "duplicate case ids"


# -- rendering ------------------------------------------------------------------------------------
def _cell(text: str) -> str:
    return (text or "—").replace("|", "\\|").replace("\n", " ")


def render_markdown() -> str:
    counts = {s: sum(c.status == s for c in CASES) for s in STATUSES}
    out = [
        "# Conversion compatibility",
        "",
        "<!-- Generated by `python tests/conversion_contract.py --markdown docs/validation/conversion-compatibility.md`."
        " Do not edit by hand: tests/test_conversion_contract.py fails if this file is stale. -->",
        "",
        "OMOPBridge's executable conversion contract. Every row is a declaration in",
        "[`tests/conversion_contract.py`](../../tests/conversion_contract.py) together with the check that",
        "proves it; `tests/test_conversion_contract.py` runs every check through OMOPBridge's public",
        "API only, against native R references (`identical()` on an R expression) or independently",
        "written Python values. The same suite must pass, unchanged, for any backend.",
        "",
        "Statuses: **lossless**; **supported with documented representation limitations**; **preserved",
        "as a native R object**; **explicitly unsupported** (an informative error, never a silent",
        "conversion); **not yet validated**.",
        "",
        "| Status | Cases |",
        "|---|---|",
    ] + [f"| {s} | {n} |" for s, n in counts.items()] + [
        "",
        "Conversion findings F-1 to F-7 (2026-12-05) and their resolution: F-1 explicit difftime",
        "conversion now refuses instead of dropping units (nested difftime stays an RObject); F-2",
        "POSIXlt keeps its documented component form, use as.POSIXct() for timestamps; F-3 nested",
        "classed values stay RObject in explicit conversion, a top-level classed list still becomes a",
        "dict by design; F-4 the one-dimensional table error is corrected; F-6 lists containing `None`",
        "stay R lists, use r.vector() for typed NA; F-7 Date columns return from pandas as POSIXct,",
        "use Series.dt.date (no midnight inference).",
        "",
    ]
    for cat in dict.fromkeys(c.category for c in CASES):
        out += [f"## {cat}", "",
                "| Case | Direction | Source → destination | Interface | Status | Precision | Missing values | "
                "Round trip | Limitations | Test |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for c in (c for c in CASES if c.category == cat):
            tests = [f"`{TEST_FILE}::test_contract[{c.id}]`"] + [f"`{a}`" for a in c.also]
            req = f" (R: {', '.join(c.requires)})" if c.requires else ""
            out.append("| " + " | ".join(_cell(x) for x in (
                f"`{c.id}`", c.direction, f"{c.source} → {c.destination}{req}", c.interface, c.status,
                c.precision, c.missing, c.roundtrip, c.limitations, "<br>".join(tests))) + " |")
        out.append("")
    return "\n".join(out)


def report(outcomes: Optional[Dict[str, Dict[str, str]]] = None, environment: Optional[dict] = None) -> dict:
    outcomes = outcomes or {}
    return {
        "report": "omopbridge-conversion-compatibility", "version": 1,
        "environment": environment or {},
        "statuses": list(STATUSES),
        "cases": [dict({k: v for k, v in dataclasses.asdict(c).items() if k != "check"},
                       requires=list(c.requires), also=list(c.also),
                       test=f"{TEST_FILE}::test_contract[{c.id}]",
                       outcome=outcomes.get(c.id, {}).get("outcome", "not run"),
                       reason=outcomes.get(c.id, {}).get("reason", ""))
                  for c in CASES],
    }


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--markdown")
    ap.add_argument("--report")
    ap.add_argument("--outcomes", help="JSON written by the test run (OMOPBRIDGE_CONVERSION_OUTCOMES)")
    a = ap.parse_args()
    if a.markdown:
        open(a.markdown, "w", encoding="utf-8").write(render_markdown())
    if a.report:
        import os
        data = json.load(open(a.outcomes)) if a.outcomes and os.path.exists(a.outcomes) else {}
        json.dump(report(data.get("outcomes"), data.get("environment")), open(a.report, "w"), indent=1,
                  ensure_ascii=False)
    if not (a.markdown or a.report):
        sys.stdout.write(render_markdown())
