"""Phase 5F: reproducibility artefacts and credential hygiene.

* The validation lockfile covers every R package the benchmarks and performance
  workflows declare, with verified provenance and no personal paths.
* Reports are scrubbed of URL credentials and token values when written.
* Recorded package provenance shows the home folder as ``~``.
* No committed artefact (notebooks, specs, configuration, lockfile, docs) contains
  credentials, tokens or home-directory paths.
"""
import json
import os
import re
from pathlib import Path

import pytest

from validation import performance as perf
from validation import spec as spec_schema

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "validation" / "validation.lock.json"


def _declared_r_packages():
    pkgs = set()
    for f in (ROOT / "validation" / "benchmarks").glob("*/spec.json"):
        pkgs |= set(spec_schema.load(f)["packages"])
    cfg = spec_schema.load_performance(ROOT / "validation" / "perf" / "perf.json")
    for w in cfg["workflows"].values():
        pkgs |= set(w["packages"])
    return pkgs


def test_validation_lockfile_covers_declared_packages_with_verified_provenance():
    lock = json.loads(LOCK.read_text())
    locked = set(lock["renv"]["Packages"])
    missing = _declared_r_packages() - locked
    assert not missing, f"packages used by validation/ but not locked: {sorted(missing)}"
    # duckdb is the one documented exception: its source commit is a candidate (identified by
    # version and timestamp, not verified against the benchmarked binary), so it is listed as
    # unverified; its exact binary is archived with a sha256 for macOS arm64 / R 4.5.
    assert lock["unverified"] == ["duckdb"]
    duck = lock["packages"]["duckdb"]
    assert duck["verified"] is False and "CANDIDATE" in duck["identification"]
    assert len(duck["binary_artifact"]["sha256"]) == 64 and "macOS arm64" in duck["binary_artifact"]["scope"]
    assert all(entry.get("verified") for name, entry in lock["packages"].items() if name != "duckdb")
    assert "/Users/" not in LOCK.read_text() and "/home/" not in LOCK.read_text()


FAKE_TOKEN = "ghp" + "_" + "examplesecretvalue1234"   # built at runtime: no token-shaped literal


def test_reports_are_scrubbed_of_credentials_when_written(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_PAT", FAKE_TOKEN)
    run = tmp_path / "run"
    run.mkdir()
    report = {"run_id": "test", "datasets": {}, "results": [],
              "note": f"https://user:hunter2@db.example.org/cdm and token {FAKE_TOKEN}"}
    (run / "report.json").write_text(json.dumps(report))
    perf.refresh_report(run)
    text = (run / "report.json").read_text() + (run / "report.md").read_text()
    assert "hunter2" not in text and FAKE_TOKEN not in text
    assert "user:***@db.example.org" in text or "***@db.example.org" in text


def test_package_provenance_hides_the_home_folder():
    from validation.bridge import _provenance
    from omopbridge import import_package
    base, utils = import_package("base"), import_package("utils")
    prov = _provenance(["stats", "utils"], base, utils)
    home = os.path.expanduser("~")
    for entry in prov.values():
        assert not entry["library"].startswith(home) or home == "/"
        assert entry["library"]


SECRET = re.compile(r"(ghp_[A-Za-z0-9]{20,}|github_pat_|glpat-[A-Za-z0-9]|PGPASSWORD=\S+|"
                    # credentials in a URL, except documented local disposable servers (README Docker example)
                    r"postgres(?:ql)?://[^\s:/@\"']+:[^\s@\"']+@(?!localhost|127\.0\.0\.1|host\b)|"
                    r"BEGIN (?:RSA|OPENSSH) PRIVATE KEY)")
# a home directory at the start of an absolute path (not a path segment such as .../home/environments)
HOME = re.compile(r"(?<![\w.~/-])(/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+)")


@pytest.mark.parametrize("pattern", ["examples/0*.ipynb", "examples/*.qmd", "examples/README.md",
                                     "validation/**/*.json", "validation/**/*.R", "docs/**/*.md",
                                     "README.md"])   # Performance_Todo_64GB.md is local-only (git-ignored)
def test_committed_artefacts_contain_no_credentials_or_home_paths(pattern):
    files = [f for f in ROOT.glob(pattern) if f.is_file()]
    assert files, pattern
    for f in files:
        text = f.read_text(errors="replace")
        assert not SECRET.search(text), (f, SECRET.search(text).group(0))
        hits = [h for h in HOME.findall(text) if h not in ("/home/user", "/Users/you")]
        assert not hits, (f, hits[:3])


SECRETS = {"GITHUB_PAT": "gh" + "p_" + "A" * 36, "GH_TOKEN": "gh" + "o_" + "B" * 36,
           "GITLAB_PAT": "gl" + "pat-" + "C" * 20, "PGPASSWORD": "pg-secret-" + "D" * 12}


@pytest.fixture
def secrets_in_env(monkeypatch):
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    return SECRETS


def _assert_clean(text):
    for name, value in SECRETS.items():
        assert value not in text, f"{name} value leaked"


def test_redaction_masks_every_recognised_credential_variable(secrets_in_env):
    from omopbridge.environment import redact
    raw = " ".join(SECRETS.values()) + " postgresql://u:" + "p" * 8 + "@db.example.org/x"
    out = redact(raw)
    _assert_clean(out)
    assert "u:" + "p" * 8 not in out and "***@db.example.org" in out


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX shell script as a fake Rscript")
def test_exceptions_from_failed_r_processes_are_redacted(secrets_in_env, tmp_path):
    from omopbridge import RuntimeSelectionError
    from omopbridge.environment import r_installation
    home = tmp_path / "fakeR"
    (home / "bin").mkdir(parents=True)
    script = home / "bin" / "Rscript"
    script.write_text("#!/bin/sh\n" + "".join(f'echo "failing with {v}" >&2\n' for v in SECRETS.values()) + "exit 1\n")
    script.chmod(0o755)
    with pytest.raises(RuntimeSelectionError) as e:
        r_installation(home)
    _assert_clean(str(e.value))


def test_validation_logs_and_errors_are_redacted(secrets_in_env, tmp_path):
    import sys
    from validation import runner
    log = tmp_path / "proc.log"
    code = "import sys; " + "".join(f"print({v!r}); print({v!r}, file=sys.stderr); " for v in SECRETS.values()) \
        + "sys.exit(2)"
    with pytest.raises(RuntimeError) as e:
        runner._run([sys.executable, "-c", code], dict(os.environ), log, 60)
    _assert_clean(str(e.value))
    _assert_clean(log.read_text())


def test_performance_manifests_and_reports_are_redacted(secrets_in_env, tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "report.json").write_text(json.dumps({"run_id": "t", "datasets": {}, "results": [],
                                                 "environment": {"leak": list(SECRETS.values())}}))
    perf.refresh_report(run)
    _assert_clean((run / "report.json").read_text() + (run / "report.md").read_text())
