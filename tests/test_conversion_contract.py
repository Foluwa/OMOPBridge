"""OMOPBridge conversion compatibility contract (see tests/conversion_contract.py).

Runs every declared case through OMOPBridge's public API. A supported conversion that
regresses, an expected refusal that becomes a silent conversion, or lost precision,
missing values or attributes fail here. Set OMOPBRIDGE_CONVERSION_OUTCOMES=path to write
per-case outcomes (used for the CI compatibility report)."""
import json
import os
import pathlib
import platform
import sys

import pytest

from conftest import r_missing_packages
import conversion_contract as contract

ROOT = pathlib.Path(__file__).resolve().parents[1]
_OUTCOMES = {}


@pytest.fixture(scope="module", autouse=True)
def _write_outcomes():
    yield
    path = os.environ.get("OMOPBRIDGE_CONVERSION_OUTCOMES")
    if path:
        import numpy, pandas
        import omopbridge
        env = {"python": platform.python_version(), "platform": f"{sys.platform}-{platform.machine()}",
               "numpy": numpy.__version__, "pandas": pandas.__version__,
               "r": str(omopbridge.diagnostics().get("r_version", ""))}    # no paths: reports are shared
        json.dump({"environment": env, "outcomes": _OUTCOMES}, open(path, "w"), indent=1)


@pytest.mark.parametrize("case", contract.CASES, ids=[c.id for c in contract.CASES])
def test_contract(case):
    if case.status == contract.NOT_VALIDATED:
        _OUTCOMES[case.id] = {"outcome": "not validated", "reason": case.limitations}
        pytest.skip(f"declared not yet validated: {case.limitations}")
    if case.requires:
        missing = r_missing_packages(case.requires)    # broken R or packages raise (never a skip)
        if missing:
            _OUTCOMES[case.id] = {"outcome": "skipped", "reason": f"R packages not installed: {missing}"}
            pytest.skip(f"optional R packages not installed: {', '.join(missing)}")
    try:
        case.check()
    except BaseException as exc:
        _OUTCOMES[case.id] = {"outcome": "failed", "reason": f"{type(exc).__name__}: {str(exc)[:300]}"}
        raise
    _OUTCOMES[case.id] = {"outcome": "passed", "reason": ""}


def test_every_category_and_status_is_declared():
    required = {"Logical", "Integer", "Large integers", "Floating point", "Complex", "Character", "Binary",
                "Missing values", "Dates", "Timestamps", "Durations", "Categorical", "Vectors", "Lists",
                "Matrices", "Arrays", "Tables", "Data frames", "Specialised tables", "Sparse matrices",
                "Functions", "Language objects", "Environments", "Specialised objects", "Database objects"}
    assert required <= {c.category for c in contract.CASES}
    assert all(c.status in contract.STATUSES for c in contract.CASES)
    for c in contract.CASES:                        # every referenced existing test exists
        for ref in c.also:
            assert (ROOT / ref.split("::")[0]).exists(), ref


def test_contract_is_backend_independent():
    """General compatibility checks use only OMOPBridge's public API."""
    src = (ROOT / "tests" / "conversion_contract.py").read_text(encoding="utf-8")
    for forbidden in ("import rpy2", "from rpy2", ".rpy2", ".native", "._runtime", "omopbridge.conversion"):
        assert forbidden not in src, forbidden


def test_generated_documentation_is_current():
    doc = (ROOT / "docs" / "validation" / "conversion-compatibility.md").read_text(encoding="utf-8")
    assert doc == contract.render_markdown(), \
        "regenerate: python tests/conversion_contract.py --markdown docs/conversion-compatibility.md"
