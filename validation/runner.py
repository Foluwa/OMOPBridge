"""Run a benchmark: native R reference and OMOPBridge in independent processes, then compare.

A benchmark is a directory with three files:

* ``spec.json``: name, package(s), parameters, optional dataset, time zone and locale,
  and per-result comparison settings (``ordered``, a justified ``tolerance``);
* ``reference.R``: native R. It sources ``$OMB_VALIDATION_R``, reads ``omb_params()``,
  calls ``omb_record()`` for each output and ends with ``omb_write()``;
* ``bridge.py``: the same calls through OMOPBridge. It uses ``Recorder.from_argv()``,
  ``rec.record()`` and ``rec.write()``.

Each side runs in a fresh process with the same TZ, locale and parameters, and builds
its own database. The runner verifies the dataset, keeps both outputs, and writes
``report.json`` and ``report.md`` to ``validation-results/<benchmark>/<run-id>/``.
The raw outputs can later be removed with ``--prune``; the reports keep the evidence.
"""
from __future__ import annotations

import datetime
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from omopbridge.environment import redact

from . import compare as cmp
from . import spec as spec_schema
from . import datasets

ROOT = Path(__file__).resolve().parents[1]
BENCHMARKS = Path(__file__).resolve().parent / "benchmarks"
R_HELPERS = Path(__file__).resolve().parent / "R" / "omb_validation.R"


def results_root() -> Path:
    return Path(os.environ.get("OMOPBRIDGE_VALIDATION_DIR", ROOT / "validation-results"))


def load_spec(benchmark: str) -> Dict[str, Any]:
    path = Path(benchmark)
    folder = path if path.is_dir() else BENCHMARKS / benchmark
    spec = spec_schema.load(folder / "spec.json")   # strict: raises SpecError before anything runs
    spec["_folder"] = str(folder)
    return spec


def _git_commit() -> Optional[str]:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ROOT), capture_output=True,
                             text=True, timeout=10)
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=str(ROOT),
                               capture_output=True, text=True, timeout=10).stdout.strip()
        return out.stdout.strip() + ("+uncommitted" if dirty else "") if out.returncode == 0 else None
    except Exception:
        return None


def _run(cmd: List[str], env: Dict[str, str], log: Path, timeout: float) -> float:
    start = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(ROOT),
                          timeout=timeout)
    elapsed = time.perf_counter() - start
    from omopbridge.environment import redact
    log.write_text(redact(proc.stdout + "\n--- stderr ---\n" + proc.stderr))
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed (exit {proc.returncode}); log: {log}\n"
                           + redact(proc.stderr[-2000:]))
    return elapsed


def run(benchmark: str, *, timeout: float = 3600.0, run_id: Optional[str] = None,
        execution: str = "embedded") -> Dict[str, Any]:
    """Run one benchmark end to end and return its report (also written to disk).

    ``execution="rsession"`` runs the same, unmodified ``bridge.py`` with OMOPBridge
    executing in an :class:`omopbridge.RSession` (see ``validation/rsession_bridge.py``)."""
    if execution not in ("embedded", "rsession"):
        raise ValueError("execution must be 'embedded' or 'rsession'")
    spec = load_spec(benchmark)
    folder = Path(spec["_folder"])
    run_id = run_id or datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
    run_id = run_id if execution == "embedded" else f"{run_id}-rsession"
    out = results_root() / spec["name"] / run_id
    out.mkdir(parents=True, exist_ok=True)
    dataset = None
    if spec.get("dataset"):
        dataset = datasets.verify(spec["dataset"])
    params = dict(spec.get("parameters", {}))
    (out / "params.json").write_text(json.dumps(params, indent=2))
    env = {k: v for k, v in os.environ.items() if not k.startswith("R_") or k in ("R_LIBS_USER",)}
    env.update(TZ=spec.get("tz", "UTC"), LC_ALL=spec.get("locale", "C"), LANG=spec.get("locale", "C"),
               OMB_VALIDATION_R=str(R_HELPERS), RPY2_CFFI_MODE=env.get("RPY2_CFFI_MODE", "ABI"),
               OMOP_DATA_FOLDER=str(datasets.data_dir()),
               PYTHONPATH=os.pathsep.join([str(ROOT)] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]))
    timings = {
        "reference_seconds": _run([shutil.which("Rscript") or "Rscript", "--no-init-file",
                                   str(folder / "reference.R"), str(out / "params.json"),
                                   str(out / "reference.json")], env, out / "reference.log", timeout),
        "bridge_seconds": _run([sys.executable] + (["-m", "validation.rsession_bridge"] if execution == "rsession"
                                                   else []) + [str(folder / "bridge.py"), str(out / "params.json"),
                                str(out / "bridge.json")], env, out / "bridge.log", timeout),
    }
    native = None
    if int(spec.get("reference_repeats", 1)) > 1:
        # Native reproducibility: run native R again; R-vs-R differences are the
        # baseline that any tolerance must be justified against.
        timings["reference_repeat_seconds"] = _run(
            [shutil.which("Rscript") or "Rscript", "--no-init-file", str(folder / "reference.R"),
             str(out / "params.json"), str(out / "reference_repeat.json")], env,
            out / "reference_repeat.log", timeout)
        rep = json.loads((out / "reference_repeat.json").read_text())
        native = cmp.compare_outputs(
            rep["results"], json.loads((out / "reference.json").read_text())["results"], spec)
    ref = json.loads((out / "reference.json").read_text())
    got = json.loads((out / "bridge.json").read_text())
    results = cmp.compare_outputs(got["results"], ref["results"], spec)
    if native is not None:
        cmp.apply_native_reproducibility(results, native, got["results"], ref["results"], rep["results"], spec)
        native = [x.to_dict() for x in native]
    report = {
        "report_version": 1, "benchmark": spec["name"], "run_id": run_id,
        "description": spec.get("description", ""), "packages": spec.get("packages", []),
        "functions": spec.get("functions", []),
        "status": cmp.overall_status(results),
        "summary": {s: sum(r.status == s for r in results)
                    for s in (cmp.EXACT, cmp.EQUIVALENT, cmp.FAILED, cmp.SKIPPED, cmp.NOT_VALIDATED)},
        "scope": {"full_exact": sum(r.status == cmp.EXACT and r.scope == "full" for r in results),
                  "partial": sum(r.scope == "partial" for r in results)},
        "parameters": params, "tz": spec.get("tz", "UTC"), "locale": spec.get("locale", "C"),
        "dataset": dataset or spec.get("generated_data"),
        "default_tolerance": cmp.Tolerance(**spec.get("default_tolerance", {})).to_dict(),
        "results": [r.to_dict() for r in results],
        "native_reproducibility": native,
        "backend": spec.get("backend"),
        "execution": (json.loads((out / "bridge.json.execution.json").read_text()) if execution == "rsession"
                      else {"execution": "embedded"}),
        "untested": spec.get("untested", []),
        "inputs": _inputs_summary(results),
        "environment": {"reference": _unbox(ref["environment"]), "bridge": _unbox(got["environment"]),
                        "host": {"os": platform.platform(), "machine": platform.machine(),
                                 "cpus": os.cpu_count()},
                        "omopbridge_commit": _git_commit()},
        "timing": {**timings, "reference_in_process_seconds": ref.get("seconds", [None])[0],
                   "bridge_in_process_seconds": got.get("seconds", [None])[0],
                   "note": "single run, separate processes, includes process start-up; "
                           "illustrative only, not a performance benchmark (Phase 5E)"},
        "scope": "computational equivalence of native R and OMOPBridge execution; says nothing "
                 "about the clinical or methodological correctness of the analysis",
        "outputs": {"reference": "reference.json", "bridge": "bridge.json"},
    }
    (out / "report.json").write_text(redact(json.dumps(report, indent=2)))   # 5F: no credentials
    (out / "report.md").write_text(redact(markdown(report)))
    latest = results_root() / spec["name"] / "latest.json"
    # relative to latest.json, so results stay readable when the repository moves
    latest.write_text(json.dumps({"run_id": run_id, "report": f"{run_id}/report.json"}))
    return report


def _inputs_summary(results: List[cmp.ComparisonResult]) -> Dict[str, Any]:
    """Input equivalence: the status of every recorded input table (``*input_*``)."""
    inputs = [r for r in results if r.name.startswith("input_") or "_input_" in r.name]
    return {"tables": len(inputs),
            "equivalent": bool(inputs) and all(r.status in (cmp.EXACT, cmp.EQUIVALENT) for r in inputs),
            "rows": {r.name: r.nrow[1] for r in inputs}}


def _unbox(value: Any) -> Any:
    """jsonlite writes R vectors as arrays; show length-1 environment values as scalars."""
    if isinstance(value, dict):
        return {k: _unbox(v) for k, v in value.items()}
    if isinstance(value, list) and len(value) == 1:
        return _unbox(value[0])
    return value


def markdown(report: Dict[str, Any]) -> str:
    lines = [f"# {report['benchmark']} — {report['status'].upper()}", "",
             report.get("description", ""), "",
             f"Run `{report['run_id']}`; packages: {', '.join(report['packages'])}; "
             f"TZ {report['tz']}, locale {report['locale']}.", "",
             "| Result | Status | Scope | Rows (bridge/reference) | Ordered | Max abs diff | Max rel diff | rtol | atol |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in report["results"]:
        tol = r.get("tolerance") or {}
        scope = r.get("scope", "full")
        if r.get("excluded_columns"):
            scope += " (excluded: " + ", ".join(r["excluded_columns"]) + ")"
        lines.append(f"| {r['name']} | {r['status']} | {scope} | {r['nrow']['bridge']}/{r['nrow']['reference']} "
                     f"| {r['ordered']} | {r['max_abs_diff']} | {r['max_rel_diff']} "
                     f"| {tol.get('rtol')} | {tol.get('atol')} |")
    for r in report["results"]:
        if r["status"] == cmp.NOT_VALIDATED or r.get("excluded_columns"):
            lines += ["", f"- **{r['name']}** ({r['status']}): {r.get('reason') or ''}"]
            lines += [f"  - excluded `{c}`: {why}" for c, why in (r.get("excluded_columns") or {}).items()]
    failed = [r for r in report["results"] if r["status"] == cmp.FAILED]
    for r in failed:
        lines += ["", f"## {r['name']}: {r['n_differences']} difference(s)", ""]
        lines += [f"- {d}" for d in r["differences"]]
    lines += ["", f"_{report['scope']}._", ""]
    return "\n".join(lines)


RAW_OUTPUTS = ("reference.json", "bridge.json", "reference_repeat.json")


def prune(root: Optional[Path] = None) -> Dict[str, int]:
    """Delete the large raw outputs of runs that did not fail; everything else stays.

    Kept in every run: ``params.json``, ``report.json`` (every comparison, its status,
    dimensions, statistics, tolerances, parameters, dataset checksum, versions and Git
    revision), ``report.md`` and the logs. Failed runs keep their raw outputs too, as evidence.
    Performance runs are never touched: their timings cannot be reproduced. The raw outputs
    can be regenerated by running the benchmark again."""
    root = root or results_root()
    counts = {"runs": 0, "files": 0, "bytes": 0, "failed_runs_kept": 0}
    for spec_file in sorted(BENCHMARKS.glob("*/spec.json")):
        for run_dir in sorted((root / spec_file.parent.name).glob("2*")):
            report_file = run_dir / "report.json"
            if report_file.is_file() and json.loads(report_file.read_text()).get("status") == cmp.FAILED:
                counts["failed_runs_kept"] += 1
                continue
            raw = [run_dir / f for f in RAW_OUTPUTS if (run_dir / f).is_file()]
            for f in raw:
                counts["bytes"] += f.stat().st_size
                f.unlink()
            counts["files"] += len(raw)
            counts["runs"] += bool(raw)
    return counts


def main(argv: Optional[List[str]] = None) -> int:
    """``python -m validation.runner [--rsession] <benchmark> [...]``: run and print the summary.

    ``python -m validation.runner --prune`` deletes raw outputs that can be regenerated (see
    ``prune``)."""
    names = list(argv if argv is not None else sys.argv[1:])
    if names == ["--prune"]:
        c = prune()
        print(f"removed {c['files']} raw output files from {c['runs']} runs "
              f"({c['bytes'] / 2**20:.0f} MB); kept {c['failed_runs_kept']} failed runs in full")
        return 0
    execution = "embedded"
    if "--rsession" in names:
        names.remove("--rsession")
        execution = "rsession"
    if not names:
        names = sorted(p.name for p in BENCHMARKS.iterdir() if (p / "spec.json").is_file())
    worst = 0
    for name in names:
        report = run(name, execution=execution)
        print(f"{report['benchmark']}: {report['status']} {report['summary']} -> "
              f"{results_root() / report['benchmark'] / report['run_id']}")
        worst = max(worst, 1 if report["status"] == cmp.FAILED else 0)
    return worst


if __name__ == "__main__":
    sys.exit(main())
