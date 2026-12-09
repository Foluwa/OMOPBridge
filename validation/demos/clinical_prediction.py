"""End-to-end clinical prediction demonstration (GiBleed, synthetic data only).

Target: new users of celecoxib (concept 1118084); outcome: gastrointestinal haemorrhage
(concept 192671) within 1-365 days after index. Everything up to the analytical dataset
runs inside the database through the original R packages (CDMConnector, PatientProfiles,
dplyr/dbplyr); the dataset is persisted once in the write schema; R models (tidymodels,
mlr3) and a Python model (scikit-learn) are trained on that same dataset definition and
evaluated on the same deterministic test split. Not a replication of
PatientLevelPrediction: a demonstration of the interoperability pieces.

Usage: python validation/demos/clinical_prediction.py [duckdb|postgres]
Requires the feasibility environment (validation/feasibility/stage1_install.py) and
scikit-learn in the Python environment (demonstration dependency only)."""
import json
import os
import resource
import sys
import time

import numpy as np

FEATURES = ["age", "male", "prior_obs_years", "prior_conditions"]   # all on comparable scales
TARGET_CONCEPT, OUTCOME_CONCEPT = 1118084, 192671


def _rss_mb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024) / 2**20


def run(backend="duckdb", batch_size=500):
    from omopbridge import Environment, import_package, r
    Environment("feasibility", isolated=False).activate()
    omock, cdmc, dplyr, DBI, pp, base = (import_package(n) for n in
                                         ("omock", "CDMConnector", "dplyr", "DBI", "PatientProfiles", "base"))
    timings, t = {}, time.perf_counter()

    # 1. CDM reference (DuckDB: omock's GiBleed; PostgreSQL: the same CDM copied into a disposable server)
    mock = omock.mockCdmFromDataset(datasetName="GiBleed", source="duckdb")
    if backend == "duckdb":
        con, cdm_schema, write_schema = cdmc.cdmCon(mock), "main", "analysis"
        DBI.dbExecute(con, f"CREATE SCHEMA IF NOT EXISTS {write_schema}")
        cdm = cdmc.cdmFromCon(con, cdmSchema=cdm_schema, writeSchema=write_schema, cdmName="GiBleed")
    else:
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tests"))
        from db_backends import postgres_env
        env = postgres_env()
        mk = r.eval("function(h, p, u, pw, d) DBI::dbConnect(RPostgres::Postgres(), host = h, port = as.integer(p), "
                    "user = u, password = pw, dbname = d, bigint = 'integer64')", convert="preserve")
        con = base.do_call(mk, {"h": env["PGHOST"], "p": env["PGPORT"], "u": env["PGUSER"],
                                "pw": env["PGPASSWORD"], "d": env["PGDATABASE"]})
        cdm_schema, write_schema = "omb_demo_cdm", "omb_demo_analysis"
        for s in (cdm_schema, write_schema):
            DBI.dbExecute(con, f"DROP SCHEMA IF EXISTS {s} CASCADE")
            DBI.dbExecute(con, f"CREATE SCHEMA {s}")
        cdmc.copyCdmTo(con, mock, schema=cdm_schema)
        cdm = cdmc.cdmFromCon(con, cdmSchema=cdm_schema, writeSchema=write_schema, cdmName="GiBleed")
    timings["cdm"] = time.perf_counter() - t

    # 2. Cohorts in the database
    t = time.perf_counter()
    cdm = cdmc.generateConceptCohortSet(cdm, conceptSet={"celecoxib": TARGET_CONCEPT}, name="target",
                                        limit="first", end="observation_period_end_date")
    cdm = cdmc.generateConceptCohortSet(cdm, conceptSet={"gi_bleed": OUTCOME_CONCEPT}, name="outcome")
    timings["cohorts"] = time.perf_counter() - t

    # 3. Features in the database (PatientProfiles), lazily; then persisted once in the write schema
    t = time.perf_counter()
    x = pp.addDemographics(cdm["target"])
    x = pp.addTableIntersectCount(x, tableName="condition_occurrence", window=[[-365, -1]],
                                  nameStyle="prior_conditions")
    x = pp.addCohortIntersectFlag(x, targetCohortTable="outcome", window=[[1, 365]], nameStyle="outcome")
    x = (x.pipe(dplyr.mutate, male=r.expr('as.integer(sex == "Male")'),
                prior_obs_years=r.expr("prior_observation / 365.25"),
                split=r.expr('dplyr::if_else(subject_id %% 5L == 0L, "test", "train")'))
          .pipe(dplyr.select, r.expr("subject_id"), *[r.expr(f) for f in FEATURES], r.expr("outcome"), r.expr("split")))
    lazy_before_compute = x.is_lazy_table
    dataset = dplyr.compute(x, name="prediction_data", temporary=False)   # CDM route: the cdm write schema
    timings["features_persisted"] = time.perf_counter() - t
    counts = dplyr.collect(dplyr.summarise(dplyr.group_by(dataset, r.expr("split")), n=r.expr("dplyr::n()"),
                                           events=r.expr("sum(outcome, na.rm = TRUE)"))).to_pandas()

    # 4. R models on the persisted table (data collected into R, never through Python)
    t = time.perf_counter()
    train_r = dplyr.collect(dataset.pipe(dplyr.filter, r.expr('split == "train"')))
    test_r = dplyr.collect(dataset.pipe(dplyr.filter, r.expr('split == "test"')))
    fit_tm = r.eval("""function(tr, te) {
      prep <- function(d) { d$outcome <- factor(d$outcome, levels = c(0, 1)); d }
      tr <- prep(tr); te <- prep(te)
      f <- parsnip::fit(parsnip::set_engine(parsnip::logistic_reg(), "glm"),
                        outcome ~ age + male + prior_obs_years + prior_conditions, data = tr)
      p <- predict(f, te, type = "prob")$.pred_1
      list(coef = unname(coef(parsnip::extract_fit_engine(f))),
           auc = yardstick::roc_auc_vec(te$outcome, p, event_level = "second"), pred = p) }""")
    tm = fit_tm.invoke([train_r, test_r], {}, convert="native")
    timings["tidymodels"] = time.perf_counter() - t
    t = time.perf_counter()
    mlr3 = import_package("mlr3"); import_package("mlr3learners")
    prep = r.eval("function(d) { d <- as.data.frame(d)[, c('age', 'male', 'prior_obs_years', 'prior_conditions', "
                  "'outcome')]; d$outcome <- factor(d$outcome, levels = c(0, 1)); d }")
    task_tr = mlr3.as_task_classif(prep(train_r), target="outcome", positive="1")
    task_te = mlr3.as_task_classif(prep(test_r), target="outcome", positive="1")
    learner = mlr3.lrn("classif.log_reg", predict_type="prob")
    learner["train"](task_tr)                                            # R6 methods: callable
    mlr3_auc = learner["predict"](task_te)["score"].invoke([mlr3.msr("classif.auc")], {}, convert="native")
    timings["mlr3"] = time.perf_counter() - t

    # 5. Python model: the same table, retrieved explicitly in DBI batches with stable dtypes
    t = time.perf_counter()
    import pandas as pd
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    res = DBI.dbSendQuery(con, f"SELECT * FROM {write_schema}.prediction_data ORDER BY subject_id")
    batches = []
    try:
        while not DBI.dbHasCompleted(res):
            batches.append(DBI.dbFetch(res, n=batch_size).to_pandas(nullable=True))
    finally:
        DBI.dbClearResult(res)
    data = pd.concat(batches, ignore_index=True)
    schemas = {tuple(b.dtypes.astype(str)) for b in batches}
    train, test = data[data["split"] == "train"], data[data["split"] == "test"]
    Xtr, Xte = train[FEATURES].astype(float).to_numpy(), test[FEATURES].astype(float).to_numpy()
    model = LogisticRegression(penalty=None, solver="newton-cg", max_iter=1000, tol=1e-12)   # unpenalised, like glm
    model.fit(Xtr, train["outcome"].astype(int).to_numpy())
    py_coef = [float(model.intercept_[0])] + [float(c) for c in model.coef_[0]]
    y_te, p_te = test["outcome"].astype(int).to_numpy(), model.predict_proba(Xte)[:, 1]
    py_auc = float(roc_auc_score(y_te, p_te))
    # The most an AUC can move when tied predictions are broken by last-bit differences:
    # (outcome, non-outcome) pairs with equal predictions (to 1e-10) / all such pairs.
    keys = np.round(p_te, 10)
    tied = sum(int(((keys == k) & (y_te == 1)).sum()) * int(((keys == k) & (y_te == 0)).sum()) for k in np.unique(keys))
    auc_tie_bound = tied / (int((y_te == 1).sum()) * int((y_te == 0).sum()))
    timings["python"] = time.perf_counter() - t

    out = {"backend": backend, "lazy_before_compute": lazy_before_compute,
           "counts": {row["split"]: {"n": int(row["n"]), "events": int(row["events"])} for _, row in counts.iterrows()},
           "feature_means": {f: float(data[f].astype(float).mean()) for f in FEATURES},
           "tidymodels": {"auc": float(tm["auc"]), "coef": [float(c) for c in tm["coef"]]},
           "mlr3": {"auc": float(mlr3_auc[0] if isinstance(mlr3_auc, list) else mlr3_auc)},
           "python": {"auc": py_auc, "coef": py_coef, "batches": len(batches), "stable_schema": len(schemas) == 1},
           "auc_tie_bound": auc_tie_bound,
           "max_abs_coef_diff_python_vs_glm": float(np.max(np.abs(np.array(py_coef) - np.array(tm["coef"])))),
           "timings_s": {k: round(v, 2) for k, v in timings.items()}, "peak_rss_mb": round(_rss_mb())}
    if backend == "postgres":
        for s in (cdm_schema, write_schema):
            DBI.dbExecute(con, f"DROP SCHEMA IF EXISTS {s} CASCADE")
        DBI.dbDisconnect(con)
    return out


NATIVE_R = r'''
suppressPackageStartupMessages({library(dplyr)})
mock <- omock::mockCdmFromDataset(datasetName = "GiBleed", source = "duckdb")
con <- CDMConnector::cdmCon(mock); DBI::dbExecute(con, "CREATE SCHEMA IF NOT EXISTS analysis")
cdm <- CDMConnector::cdmFromCon(con, cdmSchema = "main", writeSchema = "analysis", cdmName = "GiBleed")
cdm <- CDMConnector::generateConceptCohortSet(cdm, conceptSet = list(celecoxib = 1118084), name = "target",
                                              limit = "first", end = "observation_period_end_date")
cdm <- CDMConnector::generateConceptCohortSet(cdm, conceptSet = list(gi_bleed = 192671), name = "outcome")
x <- cdm$target |> PatientProfiles::addDemographics() |>
  PatientProfiles::addTableIntersectCount(tableName = "condition_occurrence", window = list(c(-365, -1)), nameStyle = "prior_conditions") |>
  PatientProfiles::addCohortIntersectFlag(targetCohortTable = "outcome", window = list(c(1, 365)), nameStyle = "outcome") |>
  mutate(male = as.integer(sex == "Male"), prior_obs_years = prior_observation / 365.25,
         split = if_else(subject_id %% 5L == 0L, "test", "train")) |>
  select(subject_id, age, male, prior_obs_years, prior_conditions, outcome, split) |> compute(name = "prediction_data", temporary = FALSE)
d <- collect(x); d$outcome <- factor(d$outcome, levels = c(0, 1)); tr <- d[d$split == "train", ]; te <- d[d$split == "test", ]
f <- glm(outcome ~ age + male + prior_obs_years + prior_conditions, data = tr, family = binomial())
p <- predict(f, te, type = "response")
cat(jsonlite::toJSON(list(n_train = nrow(tr), n_test = nrow(te), events = sum(d$outcome == "1"),
  coef = unname(coef(f)), auc = yardstick::roc_auc_vec(te$outcome, p, event_level = "second")), digits = NA, auto_unbox = TRUE))
'''


def native_reference():
    """The R part of the workflow in a fresh native R process (DuckDB), for comparison."""
    import subprocess
    from omopbridge import Environment
    lib = str(Environment("feasibility", isolated=False).library)
    out = subprocess.run(["Rscript", "-e", f'.libPaths(c("{lib}", .libPaths())); ' + NATIVE_R],
                         capture_output=True, text=True, timeout=900)
    if out.returncode != 0:
        raise RuntimeError(out.stderr[-1500:])
    return json.loads(out.stdout.strip().splitlines()[-1])


if __name__ == "__main__":
    backend = sys.argv[1] if len(sys.argv) > 1 else "duckdb"
    print(json.dumps({"omopbridge": run(backend), "native_r": native_reference()}, indent=1))
