"""Phase 5C generic improvements, offline (needs R; omopgenerics/CodelistGenerator for two cases).

* Empty results: NULL, empty vectors, zero-row data frames with schemas and empty
  specialised objects are encoded identically by R and Python, are compared
  structurally, and are never silently counted as validated.
* Lists of atomic vectors (codelists) are encoded identically by R and Python.
* Numeric text (summarised_result estimate_value) and justified column exclusions.
* Dates outside pandas' nanosecond range convert exactly instead of overflowing.
* R console output is forwarded verbatim (no "R callback write-console:" prefix).
"""
import copy
import datetime
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from omopbridge import configure, r
from validation import EQUIVALENT, EXACT, FAILED, NOT_VALIDATED, compare_outputs, compare_table
from validation.bridge import canon

HELPERS = Path(__file__).resolve().parents[1] / "validation" / "R" / "omb_validation.R"


def _has(*pkgs):
    from conftest import r_missing_packages   # broken R / failing loads raise, never skip
    return not r_missing_packages(list(pkgs))


EMPTY_CASES = {
    "null": "NULL",
    "character0": "character(0)",
    "integer0": "integer(0)",
    "date0": "as.Date(character(0))",
    "zero_row_frame": "data.frame(id = integer(0), day = as.Date(character(0)), x = numeric(0), s = character(0))",
    "empty_list": "list()",
}
LIST_CASES = {
    "list_with_empty_element": "list(a = 1:3, b = integer(0), c = 5L)",
    "date_list": "list(d = as.Date(c('2020-01-01', NA)), e = as.Date('2021-02-03'))",
    "unnamed_list": "list(c('x', 'y'), 'z')",
}


def _r_record(tmp_path, cases):
    code = f'source("{HELPERS}"); .omb$out <- "{tmp_path / "r.json"}"; '
    code += "".join(f'omb_record("{k}", {v}); ' for k, v in cases.items()) + "omb_write()"
    env = {k: v for k, v in os.environ.items() if k != "R_HOME"}
    subprocess.run([shutil.which("Rscript"), "--no-init-file", "-e", code], check=True,
                   capture_output=True, env=env)
    return json.loads((tmp_path / "r.json").read_text())["results"]


def test_empty_results_are_encoded_identically_and_not_counted_as_validated(tmp_path):
    cases = dict(EMPTY_CASES)
    if _has("omopgenerics"):
        cases["empty_summarised_result"] = "omopgenerics::emptySummarisedResult()"
    ref = _r_record(tmp_path, cases)
    got = {k: canon(r.eval(v, convert="preserve")) for k, v in cases.items()}
    assert ref["null"]["kind"] in ("NULL", ["NULL"]) and got["null"]["kind"] == "NULL"
    assert got["zero_row_frame"]["columns"] == ["id", "day", "x", "s"]
    assert got["zero_row_frame"]["classes"]["day"] == ["Date"]
    res = {x.name: x for x in compare_outputs(got, ref)}
    # structure matches, but no values were compared: not validated, with a reason
    for name, x in res.items():
        assert x.status == NOT_VALIDATED, (name, x.differences)
        assert x.empty == {"bridge": True, "reference": True} and "not evidence" in x.reason
    if "empty_summarised_result" in got:
        assert "summarised_result" in got["empty_summarised_result"]["object_class"]
    # declaring the expected emptiness (with a reason) accepts the structural match
    spec = {"results": {k: {"expected_empty": "no rows by construction"} for k in cases}}
    assert {x.status for x in compare_outputs(got, ref, spec)} == {EXACT}


def test_empty_results_with_different_structure_fail(tmp_path):
    ref = _r_record(tmp_path, EMPTY_CASES)
    spec = {"results": {k: {"expected_empty": "test"} for k in EMPTY_CASES}}
    wrong = {
        "null": canon(r.eval("data.frame()", convert="preserve")),           # NULL vs data.frame
        "character0": canon(r.eval("integer(0)", convert="preserve")),        # type
        "integer0": canon(r.eval("data.frame(value = integer(0))", convert="preserve")),  # kind
        "date0": canon(r.eval("character(0)", convert="preserve")),           # class
        "zero_row_frame": canon(r.eval("data.frame(id = integer(0), day = character(0), x = numeric(0), "
                                       "s = character(0))", convert="preserve")),  # column type
        "empty_list": canon(r.eval("NULL", convert="preserve")),
    }
    res = {x.name: x for x in compare_outputs(wrong, ref, spec)}
    assert {k: v.status for k, v in res.items()} == {k: FAILED for k in EMPTY_CASES}, \
        {k: v.differences for k, v in res.items()}
    # a non-empty result where emptiness was declared fails (the spec would be wrong)
    full = {"zero_row_frame": canon(r.eval("data.frame(id = 1L, day = Sys.Date(), x = 1, s = 'a')",
                                          convert="preserve"))}
    res = compare_outputs(full, full, {"results": {"zero_row_frame": {"expected_empty": "test"}}})
    assert res[0].status == FAILED and "expected_empty" in res[0].differences[0]
    # a non-empty result never falls under the empty policy
    assert compare_outputs(full, full)[0].status == EXACT


@pytest.mark.skipif(not _has("CodelistGenerator"), reason="CodelistGenerator not installed in R")
def test_lists_and_codelists_are_encoded_identically(tmp_path):
    cases = dict(LIST_CASES, codelist="CodelistGenerator::newCodelist(list(x = c(1L, 2L), y = 3L))")
    ref = _r_record(tmp_path, cases)
    got = {k: canon(r.eval(v, convert="preserve")) for k, v in cases.items()}
    res = compare_outputs(got, ref)
    assert [x.status for x in res] == [EXACT] * len(cases), [x.differences for x in res]
    assert got["list_with_empty_element"]["data"] == {
        "name": ["a", "a", "a", "b", "c"], "position": [1, 2, 3, 0, 1], "value": [1, 2, 3, None, 5]}
    assert "codelist" in got["codelist"]["object_class"]
    # a dropped code or a moved code is detected
    bad = copy.deepcopy(got["codelist"])
    bad["data"]["name"][1] = "y"
    assert compare_table("codelist", bad, ref["codelist"], ordered=False).status == FAILED


def _summarised(values, types):
    n = len(values)
    return {"kind": "data.frame", "object_class": ["summarised_result", "data.frame"],
            "columns": ["variable", "estimate_type", "estimate_value"],
            "classes": {"variable": ["character"], "estimate_type": ["character"],
                        "estimate_value": ["character"]},
            "nrow": [n], "data": {"variable": [f"v{i}" for i in range(n)], "estimate_type": types,
                                  "estimate_value": values}}


NT = {"column": "estimate_value", "type_column": "estimate_type", "types": ["numeric", "percentage"]}


def test_numeric_text_compares_numbers_under_tolerance_and_everything_else_exactly():
    ref = _summarised(["5364.3859485062", "120", "45.5", "2020-01-01"],
                      ["numeric", "integer", "percentage", "date"])
    noise = copy.deepcopy(ref)
    noise["data"]["estimate_value"][0] = "5364.38594850619"   # last-digit summation-order noise
    assert compare_table("x", noise, ref).status == FAILED     # as text it differs
    res = compare_table("x", noise, ref, numeric_text=NT)
    assert res.status == EQUIVALENT and 0 < res.max_rel_diff < 1e-12
    for i, value in ((0, "5364.4"), (1, "121"), (2, "45.6"), (3, "2020-01-02")):
        bad = copy.deepcopy(ref)
        bad["data"]["estimate_value"][i] = value
        assert compare_table("x", bad, ref, numeric_text=NT).status == FAILED, value
    retyped = copy.deepcopy(ref)
    retyped["data"]["estimate_type"][1] = "numeric"
    assert compare_table("x", retyped, ref, numeric_text=NT).status == FAILED


def test_excluded_columns_need_a_reason_and_are_reported():
    ref = _summarised(["1"], ["integer"])
    ref["columns"].append("time_stamp")
    ref["classes"]["time_stamp"] = ["numeric"]
    ref["data"]["time_stamp"] = ["1796404260.138001"]
    got = copy.deepcopy(ref)
    got["data"]["time_stamp"] = ["1796407077.153328"]
    assert compare_outputs({"a": got}, {"a": ref})[0].status == FAILED
    spec = {"results": {"a": {"exclude_columns": {"time_stamp": "wall-clock time"}}}}
    res = compare_outputs({"a": got}, {"a": ref}, spec)[0]
    assert res.status == EXACT and res.excluded_columns == {"time_stamp": "wall-clock time"}
    got["data"]["estimate_value"] = ["2"]       # other columns are still compared
    assert compare_outputs({"a": got}, {"a": ref}, spec)[0].status == FAILED
    with pytest.raises(ValueError, match="reason"):
        compare_outputs({"a": got}, {"a": ref}, {"results": {"a": {"exclude_columns": {"time_stamp": ""}}}})


def test_dates_outside_pandas_nanosecond_range_convert_exactly():
    x = r.eval("data.frame(d = as.Date(c('0001-01-19', NA, '9999-12-31')), "
               "t = as.POSIXct(c(-62135553600, NA, 0), origin = '1970-01-01', tz = 'UTC'))",
               convert="preserve")
    df = x.to_pandas()
    assert [None if v is None or v != v else v.date() for v in df["d"].astype(object)] == [
        datetime.date(1, 1, 19), None, datetime.date(9999, 12, 31)]
    assert str(df["d"].dtype) == "datetime64[s]"
    assert df["t"][0].to_pydatetime() == datetime.datetime(1, 1, 1, 12, tzinfo=datetime.timezone.utc)
    # in-range values keep the previous nanosecond dtype
    assert str(r.eval("data.frame(d = as.Date('2020-01-01'))", convert="preserve").to_pandas()["d"].dtype) \
        == "datetime64[ns]"
    # canonical encodings agree with R for the boundary values
    assert canon(x)["data"]["d"] == ["0001-01-19", None, "9999-12-31"]


def test_r_console_output_is_forwarded_verbatim(capfd):
    rt = configure()
    assert rt.console == "stream"
    r.eval('message("progress 1/2"); cat("stdout line\\n"); message("progress 2/2")')
    out, err = capfd.readouterr()
    assert "stdout line" in out
    assert "progress 1/2\nprogress 2/2\n" in err and "write-console" not in err
    with pytest.raises(ValueError):
        rt.set_console("silent")
    rt.set_console("rpy2")
    try:
        assert rt.console == "rpy2"
    finally:
        rt.set_console("stream")


def test_named_double_columns_keep_every_value_and_nan_position(tmp_path):
    # quantile() results carry names; the NaN mask must not collapse to one element
    cases = {"named_column": "local({x <- data.frame(n = 1:3); x$q <- c(a = 1, b = NaN, c = 3); x})",
             "named_vector": "c(a = 1, b = NaN, c = NA)"}
    ref = _r_record(tmp_path, cases)
    got = {k: canon(r.eval(v, convert="preserve")) for k, v in cases.items()}
    assert got["named_column"]["data"]["q"] == ["1.0", "NaN", "3.0"]
    assert [x.status for x in compare_outputs(got, ref)] == [EXACT, EXACT]


def _tab(**cols):
    n = len(next(iter(cols.values())))
    return {"kind": "data.frame", "object_class": ["data.frame"], "columns": list(cols),
            "classes": {c: ["integer"] for c in cols}, "nrow": [n], "data": cols}


def test_native_non_reproducibility_never_masks_stable_column_discrepancies():
    from validation.compare import apply_native_reproducibility
    spec = {"results": {k: {"ordered": False} for k in "abcd"}}
    ref = {k: _tab(age=[10, 11, 12], n=[5, 6, 7]) for k in "abcd"}
    rep = {k: _tab(age=[10, 11, 12], n=[5, 7, 7]) for k in "abc"}        # n unstable in native R
    rep["d"] = _tab(age=[10, 11, 13], n=[5, 7, 7])                      # every column unstable
    got = {"a": _tab(age=[10, 11, 12], n=[5, 8, 7]),     # differs only where native R is unstable
           "b": _tab(age=[10, 11, 99], n=[5, 6, 7]),     # differs in a column native R reproduces
           "c": _tab(age=[10, 11, 12], n=[5, 6, 7]),     # identical
           "d": _tab(age=[10, 11, 12], n=[5, 8, 7])}
    native = compare_outputs(rep, ref, spec)
    res = {x.name: x for x in apply_native_reproducibility(compare_outputs(got, ref, spec), native,
                                                           got, ref, rep, spec)}
    assert res["a"].status == NOT_VALIDATED and res["a"].scope == "partial"
    assert res["a"].stable_comparison["columns"] == ["age"] and res["a"].stable_comparison["status"] == EXACT
    assert res["a"].stable_comparison["unstable_columns"] == ["n"] and res["a"].differences
    assert res["b"].status == FAILED and "not explained" in res["b"].reason      # never masked
    assert res["c"].status == EXACT and res["c"].scope == "full"                  # never changed
    assert res["d"].status == NOT_VALIDATED and "no set of columns" in res["d"].reason


def test_column_exclusions_are_reported_as_partial_comparisons():
    ref = {"a": _tab(x=[1], t=[2])}
    spec = {"results": {"a": {"exclude_columns": {"t": "wall clock"}}}}
    assert compare_outputs(ref, ref, spec)[0].scope == "partial"
    assert compare_outputs(ref, ref)[0].scope == "full"


def test_native_row_count_instability_is_reported_as_such():
    from validation.compare import apply_native_reproducibility
    spec = {"results": {"a": {"ordered": False}}}
    ref, rep = {"a": _tab(age=[1, 2], n=[3, 4])}, {"a": _tab(age=[1], n=[7])}
    got = {"a": _tab(age=[1, 2, 3], n=[3, 4, 5])}
    res = apply_native_reproducibility(compare_outputs(got, ref, spec), compare_outputs(rep, ref, spec),
                                       got, ref, rep, spec)[0]
    assert res.status == NOT_VALIDATED and "changes which rows exist (2 and 1 rows)" in res.reason
    assert "no set of columns" in res.reason and res.differences


def test_unstable_row_membership_compares_stable_columns_as_distinct_rows():
    """TreatmentPatterns counts_age: native runs agree on the row count by chance (88/88)
    but not on which age rows exist; constant columns must not turn the row count into a
    'stable' comparison, while a changed stable value must still fail."""
    from validation.compare import apply_native_reproducibility
    spec = {"results": {"a": {"ordered": False}}}

    def counts(ages, ns, name="viral_sinusitis"):
        return _tab(age=ages, n=ns, analysis_id=[1] * len(ages), target=[name] * len(ages))

    ref = {"a": counts([0, 1, 2], [5, 6, 7])}
    rep = {"a": counts([1, 2, 3], [6, 8, 7])}            # same row count, different rows
    bridge_ok = {"a": counts([1, 2], [6, 7])}            # one row fewer, same stable values
    bridge_bad = {"a": counts([1, 2], [6, 7], name="other")}
    native = compare_outputs(rep, ref, spec)
    ok = apply_native_reproducibility(compare_outputs(bridge_ok, ref, spec), native,
                                      bridge_ok, ref, rep, spec)[0]
    assert ok.status == NOT_VALIDATED, ok.reason
    assert ok.stable_comparison["compared_as"] == "distinct rows"
    assert ok.stable_comparison["unstable_columns"] == ["age", "n"]
    bad = apply_native_reproducibility(compare_outputs(bridge_bad, ref, spec), native,
                                       bridge_bad, ref, rep, spec)[0]
    assert bad.status == FAILED and "not explained" in bad.reason
