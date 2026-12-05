"""Phase 5D: the IncidencePrevalence reference benchmark through the validation framework.

Native R and OMOPBridge run in independent processes, each generating the seeded
synthetic data itself. Inputs are compared before results. The second test deliberately
corrupts the real OMOPBridge outputs and checks that every corruption is detected.
"""
import copy
import json
import subprocess
from pathlib import Path

import pytest

from validation import EQUIVALENT, EXACT, FAILED, compare_outputs, compare_table, runner
from validation.compare import Tolerance

pytestmark = [pytest.mark.omop, pytest.mark.equivalence]
from test_phase4 import user_library_untouched  # noqa: F401,E402  (autouse: R libraries unchanged)

EXPECTED = {"input_person", "input_observation_period", "input_outcome", "denominator_members",
            "denominator_settings", "denominator_counts", "denominator_attrition",
            "outcome_members", "outcome_counts", "incidence_classes", "incidence_result",
            "incidence_settings", "incidence_estimates", "point_prevalence_result",
            "point_prevalence_settings", "point_prevalence_estimates", "period_prevalence_result",
            "period_prevalence_settings", "period_prevalence_estimates"}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    from conftest import r_missing_packages
    missing = r_missing_packages(["IncidencePrevalence", "omopgenerics", "duckdb", "jsonlite"])
    if missing:
        pytest.skip(f"R packages not installed: {', '.join(missing)}")
    import os
    os.environ.setdefault("OMOPBRIDGE_VALIDATION_DIR", str(tmp_path_factory.mktemp("validation")))
    report = runner.run("incidence_prevalence")
    folder = runner.results_root() / "incidence_prevalence" / report["run_id"]
    ref = json.loads((folder / "reference.json").read_text())
    got = json.loads((folder / "bridge.json").read_text())
    return report, ref["results"], got["results"], runner.load_spec("incidence_prevalence")


def test_incidence_prevalence_equivalence(run):
    report, ref, got, spec = run
    by_name = {r["name"]: r for r in report["results"]}
    assert set(by_name) == EXPECTED
    bad = {k: v["differences"][:3] for k, v in by_name.items() if v["status"] not in (EXACT, EQUIVALENT)}
    assert not bad, f"unexplained differences (evidence kept in the run folder): {bad}"
    assert report["status"] in (EXACT, EQUIVALENT)
    # every float comparison records its tolerance and the largest differences
    for r in report["results"]:
        assert r["tolerance"]["rtol"] == 1e-12 and r["tolerance"]["justification"]
        assert r["max_abs_diff"] == 0.0 or r["status"] == EQUIVALENT
    # the comparison covered real content (sizes from native R, not hardcoded expectations)
    assert ref["input_person"]["nrow"] == [10000]
    assert ref["denominator_counts"]["nrow"] == [6]
    assert ref["incidence_result"]["nrow"][0] > 0 and len(ref["incidence_result"]["columns"]) == 13
    for key in ("person_days", "person_years", "incidence_100000_pys",
                "incidence_100000_pys_95CI_lower", "incidence_100000_pys_95CI_upper"):
        assert key in ref["incidence_estimates"]["columns"]
    for est in ("point_prevalence_estimates", "period_prevalence_estimates"):
        assert {"prevalence", "prevalence_95CI_lower", "prevalence_95CI_upper",
                "denominator_count", "outcome_count"} <= set(ref[est]["columns"])
    env = report["environment"]
    assert env["reference"]["packages"]["IncidencePrevalence"] == env["bridge"]["packages"]["IncidencePrevalence"]
    assert report["tz"] == "UTC" and env["reference"]["tz_env"] == "UTC" and env["bridge"]["tz_env"] == "UTC"
    print(f"\nincidence result: {ref['incidence_result']['nrow'][0]} x "
          f"{len(ref['incidence_result']['columns'])} (exploratory notebook run: 742 x 13)")


def _idx(table, column, pred):
    return next(i for i, v in enumerate(table["data"][column]) if pred(v))


def _set(t, col, i, v):
    t = copy.deepcopy(t)
    t["data"][col][i] = v
    return t


def _drop(t, i):
    t = copy.deepcopy(t)
    for c in t["columns"]:
        del t["data"][c][i]
    t["nrow"] = [t["nrow"][0] - 1]
    return t


def _dup(t, i):
    t = copy.deepcopy(t)
    for c in t["columns"]:
        t["data"][c].append(t["data"][c][i])
    t["nrow"] = [t["nrow"][0] + 1]
    return t


def _scale(v, f):
    return repr(float(v) * f)


def test_corrupted_outputs_are_detected(run):
    _, ref, got, spec = run
    est = got["incidence_estimates"]
    i_rate = _idx(est, "incidence_100000_pys", lambda v: v not in (None, "0", "NaN") and float(v) > 0)
    dm = got["denominator_members"]
    settings = got["incidence_settings"]
    meta_col = next(c for c in settings["columns"]
                    if settings["classes"][c] == ["character"] and settings["data"][c][0])
    big_subject = max(dm["data"]["subject_id"]) + 1
    corrupt = {
        "missing patient": ("denominator_members", _drop(dm, 0)),
        "additional patient": ("denominator_members", _dup(_set(dm, "subject_id", 0, big_subject), 0)),
        "changed cohort start date": ("denominator_members", _set(dm, "cohort_start_date", 0, "1999-01-01")),
        "changed cohort end date": ("outcome_members", _set(got["outcome_members"], "cohort_end_date", 0, "2099-12-31")),
        "changed outcome count": ("outcome_counts", _set(got["outcome_counts"], "number_records", 0,
                                                         got["outcome_counts"]["data"]["number_records"][0] + 1)),
        "changed incidence rate": ("incidence_estimates", _set(est, "incidence_100000_pys", i_rate,
                                                               _scale(est["data"]["incidence_100000_pys"][i_rate], 1 + 1e-9))),
        "changed confidence limit": ("incidence_estimates", _set(est, "incidence_100000_pys_95CI_upper", i_rate,
                                                                 _scale(est["data"]["incidence_100000_pys_95CI_upper"][i_rate], 1.01))),
        "duplicated result row": ("incidence_result", _dup(got["incidence_result"], 0)),
        "changed missing value": ("incidence_estimates", _set(est, "incidence_100000_pys", i_rate, None)),
        "changed metadata": ("incidence_settings", _set(got["incidence_settings"], meta_col, 0, "changed")),
        "changed prevalence": ("point_prevalence_estimates", _set(
            got["point_prevalence_estimates"], "prevalence", _idx(got["point_prevalence_estimates"], "prevalence",
                                                                  lambda v: v not in (None, "0") and float(v) > 0),
            "0.5")),
        "changed class": ("incidence_classes", _set(got["incidence_classes"], "value", 0, "data.frame")),
    }
    for case, (name, bad) in corrupt.items():
        res = compare_outputs({**got, name: bad}, ref, spec)
        failed = [r.name for r in res if r.status == FAILED]
        assert failed == [name], (case, failed)
    # legitimate differences are accepted: row order, and float noise within the tolerance
    shuffled = copy.deepcopy(est)
    order = list(range(est["nrow"][0]))[::-1]
    for c in shuffled["columns"]:
        shuffled["data"][c] = [shuffled["data"][c][k] for k in order]
    noisy = _set(est, "incidence_100000_pys", i_rate, _scale(est["data"]["incidence_100000_pys"][i_rate], 1 + 2e-13))
    assert compare_table("x", shuffled, ref["incidence_estimates"], ordered=False).status == EXACT
    res = compare_table("x", noisy, ref["incidence_estimates"], ordered=False, tolerance=Tolerance())
    assert res.status == EQUIVALENT and 0 < res.max_rel_diff <= 1e-12
