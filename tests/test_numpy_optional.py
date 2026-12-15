"""NumPy is optional for native conversion.

Some rpy2 builds (3.5.x without their compiled buffer helper) need NumPy to expose a vector's
memory; without it OMOPBridge rebuilds the same bytes from the values (``_bytes_from_values``).
These tests check that path against R's own bytes (``writeBin``, an independent reference),
against the buffer path, and that the numpy/pandas converters keep their behaviour."""
import struct

import pytest

import omopbridge as ob
from omopbridge import conversion
from omopbridge.exceptions import ConversionError

# R expressions whose storage the fallback must reproduce byte for byte. integer64 is compared
# with its class removed (writeBin writes the underlying doubles).
STORAGE = {
    "double specials": "c(1.5, NA, NaN, Inf, -Inf, 0, -0, 5e-324, 2.2250738585072014e-308, "
                       ".Machine$double.xmax, 0.1)",
    "integer limits and NA": "c(1L, NA, -2147483647L, 2147483647L, 0L)",
    "logical and NA": "c(TRUE, FALSE, NA)",
    "raw 0, 1, 127, 128, 255": "as.raw(c(0, 1, 127, 128, 255))",
    "integer64 limits, NA and sNaN-shaped bits": (
        "unclass(bit64::as.integer64(c('9223372036854775807', '-9223372036854775807', "
        "'9218868437227405313', '-4503599627370497', '9007199254740993', '0', NA)))"),
    "double matrix (column-major)": "matrix(c(1, 2, NA, -0, 5, 6), nrow = 2)",
    "integer array": "array(c(1L, NA, 3L, 4L, 5L, 6L, 7L, 8L), dim = c(2, 2, 2))",
    "Date storage": "unclass(as.Date(c('1970-01-01', '0001-01-01', '9999-12-31', NA)))",
}


def _r_bytes(code):
    """R's own little-endian bytes for the value: native R, not OMOPBridge conversion."""
    be = ob.configure().backend
    with ob.configure().session():
        raw = _handle(f"writeBin(as.vector({code}), raw(), endian = 'little')")
        return bytes(b[0] if isinstance(b, (bytes, bytearray)) else b for b in be.iter_values(raw))


def _handle(code):
    obj = ob.r.eval(code, convert="preserve")
    return obj._runtime.check_owned(obj)


@pytest.fixture(autouse=True)
def _bit64():
    from conftest import require_r_packages
    require_r_packages("bit64")


@pytest.mark.parametrize("name", STORAGE)
def test_fallback_bytes_equal_r_own_bytes(name):
    code = STORAGE[name]
    be = ob.configure().backend
    with ob.configure().session():
        got = conversion._bytes_from_values(_handle(code), be)
    assert got == _r_bytes(code)


def test_fallback_keeps_integer64_extremes_and_snan_bits():
    be = ob.configure().backend
    code = STORAGE["integer64 limits, NA and sNaN-shaped bits"]
    with ob.configure().session():
        got = conversion._bytes_from_values(_handle(code), be)
    ints = list(struct.unpack(f"<{len(got) // 8}q", got))
    assert ints == [2 ** 63 - 1, -(2 ** 63 - 1), 9218868437227405313, -4503599627370497,
                    9007199254740993, 0, -(2 ** 63)]          # NA_integer64_ is INT64_MIN


def test_fallback_refuses_rather_than_inventing_na(monkeypatch):
    be = ob.configure().backend
    monkeypatch.setattr(be, "values", lambda h, coerce=None: [1, object()] if coerce is None
                        else [coerce(v) for v in [1, object()]])
    with ob.configure().session(), pytest.raises(TypeError):
        conversion._bytes_from_values(_handle("c(1L, 2L)"), be)


def test_empty_vectors_need_no_buffer():
    be = ob.configure().backend
    with ob.configure().session():
        for code in ("double(0)", "integer(0)", "logical(0)", "raw(0)"):
            assert conversion._raw_bytes(_handle(code), be) == b""


@pytest.fixture
def numpy_less_buffer(monkeypatch):
    be = ob.configure().backend

    def no_numpy(handle):
        raise ModuleNotFoundError("No module named 'numpy'", name="numpy")
    monkeypatch.setattr(be, "buffer", no_numpy)


CONVERSIONS = [
    "c(1.5, NA, NaN, Inf, -Inf, 0, -0, 5e-324)",
    "c(1L, NA, -2147483647L, 2147483647L)",
    "c(TRUE, FALSE, NA)",
    "rep(c('x', NA, 'naïve'), 700)",                       # the bulk string path
    "bit64::as.integer64(c('9223372036854775807', '9218868437227405313', NA))",
    "as.Date(c('1970-01-01', '0001-01-01', NA))",
    "factor(c('u', NA, 'v'))",
    "c(a = 1, b = NA)",
    "list(x = 1L, y = c('a', NA))",
]


def _bits(value):
    if isinstance(value, float):
        return ("float", struct.pack(">d", value).hex())
    if isinstance(value, dict):
        return {k: _bits(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_bits(v) for v in value]
    return (type(value).__name__, value)


@pytest.mark.parametrize("code", CONVERSIONS)
def test_native_conversion_without_numpy_matches_the_buffer_path(code, request):
    expected = _bits(ob.r.eval(code, convert="native"))
    request.getfixturevalue("numpy_less_buffer")
    assert _bits(ob.r.eval(code, convert="native")) == expected


def test_names_and_classes_are_kept_without_numpy(numpy_less_buffer):
    named = ob.r.eval("c(a = 1, b = NA)", convert="preserve")
    assert named.names == ["a", "b"]                       # structure, checked apart from values
    assert named.to_python() == [1.0, None]
    kept = ob.r.eval("bit64::as.integer64(c('1', NA))", convert="preserve")
    assert "integer64" in kept.classes
    assert ob.r.eval("function(x) class(x)", convert="preserve")(kept) == "integer64"


def test_other_import_errors_are_not_hidden(monkeypatch):
    be = ob.configure().backend

    def broken(handle):
        raise ModuleNotFoundError("No module named 'something_else'", name="something_else")
    monkeypatch.setattr(be, "buffer", broken)
    with pytest.raises(ModuleNotFoundError, match="something_else"):
        ob.r.eval("c(1, NA)", convert="native")


def _hide(monkeypatch, missing):
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: None if n == missing else real(n, *a))


@pytest.mark.parametrize("mode,missing,advice", [("numpy", "numpy", "pip install numpy"),
                                                 ("pandas", "pandas", r"omopbridge\[pandas\]")])
def test_numpy_and_pandas_converters_say_what_to_install(mode, missing, advice, monkeypatch):
    _hide(monkeypatch, missing)
    with pytest.raises(ConversionError, match=f"needs (numpy|{missing}), which is not installed.*{advice}"):
        ob.r.eval("data.frame(a = 1:2)", convert=mode)


@pytest.mark.parametrize("mode", ["numpy", "pandas"])
def test_r_null_still_converts_to_none_without_the_module(mode, monkeypatch):
    _hide(monkeypatch, mode)
    assert ob.r.eval("NULL", convert=mode) is None


def test_lazy_table_guard_comes_first(monkeypatch):
    _hide(monkeypatch, "pandas")
    lazy = ob.r.eval("structure(list(), class = c('tbl_lazy', 'tbl'))", convert="preserve")
    with pytest.raises(ConversionError, match="lazy database tables"):
        lazy.to_python(converter="pandas")
