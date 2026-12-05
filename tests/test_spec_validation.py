"""Strict spec.json validation (validation/spec.py): positive and negative cases."""
import copy
import json
from pathlib import Path

import pytest

from validation import runner
from validation.spec import SpecError, load, validate

BENCHMARKS = sorted((Path(__file__).resolve().parents[1] / "validation" / "benchmarks").glob("*/spec.json"))
GOOD = {
    "name": "demo", "description": "d", "packages": ["P"], "functions": ["P::f"],
    "dataset": "GiBleed", "parameters": {"free": {"nested": [1, "x", None]}},
    "default_tolerance": {"rtol": 1e-12, "atol": 0.0, "justification": "summation order"},
    "reference_repeats": 2, "untested": ["P::g (needs Java)"],
    "results": {
        "a": {"ordered": False},
        "b": {"tolerance": {"rtol": 1e-8, "atol": 0, "justification": "iterative solver"}},
        "c": {"numeric_text": {"column": "v", "type_column": "t", "types": ["numeric"]},
              "exclude_columns": {"time_stamp": "wall clock"}},
        "d": {"expected_empty": "no deaths in this dataset"},
    },
}


def _errors(spec, **kw):
    with pytest.raises(SpecError) as e:
        validate(spec, "x/spec.json", **kw)
    return e.value.errors


def _with(path, value):
    spec = copy.deepcopy(GOOD)
    *parents, last = path.split(".")
    node = spec
    for p in parents:
        node = node[p]
    if value is KeyError:
        del node[last]
    else:
        node[last] = value
    return spec


@pytest.mark.parametrize("path", BENCHMARKS, ids=lambda p: p.parent.name)
def test_every_existing_benchmark_spec_is_valid(path):
    spec = load(path)
    assert spec["name"] == path.parent.name


def test_a_complete_valid_spec_passes_unchanged():
    assert validate(copy.deepcopy(GOOD)) == GOOD
    validate(_with("results", {}))                      # every result on defaults
    validate(_with("dataset", KeyError) | {"generated_data": {"generator": "mock(10)", "seed": None}})


@pytest.mark.parametrize("path, value, expected", [
    # unknown keys at every level (typos must not silently change a comparison)
    ("exclude_column", {}, "exclude_column: unknown key"),
    ("results.a.ordred", False, "results.a.ordred: unknown key"),
    ("results.b.tolerance.rtoll", 1e-6, "results.b.tolerance.rtoll: unknown key"),
    ("results.c.numeric_text.typs", [], "results.c.numeric_text.typs: unknown key"),
    ("default_tolerance.rtols", 1, "default_tolerance.rtols: unknown key"),
    # required fields
    ("name", KeyError, "name: required field is missing"),
    ("results", KeyError, "results: required field is missing"),
    ("results.c.numeric_text.column", KeyError, "results.c.numeric_text.column: required field"),
    ("dataset", KeyError, "either dataset"),
    # strict types, no coercion
    ("results.a.ordered", "false", "results.a.ordered: must be true or false"),
    ("results.a.ordered", 0, "results.a.ordered: must be true or false"),
    ("results.b.tolerance.rtol", "1e-8", "results.b.tolerance.rtol: must be a number"),
    ("results.b.tolerance.rtol", True, "results.b.tolerance.rtol: must be a number"),
    ("reference_repeats", 2.0, "reference_repeats: must be an integer"),
    ("reference_repeats", 0, "reference_repeats: must be >= 1"),
    ("packages", "P", "packages: must be a list"),
    ("functions", ["P::f", 3], "functions[1]: must be a string"),
    ("parameters", [], "parameters: must be an object"),
    ("results.c.numeric_text.types", [], "must list at least one type"),
    # tolerances: finite, non-negative, justified
    ("results.b.tolerance.rtol", -1e-9, "results.b.tolerance.rtol: must be finite and >= 0"),
    ("results.b.tolerance.atol", float("inf"), "results.b.tolerance.atol: must be finite and >= 0"),
    ("results.b.tolerance.atol", float("nan"), "results.b.tolerance.atol: must be finite and >= 0"),
    ("results.b.tolerance.justification", KeyError, "results.b.tolerance.justification"),
    ("results.b.tolerance.justification", " ", "a reason is required"),
    ("default_tolerance", {"rtol": 1e-6}, "default_tolerance.justification: a tolerance other than"),
    # documented reasons
    ("results.c.exclude_columns", {"time_stamp": ""}, "results.c.exclude_columns.time_stamp: a reason"),
    ("results.c.exclude_columns", {"time_stamp": None}, "must be a non-empty string"),
    ("results.d.expected_empty", "", "results.d.expected_empty: a reason is required"),
    ("results.d.expected_empty", True, "results.d.expected_empty: must be a non-empty string"),
])
def test_invalid_specs_are_rejected_with_the_offending_field(path, value, expected):
    errors = _errors(_with(path, value))
    assert any(expected in e for e in errors), errors


def test_default_tolerance_equal_to_the_default_needs_no_justification():
    validate(_with("default_tolerance", {"rtol": 1e-12, "atol": 0.0}))


def test_all_errors_are_reported_together_with_the_file_name():
    spec = _with("results.a.ordred", 1)
    spec["results"]["b"]["tolerance"]["rtol"] = -1
    with pytest.raises(SpecError) as e:
        validate(spec, "validation/benchmarks/demo/spec.json")
    assert len(e.value.errors) == 2
    assert str(e.value).count("validation/benchmarks/demo/spec.json: results.") == 2


def test_file_level_checks_duplicates_constants_json_and_folder_name(tmp_path):
    folder = tmp_path / "demo"
    folder.mkdir()
    f = folder / "spec.json"
    f.write_text(json.dumps(GOOD))
    assert load(f)["name"] == "demo"
    text = json.dumps(GOOD)
    for bad, expected in [
        (text.replace('"ordered": false', '"ordered": false, "ordered": true'), "ordered: duplicate key"),
        (text[:1] + '"name": "demo", ' + text[1:], "name: duplicate key"),
        (text.replace('"rtol": 1e-08', '"rtol": NaN'), "NaN: not valid JSON"),
        (text.replace('"rtol": 1e-08', '"rtol": Infinity'), "Infinity: not valid JSON"),
        (text[:-1], "invalid JSON"),
    ]:
        f.write_text(bad)
        with pytest.raises(SpecError) as e:
            load(f)
        assert any(expected in x for x in e.value.errors), (expected, e.value.errors)
        assert str(f) in str(e.value)
    f.write_text(json.dumps(dict(GOOD, name="other")))
    with pytest.raises(SpecError, match="does not match the benchmark folder"):
        load(f)


def test_runner_validates_before_running_either_side(tmp_path, monkeypatch):
    folder = tmp_path / "demo"
    folder.mkdir()
    (folder / "spec.json").write_text(json.dumps(_with("results.a.ordred", False)))
    started = []
    monkeypatch.setattr(runner, "_run", lambda *a, **k: started.append(a))
    monkeypatch.setenv("OMOPBRIDGE_VALIDATION_DIR", str(tmp_path / "out"))
    with pytest.raises(SpecError, match="results.a.ordred: unknown key"):
        runner.run(str(folder))
    assert started == [] and not (tmp_path / "out").exists()
