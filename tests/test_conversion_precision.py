"""Pre-5G remediation A3: conversion correctness, checked against native R.

* NumPy byte strings are decoded as strict UTF-8 (previously "b'...'" text).
* Strings containing NUL are refused on every path (previously truncated by R).
* Complex NA through the NumPy converter follows the documented double rule.
* Timestamps keep the precision the destination can hold: sub-microsecond NumPy units
  become the nearest R double (previously truncated to microseconds), and R POSIXct
  converts to pandas/NumPy at nanosecond precision and back to the identical double.
* Values a double cannot hold exactly (Fraction, long double) are refused.
"""
import datetime
import math
from fractions import Fraction

import numpy as np
import pandas as pd
import pytest

from omopbridge import ConversionError, import_package, r

base = import_package("base")


def _doubles(value):
    """The doubles R holds for a converted value (NA -> None)."""
    vals = base.as_numeric.invoke([value], {}, convert="preserve").to_python()
    return vals if isinstance(vals, list) else [vals]


def _identical_in_r(py_value, r_code):
    """True if converting py_value gives exactly what native R computes from r_code."""
    return bool(base.identical(py_value, r.eval(r_code, convert="preserve")))


# -- byte strings ---------------------------------------------------------------------------
def test_numpy_bytes_are_decoded_as_utf8_and_match_r_strings():
    arr = np.array(["abc".encode(), "été".encode("utf-8"), b""])
    assert _identical_in_r(arr, 'c("abc", "\\u00e9t\\u00e9", "")')
    assert base.identity(arr) == ["abc", "été", ""]


def test_invalid_utf8_bytes_are_refused_not_corrupted():
    with pytest.raises(ConversionError, match="not valid UTF-8"):
        base.identity(np.array([b"ok", b"\xff\xfe"]))
    with pytest.raises(ConversionError):           # Python bytes scalars stay unsupported
        base.identity(b"raw")


@pytest.mark.parametrize("value", [["a\x00b", "c"], np.array(["a\x00b", "c"]), pd.Series(["a\x00b", "c"]),
                                   np.array([b"a\x00b"]),
                                   pd.Series(pd.Categorical(["x", "a\x00b"]))])
def test_strings_with_nul_are_refused_instead_of_truncated(value):
    with pytest.raises(ConversionError, match="NUL"):
        base.identity(value)


# -- complex NA ------------------------------------------------------------------------------
def test_complex_na_and_nan_through_numpy_follow_r_positions():
    x = r.eval("c(1+2i, NA, complex(real = NaN, imaginary = 0))", convert="preserve")
    arr = x.to_python(converter="numpy")
    assert arr.dtype == complex and arr[0] == 1 + 2j
    assert np.isnan(arr[1].real) and np.isnan(arr[2].real)
    r_na = base.is_na(x)                          # R: NA and NaN are both is.na() for complex
    assert [bool(v) for v in r_na] == [False, True, True]
    native = x.to_python()                        # native keeps the NA / NaN distinction
    assert native[0] == 1 + 2j and native[1] is None and math.isnan(native[2].real)


# -- timestamps -------------------------------------------------------------------------------
def test_numpy_nanosecond_datetimes_become_the_nearest_r_double():
    # Reference: the correctly rounded double of the exact instant (R's decimal parser is not
    # always correctly rounded, so an R literal is not a reliable reference).
    ts = np.array(["2023-11-14T22:13:20.123456789", "NaT"], dtype="datetime64[ns]")
    got = _doubles(base.identity.invoke([ts], {}, convert="preserve"))
    nearest = float(Fraction(1700000000123456789, 10**9))
    truncated_to_us = 1700000000.123456
    assert got[0] == nearest and got[0] != truncated_to_us and got[1] is None   # NaT -> NA
    assert _identical_in_r(ts[:1], f'structure({nearest!r}, class = c("POSIXct", "POSIXt"), tzone = "UTC")')
    ms = np.array(["2023-11-14T22:13:20.123"], dtype="datetime64[ms]")
    assert _doubles(base.identity.invoke([ms], {}, convert="preserve")) == [float(Fraction(1700000000123, 1000))]


@pytest.mark.parametrize("converter", ["pandas", "numpy"])
def test_r_posixct_converts_at_nanosecond_precision_and_round_trips(converter):
    x = r.eval('as.POSIXct(c(1700000000.123456789, NA, 0.5), origin = "1970-01-01", tz = "UTC")',
               convert="preserve")
    out = x.to_python(converter=converter)
    values = (out.array if converter == "pandas" else pd.to_datetime(out, utc=True).array)
    d = _doubles(x)[0]                                            # the double R actually holds
    exact = int(round(Fraction(d) * 10**9))                       # its exact value, in ns
    assert values[0].value == exact and pd.isna(values[1]) and values[2].value == 500_000_000
    back = pd.Series(values)                                      # back to R: the identical double
    assert _doubles(base.identity.invoke([back], {}, convert="preserve"))[0] == d


def test_out_of_range_posixct_still_converts_at_microseconds():
    x = r.eval('as.POSIXct(c(-62135596800 + 0.25, 0), origin = "1970-01-01", tz = "UTC")', convert="preserve")
    s = x.to_python(converter="pandas")
    assert s.iloc[0].year == 1 and s.iloc[0].microsecond == 250000


def test_python_datetime_conversion_rounds_to_the_nearest_microsecond():
    # Python datetime has microsecond resolution: R's double is rounded (documented)
    x = r.eval('as.POSIXct(1700000000.1234567, origin = "1970-01-01", tz = "UTC")', convert="preserve")
    value = x.to_python()
    assert value == datetime.datetime(2023, 11, 14, 22, 13, 20, 123457, tzinfo=datetime.timezone.utc)


def test_fractional_r_dates_match_rs_own_formatting():
    x = r.eval("as.Date(c(1.5, -0.5))", convert="preserve")
    assert [str(d) for d in x.to_python()] == list(base.format(x))   # R floors in format.Date


# -- exact doubles -----------------------------------------------------------------------------
def test_values_a_double_cannot_hold_exactly_are_refused():
    with pytest.raises(ConversionError, match="exactly"):
        base.identity(Fraction(1, 3))
    assert base.identity(Fraction(1, 2)) == 0.5
    ld = np.array([1, 2], dtype=np.longdouble) / np.longdouble(3)
    if np.dtype(np.longdouble).itemsize > 8 and ld[0] != np.float64(ld[0]):
        with pytest.raises(ConversionError, match="exactly"):
            base.identity(ld)
    else:   # long double is a double on this platform: nothing is lost
        assert base.identity(ld) == list(ld.astype(np.float64))


@pytest.mark.parametrize("code", ['as.POSIXct(character(0), tz = "UTC")', "numeric(0)", "integer(0)",
                                  "bit64::integer64(0)", 'data.frame(t = as.POSIXct(character(0), tz = "UTC"))'])
def test_zero_length_vectors_convert_through_bulk_paths(code):
    x = r.eval(code, convert="preserve")
    assert len(x.to_python(converter="pandas")) == 0
    if not code.startswith("data.frame"):
        assert len(x.to_python(converter="numpy")) == 0


# -- acceptance: exactness rules never reject inputs a double represents exactly ---------------
ACCEPTED = [
    ("python float", 0.1), ("python int", 2**53), ("negative int", -(2**31)), ("inf", float("inf")),
    ("-inf", float("-inf")), ("Fraction 1/2", Fraction(1, 2)), ("Fraction 3", Fraction(3)),
    ("numpy float16", np.float16(0.5)), ("numpy float32", np.float32(0.1)), ("numpy float64", np.float64(0.1)),
    ("numpy int64", np.int64(7)), ("numpy longdouble exact", np.longdouble(0.25)),
    ("float32 array", np.array([0.1, 0.2], dtype=np.float32)), ("float16 array", np.array([0.5], dtype=np.float16)),
    ("pandas float32", pd.Series([0.1, None], dtype="float32")), ("pandas Float64", pd.Series([0.5, None], dtype="Float64")),
    ("list of floats", [0.1, 0.2, 0.3]), ("mixed int/float list", [1, 2.5]),
]


@pytest.mark.parametrize("label, value", ACCEPTED, ids=[a for a, _ in ACCEPTED])
def test_supported_numeric_inputs_are_accepted_and_exact(label, value):
    out = base.identity.invoke([value], {}, convert="preserve")
    got = [v for v in (out.to_python() if isinstance(out.to_python(), list) else [out.to_python()])]
    src = list(value) if hasattr(value, "__len__") else [value]
    for g, s in zip(got, src):
        if s is None or (isinstance(s, float) and math.isnan(s)) or pd.isna(s):
            assert g is None or (isinstance(g, float) and math.isnan(g))
        else:
            assert g == float(s), (label, g, s)             # the exact double of the input


@pytest.mark.parametrize("value", [Fraction(1, 3), Fraction(2, 7), 2**53 + 1, [0.5, 2**53 + 1]])
def test_inexact_numeric_inputs_are_rejected(value):
    with pytest.raises((ConversionError, OverflowError)):
        base.identity(value)
