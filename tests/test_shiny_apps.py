"""Phase 7: generic Shiny execution (omopbridge.ShinyApp) in independent native R processes.

Covers the three launch patterns (app directory, expression returning a Shiny app object,
expression that launches the app itself), several apps at once, readiness and startup
errors, unexpected termination, an occupied port, process-group cleanup, environment
selection, loopback enforcement, and real reactive behaviour in a headless browser
(chromote; skipped with a reason when Chrome is not available)."""
import json
import os
import shutil
import signal
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

import omopbridge as ob

ROOT = Path(__file__).resolve().parents[1]
BROWSER = ROOT / "tests" / "r" / "shiny_browser.R"

APP_R = '''library(shiny)
ui <- fluidPage(titlePanel("omb-test"), numericInput("n", "n", 3), textOutput("sq"))
server <- function(input, output) output$sq <- renderText(paste("square:", input$n^2))
shinyApp(ui, server)
'''


@pytest.fixture
def app_dir(tmp_path):
    (tmp_path / "app.R").write_text(APP_R)
    return tmp_path


def _get(url):
    return urllib.request.urlopen(url, timeout=10).read().decode()


def browser(url, action="", wait=2):
    if shutil.which("Rscript") is None:
        pytest.skip("Rscript not found")
    check = subprocess.run(["Rscript", "-e", "cat(requireNamespace('chromote', quietly = TRUE) && "
                            "!is.null(tryCatch(chromote::find_chrome(), error = function(e) NULL)))"],
                           capture_output=True, text=True)
    if check.stdout.strip() != "TRUE":
        pytest.skip("chromote or Chrome not available for the browser check")
    p = subprocess.run(["Rscript", str(BROWSER), url, action, str(wait)], capture_output=True, text=True, timeout=240)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, p.stderr[-2000:]
    return json.loads(lines[-1][7:])


def test_directory_app_is_ready_reactive_and_cleaned_up(app_dir):
    from conftest import require_r_packages
    require_r_packages('shiny', 'httpuv')
    app = ob.ShinyApp(app_dir)
    with app:
        assert app.is_running() and app.url.startswith("http://127.0.0.1:")
        assert "omb-test" in _get(app.url)
        r = browser(app.url, "Shiny.setInputValue('n', 7)")
        assert r["connected"] is True                       # WebSocket, not only HTTP
        assert "square: 9" in r["text_before"] and "square: 49" in r["text_after"]
        pid = app._proc.pid
    assert not app.is_running()
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_expression_returning_an_app_object_and_self_launching_expressions():
    from conftest import require_r_packages
    require_r_packages('shiny', 'httpuv')
    obj = ob.ShinyApp(expression='shiny::shinyApp(shiny::fluidPage(shiny::h1("from-object")), function(i, o) NULL)')
    # a package-style launcher: calls runApp itself, relying on the options OMOPBridge set
    own = ob.ShinyApp(expression='shiny::runApp(shiny::shinyApp(shiny::fluidPage(shiny::h1("self-launched")), '
                                 'function(i, o) NULL))')
    with obj, own:
        assert "from-object" in _get(obj.url) and "self-launched" in _get(own.url)
        assert obj.port != own.port and obj.is_running() and own.is_running()   # several at once
    assert not obj.is_running() and not own.is_running()


def test_startup_errors_and_unexpected_termination_are_reported(app_dir):
    from conftest import require_r_packages
    require_r_packages('shiny', 'httpuv')
    with pytest.raises(ob.ShinyAppError) as e:
        ob.ShinyApp(expression='stop("deliberate failure")', startup_timeout=60).start()
    assert "exited" in str(e.value) and "deliberate failure" in e.value.log_tail
    app = ob.ShinyApp(app_dir).start()
    try:
        os.killpg(app._proc.pid, signal.SIGKILL)            # the R process dies under the app
        app._proc.wait(timeout=10)
        with pytest.raises(ob.ShinyAppError, match="stopped unexpectedly"):
            app.check()
    finally:
        app.stop()


def test_an_occupied_port_is_an_error_not_a_hang(app_dir):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    try:
        with pytest.raises(ob.ShinyAppError):
            ob.ShinyApp(app_dir, port=s.getsockname()[1], startup_timeout=60).start()
    finally:
        s.close()


def test_child_processes_of_the_app_are_stopped_with_it(tmp_path):
    from conftest import require_r_packages
    require_r_packages('shiny', 'httpuv')
    pidfile = tmp_path / "child.pid"
    expr = (f'system("sleep 600 & echo $! > {pidfile}"); '
            'shiny::shinyApp(shiny::fluidPage("with child"), function(i, o) NULL)')
    with ob.ShinyApp(expression=expr):
        pid = int(pidfile.read_text().strip())
        os.kill(pid, 0)                                     # alive while the app runs
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(pid, signal.SIGKILL)
        pytest.fail("the app's child process survived stop()")


def test_environment_selection_sets_the_library_paths(tmp_path):
    from conftest import require_r_packages
    require_r_packages('shiny', 'httpuv')
    expr = ('shiny::shinyApp(shiny::fluidPage(shiny::tags$pre(paste(.libPaths(), collapse = "\\n"))), '
            'function(i, o) NULL)')
    env = ob.Environment(path=tmp_path / "env", isolated=False)        # its library first, then R's
    with ob.ShinyApp(expression=expr, environment=env) as app:
        html = _get(app.url)
    assert html.index(str(env.library)) < html.index("library", html.index(str(env.library)) + 1)
    # an isolated Environment hides the user library: without shiny installed there, the app
    # fails clearly instead of silently using another library
    iso = ob.Environment(path=tmp_path / "iso", isolated=True)
    with pytest.raises(ob.ShinyAppError) as e:
        ob.ShinyApp(expression=expr, environment=iso, startup_timeout=60).start()
    assert "shiny" in e.value.log_tail


def test_non_loopback_hosts_need_an_explicit_opt_in(app_dir):
    with pytest.raises(ValueError, match="allow_remote"):
        ob.ShinyApp(app_dir, host="0.0.0.0")
    with pytest.raises(FileNotFoundError):
        ob.ShinyApp(app_dir / "missing")
    with pytest.raises(ValueError):
        ob.ShinyApp(app_dir, expression="1")


# -- error handling (Phase 7 acceptance) ------------------------------------------------------
def test_explicitly_requested_busy_port_is_refused_before_launch(app_dir):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        app = ob.ShinyApp(app_dir, port=port)
        with pytest.raises(ob.ShinyAppError) as e:
            app.start()
        assert f"port {port}" in str(e.value) and "Suggestion" in str(e.value)
        assert e.value.cleanup_ok is True and app.port == port            # never silently replaced
    finally:
        s.close()


def test_invalid_configuration_is_rejected_clearly(app_dir):
    for bad in (0, 70000, "8080", True):
        with pytest.raises(ValueError, match="port"):
            ob.ShinyApp(app_dir, port=bad)
    with pytest.raises(ValueError, match="cannot be resolved"):
        ob.ShinyApp(app_dir, host="no-such-host.invalid")
    with pytest.raises(ob.ShinyAppError, match="Rscript|R for the app"):
        ob.ShinyApp(app_dir, r_home="/nonexistent/R").start()


def test_r_errors_are_actionable_and_processes_cleaned_up(tmp_path):
    cases = {
        "missing": ('library(ombNotAPackage789)', "not installed", "install"),
        "syntax": ('shiny::shinyApp(ui = , server = function(i, o) {', "syntax error", "fix the R code"),
        "runtime": ('stop("model fitting failed")', "exited before the app was ready", "model fitting failed"),
    }
    for name, (expr, expect, detail) in cases.items():
        with pytest.raises(ob.ShinyAppError) as e:
            ob.ShinyApp(expression=expr, startup_timeout=60).start()
        msg = str(e.value)
        assert expect in msg and detail in msg, (name, msg[:600])
        assert e.value.cleanup_ok is True and "127.0.0.1" in msg and e.value.exit_code is not None
        assert not ob.ShinyApp.running()


def test_readiness_is_never_fooled_by_another_server_and_timeouts_clean_up():
    from conftest import require_r_packages
    require_r_packages('shiny', 'httpuv')
    # Answers HTTP like a Shiny page on the app's port, but is not Shiny (no 'Listening on').
    fake = ('httpuv::startServer(.omb_host, .omb_port, list(call = function(req) list(status = 200L, '
            'headers = list("Content-Type" = "text/html"), body = "<script src=shiny.js></script>"))); '
            'repeat { httpuv::service(); Sys.sleep(0.05) }')
    app = ob.ShinyApp(expression=fake, startup_timeout=8)
    with pytest.raises(ob.ShinyAppError) as e:
        app.start()
    assert "not ready within 8 s" in str(e.value) and "Listening on" in str(e.value)
    assert e.value.cleanup_ok is True and not app.is_running()


def test_crashes_report_the_signal_and_logs_are_redacted(app_dir, monkeypatch):
    from conftest import require_r_packages
    require_r_packages('shiny', 'httpuv')
    secret = "ghp_" + "x" * 36
    monkeypatch.setenv("GITHUB_PAT", secret)
    app = ob.ShinyApp(expression='message("token: ", Sys.getenv("GITHUB_PAT")); '
                                 'shiny::shinyApp(shiny::fluidPage("ok"), function(i, o) NULL)').start()
    try:
        assert secret not in app.logs() and "token:" in app.logs()
        os.killpg(app._proc.pid, signal.SIGSEGV)
        app._proc.wait(timeout=10)
        with pytest.raises(ob.ShinyAppError) as e:
            app.check()
        assert e.value.signal == "SIGSEGV" and "terminated by SIGSEGV" in str(e.value)
        assert secret not in str(e.value)
    finally:
        app.stop()


def test_concurrent_launches_get_distinct_ports_and_stop_independently(app_dir):
    from conftest import require_r_packages
    require_r_packages('shiny', 'httpuv')
    from concurrent.futures import ThreadPoolExecutor
    apps = [ob.ShinyApp(app_dir) for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda a: a.start(), apps))
    try:
        assert len({a.port for a in apps}) == 4 and all(a.is_running() for a in apps)
        assert set(ob.ShinyApp.running()) >= set(apps)
        apps[0].stop()                                      # stopping one leaves the others running
        assert not apps[0].is_running() and all(a.is_running() for a in apps[1:])
        assert all("omb-test" in _get(a.url) for a in apps[1:])
    finally:
        for a in apps:
            a.stop()
    assert not any(a.is_running() for a in apps)


def test_launching_shiny_does_not_start_the_embedded_r():
    from conftest import require_r_packages
    require_r_packages('shiny', 'httpuv')
    code = ('import omopbridge as ob, omopbridge.runtime as rt\n'
            'with ob.ShinyApp(expression=\'shiny::shinyApp(shiny::fluidPage("x"), function(i, o) NULL)\'):\n'
            '    pass\n'
            'print("EMBEDDED", rt._RUNTIME is not None)')
    p = subprocess.run([__import__("sys").executable, "-c", code], capture_output=True, text=True, timeout=180)
    assert "EMBEDDED False" in p.stdout, p.stderr[-1500:]
