"""Phase 0-2 gates: universal loader, naming, dispatch, errors, objects and native-R equivalence."""
import inspect
import json
import os
import subprocess
import sys
import threading

import numpy as np
import pandas as pd
import pytest

from conftest import run_r
from omopbridge import (AmbiguousNameError, ArgumentError, ExportNotFoundError, InvalidHandleError,
                        PackageNotFoundError, RExecutionError, RObject, RWarning, configure,
                        import_package, r)
from omopbridge.exceptions import RuntimeStateError

OMOP_PACKAGES = ("CDMConnector", "omopgenerics", "omock", "PatientProfiles", "CodelistGenerator")


# -- loader and no-OMOP gate -------------------------------------------------------
def test_universal_gate_without_omop_packages(tmp_path):
    """Run the first-release workflow where no OMOP package is installed at all."""
    empty = tmp_path / "empty-lib"
    empty.mkdir()
    script = r'''
import json, sys
from omopbridge import import_package, r, PackageNotFoundError
stats = import_package("stats")
test = stats.t_test(x=[23, 25, 28, 30], y=[20, 22, 24, 26])
model = stats.lm(formula=r.formula("weight ~ age"), data={"age": [25, 35, 45, 55], "weight": [65, 72, 80, 85]})
coef = stats.coef(model).to_python()
missing = []
for name in sys.argv[1:]:
    try:
        import_package(name)
    except PackageNotFoundError:
        missing.append(name)
loaded = list(r.eval("loadedNamespaces()"))
print(json.dumps({"classes": list(test.classes), "coef": coef, "missing": missing, "loaded": loaded,
                  "modules": sorted(m for m in sys.modules if "omop" in m.lower() and "__editable__" not in m)}))
'''
    # Hide every other place R could find packages: the user's ~/.Renviron and ~/.Rprofile (which can
    # set R_LIBS_USER themselves) and OMOPBridge's managed library.
    blank = tmp_path / "blank"
    blank.write_text("", encoding="utf-8")
    env = dict(os.environ, R_LIBS_USER=str(empty), R_LIBS=str(empty), R_LIBS_SITE=str(empty),
               R_ENVIRON_USER=str(blank), R_PROFILE_USER=str(blank), OMOPBRIDGE_HOME=str(tmp_path / "home"))
    out = subprocess.run([sys.executable, "-c", script, *OMOP_PACKAGES], env=env, check=True,
                         capture_output=True, text=True, cwd=str(tmp_path))
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["classes"] == ["htest"]
    assert data["coef"] == pytest.approx([48.3, 0.68], rel=1e-12)
    assert data["missing"] == list(OMOP_PACKAGES)  # really absent from this environment
    assert not set(OMOP_PACKAGES) & set(data["loaded"])
    assert data["modules"] == ["omopbridge", "omopbridge._rpy2_backend", "omopbridge._session_child", "omopbridge.applications", "omopbridge.artifacts", "omopbridge.backend",
                               "omopbridge.compatibility", "omopbridge.conversion",
                               "omopbridge.environment",
                               "omopbridge.exceptions", "omopbridge.introspection",
                               "omopbridge.objects", "omopbridge.package", "omopbridge.runtime", "omopbridge.session"]


def test_missing_package_is_import_error():
    with pytest.raises(PackageNotFoundError) as err:
        import_package("noSuchPackageXYZ")
    assert isinstance(err.value, ImportError) and "not installed" in str(err.value)
    with pytest.raises(PackageNotFoundError):
        import_package("not a/valid name")


def test_unregistered_fixture_without_source_changes(fx):
    assert fx.version == "0.0.1"
    assert "make_s3" in fx.list_functions() and "answer" not in fx.list_functions()
    assert "answer" in fx.list_exports() and fx.answer == 42
    assert fx.describe("variadic")["parameters"] == ["x", "..."]
    assert fx.describe("answer")["kind"] == "data"


def test_diagnostics():
    info = configure().info()
    assert info["r_version"].startswith("R version")
    assert info["r_lib_paths"] and info["python"].startswith("3.")


# -- names and aliases ---------------------------------------------------------------
def test_exact_names_and_aliases():
    stats, base = import_package("stats"), import_package("base")
    assert stats["t.test"] is stats.t_test
    assert base.as_data_frame is base["as.data.frame"]
    assert stats.resolve("t_test") == "t.test"
    assert "t_test" in dir(stats) and "t.test" not in dir(stats)
    with pytest.raises(ExportNotFoundError) as err:
        stats["t_test"]  # item access is exact-name only
    assert isinstance(err.value, KeyError)
    with pytest.raises(ExportNotFoundError, match="Did you mean"):
        stats.t_tset
    assert isinstance(base["if"], object)  # reserved words are reachable by exact name


def test_alias_collisions_are_never_resolved_silently(fx):
    assert fx["do.it"]() == "dot" and fx.doIt() == "camel"
    with pytest.raises(AmbiguousNameError, match="do.it"):
        fx.do_it


# -- dispatch ----------------------------------------------------------------------
def test_argument_aliases_errors_and_omitted_defaults(fx):
    base = import_package("base")
    assert base.mean(x=[1.0, float("nan"), 3.0], na_rm=True) == 2.0  # S3 method argument alias
    assert fx.kw_after_dots(alpha_value=5) == 5
    assert fx.with_defaults() == "x10"  # omitted: R evaluates the lazy default
    assert fx.with_defaults(n=3) == "x3"
    with pytest.raises(ArgumentError, match="no argument 'y'"):
        base.identity(1, y=2)
    with pytest.raises(ArgumentError, match="same R argument"):
        fx.kw_after_dots(alpha_value=1, **{"alpha.value": 2})


def test_missing_versus_null_and_positional(fx):
    assert fx.arg_state() == "missing"
    assert fx.arg_state(r.missing) == "missing"
    assert fx.arg_state(None) == "null"
    assert fx.arg_state(1) == "value"
    assert fx.positional(1, r.missing, 3) == [False, True, False]
    out = fx.variadic(1, 2, k="v")
    assert out["x"].to_python() == 1
    dots = out["dots"]
    assert dots.names == ["", "k"] and dots[0].to_python() == 2 and dots["k"].to_python() == "v"
    from omopbridge import ConversionError
    with pytest.raises(ConversionError, match="duplicate or empty names"):
        out.to_python()  # a partially named list cannot become a dict losslessly


def test_calls_are_readable_r_calls(fx):
    assert fx.caller_name(x=[1, 2, 3]) == "x"  # arguments are bound, not inlined
    model = import_package("stats").lm(formula=r.formula("weight ~ age"),
                                       data={"age": [1, 2, 3], "weight": [2, 4, 7]})
    assert str(model["call"]) == "stats::lm(formula = formula, data = data)"


def test_original_r_errors_and_warnings(fx):
    with pytest.raises(RExecutionError) as err:
        import_package("base").stop("boom")
    assert err.value.r_message == "boom" and err.value.function == "base::stop"
    with pytest.raises(RExecutionError) as err:
        fx.fail_me()
    assert err.value.r_message == "custom failure"
    assert err.value.r_classes[0] == "bridge_error"
    with pytest.warns(RWarning, match="careful"):
        assert fx.warn_me() == 1


def test_nonstandard_evaluation_with_r_expr():
    dplyr = import_package("dplyr")
    df = pd.DataFrame({"x": [1, 2, 3], "g": ["a", "b", "b"]})
    out = dplyr.filter(df, r.expr("x > 1"))
    assert "tbl_df" not in out.classes and "data.frame" in out.classes
    assert out.to_python(converter="pandas")["x"].tolist() == [2, 3]
    tib = dplyr.summarise(dplyr.group_by(dplyr.as_tibble(df), r.expr("g")), n=r.expr("dplyr::n()"))
    assert "tbl_df" in tib.classes
    assert tib.to_python() == {"g": ["a", "b"], "n": [1, 2]}


def test_invoke_options_do_not_collide_with_r_arguments():
    base = import_package("base")
    assert isinstance(base.sum.invoke([1, 2], convert="preserve"), RObject)
    assert base.sum.invoke([[1, 2]], {"na.rm": True}) == 3


def test_calls_are_serialised_across_threads():
    stats = import_package("stats")
    results, errors = [], []

    def work(i):
        try:
            results.append(stats.sd([i, i + 1.0, i + 2.0]))
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and results == [1.0] * 8


def test_fork_is_detected():
    rt = configure()
    pid = rt.pid
    rt.pid = -1
    try:
        with pytest.raises(RuntimeStateError):
            import_package("base").identity(1)
    finally:
        rt.pid = pid


# -- introspection ----------------------------------------------------------------
def test_signatures_metadata_and_help():
    stats, base = import_package("stats"), import_package("base")
    assert str(inspect.signature(stats.t_test)) == "(x, *args, **kwargs)"
    sig = inspect.signature(stats.sd)
    assert list(sig.parameters) == ["x", "na_rm"] and repr(sig.parameters["na_rm"].default) == "FALSE"
    d = base.describe("sum")
    assert d["kind"] == "primitive" and d["parameters"] == ["...", "na.rm"]
    sd = stats.describe("sd")
    assert sd["arguments"][1] == {"name": "na.rm", "python_name": "na_rm", "variadic": False,
                                  "required": False, "default": "FALSE", "default_kind": "literal",
                                  "type": "unknown", "type_source": "unknown"}
    assert sd["arguments"][0]["required"] is True
    assert stats.describe("t_test")["s3_generic"] is True
    assert "Student's t-Test" in stats.t_test.__doc__
    meta = stats.metadata()
    json.dumps(meta)
    assert {"name": "t.test", "python_name": "t_test", "kind": "function"} in meta["exports"]


def test_datasets():
    datasets, survival = import_package("datasets"), import_package("survival")
    assert "mtcars" in datasets.list_datasets()
    assert datasets.dataset("mtcars").to_python(converter="pandas").shape == (32, 11)
    lung = survival.dataset("lung")  # stored inside the 'cancer' data file
    assert "data.frame" in lung.classes
    with pytest.raises(ExportNotFoundError):
        datasets.dataset("noSuchData")


# -- objects ---------------------------------------------------------------------
def test_unknown_s3_s4_objects_round_trip(fx):
    a, b = fx.make_s3([1, 2]), fx.make_s4([3.5, 4.5])
    assert a.classes == ("BridgeS3",) and b.classes == ("BridgeS4",) and b.is_s4
    assert fx.s3_value(a) == [1, 2]
    assert fx.bridge_value(b) == [3.5, 4.5]
    assert b.slot("value").to_python() == [3.5, 4.5] and b.slot_names == ["value"]
    from omopbridge import ConversionError
    with pytest.raises(ConversionError):
        b.to_python()


def test_object_ownership_is_enforced():
    good = import_package("base").identity({"a": 1})
    foreign = RObject(good.rpy2, runtime=object())
    with pytest.raises(InvalidHandleError):
        import_package("base").identity(foreign)


def test_print_and_navigation():
    stats = import_package("stats")
    test = stats.t_test(x=[23, 25, 28, 30], y=[20, 22, 24, 26])
    assert "Welch Two Sample t-test" in str(test)
    assert "p.value" in test and test["p.value"].to_python() < 0.2
    assert test[2].to_python() == test["p.value"].to_python()
    with pytest.raises(KeyError):
        test["nope"]
    with pytest.raises(IndexError):
        test[99]


def test_representative_packages():
    survival, matrix, ggplot2 = (import_package(n) for n in ("survival", "Matrix", "ggplot2"))
    stats, base = import_package("stats"), import_package("base")
    lung = survival.dataset("lung")
    fit = survival.coxph(r.formula("survival::Surv(time, status) ~ age"), data=lung)
    assert fit.classes == ("coxph",)
    native = float(run_r('library(survival); cat(sprintf("%.17g", '
                         'coef(coxph(Surv(time, status) ~ age, data = lung))))'))
    assert stats.coef(fit).to_python() == pytest.approx(native, rel=1e-12)

    sparse = matrix.sparseMatrix(i=[1, 3], j=[2, 3], x=[4.0, 5.0], dims=[3, 3])
    assert sparse.is_s4 and sparse.classes == ("dgCMatrix",)
    assert base.dim(sparse) == [3, 3]
    assert matrix.nnzero(sparse) == 2
    assert np.asarray(base.as_matrix(sparse)).tolist() == [[0, 4, 0], [0, 0, 0], [0, 0, 5]]

    df = pd.DataFrame({"x": [1, 2], "y": [3.0, 4.0]})
    plot = ggplot2.ggplot(df, ggplot2.aes(r.expr("x"), r.expr("y")))
    layered = base["+"](plot, ggplot2.geom_point())
    assert "ggplot" in " ".join(layered.r_class).lower()


# -- native R equivalence -----------------------------------------------------------
def test_native_r_equivalence_for_general_statistics():
    stats = import_package("stats")
    x, y = [23, 25, 28, 30, 32], [20, 22, 24, 26, 28]
    got = stats.t_test(x=x, y=y)
    native = run_r('t <- t.test(c(23L,25L,28L,30L,32L), c(20L,22L,24L,26L,28L)); '
                   'cat(sprintf("%.17g", c(t$statistic, t$parameter, t$p.value, t$conf.int)))')
    expected = [float(v) for v in native.split()]
    observed = [got["statistic"].to_python(), got["parameter"].to_python(),
                got["p.value"].to_python(), *got["conf.int"].to_python()]
    assert observed == expected  # same R, same algorithm: bit-identical

    df = pd.DataFrame({"age": [25, 35, 45, 55], "weight": [65, 72, 80, 85]})
    model = stats.lm(formula=r.formula("weight ~ age"), data=df)
    native = run_r('m <- lm(weight ~ age, data = data.frame(age = c(25L,35L,45L,55L), '
                   'weight = c(65L,72L,80L,85L))); cat(sprintf("%.17g", c(coef(m), fitted(m))))')
    expected = [float(v) for v in native.split()]
    assert stats.coef(model).to_python() + stats.fitted(model).to_python() == expected
    assert stats.coef(model).names == ["(Intercept)", "age"]


def test_native_r_equivalence_for_fixture(fx, fixture_lib):
    native = run_r('library(bridgefixture); cat(bridge_value(make_s4(c(1.5, 2))), '
                   'with_defaults(), s3_value(make_s3(3L)))', lib=fixture_lib)
    assert native.split() == ["1.5", "2", "x10", "3"]
    assert fx.bridge_value(fx.make_s4([1.5, 2.0])) == [1.5, 2.0]
    assert fx.with_defaults() == "x10" and fx.s3_value(fx.make_s3(3)) == 3


def test_missing_optional_r_packages_skip_or_fail_by_profile(monkeypatch):
    """Missing optional R packages are a skip with the reason, but a failure where the validation
    profile requires them (OMOPBRIDGE_REQUIRE_R_PACKAGES=1)."""
    from conftest import require_r_packages
    absent = "ombNoSuchPackage123"
    monkeypatch.delenv("OMOPBRIDGE_REQUIRE_R_PACKAGES", raising=False)
    with pytest.raises(pytest.skip.Exception, match=absent):
        require_r_packages("stats", absent)
    monkeypatch.setenv("OMOPBRIDGE_REQUIRE_R_PACKAGES", "1")
    with pytest.raises(pytest.fail.Exception, match=absent):
        require_r_packages("stats", absent)
    require_r_packages("stats")                       # installed: nothing happens
