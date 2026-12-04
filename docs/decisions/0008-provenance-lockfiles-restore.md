# ADR 0008: Provenance, lockfiles and exact restore

Status: accepted (phase 4) · Date: 2026-12-04

## Context
Studies must be able to rebuild the exact package set they ran with. renv is the
standard R tool, but it can infer a source it did not record. For example, a package
installed from a local archive was recorded as `Repository` when a repository
offering the same version was configured. Two Git commits can also carry the same
`Version`.

## Decision
- **Provenance records.** `install_package` writes
  `<library>/.omopbridge-provenance.json` (R ignores entries without DESCRIPTION):
  - source, requested repository/ref, remote fields and redacted repos;
  - for local sources, the path and a sha256 of the archive or source tree.
  `package_provenance()` combines DESCRIPTION (Remote* and Repository) with this record.
- **Lock.** `lock(library | Environment, path)`:
  - Runs `renv::lockfile_create(libpaths=<library>, packages=...)` in an Rscript
    subprocess. It uses a private `RENV_PATHS_ROOT`/cache, auto-snapshot is off and
    token variables are unset.
  - The OMOPBridge lockfile (`omopbridge_lockfile: 1`) embeds the standard renv
    lockfile unchanged in meaning, and keeps separately:
    - `r` (version, platform, architecture);
    - `python` (version, machine, rpy2/numpy/pandas) and `omopbridge` (version);
    - a per-package verdict: `git` (RemoteSha), `repository`/`bioconductor`/`base`
      (DESCRIPTION Repository), `recorded` (OMOPBridge's record with repos), `local`
      (sha256) or unverified.
  - Unverified packages are listed in `unverified`.
- **Restore.** `restore(lockfile, library | Environment)`:
  - Refuses R's system, site and user libraries.
  - Local packages are rebuilt only from a source whose sha256 matches the lock.
    `local_sources=` can point to a moved copy and is hash-checked; the package is
    passed to renv as `Source: Local` through a private `RENV_PATHS_LOCAL`.
  - Unverified packages are refused unless `allow_unverified=True` or a local
    source is given.
  - renv restores into the target with `clean=FALSE`. Afterwards every version,
    and every Git `RemoteSha`, is compared with the lock. Any difference raises
    `PackageVersionError`, so nothing is substituted silently.
  - A differing R minor version or architecture gives a warning.
  - Restored packages get provenance records, so the library can be locked again.
- **Credentials.** URLs with userinfo are refused at install time. The lock drops
  token-like keys and redacts URLs and known token values. Tests set a fake
  `GITHUB_PAT` and assert that it never reaches the lockfile or the result.
- CLI: `omopbridge lock LIB OUT`, `omopbridge restore LOCK LIB [--allow-unverified]`.

## Consequences and limits
- Restore needs the sources: repositories, Git remotes (or local clones) and local
  archives must still be reachable.
- A repository that republishes different content under the same version cannot be
  detected. renv's lockfile hash is recorded but not re-verified.
- Restore replaces differing versions inside the (isolated) target.
