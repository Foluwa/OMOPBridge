"""Stage-1 analytical feasibility: OMOPBridge vs independent native R (Rscript).
Each experiment returns comparable numbers; native R runs the same code in a fresh
process with the same library paths and seed. Usage: feasibility.py [experiment ...]"""
import json, os, subprocess, sys, traceback
import numpy as np
import pandas as pd
from omopbridge import Environment, RObject, import_package, r

env = Environment("feasibility", isolated=False)
env.activate()
LIB = str(env.library)
base = import_package("base")
results = {}


def native(code):
    """Run R code in a fresh Rscript with the environment library first; returns parsed JSON."""
    full = f'.libPaths(c("{LIB}", .libPaths())); suppressPackageStartupMessages({{{code}}})'
    out = subprocess.run(["Rscript", "-e", full], capture_output=True, text=True, timeout=600)
    if out.returncode != 0:
        raise RuntimeError(out.stderr[-800:])
    return json.loads(out.stdout.strip().splitlines()[-1])


def close(a, b, tol=1e-10):
    a, b = np.asarray(a, dtype=float).ravel(), np.asarray(b, dtype=float).ravel()   # jsonlite wraps scalars
    return a.shape == b.shape and np.allclose(a, b, rtol=tol, atol=tol, equal_nan=True)


def exp_forecast():
    fc = import_package("forecast")
    ap = r.eval("datasets::AirPassengers", convert="preserve")
    base.set_seed(1)
    fit = fc.auto_arima(ap)
    f = fc.forecast(fit, h=12)
    mean = base.as_numeric(f["mean"])
    acc = base.as_numeric(fc.accuracy(fit))
    ref = native('library(forecast); set.seed(1); fit <- auto.arima(AirPassengers); f <- forecast(fit, h = 12); '
                 'cat(jsonlite::toJSON(list(mean = as.numeric(f$mean), acc = as.numeric(accuracy(fit)), '
                 'order = arimaorder(fit)), digits = NA))')
    return {"classes": [fit.classes, f.classes], "order": base.as_numeric(fc.arimaorder(fit)),
            "match_mean": close(mean, ref["mean"]), "match_acc": close(acc, ref["acc"]),
            "match_order": list(map(int, base.as_numeric(fc.arimaorder(fit)))) == ref["order"]}


def exp_fable():
    ts_, fbl, fab = import_package("tsibble"), import_package("fable"), import_package("fabletools")
    dates = pd.date_range("2020-01-01", periods=60, freq="D")
    rng = np.random.default_rng(3)
    df = pd.DataFrame({"day": [d.date() for d in dates], "value": 100 + np.cumsum(rng.normal(0, 1, 60))})
    tsb = ts_.as_tsibble(df, index=r.expr("day"))
    mbl = fab.model(tsb, ets=r.expr("fable::ETS(value)"))
    fc = fab.forecast(mbl, h=7)
    out_cols = import_package("dplyr").select(import_package("tibble").as_tibble(fc), r.expr("day"), r.expr(".mean"))
    mean = out_cols.to_pandas()[".mean"].tolist()          # distribution column left in R (generic gap, see report)
    vals = ",".join(repr(float(v)) for v in df["value"])
    ref = native(f'library(fable); library(tsibble); df <- data.frame(day = as.Date("2020-01-01") + 0:59, value = c({vals})); '
                 'tsb <- as_tsibble(df, index = day); fc <- fabletools::forecast(fabletools::model(tsb, ets = ETS(value)), h = 7); '
                 'cat(jsonlite::toJSON(list(mean = fc$.mean), digits = NA))')
    return {"classes": [tsb.classes[:2], mbl.classes[:2], fc.classes[:2]], "match_mean": close(mean, ref["mean"]),
            "first_mean": mean[0]}


def exp_tidymodels():
    rs, rec, ps, wf, ys = (import_package(n) for n in ("rsample", "recipes", "parsnip", "workflows", "yardstick"))
    mtcars = r.eval("datasets::mtcars", convert="preserve").to_pandas().reset_index(drop=True)
    base.set_seed(42)
    split = rs.initial_split(mtcars, prop=0.75)
    train, test = rs.training(split), rs.testing(split)
    recipe = rec.step_normalize(rec.recipe(r.formula("mpg ~ wt + hp + disp"), data=train), rec.all_predictors())
    flow = wf.add_model(wf.add_recipe(wf.workflow(), recipe), ps.set_engine(ps.linear_reg(), "lm"))
    fitted = import_package("generics").fit(flow, data=train)
    pred = import_package("stats").predict(fitted, test)
    rmse = ys.rmse_vec(base["[["](test, "mpg"), base["[["](pred, ".pred"))
    ref = native('library(rsample); library(recipes); library(parsnip); library(workflows); library(yardstick); set.seed(42); df <- mtcars; rownames(df) <- NULL; split <- initial_split(df, prop = 0.75); '
                 'tr <- training(split); te <- testing(split); '
                 'rcp <- step_normalize(recipe(mpg ~ wt + hp + disp, data = tr), all_predictors()); '
                 'f <- fit(add_model(add_recipe(workflow(), rcp), set_engine(linear_reg(), "lm")), data = tr); '
                 'p <- predict(f, te); cat(jsonlite::toJSON(list(pred = p$.pred, rmse = rmse_vec(te$mpg, p$.pred)), digits = NA))')
    return {"classes": [split.classes[:2], fitted.classes[:2]], "rmse": rmse,
            "match_pred": close(pred.to_pandas()[".pred"], ref["pred"]), "match_rmse": close([rmse], [ref["rmse"]])}


def exp_mlr3():
    m3 = import_package("mlr3"); import_package("mlr3learners")
    mtcars = r.eval("datasets::mtcars", convert="preserve")
    task = m3.as_task_regr(mtcars, target="mpg")
    learner = m3.lrn("regr.lm")
    out = {"task_classes": task.classes, "learner_classes": learner.classes}
    train = learner["train"]                                   # an R6 method: a closure handle
    out["method_handle"] = train.typeof
    out["method_callable_from_python"] = callable(train)
    base.do_call(train, base.list(task))                       # calling an R6 method via do.call (works today)
    pred = base.do_call(learner["predict"], base.list(task))
    score = base.as_numeric(base.do_call(pred["score"], base.list(m3.msr("regr.rmse"))))
    base.set_seed(7)
    rr = m3.resample(task, m3.lrn("regr.lm"), m3.rsmp("cv", folds=3))
    agg = base.as_numeric(base.do_call(rr["aggregate"], base.list(m3.msr("regr.rmse"))))
    ref = native('library(mlr3); library(mlr3learners); t <- as_task_regr(mtcars, target = "mpg"); l <- lrn("regr.lm"); '
                 'l$train(t); s <- l$predict(t)$score(msr("regr.rmse")); set.seed(7); '
                 'rr <- resample(t, lrn("regr.lm"), rsmp("cv", folds = 3)); '
                 'cat(jsonlite::toJSON(list(score = unname(s), agg = unname(rr$aggregate(msr("regr.rmse")))), digits = NA))')
    out.update(match_score=close(score, [ref["score"]]), match_resample=close(agg, [ref["agg"]]), score=score)
    return out


def exp_mlr3db():
    m3, m3db, DBI, dplyr = (import_package(n) for n in ("mlr3", "mlr3db", "DBI", "dplyr"))
    import_package("mlr3learners")
    con = r.eval("local({con <- DBI::dbConnect(duckdb::duckdb()); df <- mtcars; df$row_id <- seq_len(nrow(df)); "
                 "DBI::dbWriteTable(con, 'cars', df); con})", convert="preserve")
    tbl = dplyr.tbl(con, "cars")
    gen = m3db["DataBackendDplyr"]                               # an R6 class generator (exported object)
    backend = base.do_call(gen["new"], base.list(data=tbl, primary_key="row_id"))   # R6 $new via do.call
    task = m3.as_task_regr(backend, target="mpg")
    learner = m3.lrn("regr.lm")
    base.do_call(learner["train"], base.list(task))
    score = base.as_numeric(base.do_call(base.do_call(learner["predict"], base.list(task))["score"],
                                         base.list(m3.msr("regr.rmse"))))
    ref = native('library(mlr3); library(mlr3learners); t <- as_task_regr(mtcars, target = "mpg"); l <- lrn("regr.lm"); '
                 'l$train(t); cat(jsonlite::toJSON(list(s = unname(l$predict(t)$score(msr("regr.rmse")))), digits = NA))')
    out = {"generator_classes": gen.classes, "backend_classes": backend.classes,
           "rows_via_backend": int(base.as_numeric(backend["nrow"])[0]) if not isinstance(base.as_numeric(backend["nrow"]), float) else int(base.as_numeric(backend["nrow"])),
           "source_still_lazy": tbl.is_lazy_table, "match_score_vs_in_memory": close(score, [ref["s"]])}
    DBI.dbDisconnect(con, shutdown=True)
    return out


def exp_andromeda():
    an, dplyr = import_package("Andromeda"), import_package("dplyr")
    a = an.andromeda(cars=r.eval("datasets::mtcars", convert="preserve"))
    cars = a["cars"]
    q = dplyr.summarise(dplyr.group_by(cars, r.expr("cyl")), n=r.expr("dplyr::n()"), mpg=r.expr("mean(mpg)"))
    res = dplyr.collect(dplyr.arrange(q, r.expr("cyl"))).to_pandas()
    fn = r.eval("function(batch) nrow(batch)", convert="preserve")
    sizes = an.batchApply(cars, fn, batchSize=10)
    ref = native('library(Andromeda); a <- andromeda(cars = mtcars); x <- dplyr::collect(dplyr::arrange(dplyr::summarise('
                 'dplyr::group_by(a$cars, cyl), n = dplyr::n(), mpg = mean(mpg)), cyl)); '
                 'cat(jsonlite::toJSON(list(mpg = x$mpg, n = x$n), digits = NA))')
    out = {"classes": a.classes, "table_lazy": cars.is_lazy_table, "match": close(res["mpg"], ref["mpg"]),
           "batch_sizes": sizes if isinstance(sizes, list) else str(sizes)}
    try:                                                       # a Python function as an R callback
        an.batchApply(cars, lambda b: 1, batchSize=10)
        out["python_callback"] = "accepted"
    except Exception as e:
        out["python_callback"] = f"{type(e).__name__}: {str(e).splitlines()[0][:120]}"
    an.close(a)
    return out


for name in (sys.argv[1:] or ["forecast", "fable", "tidymodels", "mlr3", "mlr3db", "andromeda"]):
    try:
        results[name] = {"ok": True, **globals()[f"exp_{name}"]()}
    except Exception as e:
        results[name] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:400]}", "trace": traceback.format_exc()[-1200:]}
    print(name, json.dumps(results[name], default=str)[:900], flush=True)
