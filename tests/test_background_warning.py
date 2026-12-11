"""Embedded R outside the main thread warns once per process and still works; RSession calls
from background threads do not warn. (Serialised access is supported; interrupting it is not.)"""
import json
import subprocess
import sys
import textwrap

PRELUDE = textwrap.dedent('''
    import json, threading, warnings
    import omopbridge as ob
    def in_threads(fns):
        out = [None] * len(fns)
        def run(i):
            try: out[i] = ["ok", fns[i]()]
            except BaseException as e: out[i] = [type(e).__name__, str(e)]
        ts = [threading.Thread(target=run, args=(i,)) for i in range(len(fns))]
        [t.start() for t in ts]; [t.join() for t in ts]
        return out
    def caught(fn, action="always"):
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter(action)
            out = fn()
        return out, [[x.category.__name__, str(x.message), x.filename] for x in w if "main thread" in str(x.message)]
''')


def run(code):
    p = subprocess.run([sys.executable, "-c", PRELUDE + textwrap.dedent(code)], capture_output=True, text=True, timeout=120)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, p.stderr[-2000:]
    return json.loads(lines[-1][7:])


def test_warns_once_before_running_and_the_calls_still_work():
    out, warned, again = run('''
        ob.configure()
        out, warned = caught(lambda: in_threads([lambda i=i: ob.r.eval(f"{i} + 1") for i in range(8)]))
        _, again = caught(lambda: in_threads([lambda: ob.import_package("base").nchar("abc")]))
        print("RESULT " + json.dumps([out, warned, again]))
    ''')
    assert out == [["ok", i + 1.0] for i in range(8)]
    assert len(warned) == 1 and warned[0][0] == "RuntimeWarning" and "Use RSession" in warned[0][1]
    assert warned[0][2] == "<string>" and again == []                # the caller's code, once


def test_the_main_thread_never_warns():
    assert run('''
        _, w = caught(lambda: ob.import_package("base").nchar("abc"))
        print("RESULT " + json.dumps(w))
    ''') == []


def test_filters_are_respected_and_errors_are_not_silenced():
    errors, ran, later = run('''
        ob.configure(); ob.r.eval("x <- 0")
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            errors = in_threads([lambda: ob.r.eval("x <- 1")]) + in_threads([lambda: ob.r.eval("x <- 1")])
        ran = ob.r.eval("x")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            later = in_threads([lambda: ob.r.eval("x <- 2")])
        print("RESULT " + json.dumps([errors, ran, later]))
    ''')
    assert [e[0] for e in errors] == ["RuntimeWarning"] * 2 and ran == 0.0    # warned before R ran
    assert later == [["ok", 2.0]]


def test_rsession_calls_from_threads_do_not_warn():
    out, warned = run('''
        s = ob.RSession()
        out, warned = caught(lambda: in_threads([lambda: s.r.eval("1 + 1"),
                                                 lambda: s.import_package("base").nchar("abc")]))
        s.stop(); print("RESULT " + json.dumps([out, warned]))
    ''')
    assert out == [["ok", 2.0], ["ok", 3]] and warned == []


def test_a_session_may_be_created_in_a_thread_without_a_warning():
    out, warned = run('''
        def work():
            with ob.RSession() as s:
                return s.r.eval("1 + 1")
        out, warned = caught(lambda: in_threads([work]))
        print("RESULT " + json.dumps([out, warned]))
    ''')
    assert out == [["ok", 2.0]] and warned == []
