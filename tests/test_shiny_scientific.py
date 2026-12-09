"""Phase 8: existing scientific Shiny applications through the one generic ShinyApp mechanism
(validation/demos/shiny_apps.py). Each runs in an independent native R process, is driven in a
headless browser (chromote; test infrastructure only) and compared with the same application
launched directly in native R. Skipped with a reason when a package or Chrome is missing."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import r_missing_packages

pytestmark = [pytest.mark.omop]
ROOT = Path(__file__).resolve().parents[1]


def _demo():
    spec = importlib.util.spec_from_file_location("shiny_apps", ROOT / "validation/demos/shiny_apps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _need(*packages):
    """Skip unless the packages are installed: in the feasibility Environment's library (where
    the validation installs them; checked by folder, without loading - CohortDiagnostics would
    need Java just to load) or in R's default libraries."""
    from omopbridge import Environment
    lib = Environment("feasibility", isolated=False).library
    rest = tuple(p for p in ("shiny", "chromote", "jsonlite") + packages if not (lib / p / "DESCRIPTION").exists())
    missing = r_missing_packages(rest) if rest else []
    if missing:
        pytest.skip(f"R packages not installed: {missing}")
    chrome = subprocess.run(["Rscript", "-e", "cat(!is.null(tryCatch(chromote::find_chrome(), error = function(e) NULL)))"],
                            capture_output=True, text=True)
    if chrome.stdout.strip() != "TRUE":
        pytest.skip("Chrome not available for the browser checks")


def _run_isolated(name, tmp_path):
    """Each application's validation in a fresh process (it activates an Environment)."""
    import json, os
    code = (f"import json, sys; sys.path.insert(0, 'validation/demos'); import shiny_apps as d; "
            f"print('RESULT ' + json.dumps(d.{name}(sys.argv[1]), default=str))")
    p = subprocess.run([sys.executable, "-c", code, str(tmp_path / name)], capture_output=True, text=True,
                       cwd=str(ROOT), env=dict(os.environ), timeout=3000, stdin=subprocess.DEVNULL)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, p.stderr[-3000:]
    return json.loads(lines[-1][7:])


def test_omopviewer_static_and_dynamic_apps(tmp_path):
    _need("OmopViewer", "CohortCharacteristics", "omock", "CDMConnector", "omopgenerics")
    out = _run_isolated("omopviewer", tmp_path)
    for mode in ("static", "dynamic"):
        m = out[mode]
        assert m["connected"] is True, mode                       # WebSocket, not only HTTP
        assert m["shows_cohorts"] and m["expected_counts_shown"], (mode, m)   # 479 / 2,580 from the CSV
        assert m["equal_to_native"], (mode, m["numbers"], m["native_numbers"])
    assert out["dynamic"]["upload_processed"] and out["static"]["reactive_changed"]


def test_phenotyper_shiny_diagnostics(tmp_path):
    _need("PhenotypeR", "omock", "CDMConnector", "omopgenerics")
    out = _run_isolated("phenotyper", tmp_path)
    a = out["app"]
    assert a["connected"] and a["tabs"] and a["shows_cohorts"], a
    assert a["expected_subjects_shown"], (out["expected_subjects"], a["numbers"])
    assert a["equal_to_native"], (a["numbers"], a["native_numbers"])
    # suppression is in the data the app shows, not only an argument
    assert out["raw_counts_1_to_4"] > 0 and out["exported_counts_1_to_4"] == 0


def test_cohortdiagnostics_diagnostics_explorer(tmp_path):
    import os
    _need("CohortDiagnostics", "CohortGenerator", "DatabaseConnector", "RSQLite")
    java = os.environ.get("JAVA_HOME") or os.path.expanduser("~/.local/share/omopbridge/java/temurin-21/Contents/Home")
    if not os.path.isdir(java):
        pytest.skip("no JDK (JAVA_HOME) for DatabaseConnector")
    gibleed = os.environ.get("OMB_GIBLEED_DUCKDB") or os.path.expanduser("~/.cache/omopbridge/perf/gibleed.duckdb")
    if not os.path.exists(gibleed):
        pytest.skip("GiBleed DuckDB file not available (OMB_GIBLEED_DUCKDB)")
    out = _run_isolated("cohortdiagnostics", tmp_path)
    a = out["app"]
    assert a["bound_loopback_on_chosen_port"], a["listening"]   # the package's runApp honoured our options
    assert a["connected"] and a["lists_cohorts"], a
    assert a["sqlite_counts_shown"], (out["sqlite_cohort_counts"], a["numbers"])
    assert a["equal_to_native"], (a["numbers"], a["native_numbers"])


def test_three_scientific_apps_run_simultaneously(tmp_path):
    import os
    _need("OmopViewer", "PhenotypeR", "CohortDiagnostics", "CohortGenerator", "CohortCharacteristics")
    java = os.environ.get("JAVA_HOME") or os.path.expanduser("~/.local/share/omopbridge/java/temurin-21/Contents/Home")
    gibleed = os.environ.get("OMB_GIBLEED_DUCKDB") or os.path.expanduser("~/.cache/omopbridge/perf/gibleed.duckdb")
    if not (os.path.isdir(java) and os.path.exists(gibleed)):
        pytest.skip("JDK or GiBleed DuckDB file not available")
    out = _run_isolated("simultaneous", tmp_path)
    assert out["distinct_ports"] and out["distinct_processes"] and len(out["running"]) == 3
    assert all(b["connected"] and b["content"] for b in out["browser"].values()), out["browser"]
    assert out["separate_logs"]
    assert all(v["running"] and v["connected"] for v in out["after_stopping_one"].values())
    assert out["cleanup_ok"]
