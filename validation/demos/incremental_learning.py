"""Incremental (out-of-core) model training from database batches: a feasibility demonstration.

Unlike validation/demos/clinical_prediction.py, which retrieves DBI batches and then
concatenates them before fitting, this trains with scikit-learn's ``partial_fit`` batch by
batch, so the Python process never holds more than one batch of features:

1. features are prepared in the database (CDMConnector cohorts, PatientProfiles, dplyr) and
   persisted once; the table is then replicated K times *in SQL* to make the dataset grow
   while the batch size stays fixed;
2. pass 1 streams the training rows to compute feature means and scales (missing values are
   counted, not filled);
3. pass 2 streams them again: standardise, impute missing values with the pass-1 mean, then
   ``SGDClassifier(loss="log_loss").partial_fit``; batches have a stable nullable schema
   and an explicit, fixed feature order;
4. the test rows are scored batch by batch (only the scores are kept).

Every run is a fresh process; peak RSS is reported per dataset size. Synthetic data only
(GiBleed); this demonstrates feasibility, not a clinical model. scikit-learn is a
demonstration dependency only.

Usage: python validation/demos/incremental_learning.py [duckdb|postgres] [K ...]
"""
import json
import os
import resource
import sys
import time

import numpy as np

FEATURES = ["age", "male", "prior_obs_years", "prior_conditions"]   # fixed order (as the clinical demo)
TARGET_CONCEPT, OUTCOME_CONCEPT = 1118084, 192671


def _rss_mb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024) / 2**20


def _connect(backend, DBI, base, r):
    if backend == "duckdb":
        con = r.eval("DBI::dbConnect(duckdb::duckdb(), bigint = 'integer64')", convert="preserve")
        return con, "main", "analysis"
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tests"))
    from db_backends import postgres_env
    env = postgres_env()
    mk = r.eval("function(h, p, u, pw, d) DBI::dbConnect(RPostgres::Postgres(), host = h, port = as.integer(p), "
                "user = u, password = pw, dbname = d, bigint = 'integer64')", convert="preserve")
    con = base.do_call(mk, {"h": env["PGHOST"], "p": env["PGPORT"], "u": env["PGUSER"],
                            "pw": env["PGPASSWORD"], "d": env["PGDATABASE"]})
    return con, "omb_inc_cdm", "omb_inc_analysis"


def _batches(DBI, con, sql, batch_size):
    """Yield one pandas batch at a time (stable nullable schema); always clears the result."""
    res = DBI.dbSendQuery(con, sql)
    try:
        while True:
            df = DBI.dbFetch(res, n=batch_size).to_pandas(nullable=True)
            if len(df) == 0:
                break
            yield df
            if DBI.dbHasCompleted(res):
                break
    finally:
        DBI.dbClearResult(res)


def _matrix(df):
    """Fixed feature order; nullable columns become float with NaN for missing values."""
    return df[FEATURES].astype("float64").to_numpy(), df["outcome"].astype("int64").to_numpy()


def run(backend="duckdb", replicate=1, batch_size=500, seed=0):
    from sklearn.linear_model import SGDClassifier
    from sklearn.metrics import roc_auc_score
    from omopbridge import Environment, import_package, r
    Environment("feasibility", isolated=False).activate()
    omock, cdmc, dplyr, DBI, pp, base = (import_package(n) for n in
                                         ("omock", "CDMConnector", "dplyr", "DBI", "PatientProfiles", "base"))
    t0 = time.perf_counter()
    mock = omock.mockCdmFromDataset(datasetName="GiBleed", source="duckdb")
    con, cdm_schema, write = _connect(backend, DBI, base, r)
    result = {}
    try:
        for s in ((write,) if backend == "duckdb" else (cdm_schema, write)):
            DBI.dbExecute(con, f"DROP SCHEMA IF EXISTS {s} CASCADE")
            DBI.dbExecute(con, f"CREATE SCHEMA {s}")
        cdmc.copyCdmTo(con, mock, schema=cdm_schema)
        cdm = cdmc.cdmFromCon(con, cdmSchema=cdm_schema, writeSchema=write, cdmName="GiBleed")
        cdm = cdmc.generateConceptCohortSet(cdm, conceptSet={"celecoxib": TARGET_CONCEPT}, name="target",
                                            limit="first", end="observation_period_end_date")
        cdm = cdmc.generateConceptCohortSet(cdm, conceptSet={"gi_bleed": OUTCOME_CONCEPT}, name="outcome")
        x = pp.addDemographics(cdm["target"])
        x = pp.addTableIntersectCount(x, tableName="condition_occurrence", window=[[-365.0, -1.0]],
                                      nameStyle="prior_conditions")
        x = pp.addCohortIntersectFlag(x, targetCohortTable="outcome", window=[[1.0, 365.0]], nameStyle="outcome")
        x = x.pipe(dplyr.mutate, male=r.expr('as.integer(sex == "Male")'),
                   prior_obs_years=r.expr("prior_observation / 365.25"),
                   # missing values on purpose: prior condition count unknown for 1 in 10 people
                   prior_conditions=r.expr("ifelse(subject_id %% 10L == 3L, NA_real_, as.numeric(prior_conditions))"),
                   split=r.expr('if_else(subject_id %% 5L == 0L, "test", "train")'))
        x = x.pipe(dplyr.select, "subject_id", *FEATURES, "outcome", "split")
        dplyr.compute(x, name="features", temporary=False)
        # grow the dataset in the database, not in Python
        DBI.dbExecute(con, f"CREATE TABLE {write}.features_k AS SELECT f.*, g.k FROM {write}.features f "
                           f"CROSS JOIN generate_series(1, {int(replicate)}) AS g(k)")
        n_rows = int(DBI.dbGetQuery(con, f"SELECT COUNT(*) AS n FROM {write}.features_k").to_pandas()["n"][0])
        order = "ORDER BY k, subject_id"         # reproducible batches; each replicate is one pass
        train_sql = f"SELECT {', '.join(FEATURES)}, outcome FROM {write}.features_k WHERE split = 'train' {order}"
        test_sql = f"SELECT {', '.join(FEATURES)}, outcome FROM {write}.features_k WHERE split = 'test' {order}"
        prep = time.perf_counter() - t0

        # pass 1: streaming means and scales (Welford-free: sums suffice for this demonstration)
        t = time.perf_counter()
        s1 = np.zeros(len(FEATURES)); s2 = np.zeros(len(FEATURES)); cnt = np.zeros(len(FEATURES))
        n_missing = 0; max_batch_bytes = 0; schemas = set(); n_batches = 0
        for df in _batches(DBI, con, train_sql, batch_size):
            schemas.add(tuple(df.dtypes.astype(str)))
            X, _ = _matrix(df)
            ok = ~np.isnan(X)
            n_missing += int((~ok).sum())
            s1 += np.where(ok, X, 0).sum(0); s2 += np.where(ok, X * X, 0).sum(0); cnt += ok.sum(0)
            max_batch_bytes = max(max_batch_bytes, int(df.memory_usage(deep=True).sum()))
            n_batches += 1
        mean = s1 / cnt
        scale = np.sqrt(np.maximum(s2 / cnt - mean ** 2, 1e-12))

        # pass 2: incremental training (fixed seed, fixed batch order)
        max_rows_held = 0
        model = SGDClassifier(loss="log_loss", alpha=1e-4, learning_rate="constant", eta0=0.01, random_state=seed)
        for df in _batches(DBI, con, train_sql, batch_size):
            X, y = _matrix(df)
            X = np.where(np.isnan(X), mean, X)
            model.partial_fit((X - mean) / scale, y, classes=np.array([0, 1]))
            max_rows_held = max(max_rows_held, len(y))          # never more than one batch
        train_s = time.perf_counter() - t

        # streaming evaluation: keep only the scores
        scores, labels = [], []
        for df in _batches(DBI, con, test_sql, batch_size):
            X, y = _matrix(df)
            X = np.where(np.isnan(X), mean, X)
            scores.append(model.predict_proba((X - mean) / scale)[:, 1]); labels.append(y)
        auc = float(roc_auc_score(np.concatenate(labels), np.concatenate(scores)))
        reference = None
        if replicate == 1:     # the contrast: concatenate every batch, then fit once in memory
            from sklearn.linear_model import LogisticRegression
            tr = [_matrix(df) for df in _batches(DBI, con, train_sql, batch_size)]
            Xa = np.concatenate([a for a, _ in tr]); ya = np.concatenate([b for _, b in tr])
            Xa = (np.where(np.isnan(Xa), mean, Xa) - mean) / scale
            full = LogisticRegression(penalty=None, max_iter=1000).fit(Xa, ya)
            Xt = np.concatenate([(np.where(np.isnan(a), mean, a) - mean) / scale for a, _ in
                                 (_matrix(df) for df in _batches(DBI, con, test_sql, batch_size))])
            reference = round(float(roc_auc_score(np.concatenate(labels), full.predict_proba(Xt)[:, 1])), 6)
        result.update({"backend": backend, "replicate": replicate, "rows": n_rows, "batch_size": batch_size,
                "train_batches": n_batches, "stable_schema": len(schemas) == 1, "schema": sorted(schemas)[0],
                "missing_values_imputed": n_missing, "max_training_rows_held": max_rows_held, "max_batch_mb": round(max_batch_bytes / 2**20, 3),
                "coef": [round(float(c), 6) for c in model.coef_[0]], "auc": round(auc, 6),
                "auc_full_batch_reference": reference,
                "prep_s": round(prep, 1), "train_s": round(train_s, 1), "peak_rss_mb": round(_rss_mb())})
        return result
    finally:
        for s in ((write,) if backend == "duckdb" else (cdm_schema, write)):
            try:
                DBI.dbExecute(con, f"DROP SCHEMA IF EXISTS {s} CASCADE")
            except Exception:
                pass
        # cleanup check: no schema created by this run is left behind
        left = DBI.dbGetQuery(con, "SELECT COUNT(*) AS n FROM information_schema.schemata WHERE schema_name IN "
                                   f"('{write}'" + ("" if backend == "duckdb" else f", '{cdm_schema}'") + ")").to_pandas()
        result["schemas_left_after_cleanup"] = int(left["n"][0])
        DBI.dbDisconnect(con)
        result["connection_closed"] = True


if __name__ == "__main__":
    backend = sys.argv[1] if len(sys.argv) > 1 else "duckdb"
    if len(sys.argv) > 2:
        print(json.dumps(run(backend, int(sys.argv[2]))))
    else:
        import subprocess
        for k in (1, 20, 100):                               # each size in a fresh process
            out = subprocess.run([sys.executable, __file__, backend, str(k)], capture_output=True, text=True)
            line = [l for l in out.stdout.splitlines() if l.startswith("{")]
            print(line[-1] if line else out.stderr[-1500:], flush=True)
