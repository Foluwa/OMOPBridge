# OMOPBridge — Master implementation specification

**Status (2026-12-07):** Phases 0–4 implemented and tested. Phase 5A–5F implemented and verified, plus the pre-5G remediation and conversion corrections (commits `5c2f89c`, `e3960ce`). Phase 5G.1 (backend contract, rpy2 isolation) implemented and awaiting verification and checkpoint approval; 5G.2 approved, not started. PostgreSQL not yet validated. Later phases are proposed; the agreed analytical principles are in §8a and the current sequence in §20 "Implementation sequence". **Audience:** Claude Code, Codex and maintainers. **Package:** `omopbridge`.

## 1. Vision and engineering principles

Build an independent, universal Python-first interoperability framework for compatible R packages, with OMOP-based observational health research as its first major domain specialisation. Universal access is the primary development objective; OHDSI, DARWIN EU and Oxford packages are important consumers, not prerequisites. Execute original R implementations through rpy2, including analytics, visualisations, generated Shiny applications and reports. OMOPComposer is a future consumer, not a dependency.

**Discover dynamically. Convert centrally. Validate automatically. Adapt manually only when necessary.** Do not rewrite validated analytical methods, omock, Shiny, package managers or database translation. The installed R package is authoritative. Minimise manual wrappers, preserve scientific correctness, support backward compatibility and reproducibility. Do not claim official institutional endorsement.

The existing raw-rpy2 GiBleed/PostgreSQL experiment demonstrated CDM reference creation and cohort generation, but exposed integer64 and Date conversion problems. It is not validation of OMOPBridge. All API examples below are proposed; verify actual upstream signatures.

### Priority reset — universal core first

The first release must be useful to a Python researcher who has never used OMOP. The core must import and execute arbitrary compatible installed R packages without an OMOP registry entry, OMOP database, vocabulary or OMOP package dependency. The name OMOPBridge remains unchanged.

Use one loader, one dispatcher, one introspection mechanism, one conversion registry and one generic RObject fallback. OMOP-aware classes are optional specialisations registered on top of these mechanisms. Generic modules must not import OMOP-specific modules or initialise their dependencies. Do not create a second universal-loader package, a plugin framework or a separate distribution merely to achieve this separation.

Priority order:
1. Universal installed-package access and native Python arguments.
2. Reliable generic object preservation, metadata, conversion and representative non-OMOP tests.
3. Explicit package installation from repositories/local sources, version selection and compatibility.
4. OMOP validation and specialised objects, using the same universal core.
5. Generic artefacts, applications, reports and expanded Python interoperability.
6. Production hosting and OMOPComposer integration.

Do not block the first usable release on the later phases. All later capabilities remain in scope.

## 2. Architecture

```text
Python scripts / notebooks / OMOPComposer
                 |
          Public API and CLI
                 |
 Runtime + environment + package resolution
                 |
 Discovery + metadata + dispatch + conversion
                 |
      Native R objects and original packages
                 |
     Local / DuckDB / PostgreSQL / others

Cross-cutting services:
  Compatibility and reproducibility
  Artefact detection, manifests and rendering
  Application generation and isolated Shiny sessions
  Report rendering and notebook/browser integration
```

Separate execution, metadata, conversion, installation, artefacts and application lifecycle logically, without requiring a separate directory for each capability. Follow the flat-first architecture in Section 16. A generated application is an artefact; a running application is a session. Neither should be conflated with a native R object.

## 3. Universal package access

Expose `configure`, `Runtime`, `Environment`, `import_package`, `install_package`, `RObject`, `register_converter`, `datasets`, `artifacts`, `applications`, `reports` and explicit R helpers under `r`.

```python
from omopbridge import import_package
cc = import_package('CDMConnector')
print(cc.list_functions())
print(cc.describe('generateConceptCohortSet'))
```

Support original R names and automatically generated snake_case aliases for functions and arguments. Exact-name lookup (`pkg['as.data.frame']`) must handle dots, reserved words and alias collisions. Never silently resolve ambiguous names. Expose non-function exports and datasets. Universal access must work for unregistered packages; optional OMOP convenience adapters must not replace it.

### Universal loader acceptance contract

```python
from omopbridge import import_package, r

stats = import_package("stats")
test = stats.t_test(x=[23, 25, 28, 30], y=[20, 22, 24, 26])
print(test)

import pandas as pd
df = pd.DataFrame({"age": [25, 35, 45, 55], "weight": [65, 72, 80, 85]})
model = stats.lm(formula=r.formula("weight ~ age"), data=df)
coefficients = stats.coef(model)

# Same loader, no package-specific wrapper:
survival = import_package("survival")
cc = import_package("CDMConnector")
```

Illustrative proposed interfaces. The first two workflows must run in an environment without OMOP packages. Preserve the fitted model as a native R object when conversion would lose semantics. Unknown S3/S4 classes must remain usable by other compatible R functions in the same runtime. Support explicit exact-name lookup, non-function exports and a trusted R-expression escape hatch for evaluation semantics not covered by ordinary Python calls.

Representative general packages: base/stats/utils (first gate), dplyr and survival (tabular and model interoperability), Matrix (sparse), ggplot2 (plots), and a small unregistered fixture package (including S3/S4, variadic arguments and changing signatures). Later test one Bioconductor package such as GenomicRanges when its dependencies are available. These are test targets, not a package allowlist. Do not promise universal semantic compatibility or maintain a wrapper for each package.

Distinguish discoverable, invocation tested, conversion tested, specialised support and scientifically validated. Unknown packages are untested by default, not forbidden. Actual installation, execution and conversion failures must remain explicit.

### Package sources and versions

Support installed packages, CRAN, GitHub branches/tags/commits, GitLab, R-universe, Bioconductor, custom repositories, local source directories, local archives and private repositories. Delegate to pak, remotes, BiocManager, native R installation tools or pkgload where appropriate.

```python
cc = import_package('CDMConnector', version='2.8.1')
cc = import_package('CDMConnector', source='github',
                    repository='darwin-eu/CDMConnector', ref='main', install=True)
custom = import_package('MyPackage', source='local',
                        path='/projects/MyPackage', install=True)
```

Policies: never, explicit, if_missing, update. Default to explicit installation and no automatic upgrades. Support exact versions and R-compatible version constraints, installed/latest/validated/pinned policies. Pin resolved Git commits. Never silently substitute versions. Keep credentials out of manifests and logs. Installation is privileged code execution in shared deployments.

## 4. Runtime and environment management

R must be available. Support existing installations first, managed environments later, and reproducible Docker images. Detect R_HOME, executable, library paths, version, rpy2 compatibility, architecture and system dependencies. Provide `omopbridge doctor` with actionable diagnostics.

```python
from omopbridge import Environment
env = Environment(name='study', r_version='4.5.2')
```

Validate requested R version before initialization. Embedded R cannot safely switch versions after initialization; use separate fresh Python/R worker processes for multiple R versions or conflicting package versions. Avoid fork after R initialization. Respect R main-thread constraints; serialize embedded calls. Do not promise arbitrary thread safety.

Use renv and Python lockfiles. Record R/Python/Bridge versions, platform, exact package sources and transitive dependencies, system requirements, database engine, dataset fingerprint, seed and relevant settings. Support environment create/list/inspect/lock/restore. Restoration must report unavailable archives or dependencies rather than silently substitute them.

## 5. Dynamic discovery and dispatch

Use getNamespaceExports, getExportedValue, is.function, formals, args, packageVersion, packageDescription, class, typeof, methods, isS4 and structured Rd help extraction. Avoid evaluating arbitrary defaults or executing functions merely to discover metadata.

Implement package/function proxies with __getattr__, __dir__, __call__, __doc__, __name__, __signature__ where meaningful. Generate optional .pyi stubs and docs from installed packages. Do not invent type annotations.

Handle R variadic arguments, missing versus NULL, lazy evaluation, unevaluated defaults, formulas, symbols, tidy evaluation, non-standard evaluation, S3/S4 dispatch, primitives without ordinary formals and nonstandard argument names. Pass omitted parameters through as omitted so R evaluates defaults. Preserve positional and variadic semantics. Provide explicit escape hatches for expressions and typed vectors.

Dispatch: resolve runtime/package/function; resolve aliases; validate known arguments; convert inputs; check object ownership; invoke original R; capture conditions; identify output classes and declared artefacts; convert or preserve output; return result and optional execution metadata.

## 6. Metadata contract

Provide versioned JSON-compatible metadata for packages, exports, functions, parameters, defaults, documentation, return classes, output capabilities, compatibility evidence and dependencies. Include original names, aliases, required/variadic status, default kind (literal/expression/missing), type hints, allowed values and provenance.

```json
{"schema_version":"1.0","package":{"name":"CDMConnector","version":"2.8.1"},"function":{"name":"generateConceptCohortSet","python_name":"generate_concept_cohort_set","parameters":[{"name":"conceptSet","python_name":"concept_set","type":"named_list","type_source":"documentation"}],"output_capabilities":["cdm_reference"],"compatibility_status":"untested"}}
```

Illustrative partial metadata only. Provenance: introspection, documentation, inferred, curated, unknown. Unknown types remain unknown. Cache by R version, package version/source/build fingerprint and schema version; invalidate on changes. Expose describe/list_exports/export_metadata and CLI metadata/stub generation. Version-scoped declarative overrides may add UI hints, validation, side effects, output paths and exceptional conversions. Never infer safety or clinical meaning from a name.

## 7. Conversion engine

Central registry precedence: explicit user policy, specialised class converter, generic converter, preserved R proxy. Use scoped rpy2 conversion contexts, not global converter mutations.

| Python | R |
|---|---|
| bool/int/float/str | Appropriate scalar vector |
| homogeneous list | Typed atomic vector |
| mixed list | R list or explicit coercion |
| dict with string keys | Named R list |
| Pandas DataFrame/Series | Data frame/vector |
| NumPy array | Vector/matrix/array |
| date/datetime | Date/POSIXct |
| None | NULL, distinct from omitted and typed NA |
| RObject | Original runtime-owned object |

Reverse conversion supports atomic vectors, named/unnamed lists, data frames, tibbles, factors, dates, time zones, matrices, integer64, missing values and specialised classes. Define scalar-versus-vector behaviour explicitly. Preserve duplicate names, dimensions, attributes and unknown classes where lossless conversion is impossible. Empty lists require policy or explicit type.

**Critical:** bit64 integer64 values must never be interpreted as ordinary doubles. Test above 2^53 and signed boundaries; preserve nullable integers. Reject unrepresentable values rather than round. Convert R Date correctly, not as epoch-day floats. Distinguish NA, NaN, NULL and missing arguments. Test Unicode, ordered factors, nested lists, time zones and empty objects.

Provide r.vector, r.na, r.formula, r.expr, missing sentinel and custom converter registration. Expressions are trusted-code features, not public web inputs. Use separate execution options to avoid upstream argument collisions. Modes: auto, native/proxy, pandas, numpy with explicit lossiness rules.

## 8. Object ownership and database execution

Generic RObject ownership and round trips are P0. CDM, cohort and database-specific convenience objects are later specialisations; no OMOP-specific dependency is required to use generic objects.

Implement RObject plus CDMReference, DatabaseConnection, LazyTable, CohortTable, ConceptSet, SummarisedResult and ModelProxy where verified. Preserve classes and attributes. Use runtime-owned handles; release references and connections deterministically. Reject cross-runtime handles. Worker termination invalidates handles.

Never automatically collect database-backed tables. `cdm['person']` remains lazy; `collect()` explicitly transfers data. Provide bounded preview and optional collection limits. Preserve database-side operations through upstream packages. Respect CDM, vocabulary and write schemas, permissions and temporary-table semantics. Never drop or overwrite tables without explicit permission.

Initial backends: local memory, DuckDB, PostgreSQL. Use upstream connection and CDM facilities directly; do not implement a dedicated backend subsystem or database drivers. Later SQL Server, Oracle, Snowflake, BigQuery, Spark/Databricks and others according to upstream capabilities. Validate per package/function/backend; no blanket claims.

## 8a. Agreed analytical principles (2026-12-07)

These refine §8, §10 and §24 ("Native Python Ecosystem and Machine Learning
Interoperability") and govern Phase 9. They describe the direction; nothing here is
implemented unless a phase record says so.

1. **R-first analytics.** Execute the original R functions and packages (OHDSI, DARWIN
   EU, tidymodels, mlr3, forecast/fable…). Never reimplement an existing analytical
   algorithm in Python.
2. **Pythonic expressions on existing R machinery.** Custom analytics are written in Python
   but compile to existing R, dplyr, dbplyr and SQL functionality executed by R. No
   competing query engine: **no Ibis dependency**, no OMOPBridge SQL generator.
3. **Custom analytics without reimplementation:** compose existing package functions and
   dplyr/dbplyr verbs; add generic capabilities only when an experiment shows a gap.
4. **Database-native execution wherever possible.** Filtering, joining, aggregation, cohort
   and feature construction run inside the database.
5. **Persist intermediates in the authorised write schema.** Analytical intermediate
   results and ML feature tables are materialised as database tables (`compute()`,
   upstream helpers) in the user-authorised write schema, never in CDM or vocabulary
   schemas, never dropped or overwritten without explicit permission.
6. **Explicit, efficient retrieval.** Data leaves the database only on explicit request,
   with batch (chunked) retrieval for large ML/DL datasets, and size information before
   large transfers.
7. **Native Python ML alongside R modelling.** Python frameworks (scikit-learn, PyTorch,
   XGBoost…) are used directly, without wrappers, on consistently defined datasets; R
   modelling packages remain first-class.
8. **Arrow is optional** interchange, adopted only where measurements show a benefit at
   unchanged fidelity (the conversion contract applies to every path).
9. **No implicit materialisation** of database-backed tables, ever.
10. **Universal first.** Every capability is generic (any R package, any DBI backend);
    OMOP-specific conveniences stay outside the universal core.

## 9. Synthetic data and OMOP workflows

This is the first domain validation programme, not a prerequisite for the universal core release.

Reuse omock and CDMConnector dataset facilities. Discover datasets and CDM versions from upstream; cache by dataset/version/source/checksum. Separate extraction directories, validate archives, prevent path traversal, support offline cache. Candidate datasets: GiBleed, synthea-covid19-200k, synthea-breast_cancer-10k, synpuf-1k and empty CDM, subject to availability.

```python
from omopbridge import datasets
cdm = datasets.load('GiBleed', backend='duckdb')
cc = import_package('CDMConnector')
cdm = cc.generate_concept_cohort_set(cdm=cdm,
    concept_set={'test_condition':[80180]}, name='test_cohort', overwrite=True)
df = cdm['test_cohort'].collect()
```

Expose original omock functions for synthetic persons, observation periods, conditions, drugs and other tables. Support deterministic seeds and configurable populations. Verify signatures; do not rewrite omock. Compare cohort IDs, dates, counts and metadata against native R.

| Priority | Packages |
|---|---|
| P0 | omock, omopgenerics, CDMConnector, DBI, dplyr, dbplyr, duckdb, RPostgres |
| P1 | CodelistGenerator, PatientProfiles, CohortCharacteristics, OmopSketch, IncidencePrevalence, CohortSurvival, DrugUtilisation |
| P1 visual | OmopViewer, shiny, ggplot2, htmlwidgets, plotly, leaflet, DT |
| P2 | PhenotypeR, TreatmentPatterns, DatabaseConnector, SqlRender, CirceR, FeatureExtraction, CohortMethod, SelfControlledCaseSeries, PatientLevelPrediction, EmpiricalCalibration, Achilles, DataQualityDashboard |
| P2 artefacts | gt, flextable, DiagrammeR, survminer, rmarkdown, Quarto, officer, openxlsx |

Registry entries define testing priorities, capabilities and exceptional adapters, not copies of signatures. Verify actual package spelling, source, versions and licensing.

## 10. Application and artefact layer — core architectural requirement

A function may return a value, native object, plot, widget, file/directory, report or application. It may return NULL while writing files. Preserve ordinary return semantics and expose artefacts separately through an optional execution result envelope.

| Output | Handling |
|---|---|
| ggplot/grid/base graphics | Native plot handle or explicit PNG/SVG/PDF rendering |
| htmlwidget (plotly, leaflet, DT) | HTML bundle and assets |
| shiny.appobj | Runtime-owned handle or explicit launch specification |
| Generated app directory | ApplicationArtifact |
| Quarto/R Markdown source | Report source artefact |
| Rendered report | HTML/PDF/DOCX artefact |
| CSV/Parquet/ZIP/Office files | File or dataset artefact |
| Statistical model | ModelProxy, optional supported serialization |
| Unknown class | RObject |

### Artefact contract

Immutable descriptors separate from lifecycle operations. Fields: ID, kind, media type, name, relative entrypoint, files, sizes, checksums, producing function/package/version, runtime/environment ID, creation time, dependencies, sensitivity classification and provenance. Do not expose host paths or secrets to remote clients.

Provide save/export/display/open only when supported. Registry uses class detection, explicit declarations and selective package adapters. Prefer generic htmlwidget/ggplot handlers over per-package wrappers. File extensions are not proof of content or safety.

```python
result = runtime.execute(function, args=..., capture_artifacts=True)
for artifact in result.artifacts:
    print(artifact.kind, artifact.name)
```

### Side-effect capture

Use explicit per-execution output directories where upstream accepts them. Snapshot only authorised roots before/after execution; detect new/modified files, preserve nested assets, avoid symlink escapes, enforce quotas and clean temporary files. Do not scan the whole filesystem. If paths cannot be controlled, require an adapter or explicit manifest. NULL is not necessarily failure. Preserve multiple outputs and partial-failure diagnostics. Rendering must be explicit or configured, not silently expensive. Support durable export bundles and retention policies.

## 11. Visualisation and notebook integration

Use native R rendering engines: ggplot2/graphics devices for static plots, htmlwidgets save mechanisms for widgets, upstream table renderers. Capture base graphics with scoped devices and close devices on failure. Support width, height, DPI, format and background. Preserve fonts and dependencies where possible.

Support self-contained HTML where feasible and asset directories otherwise. Report external tile/network dependencies. Treat HTML as active content: use origin isolation and sandboxing as appropriate, not privileged HTML injection. Provide notebook MIME representations or display helpers. Remote notebooks (Colab/JupyterHub) require port forwarding/proxies; localhost is not necessarily accessible from the browser.

## 12. Shiny and OmopViewer application management

Reuse original R Shiny applications. Do not translate R Shiny to Python Shiny or rewrite dashboards in React merely to support them.

- ApplicationArtifact: generated files and assets.
- ApplicationSpec: entrypoint, environment, arguments, input references and launch settings.
- ApplicationSession: running process, URL, status, logs and lifecycle.

```python
from omopbridge import import_package, applications
viewer = import_package('OmopViewer')
print(viewer.list_functions())
# Invoke actual upstream generation function after inspecting its signature.
app = applications.shiny(path='./generated_app')
with app.start() as session:
    print(session.url)
    session.display()
```

Validate actual OmopViewer generation functions and output structure. Support app.R, ui.R/server.R, package launchers and explicitly declared entrypoints. For shiny.appobj, preserve native object and launch in its owning isolated worker or recreate from a documented spec. Do not assume arbitrary closures, external pointers or live DB connections can be serialized.

### Lifecycle

Run Shiny in separate R processes or dedicated workers, not blocking the primary embedded runtime. Use selected R executable/library and explicit working directory. Launch without shell interpolation. Bind loopback by default. Allocate ports with collision handling. Wait for process/HTTP readiness with timeout. States: created, starting, ready, stopping, stopped, failed. Capture bounded logs, exit codes and diagnostics. Stop process trees, handle orphan cleanup and restart only under explicit policy. Context-manager cleanup and optional persistent sessions. Methods: status, url, logs, open, display, stop, restart. Readiness is not scientific validation.

### Data handoff and hosting

Prefer persisted summarised results, documented files or supported serialized objects. Use explicit input manifests/checksums. Reconnect to databases through authorised secret references. Do not copy patient-level data by default or transfer live connections across processes.

For Composer, use authenticated reverse proxy supporting WebSockets, base paths and session routing. Per-user/study authorization, separate processes/containers, least privilege, quotas, session expiration, cleanup and audit logs. No public arbitrary ports. Restrict network/filesystem according to policy. Test iframe/CSP/cookie behaviour. Treat apps as executable code.

## 13. Reports and generated documents

Support native Quarto and R Markdown via subprocess or upstream R functions. Discover executable and system dependencies (Pandoc, TeX, browser, fonts as needed). Support explicit source, format, parameters, working directory and environment.

```python
from omopbridge import reports
report = reports.render(path='study_report.qmd', format='pdf',
                        parameters={'results_path':'./results'})
```

Preserve source and rendered outputs separately. Capture logs, dependencies, assets, exit status and provenance. Require trusted sources because rendering executes code. Support study reports, publication tables/figures, database characterisation and cohort attrition. Report missing dependencies clearly.

## 14. Compatibility and backward compatibility

Default policy warn: reports are informational and updated/untested packages remain accessible where execution is possible. Strict requires configured validation; ignore suppresses optional warnings, not actual errors or unsafe conversions.

Automatically discover new exports, optional parameters, changed defaults and ordering. Detect removed/renamed functions and parameters, new required parameters, changed classes and dependencies. Never guess semantic equivalence. Use verified version-scoped aliases only. Detect analytical changes with regression tests.

Granular status by package/version/function/backend/workflow/runtime/artefact capability: validated, untested, signature changed, partial, known issue, execution unavailable. Successful import is not scientific validation.

Maintain stable Bridge public APIs, versioned metadata/artefact schemas, lockfile migrations and deprecation guidance. Existing studies restore pinned environments rather than silently migrate. Record generated app source/assets and environment for reproducibility.

### Automated upstream monitoring

Scheduled CI detects releases, installs in isolated environments, extracts metadata, compares signatures, executes synthetic workflows and native-R equivalence tests, validates artefact generation and Shiny startup, publishes JSON/Markdown reports and opens deduplicated actionable issues. Include old/new versions, changed signatures, failures, backend, reproduction and source links. Never upgrade user environments automatically.

Create fixture R packages with versions adding optional parameters, changing defaults, renaming/removing parameters, adding required parameters, changing return classes and generating files/apps. Test independently of real upstream releases.

## 15. OMOPComposer integration contract

Bridge remains a library; Composer owns orchestration, authentication, user management, persistence and UI. Expose machine-readable metadata and typed execution requests, not a public arbitrary R execution endpoint.

Map reliable metadata to text/numeric inputs, toggles, selects, dates, CDM/cohort selectors, concept-set builders, column selectors and structured editors. Unknown types require advanced configuration/review. Support version-aware UI overrides, dependencies, conditional visibility, validation and confirmation for destructive actions. Preserve omitted versus explicitly supplied defaults.

Pin metadata to study environment, review upstream changes before migrating existing studies, allow new parameters in new configurations without hand-writing every form.

Future flow: configure study → Bridge executes original R packages → persist summarised results → OmopViewer generates application → Bridge launches isolated session → Composer embeds via authenticated proxy. Native React visualisations optional. Expose artefact manifests for plots, widgets, files and reports. Never automatically expose every discovered function or executable artefact to web users.

## 16. Lean repository and engineering architecture

Universal-first dependency rule: runtime, package proxies, introspection, conversion and generic objects must work independently of OMOP-specific helpers. Keep the existing flat-first structure; do not introduce a universal/ directory, package-specific wrapper tree or second conversion engine. Optional domain helpers may depend on the core, never the reverse. Test this boundary in an environment with no OMOP packages installed.

### 16.1 Architectural policy

Start flat and grow only in response to demonstrated complexity. Logical capabilities do not each require a directory, class hierarchy or service. The target is the smallest maintainable implementation that satisfies the acceptance gates, not an arbitrary line-count target.

Supporting a new R package should ordinarily require zero additional Python code. Use one dynamic proxy, one dispatch path, one conversion registry and one metadata contract. Prefer composition and ordinary functions over unnecessary inheritance, factories or plugin infrastructure. Add specialised adapters only for demonstrated gaps, with tests and version scope.

### 16.2 Initial implementation structure (Phases 0–2)

```text
omopbridge/
  pyproject.toml
  README.md
  LICENSE
  src/omopbridge/
    __init__.py
    runtime.py
    package.py
    introspection.py
    conversion.py
    objects.py
    exceptions.py
    environment.py      # phase 3 (+ phase 4 provenance, lock/restore)
    compatibility.py    # phase 4 snapshots and reports
    cli.py, __main__.py # phase 3–4
  tests/
  examples/
  notebooks/
  docs/
```

Begin here, not with the mature tree. Keep runtime discovery and execution in runtime.py; proxies, naming and dispatch in package.py; metadata extraction in introspection.py; all conversions in conversion.py; native handles in objects.py. Add files only when implementing a concrete requirement. Promote a module to a subpackage when distinct responsibilities, testing or dependency isolation justify it. Preserve public imports when reorganising internals.

### 16.3 Consolidated target structure (incremental, not scaffolding)

```text
omopbridge/
  pyproject.toml
  README.md
  LICENSE
  CHANGELOG.md
  CONTRIBUTING.md
  SECURITY.md
  CITATION.cff
  src/omopbridge/
    __init__.py
    config.py
    exceptions.py
    cli.py
    core/          # package/function proxies, dispatch, naming, introspection,
                   # metadata, cache, optional generated signatures and stubs
    runtime/       # R discovery, installation sources, environments, versions,
                   # lockfiles, embedded execution, workers and diagnostics
    conversion/    # shared registry, vectors, tabular data, integer64, dates,
                   # missing values, sparse matrices and standard interchange
    objects/       # RObject, CDM, lazy tables, connections, results, models;
                   # optional ML dataset abstraction only when justified
    compatibility/ # upstream scanning, comparisons, verified aliases, reports
    datasets/      # upstream dataset discovery, loading and cache
    artifacts/     # descriptors, detection, manifests, files, plots, widgets,
                   # notebook rendering, model exports, Quarto/R Markdown
    applications/  # app specs, Shiny launch, sessions and process lifecycle
    resources/     # packaged R helpers and small declarative overrides
  tests/
    unit/ integration/ equivalence/ fixtures/
  benchmarks/
  notebooks/
  examples/
  docs/
    architecture/ decisions/ user-guide/
  docker/
  .github/workflows/
```

Nine target subdirectories, not nine mandatory initial subsystems. Test directories, Docker assets and other repository files should likewise be added as needed. Do not retain both a flat module and a same-named package after migration.

| Consolidation | Ownership |
|---|---|
| introspection, metadata, generation | core |
| sources, environment, execution | runtime |
| interoperability, ML format conversion | conversion |
| rendering, reports | artifacts |
| database backends | existing upstream packages; small conveniences only if justified |
| exceptional adapters | relevant owning module; no generic dumping ground |
| optional MLDataset | objects, after alignment requirements are demonstrated |

Keep applications separate from artifacts because a running process has a distinct lifecycle. Reuse runtime process primitives where practical rather than duplicate subprocess handling. Keep compatibility reporting separate from execution policy: a report must not prevent ordinary execution under the default warning policy. The public `reports` API can delegate to artifacts; public APIs need not mirror internal directories.

### 16.4 Reuse before implementation

| Requirement | Delegate to |
|---|---|
| Python–R bridge | rpy2 and native R |
| Package installation and dependency resolution | pak, remotes, BiocManager, native R tooling |
| Reproducible environments | renv and existing Python lockfile tooling |
| Function discovery | R reflection and Rd documentation |
| Database connections and SQL | DBI, CDMConnector, dbplyr, SqlRender and upstream drivers |
| Synthetic data and downloads | omock and upstream dataset facilities |
| Data interchange | Pandas, NumPy, Arrow, SciPy and R Matrix |
| ML and AI | native Python libraries, without wrappers |
| Visualisations and reports | ggplot2, htmlwidgets, Quarto, R Markdown |
| Applications | original Shiny runtime |
| Local process lifecycle | subprocess and standard library primitives; established isolation tools for production |

Do not create a module per R package, database engine or Python ML framework. No custom dependency solver, database translation engine, synthetic generator, ML framework or report renderer. Do not duplicate upstream dataset catalogues when discovery is available.

### 16.5 Dependency and code review rules

Use pyproject packaging, pytest, Ruff, mypy/Pyright, and standard library facilities first. Introduce Pydantic or equivalent, Typer, documentation tooling and other dependencies only when justified. Keep optional Pandas/NumPy/Arrow/SciPy and visualisation dependencies appropriately scoped; never require TensorFlow or PyTorch for basic OMOP access. Use lazy imports where practical. GitHub Actions and Docker support reproducibility and validation. Proposed Apache-2.0 licence remains subject to IP/upstream licensing review.

For each new module or abstraction, document the concrete requirement, existing upstream alternatives, why existing code cannot handle it, dependency cost and test coverage. Avoid empty scaffolding, duplicated registries, speculative interfaces and blanket compatibility claims. Measure maintenance burden through manually maintained mappings, adapter count, dependency footprint and duplicated code, not directory count alone. Do not sacrifice correctness, security or scientific validation to reduce lines of code.

## 17. Errors, observability and security

Typed errors for runtime missing/initialization/mismatch, package missing/install/version, function missing, alias ambiguity, argument validation, conversion, R execution, DB connection, invalid handles, artefact capture/rendering, application startup/timeout and report failure. Preserve original R conditions and causes. Redact secrets and patient data. Record timings, versions, backend, operation and status without argument payloads by default.

Trusted package sources, explicit installation, safe subprocess argument arrays, output-root validation, archive traversal protection, quotas, least-privilege DB credentials and worker isolation. No arbitrary expressions for untrusted users. No automatic upload of data or artefacts. A Python library is not a security sandbox. Review generated HTML, apps and reports as executable/active content. Test path traversal, symlinks, credential redaction, cross-session access and cleanup.

## 18. Testing and scientific validation

**First release gate:** install and import Bridge with R/rpy2 and only required dependencies; execute base/stats functions, discover signatures, round-trip a fitted model, preserve an unknown fixture class, test exact names/aliases and argument errors, and compare outputs with native R. Run this gate without OMOP packages. Add dplyr, survival and Matrix tests as relevant conversion capabilities mature. Test a newly installed local fixture without changing Bridge source. Track manual mappings, dependency footprint and duplicated code; avoid arbitrary line-count quotas.

- Unit: aliases/collisions, signatures/defaults, metadata, versions, cache invalidation, conversion and lifecycle state machines.
- Conversion: exact integer64 above 2^53, overflow, nullable integers, NA/NaN/NULL, dates/timezones, factors, Unicode, duplicate names, empty/nested objects, unknown classes, matrices and round trips.
- Integration: real R packages, omock, CDMConnector, DuckDB/PostgreSQL, local backend assessment, lazy collection, connections and cohorts.
- Equivalence: native R vs raw rpy2 vs Bridge, identical environment/data/seed. Exact IDs, counts, dates, suppression and missing semantics; documented numerical tolerances for estimates, confidence intervals and survival probabilities. Canonicalize ordering only where irrelevant. Compare summarised result metadata.
- Artefacts: ggplot, base graphics, htmlwidget assets, file-generating NULL functions, multiple outputs, manifests/checksums, safe paths and export. Avoid pixel-perfect comparisons across platforms; validate format, dimensions, data and meaningful rendering.
- Applications: minimal Shiny fixture, generated directory, readiness, HTTP response, WebSocket/reactive interaction where feasible, startup failure, port collision, timeout, stop/restart, orphan cleanup and isolation. Validate OmopViewer with actual summarised results and upstream generation API. Test notebook display and proxy separately.
- Reports: minimal Quarto/R Markdown fixture, dependency diagnostics, output manifest and failure cleanup.
- CI: small PR matrix and broader scheduled Linux/macOS/Windows, Python/R versions, pinned/latest packages and backends. Mark unsupported combinations honestly. Synthetic data only in public CI.

## 19. Benchmark and research plan

Compare native R, raw rpy2 and OMOPBridge. Measure cold/warm initialization, import, introspection/cache, conversion, DB connection, cohort generation, incidence, survival, result collection, memory and repeated execution. Add plot/widget rendering, application generation, Shiny startup and report rendering. Separate download/install/database loading from analytical timing. Record hardware, versions, seeds and variability; repeat runs. Use GiBleed and larger available Synthea datasets. Define performance budgets after baseline measurement.

Research contribution candidates: cross-language OMOP interoperability, exact object/type preservation, dynamic metadata, automated compatibility, reproducible environments and original application reuse. Establish novelty through literature/software review before claiming it.

## 20. Delivery roadmap and acceptance gates

| Phase | Deliverable | Gate |
|---|---|---|
| 0 | Lean universal discovery and ADRs | Inspect existing PoC; verify rpy2 capabilities; agree minimal public API |
| 1 | Universal loader | Import unregistered installed packages; exact names/aliases; invoke base/stats; no OMOP dependencies |
| 2 | Generic conversion and objects | Native R equivalence for general statistics, model round trips, unknown classes, integer64/date fidelity, Pandas/NumPy |
| 3 | Universal sources and versions | Local fixture and GitHub/CRAN installation; explicit versions, R selection, diagnostics; no silent upgrades |
| 4 | Metadata and compatibility | JSON metadata, fixture signature changes, nonblocking reports, pinned environment restore |
| 5 | OMOP domain validation | GiBleed cohort equivalence, omock, DuckDB and PostgreSQL 17.12 (both validated), specialised objects only as needed. Status: complete (5A–5G); see `docs/phase5-plan.md`, `docs/audits/postgresql-validation.md` |
| 6 | Generic artefacts | Static plots, HTML widgets, file capture, manifests; non-OMOP examples. **Status: completed 2026-12-08**: every output type equals native R (`docs/feasibility/phase6-visualisation-artefacts.md`); `OutputDirectory` (explicit folder, safe paths, manifest with widget assets); non-interactive default; notebook 06 |
| 7 | Generic applications | Isolated Shiny launch, readiness, stop, generated app support. **Closed 2026-12-10** (acceptance: `docs/feasibility/phase7-8-shiny-acceptance.md`). **Done 2026-12-09 (`102a96f`):** `ShinyApp` runs any R Shiny app (directory or expression) in its own native R process; loopback by default, explicit remote opt-in; readiness tied to the app's own "Listening on" line; actionable `ShinyAppError`; process-group cleanup; several apps at once; no new Python dependency. Networking, tunnels, proxies, authentication and TLS are the researcher's infrastructure, not OMOPBridge's |
| 8 | Existing scientific Shiny applications (expanded 2026-12-09; combined with Phase 7) | **Closed 2026-12-10.** Validation targets for the one generic mechanism, not separate integrations: **OmopViewer** static and dynamic (`eeb34f0`), **PhenotypeR** Shiny Diagnostics with suppression verified in the displayed data (`f048a8a`), **CohortDiagnostics** Diagnostics Explorer (`0f22cfa`; results generated in native R on macOS), all three simultaneously (`a46d7e4`). Each driven in headless Chrome (test infrastructure only) and compared with native R. Notebook 11 with customisation and regeneration (`e737f67`), README section, CI (`5513c4a`, `ad11a08`, `d98a6f9`). Acceptance: `docs/feasibility/phase7-8-shiny-acceptance.md` |
| 9 | Analytical expansion and reports (**closed 2026-12-10**, ADR 0013: JVM and reticulate boundaries; Arrow, out-of-core infrastructure and the FeatureExtraction→SciPy demonstration remain conditional/optional) | **Delivered ahead of Phase 9 (do not repeat):** <br>• batched retrieval of database tables (DBI pattern, `to_pandas(nullable=True)`, PostgreSQL streaming); <br>• write-schema materialisation (`compute(name=in_schema(...))`); <br>• `RObject.pipe` and safe `r.expr` binding (ADR 0012); <br>• the analytical feasibility study, stages 1–2; <br>• generic corrections: list columns of R objects, callable R functions and R6 methods; <br>• the end-to-end clinical prediction demonstration (tidymodels, mlr3, scikit-learn; DuckDB and PostgreSQL; computational equivalence only). <br>**Remaining:** <br>• sparse/covariate interchange, once FeatureExtraction runs (Linux, workstation 8a); <br>• PatientLevelPrediction through OMOPBridge (Linux); <br>• the JVM and reticulate decisions (S2-1, S2-2); <br>• Arrow, only with measured benefit; <br>• incremental/out-of-core training patterns, only if a workflow needs them; <br>• Quarto/R Markdown rendering is assessed in Phase 6 (§13). <br>No separate analytical engine |
| 10 | Independent R sessions (redefined 2026-12-10, ADR 0014) | `RSession`: persistent R sessions in their own processes with the embedded analytical API; explicit ownership; lifecycle control; timeouts that end the session. **Not in scope:** job APIs, pools, scheduling, resource-limit enforcement, whole-job execution APIs. **Status:** CP1 feasibility accepted 2026-12-10 (`docs/feasibility/phase10-rsession-feasibility.md`); CP2 implemented (`omopbridge/session.py`, `omopbridge/_session_child.py`, `tests/test_rsession.py`, notebook 15). **Closed 2026-12-10** after Linux validation (run 48665268609): `docs/feasibility/phase10-rsession-acceptance.md` |
| 11 | Composer readiness (narrowed 2026-12-10) | Confirm that OMOPComposer can be built on OMOPBridge's public API alone (configure/Environment, lock/snapshot, OutputDirectory manifests, ShinyApp, RSession, structured errors). Add a public API only for a demonstrated gap. **Moved to OMOPComposer:** authenticated and secure Shiny exposure (app proxy), result disclosure and release policy, scheduling, permissions, deployment. OMOPBridge never applies disclosure control implicitly; it executes the analytical packages' own arguments (e.g. `minCellCount`) as given |
| 12 | Stable release | Documentation, reproducibility, security and external validation |

Release 0.1: universal installed-package loader and basic generic conversion/object support (phases 0–2). Release 0.2: package sources, versions and metadata/compatibility. Release 0.3: OMOP domain validation. Later releases progressively add artefacts, Shiny/OmopViewer, analytical expansion, reports and production readiness. Version numbers are proposed milestones, not dates. Do not delay the universal MVP for later features.

### Implementation sequence (agreed 2026-12-07)

| # | Step | Depends on | Blockers / conditions |
|---|---|---|---|
| 1 | Preserve the 5G.1 worktree durably | — | done: patch and files with SHA-256 in `../OMOPBridge-evidence/phase5g1-worktree-20261207.*` |
| 2 | Complete 5G.1 verification: regression suites, notebooks, **interleaved** performance (pre/post blocks, 20 processes per side, +2% upper-bound rule) | 1 | **mains power and an open lid for about 2.5 h** (sleep and battery throttling invalidated two attempts); the script now refuses to run otherwise |
| 3 | Finalise the 5G.1 report; checkpoint approval and commit | 2 | approval |
| 4 | 5G.2 bulk conversion (bulk NA mask, strings, single-copy buffers), measured separately against 5G.1 | 3 | approval |
| 5 | PostgreSQL validation with a disposable container: 10 benchmarks, contract cases, 5B database tests | 3 (can be prepared in parallel with 4) | **no container runtime is installed** on the development machine (checked 2026-12-07: no Docker, Podman or Colima); one must be installed with approval. No institutional databases |
| 6 | Analytical feasibility study (forecast/fable, tidymodels, mlr3/mlr3db, FeatureExtraction, PatientLevelPrediction, Andromeda, torch) with existing functionality | 3 | checked 2026-12-07: of the seven, only Andromeda (1.2.1) is installed; forecast/fable, tidymodels, mlr3/mlr3db, FeatureExtraction, PatientLevelPrediction, DatabaseConnector/SqlRender and torch are not. **No Java runtime** (needed by DatabaseConnector, hence FeatureExtraction/PLP). torch needs a libtorch download. Installs must go into an isolated OMOPBridge Environment library (user and system libraries untouched), as binary packages, because the local toolchain cannot link compiled code |
| 6a | **Implemented for review (2026-12-07; ADR 0012):** Pythonic analytics extension, feasibility experiments first (`docs/proposals/pythonic-analytics-extension.md`): `RObject.pipe`, safe expression value binding, reusable R language objects, DBI batched retrieval (memory, types, cleanup, early termination, transactions verified per driver), explicit write-schema targeting | 3 | experiments before implementation; no Ibis, new dependencies or new layers |
| 7 | End-to-end clinical prediction demonstration (proposal, then build) | 6 (and 5 for a PostgreSQL run) | **done 2026-12-08** (`docs/audits/clinical-prediction-demo.md`) |
| 8 | Phase 9 generic capabilities identified by 6–7 (e.g. batched retrieval) | 6, 7 | batched retrieval and materialisation done (6a); generic corrections G1–G2 done; the rest wait on Linux validation (see Phase 9 row) |
| 9 | Phases 6–8 (artefacts, Shiny, OmopViewer), 10–12 as planned | — | Phase 6 started 2026-12-08: review the existing artefact handling first, reuse before building |

GitHub Actions remain manual-dispatch only until separately approved.

### Agreed direction after the Phase 6 feasibility study and package health audit (2026-12-08)
Evidence: `docs/feasibility/phase6-visualisation-artefacts.md`, `docs/audits/package-health-audit.md`.
The guiding principle: keep OMOPBridge simple externally and handle the interoperability
complexity internally. Four separately reviewed checkpoints come before Phase 7:

1. **Dependency-aware `import_package()`.** There is still one entry point:
   - check installation and R dependencies, recursive and version-constrained, including the
     required R version, before loading;
   - install missing *required* dependencies only under the existing install policy;
   - expose declared `SystemRequirements`, reporting them as **unknown** when they cannot be
     checked;
   - cache successful checks, invalidating the cache when the libraries change;
   - raise informative exceptions that keep R's message, condition classes, warnings,
     dependency path and versions, and separate confirmed from suspected causes;
   - reuse R's own tools (`installed.packages`, `tools::package_dependencies`,
     `packageDescription`) and the existing installers. There is no new resolver.
2. **`import_package(..., verify=True)`.** It loads the package first in a fresh embedded
   OMOPBridge subprocess, in the same environment, and detects errors, native crashes,
   timeouts and shutdown hangs. It never starts a subprocess unless asked. A pass means only
   that the package loads within the tested environment.
3. **Non-interactive embedded R by default,** through rpy2's documented `initr(interactive=...)`,
   with an explicit opt-in before R starts. It never answers prompts automatically.
4. **Phase 6 completion.** Add a minimal artefact manifest over an explicitly designated
   output directory: relative paths, types, sizes and widget asset folders; no host paths;
   safe with symlinks and path traversal; never deletes or overwrites. Also document
   devices, overwrite behaviour, widget assets and Pandoc/Quarto. It is not a storage or
   reporting system.

Study-level checkpointing, retries, progress tracking and notifications belong to OMOPComposer.

### Workstream status (2026-12-08)
| Workstream | Implementation | Platform validation still outstanding |
|---|---|---|
| Package reliability | **completed** (`02dad11`, `bbdf3c5`, `4248974`): dependency-aware `import_package`, `verify=` probes, non-interactive default | none for the implemented scope; limitations documented in the README |
| Phase 6 | **completed** (acceptance: offline suite 473 passed, 0 failed; notebook 06 from a fresh kernel; artefact scan clean) | none on macOS; visual appearance is checked by eye, not pixel-compared across machines |
| Analytical feasibility | **implementation completed; Linux validation done 2026-12-09 (experiment 8a, GitHub Actions)**: stage 1 (forecast, fable, tidymodels, mlr3, Andromeda), the clinical prediction demo, incremental training, sparse exchange; on Linux rJava, SqlRender, DatabaseConnector, FeatureExtraction and PatientLevelPrediction (R model) equal native R through OMOPBridge | **limitations, not pending work:** the JVM in embedded R on macOS arm64; reticulate in embedded R on both platforms (shutdown hang; PLP Python classifiers did not finish). Larger-scale performance remains on the workstation roadmap |

**Independent CI baseline (2026-12-09, `docs/ci-validation.md`).** The repository is public;
the manual-only workflows run on free standard runners:
- conversion: Ubuntu, macOS, and minimum pandas 2.0 / NumPy 1.21 / rpy2 3.5 on Python 3.9 →
  all pass;
- extended: 435 passed, 0 failed;
- experiment 8a: as above.

The first runs found and fixed pandas 3, pandas-minimum, NumPy 1.x and Linux peak-memory
defects. **Independent scientific validation (2026-12-09, `validation.yml`, commit `5e8deeb`):**
- Ubuntu + PostgreSQL 17: 491 passed, 0 failed;
- macOS: 474 passed, 0 failed;
- all 11 benchmarks have no failed result set on either platform;
- notebooks 01–10 run on both;
- clean lockfile restoration: 112/112 packages, exact versions; duckdb at its locked commit
  with unverified origin.

It found and fixed a Linux defect (`LD_LIBRARY_PATH` order for Python subprocesses after R
starts). Still open: the benchmarks on PostgreSQL (3a), plus the formal performance and
scalability work on dedicated hardware.

Phase 9 items already delivered are listed in the roadmap above. Of Phase 9, only the
Linux-dependent items, Arrow (only with measured benefit), and incremental patterns beyond
the demonstration remain, the latter only if a workflow needs them.
Java, FeatureExtraction and PatientLevelPrediction (R model) were validated on Linux by experiment 8a (2026-12-09); reticulate in embedded R is unsupported (`docs/feasibility/linux-experiment-8a.md`).

### Phase 3 record (verified 2026-12-04)

Gate met with these verified capabilities: explicit installation into isolated
libraries from local directories and archives, custom CRAN-like repositories
(including archived versions), CRAN (latest and exact archived versions), GitHub
(tag, commit and default branch, pinned `RemoteSha`), GitLab, R-universe and
Bioconductor; R-compatible version constraints checked before loading and verified
after installing; `Environment` isolated libraries; R installation discovery and
selection before initialisation with refusal to switch afterwards; separate-process
handling of conflicting versions; `omopbridge doctor`. No silent upgrades, no writes
to system libraries; user libraries verified unchanged by the test suite. Design in
ADR 0006. Environment-specific limitation observed: this machine's Command Line Tools
cannot link shared libraries, so compiled-source installs (and pak source builds)
were not verified here; the doctor's `build_tools` probe reports this. Deferred to
phase 4: renv lockfiles and environment restore.

### Phase 4 record (verified 2026-12-04)

The gate is met with these verified capabilities. Design: ADR 0007 (metadata,
compatibility) and ADR 0008 (provenance, lockfiles).

- **Metadata schema 1.0.**
  - Function metadata has a source on every fact (`reflection`, `documentation`,
    `inferred` with `basis`, `curated`, `unknown`).
  - Rd argument documentation and unevaluated default expressions are included.
  - Package metadata covers DESCRIPTION and installation provenance, with JSON export
    (`Package.export_metadata`, CLI `metadata`).
  - `validate_arguments` is pure Python, and `describe()`/`metadata()` are unchanged.
- **Compatibility.**
  - Snapshots are taken in-process or in fresh processes for other versions.
  - `compare` reports function, export and parameter additions and removals, changed
    defaults, newly required arguments, reordering and variadic changes, with
    severities, as JSON and Markdown.
  - The `report`/`warn`/`strict` policies default to informational.
  - Renames are suggested only and never applied. No equivalence is claimed.
- **Provenance.**
  - Generic `source="git"`.
  - Reuse of installed copies is checked against the requested repository, commit
    or local content hash. This fixes the phase 3 limitation where identical
    versions from different commits were treated as interchangeable.
  - `import_package(ref=/repository=)` validates the same way.
  - Credential URLs are refused.
- **Reproducibility.**
  - `lock`/`restore` use renv in subprocesses with a private cache. Exact Git commits
    are restored when the branch head has moved, archived repository versions and
    local archives are restored hash-checked, and versions and commits are verified
    after restore.
  - Unknown origins are flagged and refused by default.
  - Protected libraries are refused, and tokens never reach lockfiles.
- **Tests.**
  - Suite: 81 passed, 2 skipped with network tests; 73 passed, 10 skipped offline
    (9 network-gated, 1 toolchain).
  - All 43 original regression tests pass. The only skips are the two toolchain
    limitations.

Not done, and deferred:

- metadata caching and stub generation;
- return-class and output-capability metadata;
- type extraction from Rd prose (that would be inference);
- automated upstream monitoring in CI.

### Immediate sprint — only phases 0–2

- Inspect the repository and reuse the existing rpy2 proof of concept where relevant.
- Start with the flat seven-file structure in Section 16; create only files needed for working code.
- Implement runtime detection, installed package proxy, exact export lookup, introspection, named calls and native Python scalar/list/dict conversion.
- Preserve unknown objects and demonstrate stats.lm → stats.coef without a package-specific wrapper.
- Add a small unregistered R fixture and native-R comparison tests; test without OMOP dependencies.
- Document install prerequisites, supported conversion behaviour and limitations.
- Stop and review the implementation before expanding to package installers, OMOP helpers, application hosting or advanced ML features.

## 21. Agent allocation and backlog

For the immediate sprint use a single core implementation owner (or a small coordinated team) plus a test/review owner. Do not activate every workstream simultaneously. Lead owns shared contracts and ADRs. Work packages are responsibilities, not instructions to create matching directories. Assign shared modules to one owner at a time; consolidate rather than duplicate implementations. Agents work in scoped branches, avoid competing implementations and coordinate integration.

| Owner | Work packages |
|---|---|
| Core | OMB-001 packaging; 002 runtime discovery; 003 diagnostics; 004 package proxy; 005 dispatch; 006 aliases |
| Metadata | OMB-007 exports; 008 signatures; 009 Rd; 010 schema; 011 cache; 012 stubs |
| Conversion | OMB-013 scalar/list; 014 integer64; 015 dates; 016 missing; 017 frames and standard interchange; 018 handles and sparse conversion |
| Environments | OMB-019 CRAN; 020 GitHub/local; 021 other sources; 022 version constraints; 023 lock/restore |
| OMOP | OMB-024 catalogue; 025 omock; 026 CDM; 027 lazy tables; 028 DuckDB; 029 PostgreSQL |
| Compatibility | OMB-030 fixtures; 031 diff; 032 reports; 033 upstream CI |
| Artefacts | OMB-034 descriptors; 035 detection; 036 manifests; 037 safe file capture; 038 plots; 039 widgets |
| Applications | OMB-040 Shiny spec; 041 lifecycle; 042 readiness/logs; 043 notebook display; 044 OmopViewer |
| Reports | OMB-045 Quarto; 046 R Markdown; 047 dependency checks |
| Validation | OMB-048 native-R equivalence; 049 benchmark and native Python ML integration; 050 security tests; 051 platform CI |
| Production | OMB-052 workers; 053 session isolation; 054 resource limits; 055 proxy integration |
| Docs/lead | OMB-056 examples; 057 docs/CLI; 058 Composer metadata prototype; 059 release review |

## 22. Master coding-agent instructions

Read this entire specification. Inspect repository and existing proof-of-concept before changing code. Verify official upstream documentation and installed signatures. Start with Phase 0 and Phase 1 using the flat initial structure in Section 16. Do not scaffold the target directory tree or create empty modules. Consolidate responsibilities and reuse upstream implementations before adding abstractions. Write ADRs for runtime selection, conversion policy, metadata schema, object ownership, artefact contract and application process model.

Every task must include implementation, tests, documentation, known limitations and reproducible commands. Do not mark untested functionality as supported. Report blockers and deviations. Prefer existing upstream tools. Do not hardcode secrets or dataset URLs unnecessarily. Do not change OMOPComposer in initial phases.

First milestone: deliver a usable universal loader without OMOP dependencies. Import arbitrary compatible installed R packages, list exports, inspect parameters, execute original and snake_case names, convert Python inputs and preserve unknown native objects. Demonstrate stats.t_test and stats.lm/coef, and an unregistered fixture, with native-R equivalence. Review the lean implementation before expanding to package sources and version management. Then reproduce GiBleed cohort workflow and verify native-R equivalence. After core is stable, implement generic artefact capture and minimal Shiny fixture before integrating OmopViewer.

### Universal MVP definition of done (first release)

- [x] Generic loader runs without OMOP packages installed.
- [x] Arbitrary compatible installed package can be accessed without adding a wrapper or registry entry.
- [x] Exact names, aliases, metadata, native arguments and original R errors work.
- [x] Unknown native objects round-trip through compatible R functions.
- [x] General statistical examples and unregistered fixture pass native-R comparison.
- [x] Critical integer64, dates and missing-value semantics tested; unsupported conversions fail clearly or preserve objects.
- [x] Minimal dependencies, no empty scaffolding, documented limitations and reproducible test commands.

### Full project definition of done (later releases)

- [ ] Installable package and runtime diagnostics.
- [ ] Universal package access with dynamic discovery and exact-name fallback.
- [ ] Native Python arguments, exact integer64/date handling and preserved objects.
- [ ] Standard Python interchange and native ML workflow tests, without framework wrappers.
- [ ] Lean architecture review: no empty scaffolding, duplicate conversion engines or unnecessary package-specific wrappers.
- [ ] omock synthetic generation and GiBleed cohort equivalence.
- [ ] Local backend assessment, DuckDB and PostgreSQL validation.
- [ ] Explicit package sources, R/package versions and reproducible environments.
- [ ] Versioned metadata and nonblocking compatibility reports.
- [ ] Generic static plot, HTML widget and generated file artefacts.
- [ ] Shiny generation/launch, lifecycle and notebook display.
- [ ] OmopViewer validated against real upstream interfaces.
- [ ] Report rendering with dependency diagnostics.
- [ ] Isolated workers and Composer integration prototype.
- [ ] Security, scientific equivalence, benchmark and documentation evidence.

## 23. Implementation references

Consult current official documentation; these are starting points, not verified API claims.

- rpy2: https://rpy2.github.io/doc/latest/html/
- R reflection: https://stat.ethz.ch/R-manual/R-devel/library/base/html/ns-reflect.html
- R formals: https://stat.ethz.ch/R-manual/R-devel/library/base/html/formals.html
- CDMConnector: https://darwin-eu.github.io/CDMConnector/
- omock: https://ohdsi.github.io/omock/
- omopgenerics: https://darwin-eu.github.io/omopgenerics/
- OMOP CDM: https://ohdsi.github.io/CommonDataModel/
- Book of OHDSI: https://ohdsi.github.io/TheBookOfOhdsi/
- Eunomia: https://github.com/darwin-eu/EunomiaDatasets
- renv: https://rstudio.github.io/renv/
- pak: https://pak.r-lib.org/
- remotes: https://remotes.r-lib.org/
- DBI: https://dbi.r-dbi.org/
- Shiny: https://shiny.posit.co/r/
- htmlwidgets: https://www.htmlwidgets.org/
- ggplot2: https://ggplot2.tidyverse.org/
- Quarto: https://quarto.org/
- R Markdown: https://rmarkdown.rstudio.com/
- DuckDB: https://duckdb.org/docs/
- Python packaging: https://packaging.python.org/

## 24. Outstanding decisions

Managed R installation across platforms, complex R evaluation, exact supported versions, package-specific database compatibility, OmopViewer's actual generation API, app object transferability, production hosting and licensing require investigation. Proposed public API, module structure, release numbers and technology choices are recommendations, not implemented features. The flat-first implementation policy is required; the consolidated target structure is illustrative and should evolve with evidence. Keep scope ambitious but deliver in dependency order. Application and artefact support is a core architectural requirement, not a reason to delay the initial analytical proof of concept.

**End goal:** Python-first access to the complete observational research workflow — data, cohorts, analysis, visualisation, interactive applications and reports — preserving original R implementations and minimizing maintainer effort.

### Native Python Ecosystem and Machine Learning Interoperability

OMOPBridge must provide seamless, bidirectional interoperability between the existing R-based OMOP research ecosystem and native Python data science, statistical analysis, machine learning and artificial intelligence libraries.

Do not reimplement or manually wrap established Python libraries such as scikit-learn, TensorFlow, PyTorch, XGBoost, SciPy or statsmodels.

Instead, expose standard Python-compatible data representations, including Pandas DataFrames, NumPy arrays, SciPy sparse matrices, Apache Arrow tables, Parquet datasets and batched data streams.

Prioritise lossless conversion, preservation of clinical identifiers, feature metadata, temporal information, missing-value semantics and patient-to-feature alignment.

Support efficient conversion of R sparse matrices and compatible OMOP covariate structures without unnecessary densification.

Standard data formats are the initial implementation. Defer the optional framework-independent MLDataset abstraction until actual FeatureExtraction or PatientLevelPrediction workflows demonstrate a need for aligned feature matrices, outcome labels, patient identifiers, prediction instance identifiers, index dates, feature definitions and study provenance. If justified, place it under objects rather than introducing a separate ML subsystem.

Provide validated examples integrating CDMConnector, PatientProfiles, FeatureExtraction and PatientLevelPrediction with native Python machine learning workflows.

Extend the artefact layer to support Python-generated predictions, datasets, models, visualisations and reports. Design the application layer to accommodate additional Python application runtimes without requiring them in the initial implementation.

Implement all interchange through the existing conversion engine, not a separate interoperability subsystem. Keep machine learning dependencies optional. Researchers must remain free to select their preferred Python libraries.

Implement integration tests demonstrating native Python model training using data extracted through OMOPBridge, and bidirectional exchange of supported analytical results between Python and R.

Maintain scientific reproducibility, privacy, security and methodological transparency throughout the interoperability process.



_______ EXTRAS _____
I agree. That gives OMOPBridge a much clearer scientific and engineering objective. We are not trying to replace R or compete with the analytical packages developed by OHDSI and DARWIN EU. We are trying to remove the language barrier without compromising the underlying scientific methodology.

**OMOPBridge should prioritise scientific fidelity, reproducibility and scalability.**

## **1. Our core principles**

| Principle           | What it means for OMOPBridge                                                                                |
| ------------------- | ----------------------------------------------------------------------------------------------------------- |
| Scientific fidelity | Equivalent inputs and analytical environments should produce equivalent results in native R and OMOPBridge. |
| No reimplementation | Execute original R analytical functions rather than rewriting their algorithms.                             |
| Scalability         | Support large observational health databases without unnecessarily transferring data into Python memory.    |
| Universality        | Support existing and future R packages without writing individual Python wrappers.                          |
| Reproducibility     | Preserve package versions, dependencies, runtime configuration and study parameters.                        |
| Interoperability    | Enable researchers to combine established R methodologies with the Python ecosystem.                        |
| Maintainability     | Let upstream package maintainers remain responsible for their analytical implementations.                   |

## **2. Scientific fidelity should be our primary acceptance criterion**

**Identical study protocol**

Same dataset, cohort definitions, parameters and package versions

**Native R**

Original R study script

**OMOPBridge**

Python study script

Original R packages

Original R packages

Result A

Result B

## **Result A = Result B**

Scientific equivalence within predefined numerical tolerances

Our validation targets should include:

| Metric                     | Target                                |
| -------------------------- | ------------------------------------- |
| Patient counts             | Exact match                           |
| Cohort membership          | Exact match                           |
| Cohort start and end dates | Exact match                           |
| Cohort attrition           | Exact match                           |
| Concept sets               | Exact match                           |
| Incidence numerators       | Exact match                           |
| Person-time denominators   | Equivalent within numerical tolerance |
| Survival estimates         | Equivalent within numerical tolerance |
| Confidence intervals       | Equivalent within numerical tolerance |
| Missing values             | Preserved                             |
| Data types                 | Semantically preserved                |

These should become formal acceptance criteria, not just exploratory tests.

## **3. Scalability is equally important**

OMOPBridge should not load an entire OMOP database into Python or R memory when the original packages support database-side computation.

**Python / OMOPBridge**

Orchestration and study configuration

**Original R analytical packages**

CDMConnector · dbplyr · DBI

SQL queries ↓ ↑ Analytical results

**OMOP database**

Computation remains close to the data where supported

This means a Python application could orchestrate a study involving millions of patients without necessarily loading millions of patient records into memory.

### **Proposed scalability benchmarks**

| Dataset size        | Purpose                         |
| ------------------- | ------------------------------- |
| 2,694 patients      | GiBleed baseline                |
| 10,000 patients     | Small-scale validation          |
| 100,000 patients    | Medium-scale validation         |
| 1 million patients  | Large-scale validation          |
| 10 million patients | Production-scale stress testing |

At each level, we should measure execution time, peak memory, database query performance, conversion overhead and scientific equivalence.

These are proposed benchmark targets, not demonstrated capacity yet.

## **4. Reproduce an existing published study**

I think this should eventually become the centrepiece of our research paper.

Rather than only demonstrating that OMOPBridge can call individual R functions, we should select an existing observational study with publicly available analytical code and accessible data, then:

1. Reproduce the study using its original R implementation.
2. Execute the equivalent workflow through OMOPBridge.
3. Compare every intermediate and final analytical result.
4. Measure execution time and resource consumption.
5. Demonstrate integration with native Python analytical tools.

That would provide substantially stronger evidence than simply reporting hundreds of passing unit tests.

## **5. How we should position OMOPBridge**

I would use the following as our working project description:

> **OMOPBridge is a universal Python–R interoperability framework designed to enable scientifically faithful, reproducible and scalable execution of established R analytical methodologies within Python, without reimplementing their underlying algorithms. The OMOP ecosystem serves as its primary domain for validation.**

A potential research paper title:

**OMOPBridge: Scientifically Faithful and Scalable Execution of R-Based Observational Health Analytics in Python**

## **6. What success looks like**

We do not necessarily need to be faster than native R. Since we execute the original R functions, some interoperability overhead is expected.

Our objective should be:

- Equivalent scientific results.
- Minimal interoperability overhead.
- Comparable scalability to native R.
- Seamless integration with Python.
- No duplication of analytical algorithms.

One important distinction is that reproducing an R result establishes **computational fidelity**, not necessarily the clinical or methodological correctness of the original study.

Nevertheless, this is a much stronger and more focused direction for OMOPBridge. I would make scientific equivalence and scalability the two primary evaluation criteria throughout the remaining implementation phases.


**Short answer:** native R gets the same doubles from the same code, so OMOPBridge is converting faithfully. OMOPBridge shouldn't change this internally, though there's a safe opt-in option.

## Why it happens

1. **DuckDB counts are 64-bit integers.** `COUNT(*)` has the SQL type `BIGINT`. I checked: `typeof(COUNT(*))` returns `"BIGINT"`.
2. **R has no native 64-bit integer type.** Its `integer` is 32-bit (maximum 2,147,483,647), so every R database driver has to decide how to represent `BIGINT`.
3. **The duckdb R driver defaults to doubles.** Its `bigint` argument defaults to `"numeric"`, which I confirmed in its signature. The alternative is `"integer64"`, from the `bit64` package, which is exact.
4. **OMOPBridge converts what R returns.** An R double becomes a pandas `float64`, so `2694` displays as `2694.0`.

The same code in native R, with no Python involved:

```
DBI::dbGetQuery(con, "SELECT COUNT(*) AS n")          ->  n: num 1
dplyr::collect(dplyr::count(cdm$person))   (GiBleed)  ->  n: num 2694
dbConnect(duckdb(), bigint = "integer64")             ->  n: integer64 1
```

The in-memory CDM in notebook 02 gave plain integers because there `dplyr::count()` runs in R, and R counts with 32-bit integers. The DuckDB CDM counts in SQL, which returns `BIGINT`.

**It isn't a data-loss bug in practice.** Doubles hold every whole number exactly up to 2^53 (about 9 × 10^15). Precision only goes beyond that: `2^53 + 1` comes back as `9007199254740992`. Ordinary OMOP counts are nowhere near that limit, but 64-bit identifiers can be, which is why the Phase 5B tests and notebook 02 use `integer64`.

## Should OMOPBridge fix it internally?

I'd recommend against all three ways it could be "fixed" inside OMOPBridge:

| Option | Problem |
|---|---|
| Change the driver's default `bigint` | The R code would then behave differently from native R. That breaks the central promise, confirmed by the validation framework, that OMOPBridge gives the same results as native R. It would also mean package-specific behaviour for duckdb, RPostgres and other drivers. |
| Convert whole-number doubles to `Int64` in Python | That's a guess. A double that happens to be whole (a dose of `2.0`, a mean of `3.0`) isn't an integer. Data types would change depending on the values. |
| Inspect the SQL type and convert later | By the time R hands the result over, the `BIGINT` type information is gone. Only the driver knows it, so the driver argument is the right place. |

## What can be done without breaking equivalence

1. **Document it.** Done: notebook 02 explains it. I'd add a line to the main README's conversion section saying `BIGINT` follows the driver's `bigint` setting, and to use `"integer64"` for exact 64-bit values.
2. **Keep integer64 exact.** It already is: OMOPBridge converts `integer64` to Python `int` or pandas `Int64` exactly, with no rounding. That's what the notebook relies on.
3. **Optional, per project:** if someone wants whole-number counts to display as integers, the existing `register_converter` hook lets a project add its own rule. That's an explicit choice by the user, not a default.

My recommendation is option 1, the README line, plus leaving the behaviour as it is. It's correct, and it matches native R. Want me to add that README line?