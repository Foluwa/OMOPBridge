"""R warnings behave alike for package calls, R functions and r.eval, embedded and in an RSession,
and R's own options(warn=) is honoured. Native R (Rscript) is the reference."""
import gc
import os
import shutil
import subprocess
import warnings

import pytest

import omopbridge as ob

F = ("function() { warning(structure(class = c('my_warning', 'warning', 'condition'), "
     "list(message = 'first', call = NULL))); warning('second'); 'value' }")


class Calls:
    """The same R code as a package call, as an R function value and through r.eval."""
    def __init__(self, r, base):
        self.r, self.base = r, base

    def run(self, kind, code):
        if kind == "package":
            return self.base.eval(self.r.expr(code))
        if kind == "function":
            return self.r.eval(f"function() {code}", convert="preserve")()
        return self.r.eval(code)


KINDS = ("package", "function", "r.eval")


@pytest.fixture(scope="module", params=["embedded", "rsession"])
def calls(request):
    if request.param == "embedded":
        yield Calls(ob.r, ob.import_package("base"))
        return
    if os.name != "posix":
        pytest.skip("RSession needs POSIX")
    with ob.RSession() as s:
        yield Calls(s.r, s.import_package("base"))


@pytest.fixture(autouse=True)
def _restore_options(calls):
    calls.r.eval("{.omb_old <- options('warn', 'warning.expression'); NULL}")
    yield
    calls.r.eval("{options(warn = 0, warning.expression = NULL); options(.omb_old); NULL}")


def outcome(fn):
    """(value or exception, [warnings])"""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            value = fn()
        except ob.RExecutionError as e:
            value = e
    return value, [w.message for w in caught if issubclass(w.category, ob.RWarning)]


def texts(found):
    return [str(w).split(": ", 1)[1] for w in found]


def native(level):
    """Native R at options(warn = level): (value or error message, warnings it reports)."""
    script = (f"f <- {F}\noptions(warn = {level})\n"
              "x <- tryCatch(f(), error = function(e) paste('ERROR', conditionMessage(e)))\n"
              "cat('VALUE', x, '\\n')\n"
              "w <- if (exists('last.warning', envir = baseenv())) names(get('last.warning', envir = baseenv()))\n"
              "cat('LAST', paste(w, collapse = '|'), '\\n')\n")
    p = subprocess.run([shutil.which("Rscript"), "--vanilla", "-"], input=script, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    lines = dict(l.strip().split(" ", 1) if " " in l.strip() else (l.strip(), "") for l in p.stdout.splitlines())
    reported = [w for w in ("first", "second") if w in p.stderr]
    return lines["VALUE"].strip(), reported


@pytest.mark.parametrize("level", [-1, 0, 1, 2])
@pytest.mark.parametrize("kind", KINDS)
def test_every_warn_level_agrees_with_native_r(calls, kind, level):
    expected, reported = native(level)
    calls.r.eval(f"{{options(warn = {level}); NULL}}")
    value, found = outcome(lambda: calls.run(kind, f"({F})()"))
    if expected.startswith("ERROR "):
        assert isinstance(value, ob.RExecutionError), (value, expected)
        assert value.r_message == expected[len("ERROR "):] and "error" in value.r_classes
    else:
        assert value == expected
    assert texts(found) == reported
    assert calls.r.eval("getOption('warn')") == level               # never reset


@pytest.mark.parametrize("kind", KINDS)
def test_messages_classes_and_order(calls, kind):
    value, found = outcome(lambda: calls.run(kind, f"({F})()"))
    assert value == "value" and texts(found) == ["first", "second"]
    assert [w.r_classes[0] for w in found] == ["my_warning", "simpleWarning"]
    assert all("warning" in w.r_classes for w in found)


@pytest.mark.parametrize("kind", KINDS)
def test_warnings_stay_with_the_call_that_produced_them(calls, kind):
    _, a = outcome(lambda: calls.run(kind, "{warning('one'); 1}"))
    value, b = outcome(lambda: calls.run(kind, "{warning('two'); stop('bad')}"))
    error, c = outcome(lambda: calls.run(kind, "stop('unrelated')"))
    _, d = outcome(lambda: calls.run(kind, "1 + 1"))
    assert (texts(a), texts(b), c, d) == (["one"], ["two"], [], [])
    assert value.r_message == "bad" and error.r_message == "unrelated"


HANDLED = {
    "suppressWarnings": ("suppressWarnings({warning('w'); 1})", 1.0, []),
    "tryCatch": ("tryCatch(warning('w'), warning = function(e) 'handled')", "handled", []),
    "muffled": ("withCallingHandlers({warning('w'); 1}, warning = function(e) invokeRestart('muffleWarning'))", 1.0, []),
    "observed": ("withCallingHandlers({warning('w'); 1}, warning = function(e) NULL)", 1.0, ["w"]),
    "immediate": ("{warning('w', immediate. = TRUE); 1}", 1.0, ["w"]),
    "no_call": ("{warning('w', call. = FALSE); 1}", 1.0, ["w"]),
    "coercion": ("is.na(as.integer('x'))", True, ["NAs introduced by coercion"]),
    "hidden_then_shown": ("{options(warn = -1); warning('hidden'); options(warn = 0); warning('shown'); 1}", 1.0, ["shown"]),
    "expression": ("{options(warning.expression = quote(assign('omb_we', TRUE, globalenv()))); warning('w'); "
                   "options(warning.expression = NULL); get('omb_we', globalenv())}", True, []),
}


@pytest.mark.parametrize("case", sorted(HANDLED))
@pytest.mark.parametrize("kind", KINDS)
def test_r_code_that_controls_its_own_warnings(calls, kind, case):
    code, expected, shown = HANDLED[case]
    value, found = outcome(lambda: calls.run(kind, code))
    assert value == expected and texts(found) == shown


@pytest.mark.parametrize("kind", KINDS)
def test_warnings_made_errors_during_a_call(calls, kind):
    value, found = outcome(lambda: calls.run(kind, "{warning('before'); options(warn = 2); warning('stops'); 1}"))
    assert isinstance(value, ob.RExecutionError) and "(converted from warning) stops" in value.r_message
    assert texts(found) == ["before"]


@pytest.mark.parametrize("kind", KINDS)
def test_rlang_parent_conditions_survive_alongside_warnings(calls, kind):
    value, found = outcome(lambda: calls.run(
        kind, "{warning('w'); rlang::abort('outer', parent = simpleError('inner'))}"))
    assert value.r_cause["message"] == "inner" and "rlang_error" in value.r_classes and texts(found) == ["w"]


@pytest.mark.parametrize("kind", KINDS)
def test_python_filters_apply(calls, kind):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        warnings.filterwarnings("ignore", category=ob.RWarning)
        assert calls.run(kind, "{warning('w'); 1}") == 1.0
    assert caught == []
    with warnings.catch_warnings():
        warnings.simplefilter("error", category=ob.RWarning)
        with pytest.raises(ob.RWarning, match="w-error"):
            calls.run(kind, "{omb_ran <- TRUE; warning('w-error'); 1}")
    assert calls.r.eval("2 + 2") == 4.0                              # still in step


def test_r_eval_warnings_point_at_the_callers_line():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        ob.r.eval("{warning('here'); 1}")
    assert caught[0].filename == __file__


def test_warnings_as_errors_leak_nothing_in_a_session(monkeypatch):
    import omopbridge.session as S
    monkeypatch.setattr(S, "_TESTING", True)
    with ob.RSession() as s:
        def size():
            gc.collect()
            s.r._test("registry")
            return s.r._test("registry")["size"]
        start = size()
        for _ in range(5):
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                with pytest.raises(ob.RWarning):
                    s.r.eval("{warning('w'); lm(dist ~ speed, cars)}")
        assert size() == start and s.r.eval("1 + 1") == 2.0
