"""End-to-end clinical prediction demonstration (validation/demos/clinical_prediction.py):
dataset, R models (tidymodels, mlr3) and the Python model (scikit-learn) agree with an
independent native R run, on each configured database engine."""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

import pytest

from conftest import r_missing_packages
from db_backends import backends

pytestmark = [pytest.mark.omop, pytest.mark.database]
ROOT = pathlib.Path(__file__).resolve().parents[1]


def _demo():
    spec = importlib.util.spec_from_file_location("clinical_prediction", ROOT / "validation/demos/clinical_prediction.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def native():
    if importlib.util.find_spec("sklearn") is None:
        pytest.skip("scikit-learn not installed (demonstration dependency)")
    from omopbridge import Environment
    have = set(Environment("feasibility", isolated=False).installed())
    if not {"parsnip", "yardstick", "mlr3", "mlr3learners"} <= have:
        pytest.skip("feasibility environment not installed (validation/feasibility/stage1_install.py)")
    if r_missing_packages(("omock", "CDMConnector", "PatientProfiles")):
        pytest.skip("OMOP R packages not installed")
    return _demo().native_reference()


def _run_isolated(backend):
    """The demo activates the feasibility Environment; run it in a fresh process so that
    activation never leaks into the test process (and into later tests' install targets)."""
    code = ("import json, sys; sys.path.insert(0, 'validation/demos'); import clinical_prediction as d; "
            "print('RESULT ' + json.dumps(d.run(sys.argv[1]), default=str))")
    p = subprocess.run([sys.executable, "-c", code, backend], capture_output=True, text=True, cwd=str(ROOT),
                       env=dict(os.environ), timeout=1800, stdin=subprocess.DEVNULL)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, p.stderr[-3000:]
    return json.loads(lines[-1][7:])


@pytest.mark.parametrize("backend", backends())
def test_demo_matches_native_r(backend, native):
    got = _run_isolated(backend)
    assert got["lazy_before_compute"]                                   # nothing materialised before compute()
    assert got["counts"]["train"]["n"] == native["n_train"] and got["counts"]["test"]["n"] == native["n_test"]
    assert got["counts"]["train"]["events"] + got["counts"]["test"]["events"] == native["events"]
    assert got["python"]["stable_schema"] and got["python"]["batches"] >= 2
    for coef in (got["tidymodels"]["coef"], got["python"]["coef"]):    # R glm, tidymodels and scikit-learn agree
        assert max(abs(a - b) for a, b in zip(coef, native["coef"])) < 1e-8
    tol = got["auc_tie_bound"] + 1e-12                                 # tie-breaking of equal predictions only
    for auc in (got["tidymodels"]["auc"], got["mlr3"]["auc"], got["python"]["auc"]):
        assert abs(auc - native["auc"]) <= tol, (auc, native["auc"], tol)
