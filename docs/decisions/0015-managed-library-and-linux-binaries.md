# ADR 0015 — A managed default library, and ready-built packages on Linux

Status: accepted (2026-12-11) · Amends: [ADR 0006](0006-package-acquisition-and-runtime-selection.md)

## Context
Installing an R package needed an explicit target: `lib=`, `environment=` or an active Environment
(ADR 0006). That kept installations deliberate, but put environment management in front of every
newcomer, including every example notebook. On Linux, R builds CRAN packages from source: in a 2-CPU
Linux machine the OMOP packages were still compiling after 68 minutes (duckdb and arrow), while Google Colab
installed them in minutes from Posit Package Manager's ready-built packages, set up by hand in R.

## Decision
- **Managed default library.** `install_package` with no `lib=`, no `environment=` and no active
  Environment installs into `$OMOPBRIDGE_HOME/library/R-<minor>-<arch>` (`~/.omopbridge`), per R minor
  version and architecture. Never R's system library (still refused), never the user's own library.
- **Skip what R already has.** In that case only, a package that R's default library path or the managed
  library already holds, in a version meeting `version=`, is not installed; the result says
  `already-installed`. Requests naming an origin (repository, ref, path, non-CRAN source) and `update=True`
  are not skipped. Explicit `lib=` or `environment=` keeps ADR 0006's behaviour exactly, so an Environment
  still holds everything its lockfile records.
- **Discovery.** When the embedded R starts without an Environment, the managed library, if it exists, is
  added to `.libPaths()` after the user's libraries and before R's site and system libraries; and again
  after an installation into it. Environments are unaffected: isolated ones still see only their library.
- **Linux repository.** With no repository given (argument or Environment) and `source="cran"`, Linux
  releases that Posit Package Manager supports (Ubuntu focal/jammy/noble, Debian bullseye/bookworm,
  Red Hat-family 8 and 9, from `/etc/os-release`) use
  `https://packagemanager.posit.co/cran/__linux__/<release>/latest`. The installer's R process sends R's
  standard `HTTPUserAgent` (R version and platform), from which Posit serves a matching ready-built
  package or, failing that, the source. Other systems are unchanged.

## Consequences
- Introductory code is `install_package("omock")`, then `import_package("omock")`.
- Provenance records the repository actually used. Lockfiles therefore may name the Posit Linux URL;
  `restore` uses the lockfile's repositories, unchanged.
- A version requested with `version=` is verified after installation as before; it is never silently
  replaced by another.
- Posit may lag a new CRAN release briefly; `repos="https://cloud.r-project.org"` selects CRAN.
- Not specific to any hosted platform: Colab benefits because it runs Ubuntu.
