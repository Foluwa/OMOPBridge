"""Stage-2 analytical feasibility (rJava, SqlRender, DatabaseConnector, FeatureExtraction,
PatientLevelPrediction). Every step runs in a disposable subprocess (a JVM or reticulate
crash cannot take the caller down), once through OMOPBridge and once in native R, each on
its own temporary copy of the GiBleed DuckDB file. Usage: stage2.py [--rsession] STEP [STEP ...] (--rsession: OMOPBridge runs in an RSession)
Requires JAVA_HOME (user-owned JDK) and the feasibility environment (stage2_install.py).
Steps: rjava, sql, featureextraction, plp_r (Cyclops lasso), plp_python (scikit-learn tree via
reticulate; set RETICULATE_PYTHON to a Python with scikit-learn)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

GIBLEED = Path(os.environ.get("OMB_GIBLEED_DUCKDB") or os.path.expanduser("~/.cache/omopbridge/perf/gibleed.duckdb"))

PY_HEAD = textwrap.dedent('''
    import json, sys
    from omopbridge import Environment, import_package, r
    Environment("feasibility", isolated=False).activate()
    base = import_package("base")
    DB = sys.argv[1]
    def out(d): print("RESULT " + json.dumps(d, default=str))
''')
# The same steps with OMOPBridge executing in an RSession (Phase 10): only where
# import_package and r come from changes. The session's shutdown is reported separately.
PY_HEAD_RSESSION = textwrap.dedent('''
    import json, sys
    from omopbridge import Environment, RSession
    session = RSession(Environment("feasibility", isolated=False))
    import_package, r = session.import_package, session.r
    base = import_package("base")
    DB = sys.argv[1]
    def out(d):
        print("RESULT " + json.dumps(d, default=str))
        print("SESSION " + json.dumps({"pid": session.info()["pid"], "stopped": session.stop(),
                                       "embedded_r_started": __import__("omopbridge").runtime._RUNTIME is not None}))
''')
R_HEAD = '.libPaths(c(LIB, .libPaths())); DB <- commandArgs(TRUE)[1]; out <- function(x) cat("RESULT", jsonlite::toJSON(x, auto_unbox = TRUE, digits = NA), "\\n")'

STEPS = {
    "rjava": (
        '''rj = import_package("rJava"); rj[".jinit"]()
out({"java_version": base.as_character(rj[".jcall"]("java/lang/System", "S", "getProperty", "java.version")),
     "arch": base.as_character(rj[".jcall"]("java/lang/System", "S", "getProperty", "os.arch")),
     "sum": base.as_numeric(rj[".jcall"]("java/lang/Math", "I", "addExact", base.as_integer(2), base.as_integer(40)))})''',
        '''library(rJava); .jinit(); out(list(java_version = .jcall("java/lang/System", "S", "getProperty", "java.version"),
  arch = .jcall("java/lang/System", "S", "getProperty", "os.arch"), sum = .jcall("java/lang/Math", "I", "addExact", 2L, 40L)))'''),
    "sql": (
        '''sr = import_package("SqlRender"); dc = import_package("DatabaseConnector")
sql = "SELECT TOP 5 person_id FROM @schema.person ORDER BY person_id;"
pg = sr.translate(sr.render(sql, schema="cdm"), targetDialect="postgresql")
ss = sr.translate(sr.render(sql, schema="cdm"), targetDialect="sql server")
details = dc.createConnectionDetails(dbms="duckdb", server=DB)
con = dc.connect(details)
n = dc.renderTranslateQuerySql(con, "SELECT COUNT(*) AS n FROM @cdm_schema.person;", cdm_schema="main")
ids = dc.querySql(con, "SELECT person_id FROM main.person ORDER BY person_id LIMIT 3")
dc.disconnect(con)
out({"pg": base.as_character(pg), "sqlserver": base.as_character(ss), "con_classes": list(con.classes), "n": n.to_pandas().iloc[0, 0],
     "ids": ids.to_pandas().iloc[:, 0].tolist()})''',
        '''library(SqlRender); library(DatabaseConnector); sql <- "SELECT TOP 5 person_id FROM @schema.person ORDER BY person_id;"
pg <- translate(render(sql, schema = "cdm"), targetDialect = "postgresql"); ss <- translate(render(sql, schema = "cdm"), targetDialect = "sql server")
con <- connect(createConnectionDetails(dbms = "duckdb", server = DB))
n <- renderTranslateQuerySql(con, "SELECT COUNT(*) AS n FROM @cdm_schema.person;", cdm_schema = "main"); ids <- querySql(con, "SELECT person_id FROM main.person ORDER BY person_id LIMIT 3")
cls <- class(con); disconnect(con); out(list(pg = as.character(pg), sqlserver = as.character(ss), con_classes = cls, n = n[1, 1], ids = ids[[1]]))'''),
}


# FeatureExtraction and PatientLevelPrediction (experiment 8a). Both sides run the same R
# function on the same GiBleed copy: through OMOPBridge (embedded R) and in native R.
_COHORT_SQL = ("CREATE SCHEMA IF NOT EXISTS scratch; DROP TABLE IF EXISTS scratch.cohort; "
               "CREATE TABLE scratch.cohort AS "
               "SELECT 1 AS cohort_definition_id, person_id AS subject_id, MIN(drug_exposure_start_date) AS cohort_start_date, "
               "MIN(drug_exposure_start_date) AS cohort_end_date FROM main.drug_exposure WHERE drug_concept_id IN "
               "(SELECT descendant_concept_id FROM main.concept_ancestor WHERE ancestor_concept_id = 1118084) GROUP BY person_id "
               "UNION ALL SELECT 2, person_id, MIN(condition_start_date), MIN(condition_start_date) FROM main.condition_occurrence "
               "WHERE condition_concept_id = 192671 GROUP BY person_id;")
_COV_R = ("FeatureExtraction::createCovariateSettings(useDemographicsGender = TRUE, useDemographicsAgeGroup = TRUE, "
          "useConditionOccurrenceLongTerm = TRUE, longTermStartDays = -365, endDays = -1)")
_PLP_R = '''function(db, out, model) {{
  suppressPackageStartupMessages({{library(DatabaseConnector); library(PatientLevelPrediction)}})
  details <- createConnectionDetails(dbms = "duckdb", server = db)
  con <- connect(details); executeSql(con, "{sql}", progressBar = FALSE, reportOverallTime = FALSE); disconnect(con)
  dd <- createDatabaseDetails(connectionDetails = details, cdmDatabaseSchema = "main", cdmDatabaseName = "GiBleed",
    cdmDatabaseId = "GiBleed", cohortDatabaseSchema = "scratch", cohortTable = "cohort", outcomeDatabaseSchema = "scratch",
    outcomeTable = "cohort", targetId = 1, outcomeIds = 2)
  plpData <- getPlpData(databaseDetails = dd, covariateSettings = {cov}, restrictPlpDataSettings = createRestrictPlpDataSettings())
  set.seed(42)
  ms <- if (model == "lasso") setLassoLogisticRegression(seed = 42, threads = 1) else   # one thread: reproducible CV
    setDecisionTree(seed = 42L, maxDepth = list(5L), minSamplesSplit = list(10), minSamplesLeaf = list(10), maxFeatures = list("sqrt"))
  res <- runPlp(plpData = plpData, outcomeId = 2, analysisId = paste0("gibleed_", model),
    populationSettings = createStudyPopulationSettings(riskWindowStart = 1, riskWindowEnd = 365, requireTimeAtRisk = FALSE),
    splitSettings = createDefaultSplitSetting(testFraction = 0.25, splitSeed = 42), modelSettings = ms,
    executeSettings = createExecuteSettings(runSplitData = TRUE, runSampleData = FALSE, runFeatureEngineering = FALSE,
      runPreprocessData = TRUE, runModelDevelopment = TRUE, runCovariateSummary = FALSE), saveDirectory = out)
  p <- res$prediction[order(res$prediction$rowId), ]
  ev <- res$performanceEvaluation$evaluationStatistics
  list(population = nrow(p), auc = ev[ev$metric == "AUROC", c("evaluation", "value")],
       prediction_sum = sum(p$value), first_predictions = head(p$value, 20))
}}'''.format(sql=_COHORT_SQL, cov=_COV_R)
_FE_R = '''function(db) {{
  suppressPackageStartupMessages({{library(DatabaseConnector); library(FeatureExtraction)}})
  con <- connect(createConnectionDetails(dbms = "duckdb", server = db))
  on.exit(disconnect(con))
  executeSql(con, "{sql}", progressBar = FALSE, reportOverallTime = FALSE)
  cd <- getDbCovariateData(connection = con, cdmDatabaseSchema = "main", cohortDatabaseSchema = "scratch",
    cohortTable = "cohort", cohortIds = 1, covariateSettings = {cov}, rowIdField = "subject_id")
  cov <- dplyr::collect(cd$covariates); cov <- cov[order(cov$rowId, cov$covariateId), ]
  list(rows = nrow(cov), subjects = length(unique(cov$rowId)), covariates = nrow(dplyr::collect(cd$covariateRef)),
       checksum = sum(as.numeric(cov$rowId) * 1e-6 + as.numeric(cov$covariateId) %% 1e6 * cov$covariateValue))
}}'''.format(sql=_COHORT_SQL, cov=_COV_R)

NEW_STEPS = {
    "featureextraction": (
        f'fe = r.eval({_FE_R!r}); out(fe(DB).to_python())',
        f'f <- {_FE_R}; out(f(DB))'),
    "plp_r": (
        f'import tempfile; plp = r.eval({_PLP_R!r}); out(plp(DB, tempfile.mkdtemp(), "lasso").to_python())',
        f'f <- {_PLP_R}; out(f(DB, tempfile(), "lasso"))'),
    "plp_python": (
        f'import tempfile; plp = r.eval({_PLP_R!r}); out(plp(DB, tempfile.mkdtemp(), "tree").to_python())',
        f'f <- {_PLP_R}; out(f(DB, tempfile(), "tree"))'),
}
STEPS.update(NEW_STEPS)


def run(step, rsession=False):
    py_body, r_body = STEPS[step]
    results = {}
    for side in ("omopbridge", "native_r"):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "gibleed.duckdb")
            if step != "rjava":                            # rjava uses no data
                shutil.copy(GIBLEED, db)                   # never touch the checksummed original
            if side == "omopbridge":
                cmd = [sys.executable, "-c", (PY_HEAD_RSESSION if rsession else PY_HEAD) + py_body, db]
            else:
                from omopbridge import Environment
                lib = str(Environment("feasibility", isolated=False).library)
                cmd = ["Rscript", "-e", f'LIB <- "{lib}"; {R_HEAD}; suppressPackageStartupMessages({{{r_body}}})', db]
            limit = float(os.environ.get("OMB_STAGE2_TIMEOUT", "1800"))
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=limit,
                                   stdin=subprocess.DEVNULL, start_new_session=True)
                out, err, code, hung = p.stdout, p.stderr, p.returncode, False
            except subprocess.TimeoutExpired as exc:   # killed; keep what it printed
                dec = lambda b: b.decode(errors="replace") if isinstance(b, bytes) else (b or "")
                out, err, code, hung = dec(exc.stdout), dec(exc.stderr), None, True
            lines = [l for l in out.splitlines() if l.startswith("RESULT ")]
            sessions = [l for l in out.splitlines() if l.startswith("SESSION ")]
            if sessions:
                results["rsession"] = json.loads(sessions[-1][8:])
            if lines and (code == 0 or hung):
                results[side] = json.loads(lines[-1][7:])
                if hung:      # result printed, then the process did not exit (e.g. reticulate)
                    results.setdefault("shutdown_hang", []).append(side)
            else:
                results[side] = {"error": ("timeout after %ss: " % limit if hung else f"exit {code}: ") +
                                 (err or out)[-1500:]}
    return results


def _as_list(x):
    return x if isinstance(x, list) else [x]


def _norm(x):
    """jsonlite writes a length-one R vector as a scalar (auto_unbox); Python keeps a list."""
    if isinstance(x, dict):
        return {k: _norm(v) for k, v in x.items()}
    if isinstance(x, list):
        return _norm(x[0]) if len(x) == 1 else [_norm(v) for v in x]
    return x


def _same(x, y):
    """Equal values. Non-integral floats may differ in the last digits only because jsonlite
    (native R side) writes 15 significant digits and Python 17: relative 1e-12."""
    if isinstance(x, dict) and isinstance(y, dict):
        return x.keys() == y.keys() and all(_same(x[k], y[k]) for k in x)
    if isinstance(x, list) and isinstance(y, list):
        return len(x) == len(y) and all(_same(a, b) for a, b in zip(x, y))
    if isinstance(x, (int, float)) and isinstance(y, (int, float)) and not isinstance(x, bool):
        return x == y or abs(x - y) <= 1e-12 * max(abs(x), abs(y))
    return x == y


def agree(step, res):
    """True if both sides succeeded and their results agree: exactly, except model outputs
    (PatientLevelPrediction), which must agree within 1e-6."""
    a, b = res.get("omopbridge", {}), res.get("native_r", {})
    if "error" in a or "error" in b:
        return False
    if not step.startswith("plp"):
        return _same(_norm(a), _norm(b))   # value equality (42 == 42.0), not serialised text
    def auc(d):   # a data frame: column dict (through OMOPBridge) or list of rows (jsonlite)
        t = d["auc"]
        if isinstance(t, dict):
            return dict(zip(_as_list(t["evaluation"]), _as_list(t["value"])))
        return {r["evaluation"]: r["value"] for r in t}
    return (a["population"] == b["population"] and
            all(abs(auc(a)[k] - auc(b)[k]) <= 1e-6 for k in auc(b)) and
            abs(a["prediction_sum"] - b["prediction_sum"]) <= 1e-6)


if __name__ == "__main__":
    rsession = "--rsession" in sys.argv[1:]
    args = [a for a in sys.argv[1:] if a not in ("--check", "--rsession")]
    ok = True
    for step in args:
        res = run(step, rsession=rsession)
        if os.environ.get("OMB_STAGE2_OUT"):              # keep the evidence even if comparing fails
            Path(os.environ["OMB_STAGE2_OUT"]).mkdir(parents=True, exist_ok=True)
            (Path(os.environ["OMB_STAGE2_OUT"]) / f"{step}.json").write_text(json.dumps(res, indent=1, default=str))
        try:
            res["agree"] = agree(step, res) and not res.get("shutdown_hang")
            if rsession:                                  # executed in the session, which then ended cleanly
                sess = res.get("rsession") or {}
                res["agree"] = res["agree"] and sess.get("stopped") is True and sess.get("embedded_r_started") is False
        except Exception as exc:                          # malformed side: record, never crash
            res["agree"], res["agree_error"] = False, f"{type(exc).__name__}: {exc}"
        ok = ok and res["agree"]
        print(step, json.dumps(res, default=str)[:3000], flush=True)
        if os.environ.get("OMB_STAGE2_OUT"):              # full record for CI artifacts
            Path(os.environ["OMB_STAGE2_OUT"]).mkdir(parents=True, exist_ok=True)
            (Path(os.environ["OMB_STAGE2_OUT"]) / f"{step}.json").write_text(json.dumps(res, indent=1, default=str))
    sys.exit(0 if (ok or "--check" not in sys.argv) else 1)
