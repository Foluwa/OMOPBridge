"""Phase 4 gates (offline): metadata, compatibility reports, provenance, lock/restore.

Every installation and restore targets a temporary library; the user's and the
system R libraries are checked to be untouched. Different package versions are
inspected in separate processes (one R session holds one version of a package).
"""
import json
import os
import subprocess
import sys
import textwrap
import warnings
from pathlib import Path

import pytest

import omopbridge as ob
from omopbridge import (CompatibilityError, CompatibilityWarning, PackageInstallError,
                        PackageVersionError, compatibility, install_package, lock, restore)
from omopbridge.environment import (default_r_home, installed_packages, package_provenance,
                                    r_installation, read_provenance)

ROOT = Path(__file__).resolve().parents[1]
# Built at runtime so the source never contains a GitHub-format token literal (which secret
# scanners and push protection would flag); the value is fake and never stored.
FAKE_TOKEN = "ghp" + "_" + "phase4FakeTokenNeverStored" + "0123456789"


def _snapshot_dir(lib):
    p = Path(lib)
    if not p.is_dir():
        return {}
    return {d.name: (d / "DESCRIPTION").stat().st_mtime for d in p.iterdir()
            if (d / "DESCRIPTION").is_file()}


@pytest.fixture(scope="module", autouse=True)
def user_library_untouched():
    """No Phase 4 test may add, remove or rewrite packages in the user's or system R library."""
    inst = r_installation(default_r_home())
    libs = [inst.user_library, inst.system_library]
    before = {lib: _snapshot_dir(lib) for lib in libs}
    yield
    assert {lib: _snapshot_dir(lib) for lib in libs} == before


def run_py(code, **env):
    out = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True,
                         text=True, cwd=str(ROOT), env={**os.environ, **env}, timeout=600)
    assert out.returncode == 0, out.stderr[-3000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def run_r(code, lib):
    return subprocess.run(["Rscript", "--no-init-file", "-e", f'.libPaths("{lib}"); {code}'],
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture(scope="module")
def cfix_libs(cfix_sources, tmp_path_factory):
    root = tmp_path_factory.mktemp("cfixlibs")
    libs = {}
    for version, src in cfix_sources.items():
        libs[version] = root / version
        install_package(path=src, lib=libs[version])
    return libs


# -- (1) metadata ---------------------------------------------------------------------------
def test_function_metadata_sources_documentation_and_types(cfix_libs, tmp_path):
    cfix = ob.import_package("cfix", lib_loc=[str(cfix_libs["1.0.0"])])
    meta = cfix.function_metadata("summarise_counts")
    assert meta["schema_version"] == "1.0" and meta["package_version"] == "1.0.0"
    assert meta["signature"] == {"text": 'summarise_counts(x, min_count = 5L, method = "exact")',
                                 "source": "reflection"}
    x, min_count, method = meta["parameters"]
    assert x["required"] and x["default"] is None
    assert x["type"] == {"value": None, "source": "unknown"}  # never invented
    assert x["documentation"] == {"text": "A numeric vector.", "source": "documentation"}
    assert min_count["default"] == {"expression": "5L", "kind": "literal", "evaluated": False}
    assert min_count["type"]["value"] == "integer" and min_count["type"]["source"] == "inferred"
    assert method["documentation"]["text"] == "Suppression threshold and counting method."
    assert meta["documentation"]["title"] == "Summarise counts"
    assert meta["documentation"]["value"] == "An integer count."
    assert meta["documentation"]["source"] == "documentation"

    lazy = cfix.function_metadata("lazy_default")  # complex default kept as text, not evaluated
    assert lazy["parameters"][1]["default"] == {"expression": 'paste0("x", n)',
                                                "kind": "expression", "evaluated": False}
    assert lazy["parameters"][1]["type"] == {"value": None, "source": "unknown"}
    assert lazy["documentation"] is None  # no Rd page: nothing made up

    dots = cfix.function_metadata("dots_fn")
    assert dots["variadic"] and dots["parameters"][1]["variadic"]

    ob.annotate("cfix", "summarise_counts", "method", type="character",
                choices=["exact", "approx"], note="from the package vignette")
    try:
        curated = cfix.function_metadata("summarise_counts")["parameters"][2]["type"]
        assert curated == {"value": "character", "source": "curated",
                           "choices": ["exact", "approx"], "note": "from the package vignette"}
    finally:
        ob.introspection.clear_annotations()

    # describe() keeps its Phase 2 shape for existing callers
    assert cfix.describe("summarise_counts")["parameters"] == ["x", "min_count", "method"]


def test_package_metadata_json_export(cfix_libs, tmp_path):
    cfix = ob.import_package("cfix", lib_loc=[str(cfix_libs["1.0.0"])])
    out = tmp_path / "cfix.json"
    doc = cfix.export_metadata(out)
    assert json.loads(out.read_text()) == json.loads(json.dumps(doc))  # lossless JSON
    assert doc["generator"] == {"name": "omopbridge", "version": ob.__version__}
    pkg = doc["package"]
    assert (pkg["name"], pkg["version"]) == ("cfix", "1.0.0")
    assert pkg["description"]["Title"] == "Fixture"
    assert pkg["provenance"]["kind"] == "recorded"  # local source: only our record knows
    assert pkg["provenance"]["record"]["source"] == "local"
    assert len(pkg["provenance"]["record"]["sha256"]) == 64
    assert {"name": "cfix_data", "python_name": "cfix_data", "kind": "data"} in doc["exports"]
    assert set(doc["functions"]) == {"summarise_counts", "old_only", "reorder_me", "dots_fn",
                                     "renamed", "lazy_default"}
    assert doc["aliases"] == {}
    stats_doc = ob.import_package("stats").export_metadata(functions=False)
    assert stats_doc["package"]["provenance"]["kind"] == "base" and stats_doc["functions"] is None


def test_validate_arguments_uses_only_reflection_facts(cfix_libs):
    meta = ob.import_package("cfix", lib_loc=[str(cfix_libs["1.0.0"])]).function_metadata(
        "summarise_counts")
    assert ob.validate_arguments(meta, {"x": [1], "min_count": "not checked"}) == []
    issues = ob.validate_arguments(meta, {"min_count": 1, "bogus": 2})
    assert [(i["code"], i["severity"], i["argument"]) for i in issues] == [
        ("unknown_argument", "error", "bogus"), ("no_default", "warning", "x")]
    dup = ob.validate_arguments(meta, {"x": 1, "min_count": 1, "min_count_": 2, "method": 1})
    assert [i["code"] for i in dup] == ["unknown_argument"]
    renamed = json.loads(json.dumps(meta))  # works on JSON-loaded metadata (no R needed)
    renamed["parameters"][1]["python_name"] = "minimum"
    assert [i["code"] for i in ob.validate_arguments(renamed, {"x": 1, "min_count": 1,
                                                               "minimum": 2})] == ["duplicate_argument"]
    dots = ob.import_package("cfix", lib_loc=[str(cfix_libs["1.0.0"])]).function_metadata("dots_fn")
    assert ob.validate_arguments(dots, {"x": 1, "anything": 2}) == []


# -- (2) compatibility -------------------------------------------------------------------------
def test_snapshot_compare_and_reports(cfix_libs, tmp_path):
    old = compatibility.snapshot("cfix", lib_loc=[str(cfix_libs["1.0.0"])], path=tmp_path / "v1.json")
    new = compatibility.snapshot("cfix", lib_loc=[str(cfix_libs["2.0.0"])])
    assert compatibility.load_snapshot(tmp_path / "v1.json") == old
    report = ob.compare(old, new)
    kinds = {(c.kind, c.function, c.parameter) for c in report.changes}
    assert ("function_removed", "old_only", None) in kinds
    assert ("function_added", "new_fn", None) in kinds
    assert ("default_changed", "summarise_counts", "min_count") in kinds
    assert ("parameter_added", "summarise_counts", "strata") in kinds
    assert ("required_changed", "reorder_me", "a") not in kinds  # still required
    assert ("order_changed", "reorder_me", None) in kinds
    assert ("variadic_removed", "dots_fn", "...") in kinds
    assert ("parameter_removed", "renamed", "cdm_name") in kinds
    assert ("parameter_added", "renamed", "database") in kinds
    assert not any(c.function == "lazy_default" for c in report.changes)
    sev = {(c.kind, c.parameter): c.severity for c in report.changes}
    assert sev[("default_changed", "min_count")] == "behavioural"
    assert sev[("parameter_added", "strata")] == "breaking"  # no default
    changed = report.by_kind("default_changed")[0]
    assert (changed.old, changed.new) == ("5L", "10L")
    assert report.possible_renames == [{"function": "renamed", "old": "cdm_name", "new": "database",
                                        "applied": False,
                                        "basis": "same position and default; unverified"}]
    assert report.breaking and report.summary["additive"] >= 1
    data = json.loads(report.to_json())
    assert data["old_version"] == "1.0.0" and data["new_version"] == "2.0.0"
    assert "do not imply" in data["note"]
    md = report.to_markdown()
    assert md.startswith("# cfix: 1.0.0 -> 2.0.0") and "never applied" in md
    assert "## Breaking" in md and "## Behavioural" in md
    same = ob.compare(old, old)
    assert same.changes == [] and "No interface changes" in same.to_markdown()
    assert "do not imply" in same.note  # equivalence is never claimed


def test_check_policies(cfix_libs, tmp_path):
    new = compatibility.snapshot("cfix", lib_loc=[str(cfix_libs["2.0.0"])], path=tmp_path / "v2.json")
    cfix = ob.import_package("cfix", lib_loc=[str(cfix_libs["1.0.0"])])  # 1.0.0 in this process
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        report = compatibility.check(cfix, tmp_path / "v2.json")  # informational by default
    assert report.old_version == "2.0.0" and report.new_version == "1.0.0"
    with pytest.warns(CompatibilityWarning):
        compatibility.check(cfix, new, policy="warn")
    with pytest.raises(CompatibilityError, match="Breaking"):
        compatibility.check(cfix, new, policy="strict")
    with pytest.raises(ValueError):
        compatibility.check(cfix, new, policy="translate")


def test_new_version_runs_with_its_own_signature(cfix_libs):
    data = run_py(f'''
        import json, omopbridge as ob
        cfix = ob.import_package("cfix", lib_loc=[{str(cfix_libs["2.0.0"])!r}])
        out = {{"new": cfix.new_fn(3), "renamed": cfix.renamed(1, database="db"),
                "reorder": cfix.reorder_me(a=1, b=2), "version": cfix.version}}
        try:
            cfix.renamed(1, cdm_name="db")   # the 1.0.0 name is not translated
            out["old_name"] = "accepted"
        except TypeError as exc:
            out["old_name"] = type(exc).__name__
        print(json.dumps(out))
    ''')
    assert data == {"new": 6.0, "renamed": "db", "reorder": 3, "version": "2.0.0",
                    "old_name": "ArgumentError"}


# -- (3) provenance and exact Git commits ----------------------------------------------------
def test_git_exact_commit_and_provenance_validation(git_fixture, tmp_path):
    from conftest import require_r_packages
    require_r_packages('remotes')
    lib = tmp_path / "lib"
    a = install_package("gfix", source="git", repository=git_fixture["url"], ref=git_fixture["a"],
                        lib=lib)
    assert a.remote["remote_sha"] == git_fixture["a"] and a.version == "1.0.0"
    assert run_r('cat(gfix::gfix_version())', lib) == "A"
    again = install_package("gfix", source="git", repository=git_fixture["url"],
                            ref=git_fixture["a"][:10], lib=lib)
    assert again.status == "already-installed"
    # same version number, different commit: never treated as interchangeable
    with pytest.raises(PackageInstallError, match="commit"):
        install_package("gfix", source="git", repository=git_fixture["url"], ref=git_fixture["b"],
                        lib=lib)
    with pytest.raises(PackageInstallError, match="repository"):
        install_package("gfix", source="git", repository="file:///elsewhere/gfix", lib=lib)
    with pytest.raises(PackageInstallError, match="local source"):
        install_package(path=git_fixture["path"], lib=lib)  # same version, unverifiable origin
    with pytest.raises(PackageInstallError, match="github source"):
        install_package("gfix", source="github", repository="someone/gfix", lib=lib, auth="none")
    b = install_package("gfix", source="git", repository=git_fixture["url"], ref=git_fixture["b"],
                        lib=lib, update=True)
    assert b.remote["remote_sha"] == git_fixture["b"]
    assert run_r('cat(gfix::gfix_version())', lib) == "B"
    assert read_provenance(lib)["gfix"]["remote"]["remote_sha"] == git_fixture["b"]
    with pytest.raises(ValueError, match="credentials"):
        install_package("gfix", source="git", repository="https://user:secret@example.com/g.git",
                        lib=tmp_path / "x")

    data = run_py(f'''
        import json, omopbridge as ob
        lib = [{str(lib)!r}]
        out = {{}}
        try:
            ob.import_package("gfix", lib_loc=lib, ref={git_fixture["a"]!r})
        except ob.PackageVersionError as exc:
            out["wrong_commit"] = "commit" in str(exc)
        pkg = ob.import_package("gfix", lib_loc=lib, ref={git_fixture["b"][:12]!r},
                                repository={git_fixture["url"]!r}, source="git")
        out["right_commit"] = pkg.gfix_version()
        print(json.dumps(out))
    ''')
    assert data == {"wrong_commit": True, "right_commit": "B"}


def test_local_source_content_is_verified(r_sources, tmp_path):
    lib = tmp_path / "lib"
    first = install_package(path=r_sources["tar"]["vfix_0.1.0"], lib=lib)
    assert first.status == "installed"
    assert install_package(path=r_sources["tar"]["vfix_0.1.0"], lib=lib).status == "already-installed"
    altered = tmp_path / "altered" / "vfix"
    import shutil
    shutil.copytree(r_sources["src"]["vfix_0.1.0"], altered)
    (altered / "R" / "code.R").write_text('vfix_version <- function() "tampered"\n')
    with pytest.raises(PackageInstallError, match="contents"):
        install_package(path=altered, lib=lib)  # identical version, different code


# -- (3) lockfiles and restore ------------------------------------------------------------------
@pytest.fixture(scope="module")
def locked(git_fixture, r_sources, tmp_path_factory):
    """A library with a Git package at an exact (non-HEAD) commit, an archived repository
    version and a local archive; and its lockfile, made with a fake token in the environment."""
    from conftest import require_r_packages
    require_r_packages('remotes', 'renv')
    root = tmp_path_factory.mktemp("lock")
    lib = root / "lib"
    install_package("gfix", source="git", repository=git_fixture["url"], ref=git_fixture["a"], lib=lib)
    install_package("vfix", version="0.1.0", source="repository", repos=[r_sources["repo"]], lib=lib)
    lfix = r_sources["tar"]["vdep_1.0.0"].parent.parent / "lfix-src"
    from conftest import _build, _write_package
    tar = _build(_write_package(lfix, "lfix", "2.1.0"))
    install_package(path=tar, lib=lib, dependencies=False)
    old = os.environ.get("GITHUB_PAT")
    os.environ["GITHUB_PAT"] = FAKE_TOKEN
    try:
        doc = lock(lib, root / "omopbridge.lock.json")
    finally:
        if old is None:
            os.environ.pop("GITHUB_PAT")
        else:
            os.environ["GITHUB_PAT"] = old
    return {"lib": lib, "doc": doc, "path": root / "omopbridge.lock.json", "tar": tar, "root": root}


def test_lockfile_contents(locked, git_fixture):
    doc = locked["doc"]
    text = locked["path"].read_text()
    assert json.loads(text) == doc
    assert FAKE_TOKEN not in text and "secret" not in text.lower()
    inst = r_installation(default_r_home())
    assert doc["r"] == {"version": inst.version, "platform": inst.platform, "arch": inst.arch}
    assert doc["python"]["version"] and doc["omopbridge"] == {"version": ob.__version__}
    assert doc["renv"]["R"]["Version"] == inst.version  # standard renv.lock section
    p = doc["packages"]
    assert p["gfix"]["provenance"] == "git" and p["gfix"]["remote_sha"] == git_fixture["a"]
    assert doc["renv"]["Packages"]["gfix"]["RemoteSha"] == git_fixture["a"]
    assert p["vfix"] == {**p["vfix"], "version": "0.1.0", "provenance": "recorded", "verified": True}
    assert p["lfix"]["provenance"] == "local" and p["lfix"]["restore"] == "local"
    assert len(p["lfix"]["sha256"]) == 64
    assert doc["unverified"] == []


def test_restore_reproduces_exact_versions_and_commits(locked, git_fixture, tmp_path):
    # the branch head is commit B (same version number): restore must still give commit A
    target = tmp_path / "restored"
    res = restore(locked["path"], target)
    assert res.packages == {"gfix": "1.0.0", "lfix": "2.1.0", "vfix": "0.1.0"}
    assert res.verified["gfix"] == f"commit {git_fixture['a']}"
    assert res.verified["lfix"].startswith("sha256 ")
    assert installed_packages(target) == res.packages
    assert run_r('cat(gfix::gfix_version(), vfix::vfix_version())', target) == "A 0.1.0"
    assert FAKE_TOKEN not in json.dumps(res.to_dict())
    # restored libraries can be locked again with the same verdicts
    relock = lock(target)
    assert relock["unverified"] == [] and relock["packages"]["gfix"]["remote_sha"] == git_fixture["a"]


def test_restore_replaces_conflicting_versions_in_isolated_target(locked, r_sources, tmp_path):
    target = tmp_path / "conflict"
    install_package(path=r_sources["tar"]["vfix_0.2.0"], lib=target)
    restore(locked["path"], target)
    assert installed_packages(target)["vfix"] == "0.1.0"  # the lock wins, explicitly verified


def test_restore_refuses_protected_libraries_and_substitutions(locked, r_sources, tmp_path):
    inst = r_installation(default_r_home())
    for protected in (inst.system_library, inst.user_library):
        with pytest.raises(PackageInstallError, match="isolated"):
            restore(locked["doc"], protected)
    # a local archive with the same version but different content is never substituted
    altered = tmp_path / "lfix"
    import shutil
    shutil.copytree(locked["tar"].parent / "lfix", altered)
    (altered / "R" / "code.R").write_text('lfix_version <- function() "tampered"\n')
    with pytest.raises(PackageVersionError, match="sha256"):
        restore(locked["doc"], tmp_path / "t1", local_sources={"lfix": altered})
    # a commit that does not exist is an error, not a fallback to another commit
    bad = json.loads(json.dumps(locked["doc"]))
    bad["renv"]["Packages"]["gfix"]["RemoteSha"] = "0" * 40
    with pytest.raises((PackageInstallError, PackageVersionError)):
        restore(bad, tmp_path / "t2")
    assert "gfix" not in installed_packages(tmp_path / "t2")


def test_unknown_provenance_is_flagged_and_refused(r_sources, tmp_path):
    from conftest import require_r_packages
    require_r_packages('remotes')
    lib = tmp_path / "lib"
    lib.mkdir()
    subprocess.run(["R", "CMD", "INSTALL", "-l", str(lib), str(r_sources["tar"]["vfix_0.2.0"])],
                   check=True, capture_output=True)  # installed behind OMOPBridge's back
    assert package_provenance(lib / "vfix")["kind"] == "unknown"
    doc = lock(lib, repos=[r_sources["repo"]])
    assert doc["unverified"] == ["vfix"] and doc["packages"]["vfix"]["verified"] is False
    with pytest.raises(PackageInstallError, match="allow_unverified"):
        restore(doc, tmp_path / "out")
    res = restore(doc, tmp_path / "out2", allow_unverified=True)
    assert res.verified["vfix"] == "version (origin unverified)"
    res = restore(doc, tmp_path / "out3", local_sources={"vfix": r_sources["tar"]["vfix_0.2.0"]})
    assert res.verified["vfix"].startswith("sha256 ")


# -- (4) external integration: language-neutral CLI --------------------------------------------
def test_cli_metadata_compare_lock_restore(cfix_libs, locked, tmp_path):
    def cli(*args):
        return subprocess.run([sys.executable, "-m", "omopbridge", *map(str, args)], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=600)
    for version in ("1.0.0", "2.0.0"):
        out = cli("metadata", "cfix", "--lib", cfix_libs[version], "-o", tmp_path / f"{version}.json")
        assert out.returncode == 0, out.stderr
    doc = json.loads((tmp_path / "2.0.0.json").read_text())
    assert doc["functions"]["summarise_counts"]["parameters"][0]["documentation"]["source"] == \
        "documentation"
    report = cli("compare", tmp_path / "1.0.0.json", tmp_path / "2.0.0.json", "--json")
    assert report.returncode == 0 and json.loads(report.stdout)["breaking"] is True
    assert cli("compare", tmp_path / "1.0.0.json", tmp_path / "2.0.0.json", "--strict").returncode == 1
    out = cli("restore", locked["path"], tmp_path / "restored")
    assert out.returncode == 0, out.stderr
    assert "gfix 1.0.0: commit" in out.stdout
    out = cli("lock", tmp_path / "restored", tmp_path / "again.json")
    assert out.returncode == 0 and "locked 3 package(s)" in out.stdout
    bad = cli("restore", locked["path"], r_installation(default_r_home()).system_library)
    assert bad.returncode == 1 and "isolated library" in bad.stderr


# -- pre-5G remediation A4: local restores need a verified checksum ---------------------------
def _local_only(doc, **lfix_changes):
    """The lockfile restricted to the local package lfix, with its entry modified."""
    d = json.loads(json.dumps(doc))
    d["packages"] = {"lfix": dict(d["packages"]["lfix"], **lfix_changes)}
    d["renv"]["Packages"] = {"lfix": d["renv"]["Packages"]["lfix"]}
    for key in list(d["packages"]["lfix"]):
        if lfix_changes.get(key, "") is None:
            del d["packages"]["lfix"][key]
    return d


@pytest.mark.parametrize("change, label", [({"sha256": None}, "missing"), ({"sha256": "not-a-hash"}, "invalid"),
                                           ({"sha256": "A" * 64}, "uppercase/invalid")])
def test_local_restore_refuses_missing_or_invalid_checksums_before_building(locked, tmp_path, change, label):
    target = tmp_path / "target"
    with pytest.raises(PackageVersionError, match="no valid sha256"):
        restore(_local_only(locked["doc"], **change), target, local_sources={"lfix": locked["tar"]})
    assert not any(target.glob("*/DESCRIPTION")), f"{label}: something was installed before the check"


def test_local_restore_refuses_a_modified_archive(locked, tmp_path):
    import shutil
    import tarfile
    work = tmp_path / "mod"
    with tarfile.open(locked["tar"]) as tf:
        tf.extractall(work)
    (work / "lfix" / "R" / "code.R").write_text('lfix_version <- function() "tampered"\n')
    modified = tmp_path / locked["tar"].name
    with tarfile.open(modified, "w:gz") as tf:
        tf.add(work / "lfix", arcname="lfix")
    with pytest.raises(PackageVersionError, match="sha256 differs"):
        restore(_local_only(locked["doc"]), tmp_path / "t", local_sources={"lfix": modified})
    # allow_unverified accepts a *missing* checksum only; a known checksum that differs is
    # always refused
    with pytest.raises(PackageVersionError, match="sha256 differs"):
        restore(_local_only(locked["doc"]), tmp_path / "t2", local_sources={"lfix": modified},
                allow_unverified=True)
    assert not any((tmp_path / "t2").glob("*/DESCRIPTION"))
    shutil.rmtree(work)


def test_local_restore_from_a_verified_archive(locked, tmp_path):   # directory: test_restore_reproduces_exact_versions_and_commits
    res = restore(_local_only(locked["doc"]), tmp_path / "from_archive", local_sources={"lfix": locked["tar"]})
    assert res.packages == {"lfix": "2.1.0"} and res.verified["lfix"].startswith("sha256 ")


def test_unverified_local_restore_needs_explicit_consent(locked, tmp_path):
    res = restore(_local_only(locked["doc"], sha256=None), tmp_path / "t", allow_unverified=True,
                  local_sources={"lfix": locked["tar"]})
    assert res.packages == {"lfix": "2.1.0"}
