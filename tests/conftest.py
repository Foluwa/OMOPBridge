import os
import shutil
import subprocess
import textwrap

import pytest

FIXTURE_R = textwrap.dedent('''
    setClass("BridgeS4", slots = c(value = "numeric"))
    setGeneric("bridge_value", function(object) standardGeneric("bridge_value"))
    setMethod("bridge_value", "BridgeS4", function(object) object@value)
    make_s3 <- function(x) structure(list(value = x), class = "BridgeS3")
    s3_value <- function(obj) UseMethod("s3_value")
    s3_value.BridgeS3 <- function(obj) obj$value
    make_s4 <- function(x) new("BridgeS4", value = x)
    variadic <- function(x, ...) list(x = x, dots = list(...))
    kw_after_dots <- function(..., alpha.value = 1) alpha.value
    with_defaults <- function(n = 10L, label = paste0("x", n)) label
    arg_state <- function(x) if (missing(x)) "missing" else if (is.null(x)) "null" else "value"
    positional <- function(a, b, c) c(missing(a), missing(b), missing(c))
    warn_me <- function() { warning("careful"); 1L }
    fail_me <- function() stop(structure(class = c("bridge_error", "error", "condition"),
                                         list(message = "custom failure", call = sys.call(-1))))
    caller_name <- function(x) deparse(substitute(x))
    do.it <- function() "dot"
    doIt <- function() "camel"
    answer <- 42L
''')

FIXTURE_NAMESPACE = textwrap.dedent('''
    import(methods)
    export(make_s3, s3_value, make_s4, variadic, kw_after_dots, with_defaults, arg_state,
           positional, warn_me, fail_me, caller_name, do.it, doIt, answer)
    exportClasses(BridgeS4)
    exportMethods(bridge_value)
    S3method(s3_value, BridgeS3)
''')


def run_r(code, lib=None):
    """Run code in a fresh native R process (the reference for equivalence tests)."""
    env = os.environ.copy()
    if lib:
        env["R_LIBS"] = str(lib)
    out = subprocess.run([shutil.which("Rscript") or "Rscript", "-e", code], check=True,
                         capture_output=True, text=True, env=env)
    return out.stdout.strip()


@pytest.fixture(scope="session")
def fixture_lib(tmp_path_factory):
    """Install an unregistered fixture package into a temporary library."""
    root = tmp_path_factory.mktemp("rfixture")
    pkg = root / "bridgefixture"
    (pkg / "R").mkdir(parents=True)
    (pkg / "DESCRIPTION").write_text(
        "Package: bridgefixture\nVersion: 0.0.1\nTitle: Fixture\nDescription: Test fixture.\n"
        "License: MIT\nAuthor: Test\nMaintainer: Test <test@example.com>\nImports: methods\n")
    (pkg / "NAMESPACE").write_text(FIXTURE_NAMESPACE)
    (pkg / "R" / "fixture.R").write_text(FIXTURE_R)
    lib = root / "lib"
    lib.mkdir()
    subprocess.run(["R", "CMD", "INSTALL", "--no-test-load", "-l", str(lib), str(pkg)],
                   check=True, capture_output=True)
    return lib


@pytest.fixture(scope="session")
def fx(fixture_lib):
    from omopbridge import import_package
    return import_package("bridgefixture", lib_loc=[str(fixture_lib)])


# -- Phase 3: versioned fixture packages and a local CRAN-like repository ----------------
def pytest_collection_modifyitems(config, items):
    """Network integration tests run only when OMOPBRIDGE_NETWORK_TESTS=1."""
    if os.environ.get("OMOPBRIDGE_NETWORK_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="network test: set OMOPBRIDGE_NETWORK_TESTS=1 to run")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)


def _write_package(root, name, version, *, imports=None, body=None):
    pkg = root / f"{name}-{version}" / name
    (pkg / "R").mkdir(parents=True)
    desc = (f"Package: {name}\nVersion: {version}\nTitle: Fixture\nDescription: Test fixture.\n"
            "License: MIT\nAuthor: Test\nMaintainer: Test <test@example.com>\n")
    if imports:
        desc += f"Imports: {imports}\n"
    (pkg / "DESCRIPTION").write_text(desc)
    fn = f"{name}_version"
    (pkg / "NAMESPACE").write_text(f"export({fn})\n")
    (pkg / "R" / "code.R").write_text(body or f'{fn} <- function() "{version}"\n')
    return pkg


def _build(pkg):
    subprocess.run(["R", "CMD", "build", "--no-manual", "--no-build-vignettes", pkg.name],
                   cwd=str(pkg.parent), check=True, capture_output=True)
    return next(pkg.parent.glob(f"{pkg.name}_*.tar.gz"))


@pytest.fixture(scope="session")
def r_sources(tmp_path_factory):
    """Fixture package sources/archives and a file:// repository with an archived version."""
    root = tmp_path_factory.mktemp("rsources")
    src = {
        "vfix_0.1.0": _write_package(root, "vfix", "0.1.0"),
        "vfix_0.2.0": _write_package(root, "vfix", "0.2.0"),
        "vdep_1.0.0": _write_package(root, "vdep", "1.0.0", imports="vfix (>= 0.2.0)",
                                     body='vdep_version <- function() paste("1.0.0 using",'
                                          ' vfix::vfix_version())\n'),
        "broken_0.1.0": _write_package(root, "broken", "0.1.0", body="broken_version <- function( {\n"),
    }
    tars = {k: _build(v) for k, v in src.items() if not k.startswith("broken")}
    contrib = root / "repo" / "src" / "contrib"
    (contrib / "Archive" / "vfix").mkdir(parents=True)
    (contrib / "Meta").mkdir()
    shutil.copy(tars["vfix_0.2.0"], contrib)
    shutil.copy(tars["vdep_1.0.0"], contrib)
    shutil.copy(tars["vfix_0.1.0"], contrib / "Archive" / "vfix")
    run_r(f'setwd("{contrib}"); tools::write_PACKAGES(".", type = "source"); '
          'i <- file.info("Archive/vfix/vfix_0.1.0.tar.gz"); '
          'rownames(i) <- "vfix/vfix_0.1.0.tar.gz"; saveRDS(list(vfix = i), "Meta/archive.rds")')
    return {"src": src, "tar": tars, "repo": "file://" + str(root / "repo")}


# -- Phase 4: interface-changing versions and a local Git repository -----------------------
CFIX_V1 = '''
summarise_counts <- function(x, min_count = 5L, method = "exact") length(x[x >= min_count])
old_only <- function() "removed in 2.0.0"
reorder_me <- function(a, b = 1) a + b
dots_fn <- function(x, ...) x
renamed <- function(data, cdm_name = NULL) if (is.null(cdm_name)) "none" else cdm_name
lazy_default <- function(n = 10L, label = paste0("x", n)) label
cfix_data <- 1:3
'''
CFIX_V2 = '''
summarise_counts <- function(x, min_count = 10L, method = "exact", strata) length(x[x >= min_count])
new_fn <- function(y, scale = 2) y * scale
reorder_me <- function(b = 1, a) a + b
dots_fn <- function(x) x
renamed <- function(data, database = NULL) if (is.null(database)) "none" else database
lazy_default <- function(n = 10L, label = paste0("x", n)) label
cfix_data <- 1:3
'''
CFIX_RD = r'''\name{summarise_counts}
\alias{summarise_counts}
\title{Summarise counts}
\description{Counts values at or above a threshold.}
\usage{summarise_counts(x, min_count = 5L, method = "exact")}
\arguments{
\item{x}{A numeric vector.}
\item{min_count, method}{Suppression threshold and counting method.}
}
\value{An integer count.}
'''


def _write_cfix(root, version, code, exports):
    pkg = root / f"cfix-{version}" / "cfix"
    (pkg / "R").mkdir(parents=True)
    (pkg / "man").mkdir()
    (pkg / "DESCRIPTION").write_text(
        f"Package: cfix\nVersion: {version}\nTitle: Fixture\nDescription: Compatibility fixture.\n"
        "License: MIT\nAuthor: Test\nMaintainer: Test <test@example.com>\n")
    (pkg / "NAMESPACE").write_text("export(" + ", ".join(exports) + ")\n")
    (pkg / "R" / "code.R").write_text(code)
    (pkg / "man" / "summarise_counts.Rd").write_text(CFIX_RD)
    return pkg


@pytest.fixture(scope="session")
def cfix_sources(tmp_path_factory):
    """cfix 1.0.0 and 2.0.0: changed signatures, defaults, exports and argument names."""
    root = tmp_path_factory.mktemp("cfix")
    common = ["summarise_counts", "reorder_me", "dots_fn", "renamed", "lazy_default", "cfix_data"]
    return {"1.0.0": _write_cfix(root, "1.0.0", CFIX_V1, common + ["old_only"]),
            "2.0.0": _write_cfix(root, "2.0.0", CFIX_V2, common + ["new_fn"])}


def _git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


@pytest.fixture(scope="session")
def git_fixture(tmp_path_factory):
    """A local Git repository with two commits of gfix 1.0.0 that behave differently."""
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    repo = tmp_path_factory.mktemp("gitrepo") / "gfix"
    pkg = _write_package(repo.parent, "gfix", "1.0.0", body='gfix_version <- function() "A"\n')
    shutil.move(str(pkg), str(repo))
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "A")
    sha_a = _git(repo, "rev-parse", "HEAD")
    (repo / "R" / "code.R").write_text('gfix_version <- function() "B"\n')  # same Version: 1.0.0
    _git(repo, "commit", "-q", "-am", "B")
    sha_b = _git(repo, "rev-parse", "HEAD")
    return {"url": "file://" + str(repo), "path": repo, "a": sha_a, "b": sha_b}


# -- R prerequisite checks -----------------------------------------------------------------
# Only a package that is genuinely *not installed* may turn into a skip. A broken R (missing
# Rscript, R failing to start or crashing), an installed package that fails to load (a
# dependency or installation problem) or a configured library path that does not exist is
# an error: a configured environment must never report such failures as skips.
_PROBE_R = r"""
inst <- rownames(installed.packages())
for (p in commandArgs(TRUE)) {
  if (!p %in% inst) { cat("MISSING", p, "\n"); next }
  ok <- tryCatch({ suppressPackageStartupMessages(loadNamespace(p)); TRUE },
                 error = function(e) gsub("[\r\n]+", " ", conditionMessage(e)))
  if (isTRUE(ok)) cat("OK", p, "\n") else cat("BROKEN", p, ok, "\n")
}
cat("DONE\n")
"""
_PROBE_CACHE = {}
# Library variables as *you* configured them: captured when pytest imports this file, before
# any test starts the embedded R (which writes R's own defaults into os.environ).
_USER_R_LIBS = {v: os.environ.get(v, "") for v in ("R_LIBS", "R_LIBS_USER", "R_LIBS_SITE")}


def r_missing_packages(packages):
    """R packages from ``packages`` that are not installed (callers may skip for these).

    Raises RuntimeError (a test error, never a skip) if R itself is unusable, if a configured
    library path does not exist, or if an installed package fails to load."""
    key = tuple(packages)
    if key in _PROBE_CACHE:
        return list(_PROBE_CACHE[key])
    rscript = shutil.which("Rscript")
    if rscript is None:
        raise RuntimeError("Rscript is not on PATH: R is required for this test suite")
    # library paths *you* configured (R's own defaults, e.g. an absent site library, are normal)
    for var, value in _USER_R_LIBS.items():
        for d in filter(None, value.split(os.pathsep)):
            if "%" not in d and not os.path.isdir(os.path.expanduser(d)):
                raise RuntimeError(f"R environment problem: {var} names a library that does not exist: {d}")
    env = {k: v for k, v in os.environ.items() if k != "R_HOME"}
    proc = subprocess.run([rscript, "--no-init-file", "-e", _PROBE_R, *packages], capture_output=True,
                          text=True, timeout=900, env=env)
    lines = proc.stdout.splitlines()
    if proc.returncode != 0 or "DONE" not in lines:
        raise RuntimeError(f"R failed while checking packages (exit {proc.returncode}): "
                           f"{(proc.stderr or proc.stdout)[-1500:]}")
    bad = [line for line in lines if line.startswith("BROKEN")]
    if bad:
        raise RuntimeError("R environment problem (not a missing optional package): " + "; ".join(bad))
    missing = [line.split()[1] for line in lines if line.startswith("MISSING")]
    _PROBE_CACHE[key] = missing
    return list(missing)


def require_r_packages(*packages):
    """Skip, with the reason, when optional R packages are not installed.

    Where a validation profile needs them (OMOPBRIDGE_REQUIRE_R_PACKAGES=1, as in validation.yml),
    a missing package fails the test instead: required checks are never reported as skips. A broken
    R or a package that fails to load is always an error (r_missing_packages)."""
    missing = r_missing_packages(packages)
    if not missing:
        return
    message = "R packages not installed: " + ", ".join(missing)
    if os.environ.get("OMOPBRIDGE_REQUIRE_R_PACKAGES") == "1":
        pytest.fail(message + " (required: OMOPBRIDGE_REQUIRE_R_PACKAGES=1)", pytrace=False)
    pytest.skip(message)
