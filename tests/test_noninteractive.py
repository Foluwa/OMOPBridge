"""Non-interactive embedded R by default (configure(interactive=True) opts in, before R
starts). R code that would wait for a person's answer returns or fails promptly, with R's
own semantics; nothing is answered automatically. Every scenario runs in a fresh process
with stdin closed and a timeout, so a prompt that blocked would fail the test, not hang it.
"""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run(code, timeout=180):
    full = "import json, warnings, omopbridge as ob\nout = {}\n" + textwrap.dedent(code) + \
           "\nprint('RESULT ' + json.dumps(out, default=str))"
    p = subprocess.run([sys.executable, "-c", full], capture_output=True, text=True, cwd=str(ROOT),
                       env=dict(os.environ), timeout=timeout, stdin=subprocess.DEVNULL)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, p.stderr[-3000:]
    return json.loads(lines[-1][7:])


CATCH = '''
import time
def attempt(code):
    t = time.monotonic()
    try:
        return {"value": ob.r.eval(code), "s": time.monotonic() - t}
    except ob.RExecutionError as e:
        return {"error": str(e), "r_message": e.r_message, "classes": list(e.r_classes), "s": time.monotonic() - t}
'''


def test_r_starts_non_interactive_and_prompts_fail_or_return_promptly(tmp_path):
    missing = tmp_path / "no" / "such" / "dir"
    out = run(CATCH + f'''
rt = ob.configure()
out["mode"] = [rt.interactive, ob.r.eval("interactive()")]
out["menu"] = attempt('utils::menu(c("yes", "no"), title = "Proceed?")')
out["readline"] = attempt('readline("Your answer? ")')
out["askyesno"] = attempt('utils::askYesNo("Continue?")')
out["ggsave"] = attempt('ggplot2::ggsave({json.dumps(str(missing / "plot.png"))}, ggplot2::ggplot(), width = 2, height = 2)')
out["check_installed"] = attempt('rlang::check_installed("ombNotAPackage456")')
out["mirror"] = attempt('utils::install.packages("ombNotAPackage456", lib = {json.dumps(str(tmp_path))}, repos = "@CRAN@")')
out["dir_created"] = {str(missing.parent)!r} and __import__("os").path.exists({str(missing.parent)!r})
out["installed"] = sorted(__import__("os").listdir({str(tmp_path)!r}))
''')
    assert out["mode"] == [False, False]
    for case in ("menu", "readline", "askyesno", "ggsave", "check_installed", "mirror"):
        assert out[case]["s"] < 30, (case, out[case])                     # nothing waited for input
    # R's own non-interactive semantics, preserved (not answered by OMOPBridge)
    assert "cannot be used non-interactively" in out["menu"]["r_message"]
    assert "non-interactively" in out["menu"]["error"] and "configure(interactive=True)" in out["menu"]["error"]
    assert out["readline"]["value"] == ""                                 # R returns "" without a console
    # askYesNo() is R's documented exception: without a console it returns its own `default`
    # (TRUE unless the caller says otherwise). That is R's rule, not an answer from OMOPBridge.
    assert out["askyesno"]["value"] is True
    assert "create.dir = TRUE" in out["ggsave"]["r_message"] and out["dir_created"] is False   # R names the opt-in
    assert "is required" in out["check_installed"]["r_message"]
    assert "without setting a mirror" in out["mirror"]["r_message"]
    assert "configure(interactive=True)" in out["mirror"]["error"]
    assert out["installed"] == []                                          # nothing installed or created


def test_interactive_mode_is_an_explicit_opt_in_chosen_before_r_starts():
    out = run('''
rt = ob.configure(interactive=True)
out["mode"] = [rt.interactive, ob.r.eval("interactive()")]
try:
    ob.configure(interactive=False)
    out["switch"] = "switched"
except ob.RuntimeStateError as e:
    out["switch"] = str(e)
out["same"] = ob.configure(interactive=True) is rt
''')
    assert out["mode"] == [True, True]
    assert "only be chosen before R starts" in out["switch"] and out["same"] is True


def test_an_r_started_outside_omopbridge_keeps_and_reports_its_own_mode():
    out = run('''
import rpy2.rinterface as ri
ri.initr(interactive=True)                        # someone else started R, interactively
with warnings.catch_warnings(record=True) as w:
    warnings.simplefilter("always")
    rt = ob.configure(interactive=False)
out["mode"] = [rt.interactive, ob.r.eval("interactive()")]
out["warnings"] = [str(x.message) for x in w if issubclass(x.category, RuntimeWarning)]
''')
    assert out["mode"] == [True, True]                                   # reported honestly, not changed
    assert any("cannot be applied to a running R" in m for m in out["warnings"])
