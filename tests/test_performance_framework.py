"""Phase 5E performance framework: statistics, measurement, configuration, equivalence
gate and a small end-to-end run (GiBleed, two workflows, two fresh processes per side).

Performance numbers are never asserted here: only that they are measured, recorded and
reported correctly. Equivalence of the outputs is asserted, because timings are only
interpretable for equivalent results.
"""
import copy
import json
import os
import shutil
import subprocess
import sys

import pytest

from validation import performance as perf
from validation.spec import SpecError, load_performance, validate_performance

CONFIG = perf.PERF / "perf.json"


def test_summary_statistics():
    s = perf.summarise([1, 2, 3, 4, 100])
    assert s["n"] == 5 and s["median"] == 3 and s["min"] == 1 and s["max"] == 100
    assert s["q1"] == 2 and s["q3"] == 4 and s["iqr"] == 2       # robust to the outlier
    assert perf.summarise([]) == {"n": 0}
    assert perf.summarise([2.0])["iqr"] == 0


def test_median_difference_only_claims_what_the_interval_shows():
    apart = perf.median_difference([2.0, 2.1, 2.05, 2.08, 2.02], [1.0, 1.1, 1.05, 1.02, 1.07], seed=1)
    assert apart["distinguishable"] and apart["ci"][0] > 0 and apart["difference"] == pytest.approx(1.0, abs=0.05)
    same = perf.median_difference([1.0, 1.3, 0.9, 1.2, 1.1], [1.1, 0.95, 1.25, 1.05, 1.15], seed=1)
    assert not same["distinguishable"] and same["ci"][0] < 0 < same["ci"][1]
    one = perf.median_difference([1.0], [2.0, 2.1])
    assert one["distinguishable"] is False and one["ci"] is None    # no conclusion from single runs
    # deterministic for a given seed
    assert perf.median_difference([1, 2, 3], [2, 3, 4], seed=7) == perf.median_difference([1, 2, 3], [2, 3, 4], seed=7)


def test_scalability_slope():
    assert perf.loglog_slope([(1e3, 1.0), (1e4, 10.0), (1e5, 100.0)]) == pytest.approx(1.0)
    assert perf.loglog_slope([(1e3, 1.0), (1e4, 1.0), (1e5, 1.0)]) == pytest.approx(0.0)
    assert perf.loglog_slope([(1e3, 1.0), (1e4, 2.0)]) is None      # needs >= 3 sizes


def test_metric_categories():
    assert perf.category("process.peak_rss_mb") == "process_totals"
    assert perf.category("process.startup_seconds") == "startup_and_loading"
    assert perf.category("process.shutdown_seconds") == "unmeasured_process_overhead"
    assert perf.category("process.outside_measured_seconds") == "unmeasured_process_overhead"
    assert perf.category("phase.load_packages") == "startup_and_loading"
    assert perf.category("step.convert_to_pandas.warm") == "conversion"
    assert perf.category("step.collect.first") == "collection"
    assert perf.category("step.call_overhead_1000.warm") == "interoperability_micro"
    assert perf.category("step.estimate_incidence.warm") == "analytical_database"


@pytest.mark.skipif(not hasattr(os, "wait4"), reason="peak RSS needs os.wait4 (POSIX)")
def test_peak_memory_is_measured_for_the_real_r_process(tmp_path):
    rscript = shutil.which("Rscript")
    small = perf.run_process([rscript, "--no-init-file", "-e", "invisible(1)"], perf._env(), 120, tmp_path / "a")
    # rep() writes every element: untouched zero-filled pages are not resident on Linux
    big = perf.run_process([rscript, "--no-init-file", "-e", "x <- rep(1, 1e8); invisible(sum(x))"],
                           perf._env(), 120, tmp_path / "b")
    assert small["returncode"] == big["returncode"] == 0
    assert big["peak_rss_bytes"] - small["peak_rss_bytes"] > 600 * 2**20   # the 800 MB vector is seen
    fail = perf.run_process([sys.executable, "-c", "raise SystemExit(3)"], perf._env(), 60, tmp_path / "c")
    assert fail["returncode"] == 3


def test_peak_memory_excludes_the_parent_and_includes_short_lived_peaks(tmp_path):
    """The measured peak is the command's own: a large parent (this process) must not
    inflate a small command (Linux would otherwise inherit the parent's high-water mark
    across exec), and a peak released before exit must still be counted (kernel high-water
    mark, not sampling)."""
    rscript = shutil.which("Rscript")
    ballast = bytearray(1024 * 2**20)              # the parent now holds 1 GiB
    ballast[::4096] = b"x" * len(ballast[::4096])  # resident, not just reserved
    small = perf.run_process([rscript, "--no-init-file", "-e", "invisible(1)"], perf._env(), 120, tmp_path / "a")
    transient = perf.run_process(
        [rscript, "--no-init-file", "-e",
         "x <- rep(1, 1e8); s <- sum(x); rm(x); invisible(gc()); Sys.sleep(0.2); invisible(s)"],
        perf._env(), 120, tmp_path / "b")
    del ballast
    assert small["returncode"] == transient["returncode"] == 0
    assert small["peak_rss_bytes"] < 400 * 2**20, small        # an empty R session, not the parent's 1 GiB
    assert transient["peak_rss_bytes"] > 700 * 2**20, transient   # the 800 MB peak, freed before exit
    assert transient["wall_seconds"] > 0.2


def test_performance_configuration_is_strict():
    cfg = load_performance(CONFIG)
    assert cfg["datasets"]["synth_10m"]["enabled"] is False          # optional stress test
    bad = copy.deepcopy(cfg)
    bad["repeats"]["default"] = 1
    bad["datasets"]["synth_10k"].pop("seed")
    bad["workflows"]["cohorts"]["outputs"]["demo_counts"]["ordred"] = False
    bad["iterations"] = 0
    with pytest.raises(SpecError) as e:
        validate_performance(bad)
    msg = "\n".join(e.value.errors)
    for expected in ("repeats.default: must be >= 2", "datasets.synth_10k.seed: required",
                     "demo_counts.ordred: unknown key", "iterations: must be >= 1"):
        assert expected in msg, msg


def test_equivalence_gate_marks_non_equivalent_timings_not_interpretable():
    cfg = load_performance(CONFIG)
    table = {"kind": "data.frame", "object_class": ["data.frame"], "columns": ["n"],
             "classes": {"n": ["integer"]}, "nrow": [1], "data": {"n": [5]}}
    other = copy.deepcopy(table)
    other["data"]["n"] = [6]
    run = {"native_r": [], "omopbridge": []}
    ok = perf._analyse("d", {"persons": 1}, "interop", run, {"native_r": {"x": table}, "omopbridge": {"x": table}},
                       cfg, {})
    assert ok["equivalence"]["interpretable"] and ok["equivalence"]["status"] == "exact"
    bad = perf._analyse("d", {"persons": 1}, "interop", run, {"native_r": {"x": table}, "omopbridge": {"x": other}},
                        cfg, {})
    assert not bad["equivalence"]["interpretable"] and bad["equivalence"]["status"] == "failed"
    missing = perf._analyse("d", {"persons": 1}, "interop", run, {"native_r": {"x": table}}, cfg, {})
    assert not missing["equivalence"]["interpretable"]
    assert perf._scalability([bad]) == []                           # never plotted when not interpretable


def _have_r_packages():
    from conftest import r_missing_packages   # broken R / failing loads raise (collection error)
    return not r_missing_packages(["omock", "CDMConnector", "duckdb", "dplyr", "dbplyr", "jsonlite"])


@pytest.mark.omop
@pytest.mark.skipif(not _have_r_packages(), reason="omock/CDMConnector/duckdb not installed in R")
def test_end_to_end_run_on_gibleed(tmp_path, monkeypatch):
    monkeypatch.setenv("OMOPBRIDGE_VALIDATION_DIR", str(tmp_path / "results"))
    report = perf.run(CONFIG, datasets=["gibleed"], workflows=["cohorts", "interop"], repeats=2, iterations=2,
                      do_generate=True, data=str(tmp_path / "data"), log=lambda *a: None)
    out = tmp_path / "results" / "performance" / report["run_id"]
    for f in ("config.json", "raw.json", "report.json", "report.md"):
        assert (out / f).exists(), f
    manifest = report["datasets"]["gibleed"]
    assert manifest["persons"] == 2694 and manifest["tables"]["person"]["rows"] == 2694
    assert len(manifest["file"]["sha256"]) == 64 and manifest["concepts"]["target_drug"]
    assert report["controls"]["repeats"] == {"gibleed": 2} and report["controls"]["iterations_per_process"] == 2
    raw = json.loads((out / "raw.json").read_text())
    assert len(raw) == 2 * 2 * 2 and not any("error" in r for r in raw)          # workflows x sides x repeats
    # alternating order: repetition 1 runs native R first, repetition 2 OMOPBridge first
    assert [r["side"] for r in raw[:4]] == ["native_r", "omopbridge", "omopbridge", "native_r"]
    assert [r["position"] for r in raw[:4]] == [0, 1, 0, 1]
    for r in report["results"]:
        assert r["equivalence"]["interpretable"], r["equivalence"]
        m = r["metrics"]
        assert m["process.wall_seconds"]["native_r"]["n"] == m["process.wall_seconds"]["omopbridge"]["n"] == 2
        assert m["step.collect.warm"]["native_r"]["n"] == 2 and "difference" in m["step.collect.warm"]
        assert m["step.convert_to_pandas.first"]["native_r"]["n"] == 0          # OMOPBridge-only cost
        if hasattr(os, "wait4"):
            assert m["process.peak_rss_mb"]["native_r"]["median"] > 50
    # the dataset copy is verified: a modified file is refused
    db = tmp_path / "data" / "gibleed.duckdb"
    with open(db, "ab") as f:
        f.write(b"x")
    with pytest.raises(ValueError, match="does not match its manifest"):
        perf.load_dataset("gibleed", tmp_path / "data")


def _fake_dataset(folder, name="synth_x", content=b"duckdb-bytes"):
    folder.mkdir(parents=True, exist_ok=True)
    db = folder / f"{name}.duckdb"
    db.write_bytes(content)
    manifest = {"name": name, "persons": 4, "tables": {"person": {"rows": 4}, "condition_occurrence": {"rows": 6},
                                                      "drug_exposure": {"rows": 2}},
                "file": {"bytes": len(content), "sha256": perf.sha256(db)}}
    (folder / f"{name}.json").write_text(json.dumps(manifest))
    return db


def test_datasets_transfer_between_machines_only_when_the_checksum_matches(tmp_path):
    src = _fake_dataset(tmp_path / "other_machine")
    cache = tmp_path / "cache"
    m = perf.import_dataset(src, cache)
    assert m["name"] == "synth_x" and (cache / "synth_x.duckdb").read_bytes() == b"duckdb-bytes"
    assert perf.verify_datasets(cache) == {"synth_x": "ok"}
    tampered = _fake_dataset(tmp_path / "tampered")
    tampered.write_bytes(b"duckdb-bytez")                     # same size, different content
    with pytest.raises(ValueError, match="does not match its manifest"):
        perf.import_dataset(tampered, tmp_path / "cache2")
    assert not (tmp_path / "cache2" / "synth_x.duckdb").exists()   # nothing copied
    renamed = tmp_path / "other_machine" / "synth_y.duckdb"
    shutil.copyfile(src, renamed)
    shutil.copyfile(src.with_suffix(".json"), renamed.with_suffix(".json"))
    with pytest.raises(ValueError, match="does not match the manifest's dataset name"):
        perf.import_dataset(renamed, tmp_path / "cache3")
    (cache / "synth_x.duckdb").write_bytes(b"changed!!!!!")
    assert perf.verify_datasets(cache)["synth_x"].startswith("FAILED")


def test_record_density_is_reported_per_person_and_per_table():
    d = perf.density({"persons": 4, "tables": {"person": {"rows": 4}, "condition_occurrence": {"rows": 6},
                                               "drug_exposure": {"rows": 2}, "concept": {"rows": 999}}})
    assert d["clinical_rows"] == 8 and d["records_per_person"] == 2.0        # vocabulary tables excluded
    assert d["per_table"] == {"condition_occurrence": 1.5, "drug_exposure": 0.5}


def _run_record(steps, phases, wall, in_process, epochs=True, fingerprints=None):
    rec = {"wall_seconds": wall, "peak_rss_bytes": None, "in_process_seconds": in_process,
           "phases": phases, "steps": steps, "spawn_epoch": 100.0, "exit_epoch": 100.0 + wall,
           "fingerprints": fingerprints, "sizes": {}}
    if epochs:
        rec.update(start_epoch=100.5, end_epoch=100.5 + in_process)
    return rec


def test_startup_is_separated_from_other_unmeasured_overhead():
    m = perf._aggregate([_run_record({"s": [1.0, 0.5]}, {"load": 0.25}, wall=3.0, in_process=2.0)])
    assert m["process.startup_seconds"] == [0.5]                    # spawn -> first measured instruction
    assert m["process.shutdown_seconds"] == [0.5]                   # results written -> exit
    assert m["process.unaccounted_in_process_seconds"] == [0.25]    # 2.0 - (0.25 + 1.0 + 0.5)
    assert "process.outside_measured_seconds" not in m
    old = perf._aggregate([_run_record({"s": [1.0]}, {}, wall=3.0, in_process=2.0, epochs=False)])
    assert old["process.outside_measured_seconds"] == [1.0] and "process.startup_seconds" not in old


def test_repetition_consistency_detects_a_changed_output():
    cfg = load_performance(CONFIG)
    same = {"x": "abc", "y": "def"}
    runs = {"native_r": [_run_record({}, {}, 1, 1, fingerprints=same), _run_record({}, {}, 1, 1, fingerprints=same)],
            "omopbridge": [_run_record({}, {}, 1, 1, fingerprints=same),
                           _run_record({}, {}, 1, 1, fingerprints={"x": "abc", "y": "CHANGED"})]}
    res = perf._analyse("d", {"persons": 1}, "interop", runs, {}, cfg, {})
    c = res["equivalence"]["repetition_consistency"]
    assert c["native_r"]["status"] == "consistent"
    assert c["omopbridge"] == {"status": "inconsistent", "repeats": 2, "differing_outputs": ["y"]}
    legacy = perf._analyse("d", {"persons": 1}, "interop", {"native_r": [_run_record({}, {}, 1, 1)],
                                                            "omopbridge": []}, {}, cfg, {})
    assert legacy["equivalence"]["repetition_consistency"]["native_r"]["status"] == "not recorded"


def test_scalability_never_mixes_record_densities():
    def res(d, persons, t):
        return {"dataset": d, "persons": persons, "workflow": "w", "equivalence": {"interpretable": True},
                "metrics": {"step.s.warm": {"native_r": {"median": t}, "omopbridge": {"median": t}}}}
    results = [res("dense", 2694, 50.0), res("s10k", 10_000, 1.0), res("s100k", 100_000, 10.0),
               res("s1m", 1_000_000, 100.0)]
    rows = perf._scalability(results, {"dense": 80.5, "s10k": 4.05, "s100k": 4.05, "s1m": 4.06})
    sparse = [r for r in rows if r["side"] == "native_r" and "s1m" in r["datasets"]][0]
    assert sorted(sparse["datasets"]) == ["s100k", "s10k", "s1m"]
    assert sparse["loglog_slope"] == pytest.approx(1.0)                # the dense point is excluded
    assert not any("dense" in r["datasets"] and len(r["datasets"]) > 1 for r in rows)
