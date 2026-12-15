"""Failed installations explain themselves (F3): the R build output reaches the Python error.

Local source packages only: no network. The compiler case needs build tools and is skipped with a
reason without them."""
import pytest

from omopbridge import install_package
from omopbridge.environment import check_build_tools
from omopbridge.exceptions import PackageInstallError


def make_package(root, name, *, imports="", c_code=None, configure=None):
    pkg = root / name
    (pkg / "R").mkdir(parents=True)
    (pkg / "DESCRIPTION").write_text(
        f"Package: {name}\nVersion: 0.0.1\nTitle: Test\nDescription: Test.\nLicense: MIT\n"
        "Authors@R: person('A', 'B', role = c('aut', 'cre'), email = 'a@b.c')\n"
        + (f"Imports: {imports}\n" if imports else ""), encoding="utf-8")
    (pkg / "NAMESPACE").write_text("export(f)\n" + ("useDynLib(" + name + ")\n" if c_code else ""), encoding="utf-8")
    (pkg / "R" / "f.R").write_text("f <- function() 1\n", encoding="utf-8")
    if c_code:
        (pkg / "src").mkdir()
        (pkg / "src" / "f.c").write_text(c_code, encoding="utf-8")
    if configure:
        script = pkg / "configure"
        script.write_text(configure, encoding="utf-8")
        script.chmod(0o755)
    return pkg


def failure(tmp_path, pkg, **kw):
    with pytest.raises(PackageInstallError) as info:
        install_package(source="local", path=str(pkg), lib=str(tmp_path / "lib"), backend="utils", **kw)
    return str(info.value)


def test_a_missing_system_library_is_named(tmp_path):
    # What a package's configure script does when a system library is missing (e.g. GSL).
    pkg = make_package(tmp_path, "ombNeedsLib", configure=(
        "#!/bin/sh\necho 'checking for gsl-config... no'\n"
        "echo 'configure: error: gsl-config not found, is GSL installed?' >&2\nexit 1\n"))
    text = failure(tmp_path, pkg)
    assert "gsl-config not found" in text


@pytest.mark.skipif(not check_build_tools()[0], reason="no C compiler for R (build tools missing)")
def test_a_compiler_error_is_shown(tmp_path):
    pkg = make_package(tmp_path, "ombBrokenC", c_code="int f(void) { return this_is_not_defined_xyz; }\n")
    text = failure(tmp_path, pkg)
    assert "this_is_not_defined_xyz" in text


def test_a_missing_dependency_is_named(tmp_path):
    pkg = make_package(tmp_path, "ombNeedsDep", imports="ombNoSuchPackage123")
    with pytest.raises(PackageInstallError) as info:
        install_package(source="local", path=str(pkg), lib=str(tmp_path / "lib"), backend="utils",
                        dependencies=False)
    assert "ombNoSuchPackage123" in str(info.value)


def test_output_stays_bounded_and_redacted(tmp_path, monkeypatch):
    secret = "ghp_" + "A" * 36
    monkeypatch.setenv("GITHUB_PAT", secret)
    pkg = make_package(tmp_path, "ombNoisy", configure=(
        "#!/bin/sh\ni=0\nwhile [ $i -lt 3000 ]; do echo \"line $i of noise\"; i=$((i+1)); done\n"
        "echo \"token $GITHUB_PAT\"\necho 'configure: error: the real cause' >&2\nexit 1\n"))
    text = failure(tmp_path, pkg)
    assert "the real cause" in text and secret not in text
    assert len(text) < 12000


def test_a_load_failure_after_building_keeps_its_reason_in_the_tail(tmp_path):
    # The xml2-against-conda case: the package builds, then R's "can it be loaded" step fails. The
    # reason is printed between the build's other lines; the tail must keep it next to them.
    pkg = make_package(tmp_path, "ombLoadFails")
    (pkg / "R" / "zzz.R").write_text(
        ".onLoad <- function(lib, pkg) stop('libombmissing.so.16: cannot open shared object file')\n",
        encoding="utf-8")
    text = failure(tmp_path, pkg)
    tail = text.split("--- R output (tail) ---", 1)[1]
    assert "libombmissing.so.16" in tail
    assert tail.index("libombmissing.so.16") < tail.index("loading failed")
