"""Phase 3 gates (offline): sources, versions, isolated libraries, R selection, doctor.

Every installation targets a temporary library; the user's R library is checked
to be untouched. Network sources are covered in test_network.py.
"""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from omopbridge import (Environment, OMOPBridgeError, PackageInstallError, PackageVersionError,
                        RuntimeSelectionError, RuntimeStateError, VersionSpec, configure,
                        find_r_installations, install_package, r_installation, select_r)
from omopbridge.environment import check_build_tools, default_r_home, installed_packages, redact

ROOT = Path(__file__).resolve().parents[1]


def _snapshot(lib):
    p = Path(lib)
    if not p.is_dir():
        return {}
    return {d.name: (d / "DESCRIPTION").stat().st_mtime for d in p.iterdir()
            if (d / "DESCRIPTION").is_file()}


@pytest.fixture(scope="module", autouse=True)
def user_library_untouched():
    """No Phase 3 test may add, remove or rewrite packages in the user's R libraries."""
    inst = r_installation(default_r_home())
    libs = [inst.user_library, inst.system_library]
    before = {lib: _snapshot(lib) for lib in libs}
    yield
    assert {lib: _snapshot(lib) for lib in libs} == before


def run_py(code, **env):
    """Run Python in a fresh process (fresh embedded R); return its last JSON line."""
    out = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True,
                         text=True, cwd=str(ROOT), env={**os.environ, **env}, timeout=600)
    assert out.returncode == 0, out.stderr[-3000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


# -- versions and redaction -------------------------------------------------------------
def test_version_specs():
    assert VersionSpec("2.8.1").exact == "2.8.1"
    spec = VersionSpec(">= 2.8, < 3")
    assert spec.satisfied_by("2.8.0") and spec.satisfied_by("2.10-1") and not spec.satisfied_by("3.0")
    assert not spec.satisfied_by("2.7.9") and spec.exact is None
    assert VersionSpec("1.0").satisfied_by("1.0") and not VersionSpec("1.0").satisfied_by("1.0.0")
    assert VersionSpec("!= 1.2").satisfied_by("1.3") and str(spec) == ">= 2.8, < 3"
    for bad in ("", "abc", ">= x", "1.2b"):
        with pytest.raises(ValueError):
            VersionSpec(bad)


def test_credentials_are_redacted(monkeypatch):
    monkeypatch.setenv("GITHUB_PAT", "ghp_supersecret123")
    text = "fetch https://user:tok3n@example.org/repo and token ghp_supersecret123"
    assert redact(text) == "fetch https://***@example.org/repo and token ***"


# -- R selection -----------------------------------------------------------------------------
# Expectations are derived from the R actually in use (not hard-coded to one machine); the
# assertions stay exact. Invalid versions and paths below are controlled fixtures.
def _this_r():
    return r_installation(default_r_home())


def test_r_installations_are_discovered_and_selected():
    this = _this_r()
    found = find_r_installations()
    assert any(i.version == this.version and i.compatible_with_python for i in found)
    assert select_r() is None  # nothing requested: rpy2's default discovery
    assert select_r(r_version=this.version).version == this.version
    assert VersionSpec(f">= {this.minor}").satisfied_by(select_r(r_version=f">= {this.minor}").version)
    assert select_r(r_home=found[0].home).home == found[0].home
    with pytest.raises(RuntimeSelectionError, match="no installed R satisfies"):
        select_r(r_version="< 3")
    with pytest.raises(RuntimeSelectionError, match="not an R installation"):
        select_r(r_home="/nonexistent/R")
    with pytest.raises(RuntimeSelectionError, match="does not satisfy"):
        select_r(r_home=found[0].home, r_version="99")


def test_r_is_selected_before_initialisation_and_never_switched():
    this = _this_r()
    data = run_py('''
        import json, omopbridge
        from rpy2.rinterface_lib import embedded
        errors = []
        for kwargs in ({"r_version": "99"}, {"r_home": "/nonexistent/R"}):
            try:
                omopbridge.configure(**kwargs)
            except omopbridge.RuntimeSelectionError as exc:
                errors.append(type(exc).__name__)
        initialised_after_errors = embedded.isinitialized()
        rt = omopbridge.configure(r_version=">=MINOR")
        switch = []
        for kwargs in ({"r_version": "<4"}, {"r_home": "/nonexistent/R"}):
            try:
                omopbridge.configure(**kwargs)
            except omopbridge.OMOPBridgeError as exc:
                switch.append(type(exc).__name__)
        print(json.dumps({"errors": errors, "initialised": initialised_after_errors,
                          "version": rt.r_version, "home": rt.r_home, "switch": switch}))
    '''.replace("MINOR", this.minor))
    assert data["errors"] == ["RuntimeSelectionError", "RuntimeSelectionError"]
    assert data["initialised"] is False  # rejected requests never started R
    assert data["version"] == this.version
    assert data["switch"] == ["RuntimeStateError", "RuntimeSelectionError"]


def test_running_runtime_rejects_incompatible_selection():
    rt = configure()
    assert configure(r_version=">= 4") is rt and configure(r_home=rt.r_home) is rt
    with pytest.raises(RuntimeStateError, match="new Python process"):
        configure(r_version="< 4")


# -- installation from local sources ----------------------------------------------------------
def test_install_local_directory_and_archive(tmp_path, r_sources):
    lib = tmp_path / "lib"
    res = install_package(path=r_sources["src"]["vfix_0.1.0"], lib=lib)
    assert (res.package, res.version, res.status, res.backend) == ("vfix", "0.1.0", "installed", "utils")
    assert installed_packages(lib) == {"vfix": "0.1.0"}
    res = install_package("vfix", source="local", path=r_sources["tar"]["vfix_0.2.0"],
                          lib=tmp_path / "lib2")
    assert res.version == "0.2.0" and json.dumps(res.to_dict())


def test_local_version_is_checked_before_installing(tmp_path, r_sources):
    with pytest.raises(PackageVersionError, match="does not satisfy"):
        install_package(path=r_sources["src"]["vfix_0.1.0"], version="0.2.0", lib=tmp_path / "lib")
    assert not (tmp_path / "lib").exists()
    with pytest.raises(PackageInstallError, match="not 'other'"):
        install_package("other", path=r_sources["src"]["vfix_0.1.0"], lib=tmp_path / "lib")


def test_existing_packages_are_never_replaced_implicitly(tmp_path, r_sources):
    lib = tmp_path / "lib"
    install_package(path=r_sources["src"]["vfix_0.1.0"], lib=lib)
    again = install_package(path=r_sources["src"]["vfix_0.1.0"], lib=lib)
    assert again.status == "already-installed"
    with pytest.raises(PackageInstallError, match="update=True"):
        install_package(path=r_sources["src"]["vfix_0.2.0"], lib=lib)
    assert installed_packages(lib) == {"vfix": "0.1.0"}
    assert install_package(path=r_sources["src"]["vfix_0.2.0"], lib=lib, update=True).version == "0.2.0"


def test_local_dependencies(tmp_path, r_sources):
    from conftest import require_r_packages
    require_r_packages('remotes')
    with pytest.raises(PackageInstallError, match="missing dependencies: vfix"):  # plain R cannot
        install_package(path=r_sources["src"]["vdep_1.0.0"], lib=tmp_path / "a", backend="utils",
                        isolated=True)
    res = install_package(path=r_sources["src"]["vdep_1.0.0"], lib=tmp_path / "b",
                          repos=[r_sources["repo"]], isolated=True)  # remotes resolves from repos
    assert res.backend == "remotes" and res.added == {"vdep": "1.0.0", "vfix": "0.2.0"}


def test_failed_installation_reports_r_output(tmp_path, r_sources):
    lib = tmp_path / "lib"
    with pytest.raises(PackageInstallError) as err:
        install_package(path=r_sources["src"]["broken_0.1.0"], lib=lib)
    assert "non-zero exit status" in str(err.value) and "R output" in str(err.value)
    assert installed_packages(lib) == {}


def test_install_targets_are_managed_or_explicit_and_never_system(tmp_path, r_sources, monkeypatch):
    # no library and no Environment: OMOPBridge's managed library (since 2026-12-11), never R's own
    monkeypatch.setenv("OMOPBRIDGE_HOME", str(tmp_path / "home"))
    done = install_package(path=r_sources["src"]["vfix_0.1.0"])
    assert done.status == "installed" and done.library.startswith(str(tmp_path / "home" / "library"))
    system = r_installation(default_r_home()).system_library
    with pytest.raises(PackageInstallError, match="system library"):
        install_package(path=r_sources["src"]["vfix_0.1.0"], lib=system)
    with pytest.raises(ValueError, match="owner/repo"):
        install_package("x", source="github", repository="noslash", lib=tmp_path)
    with pytest.raises(ValueError, match="ref= applies"):
        install_package("x", source="cran", ref="main", lib=tmp_path)


# -- custom repositories and versions -------------------------------------------------------
def test_custom_repository_versions(tmp_path, r_sources):
    from conftest import require_r_packages
    require_r_packages('remotes')
    repo = [r_sources["repo"]]
    latest = install_package("vfix", source="repository", repos=repo, lib=tmp_path / "a")
    assert (latest.version, latest.backend) == ("0.2.0", "utils")
    old = install_package("vfix", repos=repo, version="0.1.0", lib=tmp_path / "b")
    assert (old.version, old.backend) == ("0.1.0", "remotes")  # archived version
    ranged = install_package("vfix", repos=repo, version=">= 0.1.5, < 1", lib=tmp_path / "c")
    assert ranged.version == "0.2.0"
    with pytest.raises(PackageInstallError, match="0.3.0"):
        install_package("vfix", repos=repo, version="0.3.0", lib=tmp_path / "d")
    with pytest.raises(PackageInstallError, match="not installed into|not available"):
        install_package("nosuchpkg", repos=repo, lib=tmp_path / "e")
    deps = install_package("vdep", repos=repo, lib=tmp_path / "f", isolated=True)
    assert deps.added == {"vdep": "1.0.0", "vfix": "0.2.0"}



def test_pak_backend(tmp_path, r_sources):
    from conftest import require_r_packages
    require_r_packages('pak')
    built, output = check_build_tools()
    if not built:  # pak refuses source builds when R cannot compile+link (environment defect)
        pytest.skip("R build toolchain cannot link a shared library here: " + output[-200:])
    pinned = install_package("vfix", backend="pak", source="local",
                             path=r_sources["tar"]["vfix_0.1.0"], lib=tmp_path / "g")
    assert (pinned.version, pinned.backend) == ("0.1.0", "pak")


# -- loading specific versions; separate processes for conflicts -------------------------------
def test_versions_load_and_conflicts_need_separate_processes(tmp_path, r_sources):
    lib_a, lib_b = tmp_path / "a", tmp_path / "b"
    install_package(path=r_sources["src"]["vfix_0.1.0"], lib=lib_a)
    install_package(path=r_sources["src"]["vfix_0.2.0"], lib=lib_b)
    code = '''
        import json, omopbridge as ob
        a, b = %r, %r
        out = {}
        try:
            ob.import_package("vfix", lib_loc=[a], version=">= 0.2")
        except ob.PackageVersionError as exc:
            out["mismatch"] = str(exc)
        out["b"] = ob.import_package("vfix", lib_loc=[b], version="0.2.0").vfix_version()
        try:
            ob.import_package("vfix", lib_loc=[a], version="0.1.0")
        except ob.VersionConflictError as exc:
            out["conflict"] = str(exc)
        try:
            ob.install_package(path=%r, lib=a, update=True)
        except ob.VersionConflictError as exc:
            out["reinstall"] = str(exc)
        print(json.dumps(out))
    ''' % (str(lib_a), str(lib_b), str(r_sources["src"]["vfix_0.1.0"]))
    data = run_py(code)
    assert "would load 0.1.0" in data["mismatch"] and "install_package" in data["mismatch"]
    assert data["b"] == "0.2.0"
    assert "separate Python process" in data["conflict"]
    assert "loaded in this process" in data["reinstall"]
    other = run_py('''
        import json, omopbridge as ob
        print(json.dumps(ob.import_package("vfix", lib_loc=[%r], version="0.1.0").vfix_version()))
    ''' % str(lib_a))
    assert other == "0.1.0"  # the other version, in its own process


# -- environments and import-time installation ---------------------------------------------------
def test_environment_import_with_install_policy(tmp_path, r_sources):
    data = run_py('''
        import json, omopbridge as ob
        env = ob.Environment(path=%r)
        out = {}
        try:
            ob.import_package("vfix", environment=env)
        except ob.PackageNotFoundError as exc:
            out["missing"] = str(exc)
        pkg = ob.import_package("vfix", environment=env, install=True, source="local", path=%r)
        out["version"] = pkg.vfix_version()
        out["lib_paths"] = ob.r.eval(".libPaths()")
        out["library"] = str(env.library)
        out["installed"] = env.installed()
        out["again"] = ob.import_package("vfix", environment=env, install=True).version
        try:
            ob.import_package("vfix", environment=env, version="0.1.0", install=True,
                              source="local", path=%r)
        except ob.VersionConflictError as exc:
            out["other_version"] = type(exc).__name__
        print(json.dumps(out))
    ''' % (str(tmp_path / "env"), str(r_sources["src"]["vfix_0.2.0"]),
           str(r_sources["src"]["vfix_0.1.0"])))
    assert "not installed" in data["missing"] and "install=True" in data["missing"]
    assert data["version"] == "0.2.0" and data["installed"] == {"vfix": "0.2.0"}
    assert data["again"] == "0.2.0"
    assert data["lib_paths"][0] == data["library"]
    user_lib = r_installation(default_r_home()).user_library
    assert user_lib not in data["lib_paths"]  # isolated: user library hidden
    assert data["other_version"] == "VersionConflictError"


def test_environment_layout_and_listing(tmp_path, monkeypatch, r_sources):
    monkeypatch.setenv("OMOPBRIDGE_HOME", str(tmp_path))
    env = Environment("study", repos=[r_sources["repo"]])
    assert env.path == tmp_path / "environments" / "study"
    this = _this_r()
    assert env.library.name == f"R-{this.minor}-{this.arch}"
    assert env.install("vfix").version == "0.2.0"  # repository from the environment
    info = env.info()
    assert info["r_version"] == this.version and info["packages"] == {"vfix": "0.2.0"}
    assert Environment.list() == ["study"]
    with pytest.raises(RuntimeSelectionError):
        Environment("old", r_version="< 3").library
    shared = Environment(path=tmp_path / "shared", isolated=False)
    with pytest.raises(OMOPBridgeError):
        shared.install(path=r_sources["src"]["broken_0.1.0"])


# -- doctor --------------------------------------------------------------------------------
def test_doctor_cli():
    out = subprocess.run([sys.executable, "-m", "omopbridge", "doctor", "--json"],
                         capture_output=True, text=True, cwd=str(ROOT), timeout=300)
    assert out.returncode == 0, out.stderr
    report = json.loads(out.stdout)
    checks = {c["check"]: c for c in report["checks"]}
    assert checks["selected_r"]["status"] == "ok" and _this_r().version in checks["selected_r"]["detail"]
    assert checks["embedded_r"]["status"] == "ok"
    assert report["status"] in ("ok", "warn")
    bad = subprocess.run([sys.executable, "-m", "omopbridge", "doctor", "--r-home", "/nonexistent",
                          "--library", r_installation(default_r_home()).system_library],
                         capture_output=True, text=True, cwd=str(ROOT), timeout=300)
    assert bad.returncode == 1
    assert "[FAIL] selected_r" in bad.stdout and "R RHOME" in bad.stdout
    from conftest import require_r_packages
    require_r_packages("remotes")
    assert checks["r_package:remotes"]["status"] == "ok"


def test_architecture_mismatch_is_detected_with_controlled_installations():
    """Controlled fixture: no second R is needed to test the mismatch rule."""
    import platform
    from omopbridge.environment import RInstallation, _same_arch
    assert _same_arch("arm64", "aarch64") and _same_arch("x86_64", "AMD64") and not _same_arch("aarch64", "x86_64")
    machine = platform.machine()
    other = "x86_64" if _same_arch(machine, "aarch64") else "aarch64"
    mine = RInstallation(home="/r", version="4.9.9", platform=f"{machine}-test-os", rscript="/r/Rscript",
                         system_library="/r/library")
    foreign = RInstallation(home="/r", version="4.9.9", platform=f"{other}-test-os", rscript="/r/Rscript",
                            system_library="/r/library")
    assert mine.compatible_with_python and not foreign.compatible_with_python
