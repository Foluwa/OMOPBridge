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
