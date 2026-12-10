# Phases 7 and 8: Shiny applications — acceptance

Date: 2026-12-10. Code: `102a96f` (Phase 7) to `d98a6f9` (last CI fix). Phase 7 delivers one
generic mechanism, `omopbridge.ShinyApp`. Phase 8 validates it on three existing scientific
applications. **There are no package-specific wrappers**: each application is launched with
its own upstream R functions, through the same `ShinyApp`.

- **Reproduce:**
  - `pytest tests/test_shiny_apps.py tests/test_shiny_scientific.py`;
  - `python validation/demos/shiny_apps.py`;
  - notebook `examples/11_shiny_applications.ipynb`.
- **Data:** synthetic only (GiBleed, via omock/eunomia). No real patient data, and no
  institutional database.
- **Browser checks:** headless Chrome via chromote, in the test helper
  `tests/r/shiny_browser.R`. This is test infrastructure only; OMOPBridge does not depend on
  a browser.

## The mechanism (Phase 7)
`ShinyApp` runs any R Shiny application, given as a directory or as an R expression, in its
**own native R process** (`Rscript`), never in the embedded R. The Python session stays free,
and an app crash cannot take Python down with it.

| Requirement | How it is met | Test (`tests/test_shiny_apps.py`) |
|---|---|---|
| Ready means really serving | process alive **and** the app's own `Listening on http://HOST:PORT` line **and** HTTP 200 containing Shiny | `test_readiness_is_never_fooled_by_another_server_and_timeouts_clean_up` |
| Loopback by default | `127.0.0.1`; any other host needs `allow_remote=True` | `test_non_loopback_hosts_need_an_explicit_opt_in` |
| Ports | automatic free port with bounded retry (3); an explicitly requested busy port is refused before launch | `test_an_occupied_port_is_an_error_not_a_hang`, `test_explicitly_requested_busy_port_is_refused_before_launch` |
| Actionable errors | one `ShinyAppError` carrying `log_tail`, `r_error`, `exit_code`, `signal`, `host`, `port` and `cleanup_ok`, plus a diagnosed cause; logs redacted | `test_r_errors_are_actionable_and_processes_cleaned_up`, `test_startup_errors_and_unexpected_termination_are_reported`, `test_crashes_report_the_signal_and_logs_are_redacted`, `test_invalid_configuration_is_rejected_clearly` |
| Clean shutdown | the whole process group is stopped, including the app's child processes; `stop()` reports success; atexit cleanup | `test_child_processes_of_the_app_are_stopped_with_it`, `test_directory_app_is_ready_reactive_and_cleaned_up` |
| Several apps at once | distinct ports and processes; each stops independently; `ShinyApp.running()` | `test_concurrent_launches_get_distinct_ports_and_stop_independently` |
| Package environments | `environment=` sets the app's R library paths | `test_environment_selection_sets_the_library_paths` |
| No embedded R | launching an app does not start rpy2's R | `test_launching_shiny_does_not_start_the_embedded_r` |

**Data handover between Python and the app is by files only:** exported
`SummarisedResult` CSV files, generated app directories and SQLite result databases. Live R
objects are never shared across processes.

## Per-application acceptance (Phase 8)
Every application is compared with **the same application launched directly in native R**
(`Rscript -e shiny::runApp(...)`), under the same browser actions. "Equal to native R" means
every number displayed after those actions is identical.

| Check | OmopViewer static | OmopViewer dynamic | PhenotypeR Shiny Diagnostics | CohortDiagnostics Diagnostics Explorer |
|---|---|---|---|---|
| Package installation and loading | CRAN binary, feasibility Environment | same | CRAN binary | GitHub, pinned: CohortDiagnostics 3.4.2 at `fc4ad94e47`, OhdsiShinyModules 3.6.1 at `adaaafebee`, as recorded by the installer (`RemoteSha`) and reported by the demo on every run; needs a JDK |
| Input generation | GiBleed cohorts → `exportSummarisedResult` CSV, through OMOPBridge | the same CSV | `phenotypeDiagnostics` → exported results, through OMOPBridge | `executeDiagnostics` → merged SQLite, in **native R** (see Limits) |
| App generation | `exportStaticApp` | none: the upstream `launchDynamicApp()` | `shinyDiagnostics` | none: the upstream `launchDiagnosticsExplorer()` |
| Process start | directory | expression | directory | expression, with `JAVA_HOME` passed by `env=` |
| HTTP readiness | ✓ | ✓ | ✓ | ✓, and bound to loopback on the chosen port (the package's own `runApp` honoured the options) |
| WebSocket connected | ✓ | ✓ | ✓ | ✓ |
| Results displayed | cohort names; record and subject counts equal those in the CSV (479 / 2,580) | the same, after an upload | expected subject counts; all tabs present | cohort list; counts equal the SQLite database's |
| Reactive behaviour | page text changes after the browser actions | upload processed → data loaded → table rendered | tab navigation | navigation to cohort counts |
| Equal to native R | ✓ | ✓ | ✓ | ✓ |
| Shutdown | ✓, `cleanup_ok` | ✓ | ✓ | ✓ |

**PhenotypeR privacy:** minimum-cell-count suppression is verified **in the data the app
displays**, not only as an argument. The raw results contain counts from 1 to 4; the exported
results that the app reads contain none.

**All three apps at once** (`test_three_scientific_apps_run_simultaneously`):
- three distinct ports and processes;
- each connected in the browser and showing its own content;
- separate logs;
- after stopping one, the other two still run and stay connected;
- full cleanup.

## Customisation and regeneration (notebook 11, section 9)
Generated apps are ordinary R files that the researcher owns. Notebook 11 shows the
supported path:
- inspect the generator's arguments (`inspect.signature`);
- regenerate with title and theme arguments and different data (naproxen) into a new
  directory;
- copy it, edit `ui.R`, launch, and verify the served title.

To apply changes, stop and start the app. There is no editor, hot reload or file watching,
and no `restart()`: a stop and start covers the need without new API.

## Evidence
| Where | Result |
|---|---|
| macOS arm64, local, full run (2026-12-10, before `d98a6f9`) | suite **493 passed, 0 failed**, 29 skipped; notebooks 01–11 all ran; every benchmark passed. After `d98a6f9`: Shiny and clinical-prediction tests 19 passed, 1 skipped; notebooks 10 and 11 ran |
| CI `validation.yml`, run 48533907575 (`ad11a08`) | Ubuntu 508 passed, 2 failed; macOS 491 passed, 2 failed. **Notebook 11 passed on both; all Shiny tests passed on Ubuntu.** The failures were scikit-learn 1.9 (notebook 10 and its test) and one macOS page-load timeout in the browser helper, both fixed in `d98a6f9` |
| CI `validation.yml`, run 48555363319 (`d98a6f9`) | **macOS: passed** (every step, including the full suite, notebooks 01–11, all Shiny tests, and the browser fix). Ubuntu: still running when this phase was closed. Its previous run's only failures were the scikit-learn ones fixed here, which also pass locally on scikit-learn 1.10 (`.venv-py312`) |

No assertion, tolerance or skip was loosened.

## Limits
- **`ShinyApp` is not a security sandbox.** The app runs with the user's permissions.
- **No networking infrastructure.** Remote access, tunnels, proxies, authentication and TLS
  are the researcher's own infrastructure. There is no `access=` or `proxy_url=` parameter.
- **CohortDiagnostics results are generated in native R.** Generating them through
  OMOPBridge's embedded R needs the JVM in-process, which is a Linux-only path (experiment
  8a). It remains an optional investigation.
- **Two dependencies are installed from GitHub,** CohortDiagnostics and OhdsiShinyModules,
  at pinned commits rather than moving branches.
- **Browser checks compare displayed numbers,** not pixels or layout.
