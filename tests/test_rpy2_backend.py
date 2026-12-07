"""Phase 5G.1: contract conformance of the rpy2 backend (backend-specific tests).

The public conversion contract (test_conversion_contract.py) tests OMOPBridge's behaviour
independently of the backend; this file checks that Rpy2Backend implements
omopbridge.backend.RBackend, including the private-rpy2 fork workaround it isolates."""
import gc
import math

import pytest

from omopbridge import RObject, configure, import_package, r
from omopbridge.backend import RBackend, BackendRError, R_TYPES

base = import_package("base")


@pytest.fixture(scope="module")
def rt():
    return configure()


@pytest.fixture(scope="module")
def be(rt):
    return rt.backend


def _identical(rt, handle, code):
    return base.identical(RObject(handle, rt), r.eval(code, convert="preserve")) is True


def test_rpy2_backend_implements_the_contract(be):
    assert isinstance(be, RBackend) and be.name == "rpy2"
    info = be.info()
    assert info["backend"] == "rpy2" and "rpy2" in info and "rpy2_cffi_mode" in info


@pytest.mark.parametrize("kind, values, coerce, ref", [
    ("logical", [True, None], bool, "c(TRUE, NA)"),
    ("integer", [1, None], int, "c(1L, NA)"),
    ("double", [0.5, None, float("nan"), -0.0], float, "c(0.5, NA, NaN, -0)"),
    ("complex", [1j, None], complex, "c(0+1i, NA_complex_)"),
    ("character", ["é", None], None, 'c("\\u00e9", NA)'),
])
def test_vector_construction_null_and_typed_na(rt, be, kind, values, coerce, ref):
    with rt.session():
        h = be.vector(kind, values, coerce)
        assert be.typeof(h) == kind and be.length(h) == len(values)
        assert _identical(rt, h, ref)
        mask = [v is None for v in values]                            # NA given as a mask instead
        filler = {"logical": False, "integer": 0, "double": 0.0, "complex": 0j, "character": ""}[kind]
        assert _identical(rt, be.vector(kind, [filler if m else v for v, m in zip(values, mask)], coerce,
                                        mask=mask), ref)
        assert be.is_null(be.null()) and not be.is_null(h) and be.typeof(be.null()) == "NULL"


def test_bulk_construction_and_exact_bit_patterns(rt, be):
    import array
    import numpy as np
    with rt.session():
        assert _identical(rt, be.vector_from_array("double", np.array([0.5, -0.0])), "c(0.5, -0)")
        assert _identical(rt, be.vector_from_array("integer", np.array([1, 2], dtype=np.int32)), "1:2")
        bits = [2**53 + 1, -1, -(2**63 - 1)]
        h = be.double_from_bytes(memoryview(array.array("q", bits)).cast("B").cast("d"))
        copy = memoryview(be.buffer(h)).tobytes(order="A")
        assert memoryview(copy).cast("q").tolist() == bits             # exact integer64 bit patterns


def test_introspection_values_and_buffers(rt, be):
    with rt.session():
        h = r.eval("list(a = 1L, b = c(TRUE, NA), c = c('x', NA), d = c(NA_real_, NaN, 1))",
                   convert="preserve").native
        assert be.typeof(h) == "list" and be.names(h) == ["a", "b", "c", "d"] and be.length(h) == 4
        assert be.values(be.item(h, 1)) == [True, None] and be.values(be.item(h, 2)) == ["x", None]
        d = be.values(be.item(h, 3))
        assert all(math.isnan(v) for v in d[:2]) and d[2] == 1.0    # NA and NaN: both NaN (mask decides)
        assert list(be.iter_values(be.item(h, 0))) == [1]
        buf = be.buffer(be.item(h, 3))
        assert len(memoryview(buf).tobytes(order="A")) == 24
        for code, name in (("NULL", "NULL"), ("sum", "builtin"), ("function(x) x", "closure"),
                           ("quote(x)", "symbol"), ("quote(f(x))", "language"), ("new.env()", "environment"),
                           ("as.raw(1)", "raw"), ("expression(1)", "expression")):
            v = r.eval(code, convert="preserve")
            hv = be.null() if v is None else v.native
            assert be.typeof(hv) == name and name in R_TYPES
        assert be.names(be.vector("integer", [1], has_na=False)) is None


def test_errors_and_quoting(rt, be):
    with rt.session():
        with pytest.raises(BackendRError, match="deliberate"):
            be.eval_source('stop("deliberate backend failure")')
        identity = be.eval_source("identity")
        sym = r.eval("quote(not_defined_anywhere)", convert="preserve").native
        out = be.call(identity, [sym])                                # passed as a value, not evaluated
        assert be.typeof(out) == "symbol"
        with pytest.raises(BackendRError):
            be.call(identity, [sym], quote=False)                     # unquoted: R evaluates it
        assert be.is_handle(out) and not be.is_handle(1) and be.native(out) is out


def test_handles_survive_unrelated_allocations_and_gc(rt, be):
    with rt.session():
        keep = be.vector("double", [1.5, None], float)
    for _ in range(3):
        r.eval("invisible(lapply(1:2000, function(i) rnorm(100))); invisible(gc())")
        gc.collect()
    assert _identical(rt, keep, "c(1.5, NA)")


def test_native_and_rpy2_accessors_agree(rt):
    import rpy2.rinterface as ri
    obj = r.eval("1:3", convert="preserve")
    assert obj.native is obj.rpy2 and isinstance(obj.native, ri.Sexp)


def test_fork_guard_compatibility_with_the_installed_rpy2(be):
    """The private rpy2 internal the fork workaround replaces must exist; if a future rpy2
    renames it, this fails (and Runtime warns at start) instead of silently losing the guard."""
    from rpy2.rinterface_lib import _rinterface_capi as capi
    from omopbridge._rpy2_backend import FORK_NO_RELEASE, _fork_guard_compatible
    assert be.fork_guard_available() is True and _fork_guard_compatible() is True
    assert callable(capi._release) and capi._release.__name__ == "_release"   # untouched in the parent
    assert FORK_NO_RELEASE == "_omopbridge_no_release_in_forked_child"


def test_console_routing_and_restore(rt, be):
    seen = []
    try:
        be.set_console(seen.append, seen.append)
        r.eval('cat("to-out\\n"); message("to-err")')
        assert any("to-out" in s for s in seen) and any("to-err" in s for s in seen)
    finally:
        rt.set_console(rt.console or "stream")


def test_bulk_construction_with_na_mask_uses_r_typed_na(rt, be):
    """vector_from_array(kind, array, na=mask) writes R's NA (never NaN for doubles)."""
    import numpy as np
    m = np.array([False, True, False])
    with rt.session():
        assert _identical(rt, be.vector_from_array("integer", np.array([1, 0, 3]), na=m), "c(1L, NA, 3L)")
        assert _identical(rt, be.vector_from_array("logical", np.array([1, 0, 0]), na=m), "c(TRUE, NA, FALSE)")
        d = be.vector_from_array("double", np.array([0.5, 0.0, np.nan]), na=m)
        assert _identical(rt, d, "c(0.5, NA, NaN)")          # identical() distinguishes NA from NaN
