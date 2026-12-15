"""renv inside an Environment's own library is enough for lockfiles (F4).

Offline end to end: an Environment gets renv (copied from this R's installation, as env.install('renv')
would put it there) and a local package; R's own libraries are hidden so renv exists only in the
Environment. Lock, remove the package, restore, run it; then restore into a second Environment.
Runs in a subprocess so the hidden libraries apply to every R process it starts."""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from conftest import _build, _write_package

ROOT = Path(__file__).resolve().parents[1]


def _installed_renv():
    out = subprocess.run(["Rscript", "-e", "cat(find.package('renv', quiet = TRUE))"],
                         capture_output=True, text=True)
    return out.stdout.strip() or None


@pytest.mark.skipif(_installed_renv() is None, reason="renv is not installed in R (needed as the copy source)")
def test_renv_only_in_the_environment_locks_and_restores(tmp_path):
    tar = _build(_write_package(tmp_path / "src", "envfix", "1.2.3"))
    empty_user_lib = tmp_path / "no-user-lib"
    empty_user_lib.mkdir()
    renviron = tmp_path / "Renviron"
    renviron.write_text("", encoding="utf-8")
    code = textwrap.dedent(f"""
        import json, shutil, subprocess
        from omopbridge import Environment
        env = Environment(path={str(tmp_path / 'study')!r})
        lib = env.library
        # renv must not be visible outside the Environment
        seen = subprocess.run(["Rscript", "-e", "cat(nzchar(system.file(package = 'renv')))"],
                              capture_output=True, text=True).stdout
        assert seen.strip() == "FALSE", seen
        shutil.copytree({_installed_renv()!r}, str(lib / "renv"))
        env.install(path={str(tar)!r}, dependencies=False)
        lockfile = {str(tmp_path / 'omopbridge.lock.json')!r}
        doc = env.lock(lockfile)
        shutil.rmtree(lib / "envfix")
        env.restore(lockfile)
        ok = subprocess.run(["Rscript", "-e", f".libPaths('{{lib}}'); cat(envfix::envfix_version())"],
                            capture_output=True, text=True).stdout
        second = Environment(path={str(tmp_path / 'second')!r})
        shutil.copytree({_installed_renv()!r}, str(second.library / "renv"))
        second.restore(lockfile)
        print(json.dumps({{"locked": sorted(doc["packages"]), "restored": ok,
                          "second": sorted(p.name for p in second.library.iterdir())}}))
    """)
    env = {**os.environ, "R_LIBS_USER": str(empty_user_lib), "R_ENVIRON_USER": str(renviron),
           "OMOPBRIDGE_HOME": str(tmp_path / "home")}
    env.pop("R_LIBS", None)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                         cwd=str(ROOT / "tests"), timeout=600)
    assert out.returncode == 0, out.stderr[-3000:]
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert "envfix" in res["locked"]
    assert res["restored"] == "1.2.3"
    assert "envfix" in res["second"]
