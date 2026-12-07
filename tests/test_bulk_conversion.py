"""Phase 5G.2: bulk conversion paths (buffers, NA masks, packed UTF-8 strings) give exactly
the results of the element-wise paths, checked against native R and independent values.

The conversion contract covers small inputs; these cases are large enough to take the
bulk paths (character vectors >= conversion._BULK_STRINGS_MIN elements)."""
import math

import numpy as np
import pandas as pd
import pytest

from omopbridge import ConversionError, IntegerOverflowError, import_package, r
from omopbridge.conversion import _BULK_STRINGS_MIN

base = import_package("base")
N = max(5000, 2 * _BULK_STRINGS_MIN)


def R(code):
    return r.eval(code, convert="preserve")


def in_r(value, expr):
    env = R("new.env()")
    base.assign("x", value, envir=env)
    return base.eval(base.parse(text=expr), envir=env) is True


def expected_strings():
    out = []
    for i in range(1, N + 1):
        if i % 7 == 0:
            out.append(None)
        elif i % 11 == 0:
            out.append("")
        else:
            out.append(f"vé{i % 1000}\U0001F44D中")
    return out


STRINGS_R = (f'local({{i <- seq_len({N}); x <- paste0("v\\u00e9", i %% 1000, "\\U0001F44D\\u4e2d"); '
             'x[i %% 11 == 0] <- ""; x[i %% 7 == 0] <- NA; x})')


@pytest.mark.parametrize("converter", [None, "numpy", "pandas"])
def test_bulk_strings_match_independent_values(converter):
    out = R(STRINGS_R).to_python(converter=converter)
    vals = out if converter is None else list(out)
    assert vals == expected_strings()


def test_bulk_strings_edge_cases():
    assert R(f'rep("", {N})').to_python() == [""] * N
    assert R(f"rep(NA_character_, {N})").to_python() == [None] * N
    latin = R(f'rep(iconv("caf\\u00e9", "UTF-8", "latin1"), {N})')              # latin1-marked
    assert base.Encoding(latin)[0] == "latin1" and latin.to_python() == ["café"] * N



@pytest.mark.parametrize("n", [10, N])
def test_bytes_encoded_strings_are_refused_not_a_crash(n):
    """Pre-existing defect found in 5G.2: reading a string with Encoding "bytes" element by
    element aborted the embedded R (the whole process). Now: explicit conversion refuses;
    automatic return values stay RObject."""
    code = (f'local({{x <- rep("ok", {n}); x[3] <- rawToChar(as.raw(c(0x66, 0xff))); '
            'Encoding(x) <- "bytes"; x})')
    obj = r.eval(code)                                        # automatic: preserved, no crash
    assert base.typeof(obj) == "character" and len(obj) == n
    for conv in (None, "numpy", "pandas"):
        with pytest.raises(ConversionError, match="bytes"):
            obj.to_python(converter=conv)
    assert base.identity(1) == 1                              # the runtime is still alive


def test_bulk_strings_round_trip_identical_in_r():
    back = base.identity.invoke([pd.Series(expected_strings())], {}, convert="preserve")
    assert in_r(back, f"identical(x, {STRINGS_R})")


def test_bulk_numeric_logical_factor_date_columns_match_r():
    code = (f"local({{set.seed(11); n <- {N}; i <- seq_len(n); "
            "d <- runif(n); d[i %% 13 == 0] <- NA; d[i %% 17 == 0] <- NaN; d[5] <- -0; "
            "data.frame(i = ifelse(i %% 9 == 0, NA, i), l = ifelse(i %% 5 == 0, NA, i %% 2 == 0), d = d, "
            "f = factor(ifelse(i %% 4 == 0, NA, c('b', 'a')[i %% 2 + 1]), levels = c('b', 'a', 'unused')), "
            "dt = as.Date(ifelse(i %% 6 == 0, NA, i + 0.75), origin = '1970-01-01'))})")
    df = R(code).to_pandas()
    i = np.arange(1, N + 1)
    assert str(df["i"].dtype) == "Int32" and df["i"].isna().tolist() == list(i % 9 == 0)
    assert df["i"].dropna().tolist() == [int(v) for v in i[i % 9 != 0]]
    assert str(df["l"].dtype) == "boolean" and df["l"].isna().tolist() == list(i % 5 == 0)
    assert df["d"].dtype == np.float64 and math.copysign(1, df["d"][4]) == -1
    assert df["d"].isna().sum() == int(((i % 13 == 0) | (i % 17 == 0)).sum())   # NA and NaN -> NaN
    assert list(df["f"].cat.categories) == ["b", "a", "unused"] and df["f"].isna().tolist() == list(i % 4 == 0)
    assert str(df["dt"].dtype) == "datetime64[ns]" and df["dt"].isna().tolist() == list(i % 6 == 0)
    assert df["dt"][0] == pd.Timestamp("1970-01-02")                                # 1.75 floored
    assert in_r(df.drop(columns=["dt", "d"]), f"local({{y <- {code}; identical(x$i, y$i) && "
                                              "identical(x$l, y$l) && identical(x$f, y$f)})")


@pytest.mark.parametrize("code", ["integer(0)", "logical(0)", "numeric(0)", "factor(character(0))",
                                  "as.Date(numeric(0))", "character(0)"])
def test_bulk_paths_handle_empty_vectors(code):
    assert len(R(code).to_python(converter="pandas")) == 0


def test_bulk_date_range_error_matches_element_wise_message():
    with pytest.raises(ConversionError, match="R Date value 10000000.0 is outside"):
        R("as.Date(c(NA, 1e7, -800000))").to_python(converter="pandas")


def test_bulk_pandas_to_r_types_na_and_overflow():
    assert in_r(pd.Series(np.arange(N, dtype=np.int64)), f"identical(x, 0:{N - 1})")
    assert in_r(pd.Series(np.array([2**31 - 1, -(2**31)], dtype=np.int64)), "identical(x, c(2147483647, -2147483648))")
    assert in_r(pd.Series([1, None, 2**40], dtype="Int64"), "identical(x, c(1, NA, 2^40))")
    assert in_r(pd.Series([True, None], dtype="boolean"), "identical(x, c(TRUE, NA))")
    assert in_r(pd.Series([0.5, None], dtype="Float64"), "identical(x, c(0.5, NA)) && !is.nan(x[2])")
    assert in_r(pd.Series([0.5, np.nan]), "identical(x, c(0.5, NaN))")
    assert in_r(pd.Series(np.array([0.1], dtype=np.float32)), f"identical(x, {float(np.float32(0.1))!r})")
    assert in_r(np.array([True, False]), "identical(x, c(TRUE, FALSE))")
    with pytest.raises(IntegerOverflowError, match="9007199254740993"):
        base.identity(pd.Series(np.array([1, 2**53 + 1, 2**60], dtype=np.int64)))
    with pytest.raises(IntegerOverflowError):
        base.identity(pd.Series(np.array([2**64 - 1], dtype=np.uint64)))   # element-wise path, same rule
