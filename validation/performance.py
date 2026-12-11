"""Phase 5E performance and scalability benchmarks: native R versus OMOPBridge.

    python -m validation.performance                    # datasets enabled in perf.json
    python -m validation.performance --datasets gibleed,synth_10k --repeats 5
    python -m validation.performance --generate         # build missing datasets first
    python -m validation.performance --quick            # GiBleed, 2 repeats, 2 iterations

Every repetition runs each side in a fresh process (``Rscript reference.R`` and
``python bridge.py``) on a fresh copy of the same DuckDB file, alternating which side
runs first. Each process times its own phases and steps (steps are repeated
``iterations`` times: iteration 1 is the first call in a cold process, the rest are
warm-session calls). The parent records process wall time and peak RSS. The first
repetition also records each workflow's outputs, which are compared with
``validation.compare`` under the existing rules before any timing is interpreted.

Nothing here is imported by ``omopbridge``. See docs/archive/phase5-plan.md (5E) and ADR 0010.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import math
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import compare as cmp
from . import spec as spec_schema
from omopbridge.environment import redact

from .runner import ROOT, _git_commit, results_root

PERF = Path(__file__).resolve().parent / "perf"
WORKFLOWS = PERF / "workflows"
R_PERF = Path(__file__).resolve().parent / "R" / "omb_perf.R"
R_VALIDATION = Path(__file__).resolve().parent / "R" / "omb_validation.R"

# -- statistics -----------------------------------------------------------------------------


def summarise(values: Sequence[float]) -> Dict[str, Any]:
    """n, median, quartiles, IQR, min, max, mean, SD and coefficient of variation."""
    v = sorted(float(x) for x in values if x is not None)
    if not v:
        return {"n": 0}
    q1, med, q3 = (statistics.quantiles(v, n=4, method="inclusive") if len(v) > 1 else (v[0], v[0], v[0]))
    mean = statistics.fmean(v)
    sd = statistics.stdev(v) if len(v) > 1 else 0.0
    return {"n": len(v), "median": med, "q1": q1, "q3": q3, "iqr": q3 - q1, "min": v[0], "max": v[-1],
            "mean": mean, "sd": sd, "cv": (sd / mean) if mean else None}


def median_difference(bridge: Sequence[float], native: Sequence[float], *, resamples: int = 2000,
                      seed: int = 0, level: float = 0.95) -> Dict[str, Any]:
    """OMOPBridge minus native R: difference of medians, with a percentile bootstrap
    interval that resamples the independent processes of each side separately.
    ``distinguishable`` is true only when the interval excludes 0."""
    b, n = [float(x) for x in bridge if x is not None], [float(x) for x in native if x is not None]
    if len(b) < 2 or len(n) < 2:
        return {"difference": None, "ci": None, "ratio": None, "distinguishable": False,
                "note": "fewer than 2 runs on a side"}
    rng = random.Random(seed)
    diffs = sorted(statistics.median(rng.choices(b, k=len(b))) - statistics.median(rng.choices(n, k=len(n)))
                   for _ in range(resamples))
    lo, hi = diffs[int((1 - level) / 2 * resamples)], diffs[int((1 + level) / 2 * resamples) - 1]
    mb, mn = statistics.median(b), statistics.median(n)
    return {"difference": mb - mn, "ci": [lo, hi], "level": level, "ratio": (mb / mn) if mn else None,
            "distinguishable": lo > 0 or hi < 0}


def loglog_slope(points: Sequence[Sequence[float]]) -> Optional[float]:
    """Least-squares slope of log(time) on log(persons): ~1 is linear scaling."""
    pts = [(math.log(x), math.log(y)) for x, y in points if x and y and x > 0 and y > 0]
    if len(pts) < 3:
        return None
    mx, my = statistics.fmean(p[0] for p in pts), statistics.fmean(p[1] for p in pts)
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    return sum((p[0] - mx) * (p[1] - my) for p in pts) / sxx if sxx else None


# -- metric categories (how each measurement is reported) -------------------------------------

def category(metric: str) -> str:
    name = metric.split(".", 1)[1] if "." in metric else metric
    name = name.rsplit(".", 1)[0]
    if metric in ("process.wall_seconds", "process.peak_rss_mb"):
        return "process_totals"
    if metric in ("process.shutdown_seconds", "process.unaccounted_in_process_seconds",
                  "process.outside_measured_seconds"):
        return "unmeasured_process_overhead"
    if metric == "process.startup_seconds" or name in ("runtime_init", "load_packages", "connect"):
        return "startup_and_loading"
    if name.startswith("convert"):
        return "conversion"
    if name == "collect":
        return "collection"
    if name in ("call_overhead_1000",):
        return "interoperability_micro"
    if name in ("lazy_sql_build",):
        return "query_building"
    return "analytical_database"


# -- processes --------------------------------------------------------------------------------

# Linux carries the old memory image's high-water mark into a process across execve, and
# Python's subprocess starts children with vfork, so a child's ru_maxrss would include the
# *parent's* peak (here, the pytest or runner process). On Linux the measured command is
# therefore started by a minimal launcher (python -I -S), which collects the command's own
# rusage with wait4 and reports it: the command inherits at most the launcher's few MB, and
# ru_maxrss is the kernel's high-water mark (max of that small inherited value and the
# command's own peak), so short-lived peaks are included and real peaks are never understated.
_LAUNCHER = r"""
import json, os, sys, time
out, cmd = sys.argv[1], sys.argv[2:]
t0 = time.perf_counter()
pid = os.posix_spawnp(cmd[0], cmd, os.environ)
_, status, usage = os.wait4(pid, 0)
wall = time.perf_counter() - t0
with open(out, "w") as fh:
    json.dump({"maxrss_kib": usage.ru_maxrss, "status": status, "wall_seconds": wall}, fh)
sys.exit(os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else status >> 8)
"""


def run_process(cmd: Sequence[str], env: Dict[str, str], timeout: float, log: Path) -> Dict[str, Any]:
    """Run one fresh process; return wall time, peak RSS (bytes) and exit code.

    Peak RSS is the kernel's high-water mark (``ru_maxrss`` from ``wait4``) for the measured
    process itself; it covers the R interpreter that Rscript execs. macOS: measured directly.
    Linux: through a minimal launcher, because Linux would otherwise attribute the parent's
    peak to the child (see the comment above ``_LAUNCHER``); the launcher's own footprint
    (a few MB) is a floor that only matters for commands smaller than it. On native Windows
    the venv ``python.exe`` and ``Rscript.exe`` are launchers that start the real interpreter
    as a child, so memory is reported as not measured (use WSL2 for memory results)."""
    linux = sys.platform.startswith("linux")
    with open(log, "w") as fh, tempfile.TemporaryDirectory(prefix="omb-peak-") as tmp:
        report = Path(tmp) / "rusage.json"
        argv = ([sys.executable, "-I", "-S", "-c", _LAUNCHER, str(report), *cmd] if linux else list(cmd))
        spawn_epoch = time.time()
        t0 = time.perf_counter()
        proc = subprocess.Popen(argv, stdout=fh, stderr=subprocess.STDOUT, env=env, cwd=str(ROOT),
                                start_new_session=os.name == "posix")
        def _kill() -> None:                       # the whole group: launcher and measured process
            try:
                os.killpg(proc.pid, 9)
            except (ProcessLookupError, PermissionError, AttributeError):
                proc.kill()
        timer = threading.Timer(timeout, _kill)
        timer.start()
        try:
            if hasattr(os, "wait4"):
                _, status, usage = os.wait4(proc.pid, 0)
                proc.returncode = os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") \
                    else (status >> 8)
                launcher_wall = None
                if linux:
                    try:
                        rec = json.loads(report.read_text())
                        peak, launcher_wall = rec["maxrss_kib"] * 1024, rec["wall_seconds"]
                    except (OSError, ValueError, KeyError):
                        peak = None                # killed before reporting (timeout)
                else:
                    unit = 1 if sys.platform == "darwin" else 1024   # macOS reports bytes
                    peak = usage.ru_maxrss * unit
            else:
                proc.wait()
                peak = None
        finally:
            timer.cancel()
        wall = time.perf_counter() - t0
        if hasattr(os, "wait4") and linux and launcher_wall is not None:
            wall = launcher_wall                   # the command itself, without launcher start-up
        exit_epoch = time.time()
    return {"returncode": proc.returncode, "wall_seconds": wall, "peak_rss_bytes": peak,
            "spawn_epoch": spawn_epoch, "exit_epoch": exit_epoch}


def _env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("R_") or k in ("R_LIBS_USER",)}
    env.update(OMB_PERF_R=str(R_PERF), OMB_VALIDATION_R=str(R_VALIDATION), TZ="UTC", LC_ALL="C",
               PYTHONPATH=os.pathsep.join([str(ROOT)] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]))
    return env


# -- datasets ---------------------------------------------------------------------------------

def data_dir(override: Optional[str] = None) -> Path:
    d = Path(override or os.environ.get("OMOPBRIDGE_PERF_DATA") or Path.home() / ".cache" / "omopbridge" / "perf")
    d.mkdir(parents=True, exist_ok=True)
    return d


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def generate(name: str, cfg: Dict[str, Any], folder: Path, log: Path) -> Dict[str, Any]:
    db, manifest = folder / f"{name}.duckdb", folder / f"{name}.json"
    cmd = [shutil.which("Rscript") or "Rscript", "--no-init-file", str(PERF / "generate.R"), name,
           str(cfg.get("persons", 0)), str(cfg.get("chunk_size", 1_000_000)), str(cfg.get("seed", 0)),
           str(db), str(manifest)]
    rpp = cfg.get("records_per_person")
    if rpp:
        cmd += [str(rpp["condition"]), str(rpp["drug"]), str(rpp["measurement"])]
    res = run_process(cmd, _env(), float(cfg.get("timeout_seconds", 6 * 3600)), log)
    if res["returncode"] != 0:
        raise RuntimeError(f"dataset generation failed for {name}; see {log}")
    m = json.loads(manifest.read_text())
    m["file"].update(sha256=sha256(db), path=db.name)
    m["generation_peak_rss_bytes"] = res["peak_rss_bytes"]
    manifest.write_text(json.dumps(m, indent=2))
    return m


CLINICAL_TABLES = ("condition_occurrence", "drug_exposure", "measurement", "procedure_occurrence",
                   "observation", "visit_occurrence", "device_exposure", "death")


def density(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Clinical record density: records per person, overall and per clinical table."""
    persons = manifest.get("persons") or 0
    rows = {t: manifest["tables"][t]["rows"] for t in CLINICAL_TABLES if t in manifest.get("tables", {})}
    total = sum(rows.values())
    return {"clinical_rows": total, "persons": persons,
            "records_per_person": (total / persons) if persons else None,
            "per_table": {t: (n / persons if persons else None) for t, n in rows.items() if n}}


def load_dataset(name: str, folder: Path) -> Dict[str, Any]:
    db, manifest = folder / f"{name}.duckdb", folder / f"{name}.json"
    if not db.exists() or not manifest.exists():
        raise FileNotFoundError(f"dataset {name!r} not found in {folder}: run with --generate")
    m = json.loads(manifest.read_text())
    if db.stat().st_size != m["file"]["bytes"] or sha256(db) != m["file"]["sha256"]:
        raise ValueError(f"dataset {name!r}: {db} does not match its manifest (size or sha256)")
    return m


def import_dataset(source_db: Path, folder: Path) -> Dict[str, Any]:
    """Copy a dataset generated elsewhere (``<name>.duckdb`` plus its ``<name>.json``
    manifest) into the cache, after verifying its size and sha256 against the manifest.
    Nothing is copied if the check fails, so the same dataset can move between machines
    and still be proven identical."""
    source_db = Path(source_db)
    manifest_src = source_db.with_suffix(".json")
    if not manifest_src.exists():
        raise FileNotFoundError(f"{manifest_src} not found: a dataset is imported with its manifest")
    m = json.loads(manifest_src.read_text())
    name = m["name"]
    if source_db.stem != name:
        raise ValueError(f"{source_db.name} does not match the manifest's dataset name {name!r}")
    size, digest = source_db.stat().st_size, sha256(source_db)
    if size != m["file"]["bytes"] or digest != m["file"]["sha256"]:
        raise ValueError(f"{source_db} does not match its manifest (size {size} vs {m['file']['bytes']}, "
                         f"sha256 {digest[:12]}... vs {str(m['file'].get('sha256'))[:12]}...): not imported")
    folder.mkdir(parents=True, exist_ok=True)
    if source_db.resolve() != (folder / source_db.name).resolve():
        shutil.copyfile(source_db, folder / source_db.name)
        shutil.copyfile(manifest_src, folder / manifest_src.name)
    return load_dataset(name, folder)   # verifies the copy again


def verify_datasets(folder: Path) -> Dict[str, str]:
    """Re-check every cached dataset against its manifest: name -> 'ok' or the problem."""
    out = {}
    for manifest in sorted(folder.glob("*.json")):
        try:
            m = json.loads(manifest.read_text())
            if "tables" not in m or "file" not in m:
                continue
            load_dataset(m["name"], folder)
            out[m["name"]] = "ok"
        except Exception as exc:  # report every dataset, do not stop at the first problem
            out[manifest.stem] = f"FAILED: {exc}"
    return out


# -- one benchmark run --------------------------------------------------------------------------

def _aggregate(raw: List[Dict[str, Any]]) -> Dict[str, List[float]]:
    """Per-process values for every metric (the process is the unit of replication)."""
    out: Dict[str, List[float]] = {}

    def add(k: str, v: Any) -> None:
        if v is not None:
            out.setdefault(k, []).append(float(v))
    for m in raw:
        add("process.wall_seconds", m["wall_seconds"])
        add("process.peak_rss_mb", None if m["peak_rss_bytes"] is None else m["peak_rss_bytes"] / 2**20)
        if m.get("start_epoch") is not None and m.get("end_epoch") is not None:
            # spawn -> first measured instruction (interpreter start, script parsing, imports
            # before the recorder), and results written -> process exit (teardown)
            add("process.startup_seconds", m["start_epoch"] - m["spawn_epoch"])
            add("process.shutdown_seconds", m["exit_epoch"] - m["end_epoch"])
            measured = sum(m["phases"].values()) + sum(sum(v) if isinstance(v, list) else v
                                                        for v in m["steps"].values())
            add("process.unaccounted_in_process_seconds", m["in_process_seconds"] - measured)
        else:  # older recorders: startup and shutdown cannot be separated
            add("process.outside_measured_seconds", m["wall_seconds"] - m["in_process_seconds"])
        for k, v in m["phases"].items():
            add(f"phase.{k}", v)
        for k, v in m["steps"].items():
            v = v if isinstance(v, list) else [v]
            add(f"step.{k}.first", v[0])
            if len(v) > 1:
                add(f"step.{k}.warm", statistics.median(v[1:]))
    return out


def run(config_path: Path = PERF / "perf.json", *, datasets: Optional[List[str]] = None,
        workflows: Optional[List[str]] = None, repeats: Optional[int] = None,
        iterations: Optional[int] = None, do_generate: bool = False, data: Optional[str] = None,
        run_id: Optional[str] = None, log=print) -> Dict[str, Any]:
    cfg = spec_schema.load_performance(config_path)
    fingerprint = source_fingerprint()    # the source tree as the run starts (not when it ends)
    folder = data_dir(data)
    names = datasets or [k for k, v in cfg["datasets"].items() if v.get("enabled", True)]
    wfs = workflows or list(cfg["workflows"])
    unknown = [d for d in names if d not in cfg["datasets"]] + [w for w in wfs if w not in cfg["workflows"]]
    if unknown:
        raise ValueError(f"not in {config_path.name}: {unknown}")
    run_id = run_id or datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
    out = results_root() / "performance" / run_id
    (out / "logs").mkdir(parents=True, exist_ok=True)
    iters = iterations or int(cfg["iterations"])
    boot = cfg.get("bootstrap", {})
    manifests, raw, results = {}, [], []
    for d in names:
        dcfg = cfg["datasets"][d]
        if not ((folder / f"{d}.duckdb").exists() and (folder / f"{d}.json").exists()):
            if not do_generate:
                raise FileNotFoundError(f"dataset {d!r} is not generated in {folder}: use --generate")
            log(f"generating {d} ...")
            generate(d, dcfg, folder, out / "logs" / f"generate_{d}.log")
        manifests[d] = load_dataset(d, folder)
    scratch = Path(tempfile.mkdtemp(prefix="omb_perf_", dir=str(folder)))
    try:
        for d in names:
            m = manifests[d]
            reps = repeats or int(cfg["repeats"].get(d, cfg["repeats"]["default"]))
            for wf in wfs:
                per_side: Dict[str, List[Dict[str, Any]]] = {"native_r": [], "omopbridge": []}
                outputs: Dict[str, Any] = {}
                for rep in range(1, reps + 1):
                    order = ["native_r", "omopbridge"] if rep % 2 else ["omopbridge", "native_r"]
                    for pos, side in enumerate(order):
                        db = scratch / f"{d}_{wf}_{side}_{rep}.duckdb"
                        shutil.copyfile(folder / f"{d}.duckdb", db)        # outside the timing
                        params = {"dataset": d, "database": str(db), "threads": int(cfg["threads"]),
                                  "iterations": iters, "record_outputs": rep == 1, "concepts": m["concepts"],
                                  "persons": m["persons"]}
                        pfile, rfile = scratch / "params.json", scratch / f"result_{side}.json"
                        pfile.write_text(json.dumps(params))
                        if rfile.exists():
                            rfile.unlink()
                        script = WORKFLOWS / wf / ("reference.R" if side == "native_r" else "bridge.py")
                        cmd = ([shutil.which("Rscript") or "Rscript", "--no-init-file", str(script)]
                               if side == "native_r" else [sys.executable, str(script)]) + [str(pfile), str(rfile)]
                        proc = run_process(cmd, _env(), float(cfg["timeout_seconds"]),
                                           out / "logs" / f"{d}_{wf}_{side}_{rep}.log")
                        db.unlink(missing_ok=True)
                        rec = {"dataset": d, "workflow": wf, "side": side, "repeat": rep, "position": pos, **proc}
                        if proc["returncode"] != 0 or not rfile.exists():
                            rec["error"] = f"exit code {proc['returncode']}; see logs/{d}_{wf}_{side}_{rep}.log"
                            raw.append(rec)
                            log(f"  {d} {wf} {side} rep {rep}: FAILED ({rec['error']})")
                            continue
                        child = json.loads(rfile.read_text())
                        if rep == 1:
                            outputs[side] = child.pop("outputs")
                        else:
                            child.pop("outputs", None)
                        rec.update({k: child[k] for k in ("phases", "steps", "sizes", "in_process_seconds",
                                                          "environment")})
                        rec.update({k: child.get(k) for k in ("start_epoch", "end_epoch", "fingerprints")})
                        raw.append(rec)
                        per_side[side].append(rec)
                    log(f"  {d} {wf} rep {rep}/{reps} done")
                results.append(_analyse(d, m, wf, per_side, outputs, cfg, boot))
                log(f"{d} {wf}: equivalence {results[-1]['equivalence']['status']}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    used = {d: repeats or int(cfg["repeats"].get(d, cfg["repeats"]["default"])) for d in names}
    report = _report(run_id, cfg, config_path, manifests, results, names, wfs, iters, used)
    report["source_fingerprint"] = dict(fingerprint, taken="at run start")
    (out / "config.json").write_text(redact(json.dumps(cfg, indent=2)))   # 5F: no credentials
    (out / "raw.json").write_text(redact(json.dumps(raw, indent=1)))
    (out / "report.json").write_text(redact(json.dumps(report, indent=2)))
    (out / "report.md").write_text(redact(markdown(report)))
    (results_root() / "performance" / "latest.json").write_text(json.dumps(
        {"run_id": run_id, "report": f"{run_id}/report.json"}, indent=2))   # relative: portable
    return report


def _analyse(d: str, m: Dict[str, Any], wf: str, per_side: Dict[str, List[Dict[str, Any]]],
             outputs: Dict[str, Any], cfg: Dict[str, Any], boot: Dict[str, Any]) -> Dict[str, Any]:
    wcfg = cfg["workflows"][wf]
    if set(outputs) == {"native_r", "omopbridge"}:
        res = cmp.compare_outputs(outputs["omopbridge"], outputs["native_r"],
                                  {"default_tolerance": cfg.get("default_tolerance", {}),
                                   "results": wcfg.get("outputs", {})})
        status = cmp.overall_status(res)
        eq = {"status": status, "results": [r.to_dict() for r in res],
              "interpretable": status in (cmp.EXACT, cmp.EQUIVALENT)}
    else:
        eq = {"status": "missing", "results": [], "interpretable": False,
              "note": "a side failed before recording outputs"}
    consistency = {}
    for side, runs in per_side.items():
        fps = [r.get("fingerprints") for r in runs]
        if not runs or any(f is None for f in fps):
            consistency[side] = {"status": "not recorded", "repeats": len(runs)}
            continue
        ref = fps[0]
        bad = sorted({k for f in fps[1:] for k in set(f) | set(ref) if f.get(k) != ref.get(k)})
        consistency[side] = {"status": "consistent" if not bad else "inconsistent", "repeats": len(runs),
                             "differing_outputs": bad}
    eq["repetition_consistency"] = consistency
    native, bridge = _aggregate(per_side["native_r"]), _aggregate(per_side["omopbridge"])
    metrics = {}
    for k in sorted(set(native) | set(bridge)):
        entry = {"category": category(k), "native_r": summarise(native.get(k, [])),
                 "omopbridge": summarise(bridge.get(k, []))}
        if k in native and k in bridge:
            entry["difference"] = median_difference(bridge[k], native[k], resamples=int(boot.get("resamples", 2000)),
                                                    seed=int(boot.get("seed", 0)))
        metrics[k] = entry
    sizes = {}
    for side, runs in per_side.items():
        if runs:
            sizes[side] = runs[0]["sizes"]
    return {"dataset": d, "persons": m["persons"], "workflow": wf, "runs": {s: len(r) for s, r in per_side.items()},
            "equivalence": eq, "metrics": metrics, "sizes": sizes}


def _scalability(results: List[Dict[str, Any]],
                 densities: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
    """Median warm step time (and peak RSS) by population size, per workflow and side.

    Population size is only comparable at the same clinical record density. Datasets
    are therefore grouped by density (records per person, within 10%), and points and
    log-log slopes are computed within each group. GiBleed (about 80 records per
    person) is never mixed with the sparse synthetic datasets (about 4 per person)."""
    densities = densities or {}
    groups: List[List[str]] = []
    for d in sorted({r["dataset"] for r in results}, key=lambda d: densities.get(d) or 0):
        rpp = densities.get(d)
        for g in groups:
            ref = densities.get(g[0])
            if rpp and ref and abs(rpp - ref) <= 0.1 * ref:
                g.append(d)
                break
        else:
            groups.append([d])
    rows = []
    keys = {(r["workflow"], k) for r in results for k in r["metrics"]
            if k.startswith("step.") and k.endswith(".warm") or k == "process.peak_rss_mb"}
    for group in groups:
        rpp = densities.get(group[0])
        for wf, k in sorted(keys):
            for side in ("native_r", "omopbridge"):
                pts = [(r["persons"], r["metrics"][k][side].get("median")) for r in results
                       if r["dataset"] in group and r["workflow"] == wf and k in r["metrics"]
                       and r["equivalence"]["interpretable"]]
                pts = sorted(p for p in pts if p[1] is not None)
                if len(pts) >= 2:
                    rows.append({"workflow": wf, "metric": k, "side": side, "datasets": group,
                                 "records_per_person": rpp, "points": pts, "loglog_slope": loglog_slope(pts)})
    return rows


def refresh_report(run_dir: Path) -> Dict[str, Any]:
    """Recompute the derived sections (density, scalability, report.md) of a stored run
    from its own results. Raw measurements (raw.json) are never modified."""
    path = Path(run_dir) / "report.json"
    report = json.loads(path.read_text())
    for name, m in report["datasets"].items():
        m["density"] = density(m)
    dens = {n: m["density"]["records_per_person"] for n, m in report["datasets"].items()}
    report["scalability"] = _scalability(report["results"], dens)
    report.setdefault("refreshed", []).append(datetime.datetime.now().isoformat(timespec="seconds"))
    path.write_text(redact(json.dumps(report, indent=2)))
    (Path(run_dir) / "report.md").write_text(redact(markdown(report)))
    return report


def _report(run_id, cfg, config_path, manifests, results, names, wfs, iters, used) -> Dict[str, Any]:
    from .bridge import environment as bridge_env
    try:
        env = bridge_env()
    except Exception as exc:  # pragma: no cover - environment capture must never fail a run
        env = {"error": str(exc)}
    return {
        "report_version": 1, "run_id": run_id, "config": str(config_path.relative_to(ROOT)),
        "datasets": {d: dict(manifests[d], density=density(manifests[d])) for d in names}, "workflows": wfs,
        "controls": {
            "repeats": used,                      # fresh processes per side actually run
            "iterations_per_process": iters, "duckdb_threads": int(cfg["threads"]),
            "order": "alternating per repetition (odd: native R first; even: OMOPBridge first)",
            "process": "each repetition is a fresh process per side on a fresh copy of the dataset file",
            "cache": ("OS page cache warm (the dataset file is copied immediately before each run); "
                      "DuckDB buffer cache cold at process start; cold-OS-cache runs were not performed"),
            "timing": ("in-process: R Sys.time / Python time.perf_counter around each phase and step; "
                       "process wall time and peak RSS from os.wait4 in the parent"),
            "unit_of_replication": "process (warm = median of iterations 2..n within each process)",
            "tz": "UTC", "locale": "C",
        },
        "host": {"os": platform.platform(), "machine": platform.machine(), "processor": platform.processor(),
                 "cpu_count": os.cpu_count(), "memory_bytes": _memory_bytes(), "python": platform.python_version()},
        "environment": env, "omopbridge_commit": _git_commit(), "source_fingerprint": source_fingerprint(),
        "results": results,
        "scalability": _scalability(results, {d: density(manifests[d])["records_per_person"] for d in names}),
    }


def source_fingerprint() -> Dict[str, Any]:
    """sha256 over the files of omopbridge/ and validation/ (paths and contents), so a
    measurement can be tied to the exact source tree that produced it, committed or not."""
    h, n = hashlib.sha256(), 0
    files = sorted(p for top in ("omopbridge", "validation") for p in (ROOT / top).rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc")
    for p in files:
        h.update(str(p.relative_to(ROOT)).encode() + b"\0")
        h.update(p.read_bytes())
        n += 1
    return {"sha256": h.hexdigest(), "files": n, "scope": "omopbridge/ and validation/"}


def _memory_bytes() -> Optional[int]:
    try:
        if sys.platform == "darwin":
            return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout)
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except Exception:
        return None


def markdown(report: Dict[str, Any]) -> str:
    fmt = lambda x: "–" if x is None else (f"{x:.3g}" if isinstance(x, float) else str(x))  # noqa: E731
    lines = [f"# OMOPBridge performance run {report['run_id']}", "",
             "Equivalence is checked first; timings of a workflow whose outputs are not equivalent "
             "are not interpretable. Differences are OMOPBridge minus native R; 'distinguishable' "
             "means the bootstrap 95% interval excludes 0.", ""]
    for r in report["results"]:
        lines += [f"## {r['dataset']} ({r['persons']} persons) — {r['workflow']}: equivalence "
                  f"{r['equivalence']['status']}", "",
                  "| Metric | Category | Native R median (IQR) | OMOPBridge median (IQR) | Difference [95% CI] |",
                  "|---|---|---|---|---|"]
        for k, v in r["metrics"].items():
            nr, ob, df = v["native_r"], v["omopbridge"], v.get("difference") or {}
            lines.append(f"| {k} | {v['category']} | {fmt(nr.get('median'))} ({fmt(nr.get('iqr'))}) | "
                         f"{fmt(ob.get('median'))} ({fmt(ob.get('iqr'))}) | {fmt(df.get('difference'))} "
                         f"{'[' + ', '.join(fmt(c) for c in df['ci']) + ']' if df.get('ci') else ''}"
                         f"{' *' if df.get('distinguishable') else ''} |")
        lines.append("")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", default=str(PERF / "perf.json"))
    ap.add_argument("--datasets", help="comma-separated dataset names (default: enabled in config)")
    ap.add_argument("--workflows", help="comma-separated workflow names (default: all)")
    ap.add_argument("--repeats", type=int, help="fresh processes per side (overrides config)")
    ap.add_argument("--iterations", type=int, help="step iterations per process (overrides config)")
    ap.add_argument("--generate", action="store_true", help="generate missing datasets first")
    ap.add_argument("--generate-only", action="store_true", help="only generate the datasets")
    ap.add_argument("--data-dir", help="dataset cache folder (default $OMOPBRIDGE_PERF_DATA or ~/.cache/omopbridge/perf)")
    ap.add_argument("--quick", action="store_true", help="GiBleed only, 2 repeats, 2 iterations")
    ap.add_argument("--import-dataset", metavar="PATH.duckdb", action="append",
                    help="copy a dataset generated elsewhere (with its .json manifest) into the cache after "
                         "verifying its sha256; repeatable")
    ap.add_argument("--verify-datasets", action="store_true", help="re-check every cached dataset's sha256")
    ap.add_argument("--refresh-report", metavar="RUN_ID",
                    help="recompute derived sections of a stored run (raw measurements unchanged)")
    a = ap.parse_args(argv)
    if a.refresh_report:
        refresh_report(results_root() / "performance" / a.refresh_report)
        print(f"refreshed {a.refresh_report}")
        return 0
    split = lambda s: [x.strip() for x in s.split(",") if x.strip()] if s else None  # noqa: E731
    if a.import_dataset or a.verify_datasets:
        folder = data_dir(a.data_dir)
        for src in a.import_dataset or []:
            m = import_dataset(Path(src), folder)
            print(f"imported {m['name']}: {m['persons']} persons, sha256 {m['file']['sha256'][:16]}... verified")
        if a.verify_datasets:
            res = verify_datasets(folder)
            for name, status in res.items():
                print(f"{name}: {status}")
            return 1 if any(v != "ok" for v in res.values()) else 0
        return 0
    if a.generate_only:
        cfg = spec_schema.load_performance(Path(a.config))
        folder = data_dir(a.data_dir)
        for d in split(a.datasets) or [k for k, v in cfg["datasets"].items() if v.get("enabled", True)]:
            if (folder / f"{d}.json").exists():
                print(f"{d}: already generated ({folder})")
                continue
            m = generate(d, cfg["datasets"][d], folder, folder / f"generate_{d}.log")
            print(f"{d}: {m['persons']} persons, {m['file']['bytes'] / 2**20:.1f} MB, "
                  f"{m['generation_seconds']:.0f} s")
        return 0
    if a.quick:
        a.datasets, a.repeats, a.iterations = a.datasets or "gibleed", a.repeats or 2, a.iterations or 2
    report = run(Path(a.config), datasets=split(a.datasets), workflows=split(a.workflows), repeats=a.repeats,
                 iterations=a.iterations, do_generate=a.generate, data=a.data_dir)
    bad = [f"{r['dataset']}/{r['workflow']}" for r in report["results"] if not r["equivalence"]["interpretable"]]
    print(f"performance run {report['run_id']}: {len(report['results'])} dataset x workflow results; "
          f"not interpretable: {bad or 'none'} -> {results_root() / 'performance' / report['run_id']}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
