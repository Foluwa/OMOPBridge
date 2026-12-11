"""Errors raised inside r.eval carry R's message, classes, call and parent condition, as errors
from package calls do, in embedded execution and in an RSession. Values and unrelated
console output of r.eval are unchanged (warnings: test_r_warnings.py)."""
import os
import subprocess
import sys
import textwrap

import pytest

import omopbridge as ob


@pytest.fixture(scope="module", params=["embedded", "rsession"])
def r(request):
    if request.param == "embedded":
        yield ob.r
        return
    if os.name != "posix":
        pytest.skip("RSession needs POSIX")
    with ob.RSession() as s:
        yield s.r


def error(r, code):
    with pytest.raises(ob.RExecutionError) as e:
        r.eval(code)
    assert e.value.function is None
    return e.value


SIMPLE = ("simpleError", "error", "condition")
CASES = {
    # name: (R code, message, classes, call)
    "plain": ("stop('plain')", "plain", SIMPLE, ""),
    "in_a_function": ("{f <- function(a) stop('in f'); f(1)}", "in f", SIMPLE, "f(1)"),
    "no_call": ("stop('nc', call. = FALSE)", "nc", SIMPLE, ""),
    "classed": ("stop(structure(class = c('myError', 'error', 'condition'), list(message = 'm', call = NULL)))",
                "m", ("myError", "error", "condition"), ""),
    "several_lines": ("stop('line1\\nline2')", "line1\nline2", SIMPLE, ""),
    "unicode": ("stop('caf\\u00e9 \\u4e2d')", "café 中", SIMPLE, ""),
    "missing_object": ("no_such_thing_x", "object 'no_such_thing_x' not found", SIMPLE, ""),
    "missing_package": ("notAPackageX::f()", None, ("packageNotFoundError", "error", "condition"), "loadNamespace(x)"),
    "warning_as_error": ("{o <- options(warn = 2); on.exit(options(o)); f <- function() warning('esc'); "
                         "tryCatch(f(), finally = options(o))}", "(converted from warning) esc", SIMPLE, "f()"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_errors_keep_r_message_classes_and_call(r, case):
    code, message, classes, call = CASES[case]
    e = error(r, code)
    if message is not None:
        assert e.r_message == message
    assert e.r_classes[:len(classes)] == classes or e.r_classes == classes
    assert e.r_call == call and e.r_cause is None
    assert e.r_message in str(e)
    assert "eval(parse(" not in str(e)                  # OMOPBridge's own code is not reported


def test_syntax_errors_are_reported(r):
    for code, text in (("1 +", "unexpected end of input"), ("x y", "unexpected symbol")):
        e = error(r, code)
        assert text in e.r_message and "error" in e.r_classes and e.r_call == ""


def test_rlang_errors_keep_their_message_classes_and_parent(r):
    e = error(r, "rlang::abort('outer', class = 'my_rlang')")
    assert e.r_message == "outer" and e.r_classes[:2] == ("my_rlang", "rlang_error") and e.r_cause is None
    e = error(r, "rlang::abort('outer', parent = rlang::error_cnd('inner_class', message = 'inner cause'))")
    assert e.r_message.startswith("outer") and "rlang_error" in e.r_classes
    assert e.r_cause["message"] == "inner cause" and "inner_class" in e.r_cause["classes"]


def test_r_eval_and_package_calls_describe_an_error_alike():
    base = ob.import_package("base")
    code = "{f <- function() rlang::abort('same', parent = simpleError('why')); f()}"
    a = error(ob.r, code)
    with pytest.raises(ob.RExecutionError) as e:
        base.eval(ob.r.expr(code))
    b = e.value
    assert (a.r_message, a.r_classes, a.r_call, a.r_cause) == (b.r_message, b.r_classes, b.r_call, b.r_cause)


def test_values_and_later_calls_are_unaffected(r):
    assert r.eval("1 + 1") == 2.0 and r.eval("NULL") is None and r.eval("invisible(3)") == 3.0
    assert r.eval("tryCatch(stop('x'), error = function(e) 'caught')") == "caught"
    assert r.eval("'ok'") == "ok"
    assert r.eval("quote(x + 1)", convert="preserve").typeof == "language"
    assert r.eval("list(ok = FALSE, message = 'data, not an error')", convert="preserve")["message"] is not None
    error(r, "stop('once')")
    assert r.eval("2 + 2") == 4.0


def test_errors_keep_their_public_types(r):
    e = error(r, "stop('x')")
    assert isinstance(e, ob.OMOPBridgeError) and isinstance(e, RuntimeError)


def test_console_output_and_warnings():
    """Errors and warnings reach Python and are not repeated on the console; other output is."""
    script = textwrap.dedent('''
        import json, warnings
        import omopbridge as ob
        def run(code):
            print("<<" + code, flush=True)
            with warnings.catch_warnings(record=True) as w:
                warnings.simplefilter("always")
                try:
                    ob.r.eval(code)
                except ob.RExecutionError as e:
                    assert "unique-error" in str(e)
            print(">>", len(w), flush=True)
        ob.configure(); ob.r.eval("1")
        run("{cat('printed\\\\n'); message('a message'); warning('unique-warning'); stop('unique-error')}")
        run("{warning('success-warning'); 1}")
    ''')
    p = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    out = p.stdout + p.stderr
    assert "unique-error" not in out.replace("stop('unique-error')", "")
    assert "printed" in p.stdout and "a message" in out
    assert p.stdout.count(">> 1") == 2                  # each warning reaches Python, once
    assert "unique-warning" not in p.stderr             # and R does not also print it
