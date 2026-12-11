# ADR 0006 — Package acquisition, versions and R runtime selection

Status: accepted (phase 3) · Date: 2026-12-04 · Amended by [ADR 0015](0015-managed-library-and-linux-binaries.md): installing without a target now uses a managed library

## Context
Phase 3 adds installing R packages from many sources, version selection, isolated
libraries and choosing an R installation. One embedded R per process cannot switch
R version or unload a package version, and installing over a loaded package is
unsafe.

## Decision
- **Separate processes.** Installation, R discovery and diagnostics run `Rscript`
  subprocesses (`--no-init-file --no-site-file`; R_HOME and other variables the
  embedded R exported are not inherited). The embedded runtime is never used to
  install. Conflicting R or package versions are served by separate Python
  processes; OMOPBridge raises `VersionConflictError`/`RuntimeStateError` with that
  advice instead of trying to switch.
- **Delegate to R tooling, none mandatory.** Backend `auto` chooses: `utils` for
  current CRAN/repository/R-universe packages and dependency-free local sources;
  `remotes` (else `pak`) for specific versions, GitHub/GitLab and local sources with
  missing dependencies; `BiocManager` (else `pak`) for Bioconductor. An explicit
  `backend=` is honoured. Missing tools produce an actionable error.
- **Explicit and non-destructive.** Installation requires an explicit target
  (`lib=` or an `Environment`); R's system library is refused; a package already in
  the target is only replaced with `update=True` (a local source of a different
  version counts as a different request); dependencies use `upgrade="never"`.
  `import_package(install=...)` policies: `never` (default), `if_missing` (`True`),
  `update`.
- **Versions.** `VersionSpec` implements R's ordering and constraints
  (`"2.8.1"`, `">= 2.8, < 3"`). Requested versions are checked before loading (the
  copy R would load), local sources are checked before installing, and installed
  results are verified afterwards; a mismatch is an error, never a substitution.
  Git installs record `RemoteSha` (the pinned commit) in `InstallResult.remote`.
- **Environments.** `Environment(name | path, r_home=, r_version=, isolated=True,
  repos=)` owns `<path>/library/R-<major.minor>-<arch>`. Isolated environments hide
  the user library (`.libPaths(lib)` keeps only R's system library besides it), so
  dependencies are installed into the environment.
- **R selection.** `configure(r_home=, r_version=)` (or an environment's) validates
  the installation in a subprocess (exists, version constraint, architecture
  matches Python) *before* rpy2 starts R, then sets R_HOME for rpy2. Afterwards any
  different request raises `RuntimeStateError`.
- **Credentials** are resolved by R itself (GITHUB_PAT/GITLAB_PAT, gitcreds); they
  are never passed through Python, and logs/messages are redacted. `auth="none"`
  installs public repositories anonymously.
- **Diagnostics.** `omopbridge doctor` (console script and `python -m omopbridge`)
  reports Python/rpy2, discovered R installations, the selected R and architecture,
  libraries, R tooling, a real compile-and-link probe, git/make, an embedded-R
  probe in a subprocess, optional Python packages and (with `--network`)
  repository reachability. Exit code 1 on errors.

## Module layout
New file `omopbridge/environment.py` (sources, versions, environments, R
discovery): it is subprocess-based and independent of the embedded runtime, which
`runtime.py` owns. New `cli.py` (+ `__main__.py`) for the command line.

## Amendment (phase 4)
A generic `source="git"` (any Git URL; `remotes::install_git`) was added. Reuse of an
already-installed copy is now checked against the requested origin
(`provenance_mismatch`). Matching version numbers are not enough: Git requests must
match the repository and commit, and local requests must match the recorded sha256 of
the source. `import_package(..., ref=/repository=/source=/path=)` applies the same
check. URLs with embedded credentials are refused. Lockfiles and restore: ADR 0008.

## Deferred
Managed R
installation (rig) and multiple concurrent runtimes/workers (phase 10).
