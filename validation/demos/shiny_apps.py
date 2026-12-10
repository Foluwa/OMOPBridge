"""Phase 8: existing scientific Shiny applications through the one generic ShinyApp mechanism.

For each application: analytical inputs are produced with the original R packages, the
application is generated or launched by the package's own functions, run with
``omopbridge.ShinyApp`` in an independent native R process, driven in a headless browser
(chromote, test infrastructure only), and compared with the same application launched
directly in native R (``Rscript -e shiny::runApp(...)``) under the same browser actions.

Synthetic data only (GiBleed); exported results are summarised and use the packages' own
minimum cell count suppression. Usage: python validation/demos/shiny_apps.py [omopviewer ...]
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BROWSER = ROOT / "tests" / "r" / "shiny_browser.R"


def click(pattern, selector="a"):
    """JS: click the last visible element matching selector whose text matches pattern."""
    return ("Array.from(document.querySelectorAll(%r)).filter(e => e.offsetParent !== null && "
            "/%s/i.test(e.innerText)).pop().click()" % (selector, pattern))


def browse(url, actions=(), wait=8):
    p = subprocess.run(["Rscript", str(BROWSER), url, " ;; ".join(actions), str(wait)],
                       capture_output=True, text=True, timeout=600)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    if not lines:
        raise RuntimeError("browser check failed: " + p.stderr[-1500:])
    return json.loads(lines[-1][7:])


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def native_run(r_code, libs, actions, wait=8, timeout=240):
    """The same app started directly with Rscript (no OMOPBridge), driven by the same actions."""
    port = _free_port()
    code = (f'.libPaths(c({", ".join(repr(str(l)) for l in libs)}, .libPaths())); '
            f'options(shiny.port = {port}L, shiny.host = "127.0.0.1", shiny.launch.browser = FALSE); '
            + r_code)
    log = tempfile.NamedTemporaryFile("w+", suffix=".log", delete=False)
    proc = subprocess.Popen(["Rscript", "-e", code], stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True, env=dict(os.environ))
    try:
        url = f"http://127.0.0.1:{port}/"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if f"Listening on http://127.0.0.1:{port}" in Path(log.name).read_text(errors="replace"):
                break
            if proc.poll() is not None:
                raise RuntimeError("native app exited: " + Path(log.name).read_text()[-1500:])
            time.sleep(0.25)
        return browse(url, actions, wait)
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        os.unlink(log.name)


def numbers(text):
    """Numeric tokens of a page text (thousands separators removed) - for comparing results."""
    return sorted(re.findall(r"\b\d+(?:\.\d+)?\b", (text or "").replace(",", "")))


def omopviewer(workdir):
    """Static (exportStaticApp) and dynamic (launchDynamicApp) OmopViewer apps on GiBleed."""
    from omopbridge import Environment, ShinyApp, import_package
    env = Environment("feasibility", isolated=False)
    env.activate()
    omock, cdmc, cc, og, ov = (import_package(p) for p in
                               ("omock", "CDMConnector", "CohortCharacteristics", "omopgenerics", "OmopViewer"))
    out = {"package_versions": {p: import_package(p).version for p in ("OmopViewer", "shiny", "CohortCharacteristics")}}
    cdm = omock.mockCdmFromDataset(datasetName="GiBleed", source="duckdb")
    cdm = cdmc.generateConceptCohortSet(cdm, conceptSet={"gi_bleed": 192671, "acetaminophen": 1127433}, name="cohorts")
    res = og.bind(cc.summariseCohortCount(cdm["cohorts"]), cc.summariseCharacteristics(cdm["cohorts"]))
    og.cdmDisconnect(cdm)
    Path(workdir).mkdir(parents=True, exist_ok=True)
    static_dir = Path(workdir) / "static"
    og.exportSummarisedResult(res, minCellCount=5, path=str(workdir), fileName="results.csv")
    ov.exportStaticApp(result=res, directory=str(static_dir), open=False)
    expected = expected_counts(Path(workdir) / "results.csv")
    actions = [click("CohortCharacteristics"), click("Cohort Count"), click("Update content", "button")]
    with ShinyApp(static_dir / "shiny", environment=env, startup_timeout=180) as app:
        got = browse(app.url, actions)
        out["static"] = {"url_port": app.port, "connected": got["connected"],
                         "shows_cohorts": all(c in got["text_after"] for c in ("gi_bleed", "acetaminophen")),
                         "reactive_changed": got["texts"][-1] != got["texts"][0]}
        out["static"]["numbers"] = numbers(got["text_after"])
    native = native_run(f"shiny::runApp({str(static_dir / 'shiny')!r})", [env.library], actions)
    out["static"]["native_numbers"] = numbers(native["text_after"])
    out["static"]["equal_to_native"] = out["static"]["numbers"] == out["static"]["native_numbers"]
    shown = set(out["static"]["numbers"])
    out["static"]["expected_counts_shown"] = bool(expected) and all(
        v in shown for vals in expected.values() for v in vals.values())
    out["expected_counts"] = expected

    # Dynamic app: launchDynamicApp() returns a Shiny app object; data reach it the way the app
    # is designed for - uploading the exported summarised result (results.csv) in its UI.
    # The upload table is a DT widget, which ignores synthetic clicks on its rows; the row
    # selection DT would send is set through Shiny's input instead. Everything after it (loading,
    # panels, tables) is the app's own reactive code.
    dyn_actions = [f"UPLOAD:input[type=file]:{Path(workdir) / 'results.csv'}",
                   "Shiny.setInputValue('upload_data_uploaded_rows_selected', [1])",
                   "document.getElementById('load_data_go').click()",
                   click("Cohort Count"), click("Update content", "button")]
    with ShinyApp(expression="OmopViewer::launchDynamicApp()", environment=env, startup_timeout=180) as app:
        got = browse(app.url, dyn_actions)
        out["dynamic"] = {"url_port": app.port, "connected": got["connected"],
                          "upload_processed": "processed correctly" in got["texts"][0],
                          "shows_cohorts": all(c in got["text_after"] for c in ("gi_bleed", "acetaminophen")),
                          "numbers": numbers(got["text_after"])}
    native = native_run("shiny::runApp(OmopViewer::launchDynamicApp())", [env.library], dyn_actions)
    out["dynamic"]["native_numbers"] = numbers(native["text_after"])
    out["dynamic"]["equal_to_native"] = out["dynamic"]["numbers"] == out["dynamic"]["native_numbers"]
    shown = set(out["dynamic"]["numbers"])
    out["dynamic"]["expected_counts_shown"] = bool(expected) and all(
        v in shown for vals in expected.values() for v in vals.values())
    return out


def expected_counts(csv_path):
    """{cohort: {variable: value}} of the cohort-count rows of an exported summarised result."""
    import csv
    out = {}
    with open(csv_path, newline="") as fh:
        for row in csv.DictReader(fh):
            if row["variable_name"] in ("Number records", "Number subjects") and row["group_name"] == "cohort_name":
                out.setdefault(row["group_level"], {})[row["variable_name"]] = row["estimate_value"]
    return out


def phenotyper(workdir):
    """PhenotypeR diagnostics -> shinyDiagnostics(open = FALSE, minCellCount = 5) app directory."""
    import csv
    from omopbridge import Environment, ShinyApp, import_package
    env = Environment("feasibility", isolated=False)
    env.activate()
    omock, cdmc, og, ph = (import_package(p) for p in ("omock", "CDMConnector", "omopgenerics", "PhenotypeR"))
    out = {"package_versions": {p: import_package(p).version for p in ("PhenotypeR", "shiny")}}
    Path(workdir).mkdir(parents=True, exist_ok=True)
    cdm = omock.mockCdmFromDataset(datasetName="GiBleed", source="duckdb")
    cdm = cdmc.generateConceptCohortSet(cdm, conceptSet={"gi_bleed": 192671, "acetaminophen": 1127433}, name="phen")
    res = ph.phenotypeDiagnostics(cdm["phen"])
    df = res.to_pandas()
    is_count = (df["estimate_name"] == "count") & df["estimate_value"].str.fullmatch(r"\d+")
    out["raw_counts_1_to_4"] = int(df.loc[is_count, "estimate_value"].astype(int).between(1, 4).sum())
    settings = og.settings(res).to_pandas()
    count_ids = set(settings.loc[settings["result_type"] == "summarise_cohort_count", "result_id"].astype(int))
    expected = {r.group_level: r.estimate_value for r in df[(df["variable_name"] == "Number subjects")
                & (df["group_name"] == "cohort_name") & is_count
                & df["result_id"].astype(int).isin(count_ids)].itertuples()}
    ph.shinyDiagnostics(result=res, directory=str(workdir), minCellCount=5, open=False)
    og.cdmDisconnect(cdm)
    app_dir = Path(workdir) / "PhenotypeRShiny"
    left = 0
    for f in app_dir.glob("data/raw/*.csv"):                 # what the app will display
        for r in csv.DictReader(open(f, newline="")):
            v = r.get("estimate_value", "")
            left += r.get("estimate_name") == "count" and v.isdigit() and 1 <= int(v) <= 4
    out["exported_counts_1_to_4"] = left
    actions = [click("Cohort diagnostics"), click("Cohort count"), click("^\\s*Update\\s*$", "button")]
    with ShinyApp(app_dir, environment=env, startup_timeout=300) as app:
        got = browse(app.url, actions, 10)
        tabs = ("Database diagnostics", "Codelist diagnostics", "Cohort diagnostics", "Population diagnostics")
        out["app"] = {"url_port": app.port, "connected": got["connected"],
                      "tabs": all(t in got["text_before"] for t in tabs),
                      "shows_cohorts": all(c in got["text_after"] for c in ("gi_bleed", "acetaminophen")),
                      "numbers": numbers(got["text_after"])}
    native = native_run(f"shiny::runApp({str(app_dir)!r})", [env.library], actions, wait=10)
    out["app"]["native_numbers"] = numbers(native["text_after"])
    out["app"]["equal_to_native"] = out["app"]["numbers"] == out["app"]["native_numbers"]
    out["expected_subjects"] = expected
    out["app"]["expected_subjects_shown"] = bool(expected) and all(
        str(int(v)) in out["app"]["numbers"] for v in expected.values())
    return out


def java_home():
    """The JDK for DatabaseConnector: JAVA_HOME, else OMOPBridge's local Temurin 21."""
    return os.environ.get("JAVA_HOME") or os.path.expanduser("~/.local/share/omopbridge/java/temurin-21/Contents/Home")


def gibleed_duckdb():
    """The checksummed GiBleed DuckDB file: OMB_GIBLEED_DUCKDB, else the local performance cache."""
    return Path(os.environ.get("OMB_GIBLEED_DUCKDB") or Path.home() / ".cache/omopbridge/perf/gibleed.duckdb")


def package_provenance(library, package):
    """Version and source of an installed package, read from its DESCRIPTION without loading it
    (CohortDiagnostics would need Java just to load). A GitHub commit is reported only when the
    installer recorded one (RemoteSha); it is never inferred from the version number."""
    path = Path(library) / package / "DESCRIPTION"
    if not path.exists():
        return {"installed": False}
    fields = {}
    for line in path.read_text(errors="replace").splitlines():
        if ":" in line and not line[:1].isspace():
            k, v = line.split(":", 1)
            fields[k] = v.strip()
    out = {"installed": True, "version": fields.get("Version"), "built": fields.get("Built")}
    if fields.get("RemoteType") == "github" and fields.get("RemoteSha"):
        out["source"] = {"type": "github", "repository": f"{fields.get('RemoteUsername')}/{fields.get('RemoteRepo')}",
                         "commit": fields["RemoteSha"], "recorded_by": "installer (RemoteSha in DESCRIPTION)"}
    elif fields.get("Repository"):
        out["source"] = {"type": "repository", "name": fields["Repository"]}
    else:
        out["source"] = {"type": "unknown", "note": "no source recorded in DESCRIPTION"}
    return out


def cohortdiagnostics(workdir, gibleed=None):
    """CohortDiagnostics: results generated in NATIVE R (cohortdiagnostics_results.R; the JVM
    cannot start in embedded R on macOS), merged into SQLite, then the package's own
    launchDiagnosticsExplorer() run through ShinyApp(expression=...)."""
    import sqlite3
    from omopbridge import Environment, ShinyApp, import_package
    env = Environment("feasibility", isolated=False)
    Path(workdir).mkdir(parents=True, exist_ok=True)
    java = java_home()
    src = Path(gibleed) if gibleed else gibleed_duckdb()
    db = Path(workdir) / "gibleed.duckdb"
    shutil.copy(src, db)                                       # never touch the checksummed original
    gen_env = dict(os.environ, JAVA_HOME=java, R_LIBS=str(env.library))
    t = time.time()
    g = subprocess.run(["Rscript", str(ROOT / "validation/demos/cohortdiagnostics_results.R"), str(db), str(Path(workdir) / "out")],
                       capture_output=True, text=True, timeout=3600, env=gen_env)
    lines = [l for l in g.stdout.splitlines() if l.startswith("RESULT ")]
    if g.returncode != 0 or not lines:
        raise RuntimeError("native diagnostics generation failed: " + (g.stderr or g.stdout)[-2000:])
    sqlite_path = lines[-1].split(" ", 1)[1].strip()
    out = {"generation": {"where": "native R (Rscript)", "seconds": round(time.time() - t)}}
    with sqlite3.connect(sqlite_path) as con:
        counts = con.execute("SELECT cohort_id, cohort_entries, cohort_subjects FROM cohort_count").fetchall()
    out["sqlite_cohort_counts"] = counts
    expr = f"CohortDiagnostics::launchDiagnosticsExplorer(sqliteDbPath = {sqlite_path!r})"
    actions = [click("Cohort Counts")]
    with ShinyApp(expression=expr, environment=env, env={"JAVA_HOME": java}, startup_timeout=300) as app:
        listening = [l for l in app.logs().splitlines() if "Listening on" in l]
        got = browse(app.url, actions, 12)
        out["app"] = {"url_port": app.port, "listening": listening,
                      "bound_loopback_on_chosen_port": listening == [f"Listening on http://127.0.0.1:{app.port}"],
                      "connected": got["connected"],
                      "lists_cohorts": "Gastrointestinal hemorrhage" in got["text_before"],
                      "numbers": numbers(got["text_after"])}
    os.environ["JAVA_HOME"] = java                            # for the native comparison process
    native = native_run(expr, [env.library], actions, wait=12)
    out["app"]["native_numbers"] = numbers(native["text_after"])
    out["app"]["equal_to_native"] = out["app"]["numbers"] == out["app"]["native_numbers"]
    shown = set(out["app"]["numbers"])
    out["app"]["sqlite_counts_shown"] = bool(counts) and all(
        str(n) in shown for _, e, s in counts for n in (e, s) if n is not None and n >= 5)
    out["package_versions"] = {p: package_provenance(env.library, p) for p in ("CohortDiagnostics", "OhdsiShinyModules")}
    out["package_versions"]["shiny"] = import_package("shiny").version
    return out


def simultaneous(workdir):
    """OmopViewer, PhenotypeR and CohortDiagnostics running at the same time in one session."""
    from omopbridge import Environment, ShinyApp, import_package
    env = Environment("feasibility", isolated=False)
    env.activate()
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    omock, cdmc, cc, og, ov, ph = (import_package(p) for p in ("omock", "CDMConnector", "CohortCharacteristics",
                                                                 "omopgenerics", "OmopViewer", "PhenotypeR"))
    cdm = omock.mockCdmFromDataset(datasetName="GiBleed", source="duckdb")
    cdm = cdmc.generateConceptCohortSet(cdm, conceptSet={"gi_bleed": 192671, "acetaminophen": 1127433}, name="cohorts")
    ov.exportStaticApp(result=og.bind(cc.summariseCohortCount(cdm["cohorts"]), cc.summariseCharacteristics(cdm["cohorts"])),
                       directory=str(work / "omopviewer"), open=False)
    ph.shinyDiagnostics(result=ph.phenotypeDiagnostics(cdm["cohorts"]), directory=str(work / "phenotyper"),
                        minCellCount=5, open=False)
    og.cdmDisconnect(cdm)
    java = java_home()
    db = work / "gibleed.duckdb"
    shutil.copy(gibleed_duckdb(), db)
    g = subprocess.run(["Rscript", str(ROOT / "validation/demos/cohortdiagnostics_results.R"), str(db), str(work / "cd")],
                       capture_output=True, text=True, timeout=3600, env=dict(os.environ, JAVA_HOME=java, R_LIBS=str(env.library)))
    sqlite_path = [l for l in g.stdout.splitlines() if l.startswith("RESULT ")][-1].split(" ", 1)[1].strip()

    apps = {
        "omopviewer": ShinyApp(work / "omopviewer" / "shiny", environment=env, startup_timeout=300),
        "phenotyper": ShinyApp(work / "phenotyper" / "PhenotypeRShiny", environment=env, startup_timeout=300),
        "cohortdiagnostics": ShinyApp(expression=f"CohortDiagnostics::launchDiagnosticsExplorer(sqliteDbPath = {sqlite_path!r})",
                                      environment=env, env={"JAVA_HOME": java}, startup_timeout=300),
    }
    marker = {"omopviewer": "CohortCharacteristics", "phenotyper": "Cohort diagnostics",
              "cohortdiagnostics": "Gastrointestinal hemorrhage"}
    out = {}
    try:
        for a in apps.values():
            a.start()
        out["ports"] = {k: a.port for k, a in apps.items()}
        out["pids"] = {k: a._proc.pid for k, a in apps.items()}
        out["distinct_ports"] = len(set(out["ports"].values())) == 3
        out["distinct_processes"] = len(set(out["pids"].values())) == 3
        out["running"] = sorted(k for k, a in apps.items() if a in ShinyApp.running())
        out["browser"] = {}
        for k, a in apps.items():
            got = browse(a.url, (), 6)
            out["browser"][k] = {"connected": got["connected"], "content": marker[k] in got["text_before"]}
        out["separate_logs"] = all(f":{a.port}" in a.logs() and all(f":{b.port}" not in a.logs()
                                   for b in apps.values() if b is not a) for a in apps.values())
        apps["phenotyper"].stop()                              # one stops; the others carry on
        out["after_stopping_one"] = {k: {"running": a.is_running(), "connected": browse(a.url, (), 4)["connected"]}
                                     for k, a in apps.items() if k != "phenotyper"}
    finally:
        cleanup = {k: a.stop() for k, a in apps.items()}
    out["cleanup_ok"] = all(cleanup.values()) and not ShinyApp.running()
    return out


if __name__ == "__main__":
    which = sys.argv[1:] or ["omopviewer"]
    with tempfile.TemporaryDirectory() as tmp:
        for name in which:
            print(name, json.dumps(globals()[name](Path(tmp) / name), default=str), flush=True)
