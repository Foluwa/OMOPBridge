"""Generic interoperability corrections from the analytical feasibility study (stage 1):

G1  pandas conversion of lists / list-columns whose elements stay preserved R objects
G2  R function values (closures, builtins, R6 methods and constructors) are callable

The workflows that demonstrated the gaps (fable, mlr3) run in a subprocess with the
feasibility environment (validation/feasibility/stage1_install.py) and are compared with
native R; they skip with a reason when that environment is absent."""
import json
import subprocess
import sys
import textwrap

import pandas as pd
import pytest

from conftest import r_missing_packages, run_r
from omopbridge import Environment, RExecutionError, RObject, RWarning, import_package, missing, r

base = import_package("base")


# -- G1 -----------------------------------------------------------------------------------------
def test_list_of_preserved_objects_converts_to_pandas():
    x = r.eval("list(structure(list(a = 1), class = 'foo'), 2, structure(list(a = 3), class = 'foo'))",
               convert="preserve")
    s = x.to_python(converter="pandas")
    assert s.dtype == object and len(s) == 3
    assert isinstance(s[0], RObject) and s[0].classes == ("foo",) and s[1] == 2.0
    assert base.identical(s[2], r.eval("structure(list(a = 3), class = 'foo')", convert="preserve"))


def test_data_frame_list_column_of_preserved_objects():
    df = r.eval("local({d <- data.frame(id = 1:2); d$obj <- list(structure(list(1), class = 'foo'), "
                "structure(list(2), class = 'foo')); d})", convert="preserve").to_pandas()
    assert df["id"].tolist() == [1, 2] and all(isinstance(v, RObject) for v in df["obj"])
    assert [v.classes for v in df["obj"]] == [("foo",), ("foo",)]


# -- G2 -----------------------------------------------------------------------------------------
def test_r_function_values_are_callable_like_package_functions():
    f = r.eval("function(x, y = 2) x + y")
    assert f(1) == 3.0 and f(1, y=5) == 6.0
    assert f.invoke([1], {}, convert="preserve").typeof == "double"
    assert r.eval("sum")(1, 2, 3) == 6 and r.eval("`if`").typeof == "special"
    assert r.eval("function(x) missing(x)")(missing) is True             # r.missing omitted
    with pytest.raises(RExecutionError, match="non-numeric"):
        f("a")
    with pytest.warns(RWarning, match="careful"):
        assert r.eval("function() { warning('careful'); 1L }")() == 1
    with pytest.raises(TypeError, match="not a function"):
        r.eval("1:3", convert="preserve")()


def test_r6_methods_and_constructors_are_callable():
    if r_missing_packages(("R6",)):
        pytest.skip("R6 not installed")
    gen = r.eval("R6::R6Class('Counter', public = list(n = 0L, add = function(k = 1L) { self$n <- self$n + k; "
                 "invisible(self) }, get = function() self$n))")
    obj = gen["new"]()                                                    # constructor
    assert obj.classes == ("Counter", "R6")
    obj["add"](2)
    obj["add"](k=3)                                                       # R argument names
    assert obj["get"]() == 5                                              # state kept in the R6 object
    native = run_r("c <- R6::R6Class('C', public = list(n = 0L, add = function(k = 1L) { self$n <- self$n + k; "
                   "invisible(self) }))$new(); c$add(2L); c$add(k = 3L); cat(c$n)")
    assert str(obj["get"]()) == native


# -- the feasibility workflows (fable, mlr3) ---------------------------------------------------
def _feasibility_env():
    env = Environment("feasibility", isolated=False)
    have = set(env.installed()) if env.path.exists() else set()
    if not {"fable", "fabletools", "tsibble", "mlr3", "mlr3learners"} <= have:
        pytest.skip("feasibility environment not installed (python validation/feasibility/stage1_install.py)")
    return env


_WORKFLOWS = textwrap.dedent(r'''
    import json
    from omopbridge import Environment, RObject, import_package, r
    env = Environment("feasibility", isolated=False); env.activate()
    base = import_package("base"); fab = import_package("fabletools"); import_package("fable")
    tsb = import_package("tsibble").as_tsibble(
        r.eval('data.frame(day = as.Date("2020-01-01") + 0:29, value = cumsum(1:30))', convert="preserve"),
        index=r.expr("day"))
    fc = fab.forecast(fab.model(tsb, ets=r.expr("fable::ETS(value)")), h=3).to_pandas()   # G1: distribution column
    m3 = import_package("mlr3"); import_package("mlr3learners")
    task = m3.as_task_regr(r.eval("datasets::mtcars", convert="preserve"), target="mpg")
    learner = m3.lrn("regr.lm")
    learner["train"](task)                                                # G2: R6 methods
    score = learner["predict"](task)["score"].invoke([m3.msr("regr.rmse")], {}, convert="native")   # named -> list
    print(json.dumps({"columns": list(fc.columns), "dist_is_robject": all(isinstance(v, RObject) for v in fc["value"]),
                      "dist_classes": list(fc["value"][0].classes), "mean": fc[".mean"].tolist(),
                      "score": float(score[0] if isinstance(score, list) else score)}))
''')


def test_fable_and_mlr3_workflows_that_demonstrated_the_gaps():
    env = _feasibility_env()
    proc = subprocess.run([sys.executable, "-c", _WORKFLOWS], capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr[-2000:]
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert got["columns"] == [".model", "day", "value", ".mean"]
    assert got["dist_is_robject"] and got["dist_classes"][0] == "dist_normal"   # each element: a distribution object
    lib = str(env.library)
    native = json.loads(run_r(
        f'.libPaths(c("{lib}", .libPaths())); suppressPackageStartupMessages({{library(fable); library(mlr3); '
        'library(mlr3learners)}); tsb <- tsibble::as_tsibble(data.frame(day = as.Date("2020-01-01") + 0:29, '
        'value = cumsum(1:30)), index = day); fc <- fabletools::forecast(fabletools::model(tsb, ets = ETS(value)), h = 3); '
        't <- as_task_regr(mtcars, target = "mpg"); l <- lrn("regr.lm"); l$train(t); '
        'cat(jsonlite::toJSON(list(mean = fc$.mean, score = unname(l$predict(t)$score(msr("regr.rmse")))), digits = NA))'))
    assert pytest.approx(native["mean"], rel=1e-12) == got["mean"]
    assert pytest.approx(native["score"][0] if isinstance(native["score"], list) else native["score"], rel=1e-12) == got["score"]



def test_r_warnings_are_attributed_to_the_callers_line():
    """R warnings are re-issued as RWarning pointing at the user's code, not OMOPBridge
    internals, whichever call path is used (regression found after G2)."""
    import warnings as w
    base_ = import_package("base")
    fn = r.eval("function() { warning('careful'); 1L }")
    for call in (lambda: base_.as_integer("x"), lambda: base_.as_integer.invoke(["x"], {}), lambda: fn(),
                 lambda: fn.invoke([], {})):
        with w.catch_warnings(record=True) as caught:
            w.simplefilter("always")
            call()
        rw = [c for c in caught if issubclass(c.category, RWarning)]
        assert rw and rw[0].filename == __file__, [c.filename for c in rw]
