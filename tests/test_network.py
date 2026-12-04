"""Phase 3 integration tests that download packages (marker: network).

Git tests use auth="none" so they exercise anonymous public access and do not
depend on (or reveal) any token configured on the machine.

Skipped unless OMOPBRIDGE_NETWORK_TESTS=1. Everything installs into temporary
libraries; dependencies already installed elsewhere are reused (isolated=False)
to keep downloads small, except where isolation itself is under test.
"""
import pytest

from omopbridge import install_package
from omopbridge.environment import check_build_tools

pytestmark = pytest.mark.network
PRAISE_TAG_SHA = "2c8c1229c06f953d8dddc1f45e85bcbf6f7e5278"  # rladies/praise v1.0.0


def test_cran_latest_and_specific_version(tmp_path):
    latest = install_package("praise", lib=tmp_path / "a")
    assert latest.backend == "utils" and latest.remote.get("repository") == "CRAN"
    exact = install_package("praise", version="1.0.0", lib=tmp_path / "b")
    assert (exact.version, exact.backend) == ("1.0.0", "remotes")


def test_cran_isolated_dependencies(tmp_path):
    res = install_package("rematch2", lib=tmp_path / "iso", isolated=True)
    assert "tibble" in res.added  # dependencies resolved into the isolated library only


def test_github_tag_commit_and_branch(tmp_path):
    tag = install_package("praise", source="github", repository="rladies/praise", ref="v1.0.0",
                          lib=tmp_path / "tag", auth="none")
    assert tag.remote["remote_sha"] == PRAISE_TAG_SHA and tag.remote["remote_type"] == "github"
    commit = install_package("praise", source="github", repository="rladies/praise",
                             ref=PRAISE_TAG_SHA[:12], lib=tmp_path / "commit", auth="none")
    assert commit.remote["remote_sha"] == PRAISE_TAG_SHA
    branch = install_package("praise", source="github", repository="rladies/praise",
                             lib=tmp_path / "branch", auth="none")
    assert len(branch.remote["remote_sha"]) == 40  # default branch, pinned to a commit
    again = install_package("praise", source="github", repository="rladies/praise",
                            ref=PRAISE_TAG_SHA[:12], lib=tmp_path / "commit")
    assert again.status == "already-installed"


def test_r_universe(tmp_path):
    res = install_package("brio", source="r-universe", repository="r-lib", lib=tmp_path / "u")
    assert res.version.endswith(".9000")  # development build only published on the universe
    assert "r-universe.dev" in res.remote.get("repository", "")


def test_gitlab(tmp_path):
    # package name (osmapiR) differs from the repository name (osmapir)
    res = install_package("osmapiR", source="gitlab", repository="jmaspons/osmapir",
                          lib=tmp_path / "gl", auth="none")
    assert res.remote["remote_type"] == "gitlab" and len(res.remote["remote_sha"]) == 40
    assert res.remote["remote_host"] == "gitlab.com"


def test_gitlab_compiled_package(tmp_path):
    if not check_build_tools()[0]:
        pytest.skip("GitLab fixture has compiled code and the R toolchain cannot link here")
    res = install_package("punycoder", source="gitlab", repository="bart-turczynski/punycoder",
                          lib=tmp_path / "glc", auth="none")
    assert res.remote["remote_type"] == "gitlab" and len(res.remote["remote_sha"]) == 40


def test_bioconductor(tmp_path):
    res = install_package("BiocVersion", source="bioconductor", lib=tmp_path / "bioc")
    assert res.backend in ("BiocManager", "pak") and res.version.startswith("3.")


def test_import_package_installs_into_environment(tmp_path):
    import subprocess, sys, json, textwrap
    code = textwrap.dedent('''
        import json, omopbridge as ob
        env = ob.Environment(path=%r)  # isolated: the user library (which has praise) is hidden
        praise = ob.import_package("praise", environment=env, install=True, version="1.0.0")
        print(json.dumps({"version": praise.version, "word": isinstance(praise.praise(), str),
                          "installed": env.installed()}))
    ''') % str(tmp_path / "env")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=600)
    assert out.returncode == 0, out.stderr[-2000:]
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data == {"version": "1.0.0", "word": True, "installed": {"praise": "1.0.0"}}


def test_lock_and_restore_cran_version(tmp_path):
    from omopbridge import lock, restore
    from omopbridge.environment import installed_packages
    install_package("praise", version="1.0.0", lib=tmp_path / "src")
    doc = lock(tmp_path / "src", tmp_path / "lock.json")
    entry = doc["packages"]["praise"]
    assert (entry["version"], entry["provenance"], entry["repository"]) == ("1.0.0", "repository", "CRAN")
    res = restore(tmp_path / "lock.json", tmp_path / "dst")
    assert installed_packages(tmp_path / "dst") == {"praise": "1.0.0"} and res.verified["praise"] == "version"
