# Audit: package dependencies, errors, environments and diagnostics

Date: 2026-12-08. Code: commit `9da4c4b`. **Audit only; no production code was changed.**

- **Reproduce:** `python validation/feasibility/package_health_audit.py`. It builds pure-R
  fixture packages in a temporary library, then runs each scenario in a disposable
  subprocess through OMOPBridge and compares it with native R.
- **Evidence:** in `../OMOPBridge-evidence/phase6-and-package-health-20261208/`.

## 1. How `import_package` reports failures today (actual output)
| Scenario | OMOPBridge raises | Message (abridged) | Native R |
|---|---|---|---|
| Package not installed | `PackageNotFoundError` (`ImportError`) | `R package 'x' is not installed. Install it explicitly with install_package('x', lib=...) or pass install=True with an Environment, or pass lib_loc=...` | `packageNotFoundError` |
| Installed, but a dependency named in NAMESPACE was removed | `PackageLoadError` | `R package 'ombMissingDepNs' failed to load: there is no package called 'ombDepA'` | same message, class `packageNotFoundError` |
| Installed, but a dependency listed only in DESCRIPTION `Imports` was removed | **loads without error** | — | **also loads**: R checks only NAMESPACE imports at load time; the failure appears when code is called |
| Dependency installed at too low a version (`rlang (>= 99.0.0)`) | **loads without error** | — | **also loads**: versions are checked at install time, not load time |
| `.onLoad` fails with a classed error and a parent cause | `PackageLoadError` | full R text, including `Caused by error: ! libfoo.so: cannot open shared object file` | same text |
| rJava with an invalid `JAVA_HOME` (missing system runtime) | `PackageLoadError` | `.onLoad failed in loadNamespace() for 'rJava' ... error: JVM could not be found` | same |
| rJava `.jinit()` on macOS arm64 (stage 2) | **process crash (SIGBUS)** | no Python exception: the interpreter dies | works |
| reticulate (stage 2) | works, then **hangs at interpreter shutdown** | — | — |
| A function calls `rlang::check_installed()` for a missing Suggests package | **hangs**: an interactive "install it?" menu, looping on closed stdin | — | `Rscript`: an error, `The package "…" is required` |
| SystemRequirements `Java (>= 8), libxml2, GNU make` unmet | **loads**: requirements are not inspected | — | not inspected either |

## 2. R conditions, warnings and causes
- **Errors from calls:** `RExecutionError` keeps the R message (including rlang
  `Caused by` parent chains), the R call and the **condition classes**, e.g.
  `['omb_custom', 'rlang_error', 'error', 'condition']`.
- **Load errors:** `PackageLoadError` keeps the message only. The `load_namespace` helper
  drops the condition classes, so `packageNotFoundError` (a missing dependency) cannot be
  told apart from an `.onLoad` failure without parsing text.
- **Warnings:** an `RWarning` keeps the message and points at the caller's line. It **drops
  the warning's classes** (e.g. `lifecycle_warning_deprecated`), so warnings cannot be
  filtered by R class.
- **Python causes:** `__cause__` is deliberately empty (`from None`). The R detail is in the
  message and attributes, so nothing is lost.

## 3. Inspecting dependencies with existing R functionality
| R function | Result here | Use |
|---|---|---|
| `find.package`, `installed.packages(lib.loc)` | location and version per library | already used (`load_namespace`, `installed_packages`) |
| `packageDescription` | DESCRIPTION fields, including **`SystemRequirements` as free text**. rJava: `Java JDK 1.2 or higher …, GNU make`; DatabaseConnector: `Java (>= 8)`; reticulate: `Python (>= 2.7.0)` | `Package.package_info()` reads DESCRIPTION but **omits `SystemRequirements`** |
| `tools::package_dependencies(db = installed.packages(), recursive = TRUE)` | resolves PatientLevelPrediction's **73 recursive hard dependencies offline**, none missing | **ignores version constraints.** Check them against each DESCRIPTION with the existing `VersionSpec` |
| `requireNamespace` / `loadNamespace` | the definitive load test | must run in a **subprocess**: it changes the session and can crash it |
| `pak::pkg_sysreqs`, `pak::sysreqs_check_installed` | pak 0.11.2: **"Unknown OS … aarch64-apple-darwin20"**; `sysreqs_is_supported()` is FALSE on macOS. pak also **downloaded about 8 MB of CRAN metadata** | optional, **Linux only**, network. Otherwise the status is "unknown" |

## 4. Existing capabilities
| API | Already provides | Missing for package health |
|---|---|---|
| `omopbridge doctor` (`cli.doctor`) | Python, rpy2, R installations and architecture, libraries, compilers and build test, make/git, optional R tools (pak, remotes, renv), embedded-R start probe (subprocess, 120 s timeout), network | no per-package check; Pandoc/Quarto not reported |
| `Environment` | isolated library, `installed()`, `install`, `lock`/`restore`, `info()`, `activate` | no dependency or load check |
| `import_package` | version constraints on the requested package; clear not-installed, version and load errors; provenance checks | dependencies' versions, SystemRequirements, structured causes |
| `compatibility.snapshot` | **subprocess** import of a package with a timeout | reports only the last stderr line; does not decode signals (a crash is just "exit -10") or detect shutdown hangs |
| `environment.run_rscript` | native R subprocess without profiles | — |

## 5. Gaps, in priority order
| # | Gap | Generic remedy |
|---|---|---|
| H1 | **Interactive embedded R**: prompts block forever (install offers, `ggsave` directory creation) | start R non-interactive where no person can answer, via rpy2's `initr(interactive=False)` (same as Phase 6 P6-1) |
| H2 | No way to see, before importing, that a dependency is missing, too old or only DESCRIPTION-listed | dependency check: `tools::package_dependencies` plus `VersionSpec` |
| H3 | No embedded-runtime probe for a package: a crash kills the caller, and a hang blocks it | **subprocess probe** reusing the `_embedded_probe` pattern, with `stdin=DEVNULL`, a timeout, signal decoding and **shutdown-hang detection** (result printed, but the process does not exit) |
| H4 | `PackageLoadError` lacks R condition classes; `RWarning` lacks warning classes | add `r_classes` (an additive attribute, same as `RExecutionError`) |
| H5 | `SystemRequirements` is not exposed | add it to `package_info()`; report it verbatim, recursively; "unknown" unless pak can check it (Linux) |

## 6. Proposed minimal health check (extends doctor and Environment; no new layer)
```python
from omopbridge import doctor, Environment
env = Environment("feasibility", isolated=False)
h = env.check_package("DatabaseConnector", load=True, smoke=None, timeout=120)
# CLI equivalent: omopbridge doctor --package DatabaseConnector --environment feasibility
h.levels
# {'installed':          ('ok', '8.0.0 in <env library>'),
#  'dependencies':       ('ok', '47 recursive (Depends/Imports/LinkingTo), all present, constraints met'),
#  'system_requirements':('unknown', "declared: 'Java (>= 8)' (DatabaseConnector), 'Java JDK 1.2 or higher…' (rJava); not checkable on this OS"),
#  'namespace_loadable': ('ok', 'native R subprocess'),
#  'embedded_runtime':   ('ok', 'loaded in an embedded subprocess; exited cleanly'),
#  'functionally_validated': ('not_validated', 'no validation record')}
```

**The six levels:**
1. **Installed:** `find.package` / DESCRIPTION.
2. **Required dependencies satisfied:** recursive Depends, Imports and LinkingTo, with their
   version constraints. Missing Suggests are listed as optional.
3. **Declared system requirements:** reported verbatim. The status is `ok` or `failed` only
   where pak supports the OS; otherwise `unknown`. There are **no hard-coded Java or Python
   checks**.
4. **Namespace loadable:** `loadNamespace` in a native-R subprocess.
5. **Embedded runtime compatible within the tested scope:** load (and an optional
   user-supplied smoke expression) in an embedded-Python subprocess. The outcome is `ok`,
   `failed` (R error), `crashed (SIGBUS)`, `timeout` or `shutdown_hang`.
   - **rJava:** loads, but `smoke="rJava::.jinit()"` gives `crashed (SIGBUS)`; native R works.
   - **reticulate:** loads and runs, then gives `shutdown_hang`.
   - The smoke expression comes from the user, so OMOPBridge does no package-specific checking.
6. **Functionally validated:** only from recorded evidence (the existing
   `validation/benchmarks` results or a user-supplied test). It is never inferred from
   levels 1–5.

The check reads and probes only: it never installs and never changes system state. It
returns a plain dict or dataclass with `to_dict()`/JSON, like `doctor`. The doctor also
reports Pandoc and Quarto (Phase 6), read-only.

**Implementation footprint:**
- about one R helper (dependencies plus constraints);
- a subprocess-probe function generalised from `_embedded_probe` and `_snapshot_subprocess`;
- `Environment.check_package`;
- a `doctor --package` option;
- fixture-package tests, as in this audit.

There are no new dependencies (pak is used only if installed and the platform supports it).
