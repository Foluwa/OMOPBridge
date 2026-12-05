"""The comparison framework itself: it must detect real differences (negative tests),
accept legitimate ones (unordered rows, justified float tolerance), and the R and
Python encoders must agree. Offline: needs R and bit64 only."""
import copy
import json
import math
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from omopbridge import r
from validation import (EQUIVALENT, EXACT, FAILED, NOT_VALIDATED, Tolerance, compare_outputs,
                        compare_table, overall_status)
from validation.bridge import canon
from validation.compare import ComparisonResult
from validation.datasets import DatasetIntegrityError, DatasetMissingError, KNOWN, verify

ROOT = Path(__file__).resolve().parents[1]
HELPERS = ROOT / "validation" / "R" / "omb_validation.R"


def table(**cols):
    classes = {k: ["numeric"] if any(isinstance(v, float) for v in vals) else ["integer"]
               if all(isinstance(v, int) or v is None for v in vals) else ["character"]
               for k, vals in cols.items()}
    n = len(next(iter(cols.values())))
    return {"columns": list(cols), "classes": classes, "nrow": [n],
            "data": {k: [repr(v) if isinstance(v, float) else v for v in vals]
                     for k, vals in cols.items()}}


REF = table(subject_id=[1, 2, 3, 3], start=["2010-01-01", "2011-05-02", "2012-03-04", "2013-01-01"],
            rate=[0.1, 2.5, 1e-300, 0.0])


def mutate(t, column, i, value):
    t = copy.deepcopy(t)
    t["data"][column][i] = value
    return t


def drop(t, i):
    t = copy.deepcopy(t)
    for c in t["columns"]:
        del t["data"][c][i]
    t["nrow"] = [t["nrow"][0] - 1]
    return t


def append(t, row):
    t = copy.deepcopy(t)
    for c in t["columns"]:
        t["data"][c].append(row[c])
    t["nrow"] = [t["nrow"][0] + 1]
    return t


def shuffle(t, order):
    t = copy.deepcopy(t)
    for c in t["columns"]:
        t["data"][c] = [t["data"][c][i] for i in order]
    return t


# -- positives ------------------------------------------------------------------------------
def test_identical_and_reordered_rows():
    assert compare_table("t", REF, REF).status == EXACT
    shuffled = shuffle(REF, [3, 1, 0, 2])
    assert compare_table("t", shuffled, REF, ordered=False).status == EXACT
    res = compare_table("t", shuffled, REF, ordered=True)   # order matters when declared
    assert res.status == FAILED and res.n_differences > 0


def test_justified_float_difference_is_equivalent_and_reported():
    near = mutate(REF, "rate", 1, repr(2.5 * (1 + 4e-13)))
    res = compare_table("t", near, REF)
    assert res.status == EQUIVALENT and 0 < res.max_rel_diff <= 1e-12
    assert res.tolerance == {"rtol": 1e-12, "atol": 0.0,
                             "justification": Tolerance().justification}
    loose = Tolerance(rtol=1e-6, atol=0.0, justification="documented in spec")
    assert compare_table("t", mutate(REF, "rate", 1, repr(2.5000001)), REF,
                         tolerance=loose).status == EQUIVALENT


# -- negatives: every one must fail ---------------------------------------------------------
NEGATIVES = {
    "missing patient": lambda t: drop(t, 1),
    "additional patient": lambda t: append(t, {"subject_id": 99, "start": "2010-01-01", "rate": "0.1"}),
    "changed start date": lambda t: mutate(t, "start", 0, "2010-01-02"),
    "duplicated row": lambda t: append(t, {"subject_id": 2, "start": "2011-05-02", "rate": "2.5"}),
    "missing duplicate (multiplicity)": lambda t: drop(t, 3),
    "changed missing value": lambda t: mutate(t, "rate", 0, None),
    "rate outside tolerance": lambda t: mutate(t, "rate", 1, repr(2.5 * (1 + 1e-9))),
    "change near zero (atol=0)": lambda t: mutate(t, "rate", 3, repr(1e-300)),
    "NaN instead of value": lambda t: mutate(t, "rate", 0, "NaN"),
    "Inf instead of value": lambda t: mutate(t, "rate", 0, "Inf"),
    "changed identifier": lambda t: mutate(t, "subject_id", 0, 4),
}


@pytest.mark.parametrize("ordered", [True, False])
@pytest.mark.parametrize("case", sorted(NEGATIVES))
def test_negative_cases_are_detected(case, ordered):
    res = compare_table("t", NEGATIVES[case](REF), REF, ordered=ordered)
    assert res.status == FAILED and res.n_differences >= 1, (case, res)


def test_structural_and_metadata_differences():
    renamed = copy.deepcopy(REF)
    renamed["columns"][2] = "rate2"
    renamed["data"]["rate2"] = renamed["data"].pop("rate")
    renamed["classes"]["rate2"] = renamed["classes"].pop("rate")
    assert compare_table("t", renamed, REF).status == FAILED
    retyped = copy.deepcopy(REF)
    retyped["classes"]["subject_id"] = ["numeric"]
    assert "class" in compare_table("t", retyped, REF).differences[0]
    big = table(id=["9007199254740993"])
    big["classes"]["id"] = ["integer64"]
    assert compare_table("t", mutate(big, "id", 0, "9007199254740992"), big).status == FAILED
    settings = table(analysis_interval=["years"], outcome_washout=["Inf"])
    assert compare_table("s", mutate(settings, "analysis_interval", 0, "months"), settings).status == FAILED
    out = compare_outputs({"a": REF}, {"a": REF, "b": REF})
    assert [x.status for x in out] == [EXACT, FAILED] and overall_status(out) == FAILED
    assert overall_status([ComparisonResult("pg", NOT_VALIDATED)]) == NOT_VALIDATED
    with pytest.raises(ValueError, match="justification"):
        compare_outputs({"a": REF}, {"a": REF}, {"results": {"a": {"tolerance": {"rtol": 1e-3}}}})


# -- the two encoders agree on every special value ------------------------------------------
CASES_R = '''data.frame(
  i = c(1L, NA, -3L), d = c(0.1, NA, NaN), inf = c(Inf, -Inf, 1e-300),
  big = bit64::as.integer64(c("9007199254740993", NA, "-1")),
  day = as.Date(c("2010-01-01", NA, "1899-12-31")),
  ts = as.POSIXct(c(0, NA, 1.5e9), origin = "1970-01-01", tz = "UTC"),
  f = factor(c("b", NA, "a"), levels = c("a", "b")), l = c(TRUE, NA, FALSE),
  s = c("x", NA, "é"), stringsAsFactors = FALSE)'''


def test_r_and_python_encoders_agree(tmp_path):
    code = (f'source("{HELPERS}"); .omb$out <- "{tmp_path / "r.json"}"; '
            f'omb_record("cases", {CASES_R}); omb_record("vec", c(1.5, NA, NaN)); omb_write()')
    env = {k: v for k, v in os.environ.items() if k != "R_HOME"}
    subprocess.run([shutil.which("Rscript"), "--no-init-file", "-e", code], check=True,
                   capture_output=True, env=env)
    ref = json.loads((tmp_path / "r.json").read_text())["results"]
    got = {"cases": canon(r.eval(CASES_R, convert="preserve")),
           "vec": canon(r.eval("c(1.5, NA, NaN)", convert="preserve"))}
    res = compare_outputs(got, ref)
    assert [x.status for x in res] == [EXACT, EXACT], [x.differences for x in res]
    data = ref["cases"]["data"]
    assert data["big"] == ["9007199254740993", None, "-1"] and data["d"] == ["0.10000000000000001", None, "NaN"]
    assert data["inf"][:2] == ["Inf", "-Inf"] and data["day"] == ["2010-01-01", None, "1899-12-31"]


# -- dataset integrity --------------------------------------------------------------------------
def test_dataset_verification_detects_corruption_and_never_downloads(tmp_path):
    with pytest.raises(DatasetMissingError, match="download it explicitly"):
        verify("GiBleed", tmp_path)
    fake = tmp_path / KNOWN["GiBleed"]["file"]
    fake.parent.mkdir(parents=True)
    fake.write_bytes(b"not the dataset")
    with pytest.raises(DatasetIntegrityError, match="not replaced automatically"):
        verify("GiBleed", tmp_path)
    assert fake.read_bytes() == b"not the dataset"  # left in place for inspection
    with pytest.raises(KeyError):
        verify("unpinned", tmp_path)
    cached = Path(os.environ.get("OMOPBRIDGE_OMOP_DATA") or "~/.omopbridge/data").expanduser()
    if not (cached / KNOWN["GiBleed"]["file"]).is_file():
        pytest.skip("GiBleed not cached; positive verification covered by the OMOP tests")
    first = verify("GiBleed", cached, policy="always")
    assert first["verification"] == "full hash" and first["sha256"] == KNOWN["GiBleed"]["sha256"]
    assert verify("GiBleed", cached)["verification"].startswith("cached hash")
    copy_dir = tmp_path / "copy"
    (copy_dir / "mockDatasets").mkdir(parents=True)
    data = bytearray((cached / KNOWN["GiBleed"]["file"]).read_bytes())
    data[1000] ^= 0xFF  # one flipped byte, same size
    (copy_dir / KNOWN["GiBleed"]["file"]).write_bytes(bytes(data))
    with pytest.raises(DatasetIntegrityError):
        verify("GiBleed", copy_dir)
