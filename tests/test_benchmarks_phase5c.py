"""Phase 5C: analytical package benchmarks through the validation framework.

Each benchmark runs native R and OMOPBridge in independent processes (see
validation/benchmarks/<name>). The tests assert that no result fails, and that every
not_validated result is one of the known cases (empty on both sides, or not
reproducible in native R) and carries its reason. They then corrupt real OMOPBridge
outputs and check that the comparison detects it.
"""
import copy
import json
import os
import subprocess

import pytest

from validation import EQUIVALENT, EXACT, FAILED, NOT_VALIDATED, compare_outputs, runner

pytestmark = [pytest.mark.omop, pytest.mark.equivalence]
from test_phase4 import user_library_untouched  # noqa: F401,E402  (autouse: R libraries unchanged)

# Result sets expected to be not_validated. Each one was reviewed individually
# (2026-12-04); a new not_validated result fails this test until it is reviewed and
# added here with its justification. Value: (justification, text the reason must contain).
KNOWN_NOT_VALIDATED = {
    "omop_sketch": {
        "concept_display_missing_standard": (
            "GiBleed has no condition record with a missing standard concept (65,332 records, 0 with "
            "concept 0/NA; verified in native R), so the display is empty in native R too. The non-empty "
            "case is validated by fixture_concept_display_missing_standard", "empty on both sides"),
        "concept_display_missing_source": (
            "GiBleed has no condition record with a missing source concept (0 of 65,332). The non-empty "
            "case is validated by fixture_concept_display_missing_source", "empty on both sides"),
    },
    "treatment_patterns": {
        "counts_age": (
            "TreatmentPatterns 3.1.2 countAge keeps slice(which.min(indexYear)) per person; ties with "
            "different ages are broken by non-deterministic row order. Five native R runs all differed "
            "(86-90 rows). Its inputs (treatmentHistoryFinal_by_subject) are compared exactly",
            "native R is not reproducible"),
    },
}
# results that must be exact or equivalent with every column compared (no exclusions)
MUST_BE_FULL = {
    "omop_sketch": {"fixture_concept_display_missing_standard", "fixture_concept_display_missing_source"},
    "treatment_patterns": {"treatmentHistory_by_subject", "treatmentHistoryFinal_by_subject",
                           "treatmentHistory_sequences", "treatmentHistoryFinal_sequences",
                           "person_map_check", "treatment_pathways", "counts_sex", "counts_year"},
}
BENCHMARKS = ["patient_profiles", "codelist_generator", "cohort_characteristics", "cohort_survival",
              "drug_utilisation", "omop_sketch", "vis_omop_results", "treatment_patterns",
              "omop_study_builder", "cohort_constructor"]


def _available(spec):
    """True if all packages are installed; a broken R or a package that fails to load is an
    error (raised by r_missing_packages), never a skip."""
    from conftest import r_missing_packages
    return not r_missing_packages(spec["packages"] + ["jsonlite"])


@pytest.fixture(scope="module", params=BENCHMARKS)
def run(request, tmp_path_factory):
    name = request.param
    spec = runner.load_spec(name)
    if not _available(spec):
        pytest.skip(f"{name}: R packages {spec['packages']} not all installed")
    os.environ.setdefault("OMOPBRIDGE_VALIDATION_DIR", str(tmp_path_factory.mktemp("validation")))
    report = runner.run(name)
    folder = runner.results_root() / name / report["run_id"]
    ref = json.loads((folder / "reference.json").read_text())["results"]
    got = json.loads((folder / "bridge.json").read_text())["results"]
    return name, report, ref, got, spec


def test_benchmark_has_no_unexplained_differences(run):
    name, report, ref, got, spec = run
    by = {r["name"]: r for r in report["results"]}
    failed = {k: v["differences"][:3] for k, v in by.items() if v["status"] == FAILED}
    assert not failed, f"{name}: unexplained differences (evidence kept in the run folder): {failed}"
    known = KNOWN_NOT_VALIDATED.get(name, {})
    nv = {k for k, v in by.items() if v["status"] == NOT_VALIDATED}
    assert nv == set(known), f"{name}: not_validated results changed; review each one: {nv ^ set(known)}"
    for k, (_, must_contain) in known.items():
        assert must_contain in by[k]["reason"], (k, by[k]["reason"])
    for k in MUST_BE_FULL.get(name, ()):
        assert by[k]["status"] in (EXACT, EQUIVALENT) and by[k]["scope"] == "full", (k, by[k]["status"])
        assert not by[k]["empty"]["reference"], k
    # a partial comparison is always one with documented exclusions
    for k, v in by.items():
        assert (v["scope"] == "partial") == bool(v["excluded_columns"] or v["stable_comparison"]), k
    # the benchmark compared real content, not only empty objects (OmopStudyBuilder, the
    # smallest, has two non-empty results plus initStudy's declared-empty NULL return)
    assert sum(v["status"] in (EXACT, EQUIVALENT) and not v["empty"]["reference"] for v in by.values()) >= 2
    assert set(by) == set(ref) == set(got)
    if report["inputs"]["tables"]:
        assert report["inputs"]["equivalent"]
    for k, cols in ((k, v["excluded_columns"]) for k, v in by.items()):
        assert all(reason for reason in cols.values()), k


def _corruptible(table):
    return table.get("kind") != "NULL" and table["nrow"] and (table["nrow"][0] if isinstance(
        table["nrow"], list) else table["nrow"]) > 0


def _corrupt(v):
    """A value of the same kind that differs far beyond any tolerance."""
    if isinstance(v, bool):
        return not v
    if isinstance(v, (int, float)):
        return v + 1000
    if v is None:
        return 0
    try:
        return repr(float(v) + 1000.0) if v not in ("NaN", "Inf", "-Inf") else "1.0"
    except ValueError:
        return v + "_corrupted"


def test_corrupted_outputs_are_detected(run):
    name, report, ref, got, spec = run
    passed = [r["name"] for r in report["results"] if r["status"] in (EXACT, EQUIVALENT)
              and _corruptible(got[r["name"]])]
    assert passed
    for res_name in passed:
        excluded = spec.get("results", {}).get(res_name, {}).get("exclude_columns", {})
        bad = copy.deepcopy(got[res_name])
        col = next(c for c in bad["columns"] if c not in excluded)
        values = bad["data"][col]
        values[0] = _corrupt(values[0])
        out = compare_outputs({res_name: bad}, {res_name: ref[res_name]}, spec)[0]
        assert out.status == FAILED, (name, res_name, col)
        # a dropped row is detected too
        short = copy.deepcopy(got[res_name])
        for c in short["columns"]:
            short["data"][c] = short["data"][c][1:]
        short["nrow"] = [short["nrow"][0] - 1] if isinstance(short["nrow"], list) else short["nrow"] - 1
        out = compare_outputs({res_name: short}, {res_name: ref[res_name]}, spec)[0]
        assert out.status == FAILED, (name, res_name, "dropped row")
