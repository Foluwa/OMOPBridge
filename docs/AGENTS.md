# Instructions for anyone changing OMOPBridge

For people and coding agents alike (Claude, Codex or others). This file is not discovered automatically:
read it, and the documents below, before changing anything.

## Read first

1. this file
2. [README.md](README.md): where everything is
3. [architecture.md](architecture.md)
4. [roadmap.md](roadmap.md): what is current, and what is deferred
5. the relevant [ADRs](decisions/) and [validation reports](validation/reports/)
6. the relevant source code and its tests

## What OMOPBridge is

An independent Python interface to R. It runs **original** R packages in the user's R, keeps R objects as
R objects, and converts only when asked. OMOP research is its first application. OMOPComposer, a separate
project, will later use OMOPBridge's public API; nothing Composer-specific belongs here.

## Principles that are not negotiable

- **Universal first:** any installed R package works through the same loader. No package-specific
  wrappers in the package.
- **Original R semantics:** never reimplement an R analytical method in Python. Keep R function and
  argument names.
- **Database native:** queries run in the database; never collect a large table automatically.
  Conversion to Python is always explicit.
- **Preserve public APIs.** Do not remove, rename or privatise them without the owner's approval.
- **No new mandatory dependencies.** rpy2 is the only one; documentation and test tools stay optional.

## How to work

- Establish the expected behaviour, reproduce the problem, and compare with **native R** where results
  matter. Decide whether the cause is OMOPBridge, rpy2, an R package, the database or the environment.
  Fix only genuine OMOPBridge defects, with the smallest change and a test that fails without it.
- Run focused tests for every change; the full suite (`python -m pytest`) before anything is committed.
  Report results exactly: passed, failed, skipped, and what was not run.
- Validation outcomes are *exact*, *equivalent*, *failed* or *not validated*. Never claim more than was
  tested; a successful import is not validation.
- Documentation follows [documentation-standard.md](documentation-standard.md): NumPy docstrings, examples
  in notebooks with one `import_package` per line and full snake_case package names (`cohort_constructor`).
- Keep [roadmap.md](roadmap.md) current instead of writing handover documents.
- Do not rewrite historical documents ([archive/](archive/), [validation reports](validation/reports/),
  ADRs) to look current.

## Data and security

Synthetic or approved demonstration data only (GiBleed, package mocks). No credentials, real patient data
or private filesystem paths in tracked files; `tests/test_reproducibility.py` scans for them. Preserve
scientific evidence: failed runs, checksums, environment records and historical timings.

## Needs the owner's approval

- committing, pushing, starting any GitHub workflow, or publishing anything;
- GitHub workflows stay **manual-only**, on standard free runners; no paid infrastructure;
- anything listed as **deferred** in [roadmap.md](roadmap.md): website publication, PyPI, licence, release
  preparation, large-scale performance experiments, Phase 11, OMOPComposer integration.

## Everyday commands

```bash
python -m pytest                       # tests (skips with a reason when R packages or services are missing)
make docs / make docs-preview / make docs-clean
make validate BENCHMARKS="..." / make validate-report / make validate-clean
```
