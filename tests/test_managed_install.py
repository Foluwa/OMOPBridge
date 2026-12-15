"""install_package without a library or Environment: a managed default library, packages R already has
are skipped, imports find what was installed, and Linux uses Posit's ready-built packages unless a
repository is chosen. Explicit libraries and Environments behave as before."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omopbridge import environment as E

ROOT = Path(__file__).resolve().parents[1]


def os_release(tmp_path, text):
    f = tmp_path / "os-release"
    f.write_text(text)
    return str(f)


@pytest.mark.parametrize("text, expected", [
    ('ID=ubuntu\nVERSION_CODENAME=noble\n', "noble"),
    ('ID=ubuntu\nVERSION_CODENAME=jammy\n', "jammy"),
    ('ID=debian\nVERSION_CODENAME=bookworm\n', "bookworm"),
    ('ID=pop\nID_LIKE="ubuntu debian"\nVERSION_CODENAME=noble\n', "noble"),
    ('ID="rocky"\nID_LIKE="rhel centos fedora"\nVERSION_ID="9.4"\n', "rhel9"),
    ('ID=ubuntu\nVERSION_CODENAME=bionic\n', None),          # too old: CRAN
    ('ID=alpine\nVERSION_ID=3.20\n', None),
    ('ID=fedora\nVERSION_ID=40\n', None),
])
def test_posit_repository_only_for_supported_linux(tmp_path, monkeypatch, text, expected):
    monkeypatch.setattr(E.platform, "system", lambda: "Linux")
    got = E._posit_linux_repository(os_release(tmp_path, text))
    assert got == (None if expected is None else E.POSIT_CRAN.format(release=expected))


def test_other_systems_never_use_posit(tmp_path, monkeypatch):
    for system in ("Darwin", "Windows"):
        monkeypatch.setattr(E.platform, "system", lambda s=system: s)
        assert E._posit_linux_repository(os_release(tmp_path, "ID=ubuntu\nVERSION_CODENAME=noble\n")) is None


@pytest.fixture
def captured(monkeypatch, tmp_path):
    """Stop install_package at the R step and keep the request it would have sent."""
    seen = {}
    real = E.run_rscript

    def fake(home, args, **kw):
        if len(args) != 3:                            # not an installation: R start-up queries
            return real(home, args, **kw)
        seen.update(E._decode_kv(Path(args[1]).read_text(encoding="utf-8")))
        Path(args[2]).write_text(E._encode_kv({"status": "error", "message": "stopped by the test"}))
        return subprocess.CompletedProcess(args, 1, "", "")
    monkeypatch.setattr(E, "run_rscript", fake)
    # These tests check the request that would be sent, whatever R this process has loaded: an earlier
    # test may have loaded the package in the embedded R, and that guard has its own tests.
    monkeypatch.setattr(E, "_check_not_loaded", lambda name, target: None)
    monkeypatch.setenv("OMOPBRIDGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(E, "_posit_linux_repository", lambda: "https://posit.example/cran/__linux__/noble/latest")
    return seen


def test_no_repository_chosen_means_posit_where_available(captured):
    with pytest.raises(E.PackageInstallError, match="stopped by the test"):
        E.install_package("ombNotAPackage999")
    assert captured["repos"] == "https://posit.example/cran/__linux__/noble/latest"


def test_an_explicit_repository_always_wins(captured):
    with pytest.raises(E.PackageInstallError):
        E.install_package("ombNotAPackage999", repos="https://cloud.r-project.org")
    assert captured["repos"] == "https://cloud.r-project.org"


def test_an_environment_with_repositories_keeps_them(captured, tmp_path):
    env = E.Environment(path=tmp_path / "env", repos=["https://my.mirror/cran"])
    with pytest.raises(E.PackageInstallError):
        E.install_package("ombNotAPackage999", environment=env)
    assert captured["repos"] == "https://my.mirror/cran"


def test_default_target_is_the_managed_library(captured):
    with pytest.raises(E.PackageInstallError):
        E.install_package("ombNotAPackage999")
    inst = E.r_installation(E.default_r_home())
    assert Path(captured["lib"]) == E._managed_library(inst)
    assert "/library/R-" in captured["lib"] and os.environ["OMOPBRIDGE_HOME"] in captured["lib"]


def test_installed_packages_are_skipped_without_a_download(captured):
    first = E.install_package("stats")                 # ships with R
    again = E.install_package("stats")
    assert first.status == again.status == "already-installed" and captured == {}


def test_version_constraints_still_apply(captured):
    with pytest.raises(E.PackageInstallError):       # the installed copy is too old: it tries to install
        E.install_package("stats", version=">= 99")
    assert captured.get("version") == ">= 99"


def test_explicit_library_behaves_as_before(captured, tmp_path):
    with pytest.raises(E.PackageInstallError):
        E.install_package("stats", lib=tmp_path / "lib")      # not in that library: installs there
    assert Path(captured["lib"]) == (tmp_path / "lib").absolute()


@pytest.mark.network
@pytest.mark.skipif(os.environ.get("OMOPBRIDGE_NETWORK_TESTS") != "1", reason="network test: set OMOPBRIDGE_NETWORK_TESTS=1 to run")
def test_install_then_import_in_a_fresh_process(tmp_path):
    """A small CRAN package that is not installed: installed into the managed library, then imported
    by a new Python process with no Environment."""
    env = {**os.environ, "OMOPBRIDGE_HOME": str(tmp_path / "home")}
    code = ("import omopbridge as ob\nr = ob.install_package('fortunes')\nprint('STATUS', r.status, r.library)\n"
            "print('AGAIN', ob.install_package('fortunes').status)\n"
            "print('IMPORT', ob.import_package('fortunes').version)\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=600)
    assert "STATUS installed" in out.stdout and str(tmp_path / "home") in out.stdout, out.stderr[-2000:]
    assert "AGAIN already-installed" in out.stdout and "IMPORT " in out.stdout
    later = subprocess.run([sys.executable, "-c", "import omopbridge as ob\nprint('LATER', ob.import_package('fortunes').version)"],
                           capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=300)
    assert "LATER " in later.stdout, later.stderr[-2000:]
    record = json.loads(next((tmp_path / "home" / "library").glob("R-*/.omopbridge-provenance.json")).read_text()) \
        if list((tmp_path / "home" / "library").glob("R-*/.omopbridge-provenance.json")) else {}
    assert "fortunes" in json.dumps(record) or record == {}


def test_tools_in_the_managed_library_are_visible_to_installs_and_lockfiles(tmp_path, monkeypatch):
    """renv or remotes installed with install_package (into the managed library) must be found by the
    separate R processes that install packages and write lockfiles."""
    monkeypatch.setenv("OMOPBRIDGE_HOME", str(tmp_path / "home"))
    inst = E.r_installation(E.default_r_home())
    lib = E._managed_library(inst)
    lib.mkdir(parents=True)
    script = tmp_path / "paths.R"                    # built like the installer and lockfile scripts
    script.write_text(E._KV_R + "cat(.libPaths(), sep = '\\n')\n")
    out = E.run_rscript(inst.home, [str(script)])
    paths = out.stdout.split()
    assert os.path.realpath(paths[-1]) == os.path.realpath(lib), out.stdout + out.stderr


def test_shiny_apps_see_the_managed_library_unless_isolated(tmp_path, monkeypatch):
    from omopbridge import applications as A
    monkeypatch.setenv("OMOPBRIDGE_HOME", str(tmp_path / "home"))
    inst = E.r_installation(E.default_r_home())
    lib = E._managed_library(inst)
    lib.mkdir(parents=True)
    for isolated, expected in (("0", True), ("1", False)):
        code = A._LAUNCH_R.split(".omb_host")[0] + "cat(.libPaths(), sep = '\\n')"
        env = {"OMB_HOME": str(tmp_path / "home"), "OMB_SHINY_LIBS": "", "OMB_SHINY_ISOLATED": isolated}
        out = E.run_rscript(inst.home, [], code=code, env=env)
        found = any(os.path.realpath(p) == os.path.realpath(lib) for p in out.stdout.split())
        assert found is expected, (isolated, out.stdout, out.stderr)


def test_unavailable_version_says_so_instead_of_suggesting_update(tmp_path):
    from omopbridge import install_package
    from omopbridge.exceptions import PackageInstallError
    lib = tmp_path / "lib"
    pkg = lib / "fakepkg"
    pkg.mkdir(parents=True)
    (pkg / "DESCRIPTION").write_text("Package: fakepkg\nVersion: 1.0.0\n", encoding="utf-8")
    with pytest.raises(PackageInstallError) as info:
        install_package("fakepkg", version=">=99.0", lib=str(lib))
    text = str(info.value)
    assert "no such version is available" in text
    assert "Same version numbers" not in text


def test_hint_for_a_version_r_cannot_find():
    from omopbridge.environment import _hint
    hint = _hint("version '>= 99.0' is invalid for package 'cli'", "cran", "none")
    assert "no version matching the request is available" in hint
