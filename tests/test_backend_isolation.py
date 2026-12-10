"""Phase 5G.1: rpy2 is isolated in omopbridge/_rpy2_backend.py (AST-enforced), and the
backend-neutral modules work with a fake backend while rpy2 is not even imported."""
import ast
import pathlib
import subprocess
import sys
import textwrap

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = ROOT / "omopbridge"
BACKEND = "_rpy2_backend.py"

# Names and attributes that only the rpy2 backend may use.
FORBIDDEN_NAMES = {"ri", "ro", "rpy2"}
FORBIDDEN_ATTRS = {"ri", "ro", "rpy2", "native", "RTYPES", "Sexp", "memoryview", "from_memoryview",
                   "NA_Logical", "NA_Integer", "NA_Real", "NA_Character", "NA_Complex",
                   "typeof", "names", "rlock", "localconverter", "RRuntimeError"}
# Public RObject properties of the same name, used on `self` inside these modules only.
# session.py mirrors them on its own proxies (plain values from the session, not R handles).
ALLOWED_SELF_ATTRS = {"objects.py": {"native", "typeof", "names"}, "session.py": {"typeof", "names"}}


def _modules():
    return sorted(p for p in PKG.glob("*.py"))


def _violations(path: pathlib.Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [f"import {a.name}" for a in node.names if a.name.split(".")[0] == "rpy2"]
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] == "rpy2":
                out.append(f"from {node.module} import ...")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            out.append(f"name {node.id!r} (line {node.lineno})")
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_ATTRS:
            on_self = isinstance(node.value, ast.Name) and node.value.id == "self"
            # contract calls on the backend object itself: be.typeof(h), rt.backend.native(h)
            on_backend = (isinstance(node.value, ast.Name) and node.value.id == "be") or \
                (isinstance(node.value, ast.Attribute) and node.value.attr == "backend")
            if on_backend and node.attr not in {"ri", "ro", "rpy2"}:
                continue
            if not (on_self and node.attr in ALLOWED_SELF_ATTRS.get(path.name, ())):
                out.append(f"attribute .{node.attr} (line {node.lineno})")
    return out


@pytest.mark.parametrize("path", [p for p in _modules() if p.name != BACKEND], ids=lambda p: p.name)
def test_only_the_rpy2_backend_uses_rpy2_or_inspects_handles(path):
    assert _violations(path) == [], f"{path.name} reaches past the backend contract"


def test_the_backend_module_is_the_one_that_imports_rpy2():
    assert any(v.startswith(("import rpy2", "from rpy2")) for v in _violations(PKG / BACKEND))
    contract = (PKG / "backend.py").read_text(encoding="utf-8")
    assert "import rpy2" not in contract and "from rpy2" not in contract


def test_isolation_check_catches_violations(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("from rpy2 import robjects\nx = rt.ri.NULL\ny = h.typeof\nz = obj.rpy2\n")
    found = _violations(bad)
    assert len(found) >= 4, found


_FAKE_SCRIPT = textwrap.dedent(r'''
    import sys, threading
    sys.path.insert(0, {tests!r})
    import numpy as np
    import omopbridge
    from omopbridge import conversion, ConversionError
    from omopbridge.runtime import Runtime, plain
    from omopbridge.backend import RBackend
    from _fake_backend import FakeBackend, FakeHandle

    be = FakeBackend()
    assert isinstance(be, RBackend)
    rt = Runtime.__new__(Runtime)              # a Runtime around the fake backend (no R start)
    rt.backend, rt.lock, rt._pending, rt.pid = be, be.lock, [], __import__("os").getpid()

    v = conversion.vector([True, None, False], "logical", rt)
    assert (v.kind, v.data) == ("logical", [True, None, False])
    v = conversion.vector([1, None, -2147483647], "integer", rt)
    assert (v.kind, v.data) == ("integer", [1, None, -2147483647])
    v = conversion.vector([0.5, None], "double", rt)
    assert (v.kind, v.data) == ("double", [0.5, None])
    v = conversion.vector(["é", None], "character", rt)
    assert (v.kind, v.data) == ("character", ["é", None])
    v = conversion.vector([1j, None], "complex", rt)
    assert (v.kind, v.data) == ("complex", [1j, None])
    for bad, kind in (([1], "logical"), (["1"], "integer"), (["a\x00b"], "character")):
        try:
            conversion.vector(bad, kind, rt)
            raise SystemExit("policy did not refuse %r" % (bad,))
        except ConversionError:
            pass
    from fractions import Fraction
    try:
        conversion.vector([Fraction(1, 3)], "double", rt)
        raise SystemExit("inexact double accepted")
    except ConversionError:
        pass

    assert conversion.to_r(None, rt) is be.null()
    assert conversion.to_r(7, rt).data == [7] and conversion.to_r(7, rt).kind == "integer"
    assert conversion.to_r(2**40, rt).kind == "double"
    assert conversion.to_r([0.5, 1.5], rt).data == [0.5, 1.5]
    assert conversion.to_r(["a", "b"], rt).kind == "character"
    nested = conversion.to_r([1, "a", [True]], rt)
    assert nested.kind == "list" and [h.kind for h in nested.data] == ["integer", "character", "logical"]
    arr = conversion.to_r(np.array([1.5, 2.5]), rt)
    assert arr.kind == "double" and arr.data == [1.5, 2.5]
    assert conversion.to_r(np.array([1, 2], dtype=np.int8), rt).kind == "integer"

    rec = FakeHandle("list", [FakeHandle("logical", [True]), FakeHandle("character", ["x", None])],
                     names=["ok", "v"])
    assert plain(rec, rt) == {{"ok": True, "v": ["x", None]}}
    assert plain(be.null(), rt) is None

    loaded = sorted(m for m in sys.modules if m == "rpy2" or m.startswith("rpy2."))
    print("RPY2_MODULES", loaded)
    print("FAKE_OK")
''')


def test_backend_neutral_modules_work_with_a_fake_backend_without_rpy2():
    """Genuine isolation: the conversion policy, plain() and the Runtime session run on the
    test-only fake backend, in a process where rpy2 is never imported."""
    code = _FAKE_SCRIPT.format(tests=str(ROOT / "tests"))
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                          cwd=str(ROOT))
    assert proc.returncode == 0, proc.stdout + proc.stderr[-3000:]
    assert "FAKE_OK" in proc.stdout
    assert "RPY2_MODULES []" in proc.stdout, proc.stdout


def test_importing_omopbridge_does_not_import_rpy2():
    code = "import sys, omopbridge, omopbridge.conversion, omopbridge.backend; " \
           "print(sorted(m for m in sys.modules if m.split('.')[0] == 'rpy2'))"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                          cwd=str(ROOT))
    assert proc.returncode == 0 and proc.stdout.strip() == "[]", proc.stdout + proc.stderr
