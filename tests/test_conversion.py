"""Phase 2 conversion gates: integer64, dates, missing values, factors, frames, arrays."""
import datetime as dt
import decimal
import math
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from conftest import run_r
from omopbridge import (ConversionError, IntegerOverflowError, RObject, import_package, r,
                        register_converter)


@pytest.fixture(scope="module")
def base():
    return import_package("base")


# -- integers ------------------------------------------------------------------------
def test_integer_boundaries(base):
    assert base.typeof(2**31 - 1) == "integer" and base.identity(2**31 - 1) == 2**31 - 1
    # -2**31 is NA_integer_ in R, so it must travel as an exact double instead
    assert base.typeof(-(2**31)) == "double" and base.identity(-(2**31)) == -(2**31)
    assert base.identity(2**53) == 2**53 and base.typeof([1, 2**40]) == "double"
    for bad in (2**53 + 1, -(2**53) - 1, [1, 2**63]):
        with pytest.raises(IntegerOverflowError):
            base.identity(bad)
    with pytest.raises(IntegerOverflowError):
        base.identity([1.5, 2**60])  # ints mixed with floats are not silently rounded
    with pytest.raises(IntegerOverflowError):
        r.vector([2**31], "integer")


def test_integer64_is_exact():
    bit64 = import_package("bit64")
    values = [2**53 + 1, -(2**63 - 1), 2**63 - 1, -1, 0, None]
    x = r.vector(values, "integer64")
    assert x.classes == ("integer64",)
    assert x.to_python() == values  # -1 has a NaN bit pattern as a double: still exact
    assert import_package("base").as_character(x).to_python() == [
        "9007199254740993", "-9223372036854775807", "9223372036854775807", "-1", "0", None]
    total = import_package("base")["+"](r.vector([2**53 + 1], "integer64"), r.vector([1], "integer64"))
    assert total.to_python() == 2**53 + 2  # bit64 arithmetic on preserved objects
    native = run_r('x <- bit64::as.integer64("9007199254740993") + 1L; cat(as.character(x))')
    assert str(total.to_python()) == native
    assert x.to_python(converter="pandas").dtype == "Int64"
    assert x.to_python(converter="pandas").tolist()[:5] == values[:5]
    with pytest.raises(ConversionError, match="NA"):
        x.to_python(converter="numpy")
    assert r.vector([2**62], "integer64").to_python(converter="numpy").tolist() == [2**62]
    with pytest.raises(IntegerOverflowError):
        r.vector([2**63], "integer64")
    with pytest.raises(IntegerOverflowError):
        r.vector([-(2**63)], "integer64")  # the NA bit pattern is not a value


def test_numpy_and_pandas_integers_are_range_checked(base):
    assert base.typeof(np.array([1, -(2**31)], dtype=np.int64)) == "double"
    assert base.identity(np.array([1, -(2**31)], dtype=np.int64)) == [1.0, -(2**31)]
    with pytest.raises(IntegerOverflowError):
        base.identity(np.array([2**60], dtype=np.int64))
    df = base.identity(pd.DataFrame({"big": [1, 2**40], "small": [1, 2]}))
    assert base.vapply(df, "typeof", "").to_python() == ["double", "integer"]
    with pytest.raises(IntegerOverflowError):
        base.identity(pd.DataFrame({"huge": [1, 2**60]}))


# -- missing values --------------------------------------------------------------------
def test_na_nan_null_and_missing_are_distinct(base):
    assert base.identity(None) is None and base.is_null(None) is True
    assert math.isnan(base.identity(float("nan")))
    na_real = r.na("double")
    assert base.is_na(na_real) is True and base.is_nan(na_real) is False
    assert base.is_nan(float("nan")) is True
    for kind in ("logical", "integer", "double", "character", "complex"):
        value = base.identity(r.na(kind))
        assert isinstance(value, RObject) and value.to_python() is None
        assert base.typeof(value) == {"double": "double"}.get(kind, kind)
    mixed = base.identity(r.vector([1.0, None, float("nan")], "double")).to_python()
    assert mixed[0] == 1.0 and mixed[1] is None and math.isnan(mixed[2])
    assert r.vector([1, None], "integer").to_python() == [1, None]
    assert r.vector([True, None], "logical").to_python(converter="pandas").dtype == "boolean"
    with pytest.raises(ConversionError):
        r.vector([1, None], "integer").to_python(converter="numpy")


# -- dates and time zones --------------------------------------------------------------
def test_dates(base):
    d = dt.date(2024, 1, 2)
    v = base.identity(d)
    assert v.classes == ("Date",) and v.to_python() == d
    assert base.is_object(v) and base.as_character(v) == "2024-01-02"  # primitive dispatch
    assert base.format(d) == "2024-01-02"
    assert base.as_numeric(d) == float(run_r('cat(as.numeric(as.Date("2024-01-02")))'))
    assert base.identity([d, dt.date(1900, 3, 1)]).to_python() == [d, dt.date(1900, 3, 1)]
    assert r.vector([d, None], "date").to_python() == [d, None]
    assert base.seq(d, by="day", length_out=3).to_python()[-1] == dt.date(2024, 1, 4)
    arr = base.identity(np.array(["2024-01-02", "NaT"], dtype="datetime64[D]"))
    assert arr.to_python() == [d, None]
    assert arr.to_python(converter="numpy").dtype == np.dtype("datetime64[D]")


def test_datetimes_and_time_zones(base):
    ny = dt.datetime(2024, 3, 10, 1, 30, 15, 250000, tzinfo=ZoneInfo("America/New_York"))
    v = base.identity(ny)
    assert "POSIXct" in v.classes and v.attr("tzone").to_python() == "America/New_York"
    back = v.to_python()
    assert back == ny and back.tzinfo.key == "America/New_York"
    assert base.format(ny, format="%Y-%m-%d %H:%M:%S %Z") == "2024-03-10 01:30:15 EST"
    utc = dt.datetime(2024, 1, 2, 3, 4, tzinfo=dt.timezone.utc)
    assert base.identity(utc).attr("tzone").to_python() == "UTC"
    naive = dt.datetime(2024, 1, 2, 3, 4)  # naive datetimes are interpreted as UTC
    assert base.identity(naive).to_python() == naive.replace(tzinfo=dt.timezone.utc)
    native = run_r('cat(sprintf("%.17g", as.numeric(as.POSIXct("2024-03-10 01:30:15.25", '
                   'tz = "America/New_York"))))')
    assert base.as_numeric(ny) == pytest.approx(float(native), abs=1e-6)


# -- factors, strings, nested and empty objects ------------------------------------------
def test_factors_and_unicode(base):
    f = base.factor(["low", "high", None, "low"], levels=["low", "high"])
    assert f.classes == ("factor",) and f.to_python() == ["low", "high", None, "low"]
    o = base.factor(["b", "a"], levels=["b", "a"], ordered=True)
    cat = o.to_python(converter="pandas")
    assert cat.dtype.ordered and list(cat.cat.categories) == ["b", "a"]
    text = "héllo ✓ 漢字 🧬"
    assert base.identity(text) == text and base.nchar(text) == 12
    assert base.identity({text: 1}).names == [text]


def test_nested_empty_and_duplicate_names(base):
    nested = {"a": {"b": [1, 2], "c": "x"}, "d": [True, False], "e": [1, "mixed"]}
    assert base.identity(nested).to_python() == nested
    empty = base.identity([])
    assert empty.typeof == "list" and empty.to_python() == []
    assert base.identity({}).to_python() == []  # empty named list carries no names
    assert r.vector([], "character").to_python() == []
    dup = r.eval("list(a = 1, a = 2)")
    assert dup.names == ["a", "a"]
    with pytest.raises(ConversionError, match="duplicate"):
        dup.to_python()
    assert [x.to_python() for x in dup] == [1.0, 2.0]
    with pytest.raises(ConversionError):
        base.identity({1: "non-string key"})


def test_matrices_and_arrays(base):
    m = base.matrix([1, 2, 3, 4, 5, 6], nrow=2)
    assert m.dim == [2, 3] and m.to_python() == [[1, 3, 5], [2, 4, 6]]
    assert m.to_python(converter="numpy").tolist() == [[1, 3, 5], [2, 4, 6]]
    a = np.arange(6.0).reshape(2, 3)
    rm = base.identity(a)
    assert rm.dim == [2, 3] and base.sum(base.diag(base.crossprod(a))) == float((a * a).sum())
    assert np.array_equal(rm.to_python(converter="numpy"), a)
    cube = base.array(list(range(24)), dim=[2, 3, 4])
    assert cube.to_python(converter="numpy").shape == (2, 3, 4)
    with pytest.raises(ConversionError):
        cube.to_python()


# -- data frames ----------------------------------------------------------------------
def test_pandas_round_trip(base):
    df = pd.DataFrame({
        "i": [1, 2, 3],
        "n": pd.array([1, None, 3], dtype="Int64"),
        "f": [1.5, np.nan, 3.0],
        "b": [True, False, True],
        "s": ["a", None, "ü"],
        "c": pd.Categorical(["x", "y", "x"]),
        "d": [dt.date(2024, 1, 1), None, dt.date(2024, 1, 3)],
        "t": pd.to_datetime(["2024-01-01 10:00", "2024-01-02 11:00", None]).tz_localize("Europe/London"),
    }, index=["r1", "r2", "r3"])
    rdf = base.identity(df)
    assert "data.frame" in rdf.classes
    types = base.vapply(rdf, r.expr("function(col) class(col)[1]"), "").to_python()
    assert types == ["integer", "integer", "numeric", "logical", "character", "factor", "Date", "POSIXct"]
    assert base.row_names(rdf) == ["r1", "r2", "r3"]
    back = rdf.to_python(converter="pandas")
    assert list(back.index) == ["r1", "r2", "r3"] and list(back.columns) == list(df.columns)
    assert back["n"].tolist()[0] == 1 and back["n"].isna().tolist() == [False, True, False]
    assert back["s"].tolist() == ["a", None, "ü"]
    assert back["d"].tolist()[0] == pd.Timestamp("2024-01-01") and pd.isna(back["d"].iloc[1])
    assert str(back["t"].dt.tz) == "Europe/London" and back["t"].iloc[0] == df["t"].iloc[0]
    assert back["c"].dtype == "category"
    native = rdf.to_python()
    assert native["d"] == [dt.date(2024, 1, 1), None, dt.date(2024, 1, 3)]
    assert native["n"] == [1, None, 3]


def test_tibble_and_list_columns():
    tibble = import_package("tibble")
    t = tibble.tibble(x=[1, 2], y=["a", "b"])
    assert t.classes == ("tbl_df", "tbl", "data.frame")
    assert t.to_python(converter="pandas").to_dict("list") == {"x": [1, 2], "y": ["a", "b"]}


def test_pandas_series_and_numpy_vectors(base):
    s = base.identity(pd.Series([1.5, 2.5], index=["a", "b"]))
    assert s.names == ["a", "b"] and s.to_python(converter="pandas").to_dict() == {"a": 1.5, "b": 2.5}
    assert base.identity(np.array([True, False])) == [True, False]
    assert base.identity(np.array(["a", "b"])) == ["a", "b"]
    assert base.identity(np.float32(1.5)) == 1.5 and base.identity(np.int64(7)) == 7
    with pytest.raises(ConversionError):
        base.identity(pd.DataFrame({"m": [1, "x"]}))  # mixed object column: explicit failure


# -- registry ------------------------------------------------------------------------
def test_custom_converters(base):
    with pytest.raises(ConversionError):
        base.identity(decimal.Decimal("1.25"))
    remove = register_converter(python_type=decimal.Decimal, to_r=lambda d: r.vector([str(d)], "character"))
    try:
        assert base.identity(decimal.Decimal("1.25")) == "1.25"
    finally:
        remove()
    stats = import_package("stats")
    remove = register_converter(r_class="htest", to_python=lambda o: ("htest", o["p.value"].to_python()))
    try:
        kind, p = stats.t_test([1, 2, 3, 4], [2, 3, 4, 6]).to_python()
        assert kind == "htest" and 0 < p < 1
    finally:
        remove()
    assert isinstance(stats.t_test([1, 2, 3, 4], [2, 3, 4, 6]).to_python(), dict)
