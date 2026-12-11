"""validation.runner --prune removes regenerable raw outputs only; latest.json is portable."""
import json

from validation import runner


def run_folder(root, benchmark, run_id, status, raw=True):
    d = root / benchmark / run_id
    d.mkdir(parents=True)
    (d / "report.json").write_text(json.dumps({"status": status}))
    for f in ("report.md", "params.json", "reference.log", "bridge.log"):
        (d / f).write_text("kept")
    if raw:
        for f in runner.RAW_OUTPUTS:
            (d / f).write_text("x" * 100)
    return d


def test_prune_keeps_reports_failures_and_performance(tmp_path):
    exact = run_folder(tmp_path, "cohort_constructor", "20260101T000000", "exact")
    failed = run_folder(tmp_path, "cohort_constructor", "20260102T000000", "failed")
    aborted = tmp_path / "omop_sketch" / "20260103T000000"
    aborted.mkdir(parents=True)
    (aborted / "reference.json").write_text("x")
    (aborted / "params.json").write_text("kept")
    perf = tmp_path / "performance" / "20260104T000000"
    perf.mkdir(parents=True)
    (perf / "raw.json").write_text("timings")

    counts = runner.prune(tmp_path)

    assert counts["failed_runs_kept"] == 1 and counts["files"] == 4
    assert sorted(p.name for p in exact.iterdir()) == ["bridge.log", "params.json", "reference.log",
                                                        "report.json", "report.md"]
    assert all((failed / f).exists() for f in runner.RAW_OUTPUTS)
    assert [p.name for p in aborted.iterdir()] == ["params.json"]
    assert (perf / "raw.json").read_text() == "timings"
    assert runner.prune(tmp_path)["files"] == 0                  # idempotent


def test_latest_points_to_its_run_relative_to_itself(tmp_path, monkeypatch):
    monkeypatch.setenv("OMOPBRIDGE_VALIDATION_DIR", str(tmp_path))
    source = (runner.ROOT / "validation" / "runner.py").read_text()
    assert '"report": f"{run_id}/report.json"' in source
    perf = (runner.ROOT / "validation" / "performance.py").read_text()
    assert '"report": f"{run_id}/report.json"' in perf
