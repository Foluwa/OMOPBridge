"""R installations, version constraints, isolated libraries and explicit package installation.

Everything here runs R in *separate* processes (``Rscript``), never in the embedded
runtime: installation must not touch a live R session, R selection must happen
before rpy2 initialises, and different R or package versions need different
processes. Installation delegates to R's own tools (utils, remotes, pak,
BiocManager); none of them is a hard dependency.
"""
from __future__ import annotations

import functools
import glob
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote, unquote

from .exceptions import (PackageInstallError, PackageVersionError, RuntimeSelectionError,
                         VersionConflictError)

PathLike = Union[str, "os.PathLike[str]"]
DEFAULT_CRAN = "https://cloud.r-project.org"
SOURCES = ("cran", "repository", "r-universe", "github", "gitlab", "git", "bioconductor", "local")
GIT_SOURCES = ("github", "gitlab", "git")
BACKENDS = ("auto", "utils", "remotes", "pak", "BiocManager")

# -- version constraints -------------------------------------------------------------
_OPS = ("==", "!=", ">=", "<=", ">", "<")
_VERSION = re.compile(r"^\d+([.-]\d+)*$")


def parse_version(text: str) -> Tuple[int, ...]:
    """R package version ("1.2-3") as a comparable tuple (same ordering as R)."""
    text = str(text).strip()
    if not _VERSION.match(text):
        raise ValueError(f"invalid R version {text!r}")
    return tuple(int(p) for p in re.split(r"[.-]", text))


class VersionSpec:
    """An R-compatible version constraint: "2.8.1" (exact) or ">= 2.8, < 3".

    Functions that take a version also accept the text itself.

    Parameters
    ----------
    text : str
        Versions with ``==``, ``!=``, ``>=``, ``<=``, ``>`` or ``<``, separated by commas.

    Raises
    ------
    ValueError
        If the text is not a valid constraint.

    Examples
    --------
    >>> from omopbridge import VersionSpec
    >>> VersionSpec(">= 2.8, < 3").satisfied_by("2.9.1")
    True
    """

    def __init__(self, text: str):
        self.text = str(text).strip()
        self.clauses: List[Tuple[str, Tuple[int, ...], str]] = []
        for part in self.text.split(","):
            part = part.strip()
            if not part:
                continue
            op = next((o for o in _OPS if part.startswith(o)), "==")
            raw = part[len(op):].strip() if part.startswith(op) else part
            try:
                self.clauses.append((op, parse_version(raw), raw))
            except ValueError:
                raise ValueError(f"invalid version constraint {text!r}; use e.g. '2.8.1' or "
                                 "'>= 2.8, < 3'") from None
        if not self.clauses:
            raise ValueError("empty version constraint")

    @property
    def exact(self) -> Optional[str]:
        """The version, if the constraint is one exact version; otherwise None."""
        if len(self.clauses) == 1 and self.clauses[0][0] == "==":
            return self.clauses[0][2]
        return None

    def satisfied_by(self, version: str) -> bool:
        """Whether a version meets the constraint.

        Parameters
        ----------
        version : str

        Returns
        -------
        bool
        """
        v = parse_version(version)
        checks = {"==": lambda a, b: a == b, "!=": lambda a, b: a != b, ">=": lambda a, b: a >= b,
                  "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, "<": lambda a, b: a < b}
        return all(checks[op](v, target) for op, target, _ in self.clauses)

    def r_constraint(self) -> str:
        """The constraint in the syntax remotes::install_version accepts."""
        return ", ".join(f"{op} {raw}" for op, _, raw in self.clauses)

    def __str__(self) -> str:
        return self.r_constraint()

    def __repr__(self) -> str:
        return f"VersionSpec({self.text!r})"


def _spec(version: Union[None, str, VersionSpec]) -> Optional[VersionSpec]:
    if version is None or isinstance(version, VersionSpec):
        return version
    return VersionSpec(version)


# -- redaction ------------------------------------------------------------------------
_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
# Credential variables whose *values* are masked wherever OMOPBridge writes logs, errors or
# reports: the Git hosting tokens R's remotes/pak/gitcreds read (GH_TOKEN is the gh CLI's),
# and libpq's PGPASSWORD (PostgreSQL tests and examples). URL credentials are masked by
# _USERINFO for every scheme. Values shorter than 6 characters are not masked (too likely
# to match ordinary text).
_SECRET_VARS = ("GITHUB_PAT", "GITHUB_TOKEN", "GH_TOKEN", "GITLAB_PAT", "GITLAB_TOKEN",
                "BITBUCKET_PASSWORD", "PGPASSWORD")


def redact(text: str) -> str:
    """Remove URL credentials and known token values from logs and messages."""
    text = _USERINFO.sub(r"\1***@", text)
    for var in _SECRET_VARS:
        value = os.environ.get(var)
        if value and len(value) >= 6:
            text = text.replace(value, "***")
    return text


# -- R subprocesses ---------------------------------------------------------------------
def _encode_kv(data: Dict[str, Any]) -> str:
    lines = []
    for key, value in data.items():
        if isinstance(value, (list, tuple)):
            value = "\n".join(str(v) for v in value)
        lines.append(f"{key}\t{quote('' if value is None else str(value), safe='')}")
    return "\n".join(lines) + "\n"


def _decode_kv(text: str) -> Dict[str, str]:
    out = {}
    for line in text.splitlines():
        if not line.strip() or "\t" not in line:
            continue
        key, _, value = line.partition("\t")
        out[key] = unquote(value)
    return out


def _subprocess_env(r_home: Optional[str]) -> Dict[str, str]:
    """Environment for a child R: drop variables the embedded R exported for itself."""
    keep = {"R_LIBS", "R_LIBS_USER", "R_LIBS_SITE", "R_MAKEVARS_USER", "R_MAKEVARS_SITE",
            "R_ENVIRON", "R_ENVIRON_USER", "R_PROFILE", "R_PROFILE_USER", "R_USER"}
    # R_HOME is deliberately not exported: Rscript is invoked by absolute path and
    # derives its own home, and a mismatched R_HOME makes nested `R CMD` warn.
    return {k: v for k, v in os.environ.items() if not k.startswith("R_") or k in keep}


# -- isolated package probes ----------------------------------------------------------
# A fresh Python process with its own embedded R: loads one package exactly as the caller's
# runtime would (same R installation, Environment and library paths) and reports back. A
# native crash, hang or broken shutdown then affects only this process.
_PROBE_CHILD = r"""
import json, sys
req = json.loads(sys.argv[1])
def emit(kind, d):
    sys.stdout.write("OMB_PROBE " + kind + " " + json.dumps(d, default=str) + "\n")
    sys.stdout.flush()
try:
    import omopbridge as ob
    env = None
    if req["environment"]:
        e = req["environment"]
        env = ob.Environment(path=e["path"], isolated=e["isolated"], r_home=req["r_home"])
    rt = ob.configure(r_home=req["r_home"], environment=env)
    emit("dependencies", rt.dependency_report(req["name"], req["lib_loc"]))
    ob.import_package(req["name"], lib_loc=req["lib_loc"])
    if req["smoke"]:
        ob.r.eval(req["smoke"])
    emit("result", {"ok": True})
except BaseException as exc:
    emit("result", {"ok": False, "type": type(exc).__name__, "message": str(exc)[-4000:],
                    "r_classes": list(getattr(exc, "r_classes", ()))})
"""


def _kill_process_tree(proc: "subprocess.Popen") -> None:
    """Terminate the probe and everything it started (its process group): a JVM, a shell
    command or a helper process must not outlive a timed-out or hung probe."""
    import signal
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)         # the group outlives its leader's exit
        except (ProcessLookupError, PermissionError):
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def _signal_name(code: Optional[int]) -> Optional[str]:
    if code is None or code >= 0:
        return None
    import signal
    try:
        return signal.Signals(-code).name
    except ValueError:
        return f"signal {-code}"


def _probe_package(name: str, *, lib_loc: Optional[Sequence[str]] = None, r_home: Optional[str] = None,
                   environment: Optional["Environment"] = None, smoke: Optional[str] = None,
                   timeout: float = 300.0, shutdown_timeout: float = 30.0) -> Dict[str, Any]:
    """Load ``name`` (and run the optional R ``smoke`` expression) in a fresh, isolated
    OMOPBridge process and classify what happened.

    ``outcome``: ``ok``, ``error`` (ordinary R/Python error), ``crashed`` (killed by a
    signal), ``timeout`` (no result within ``timeout`` seconds) or ``shutdown_hang`` (the
    result arrived but the process did not exit within ``shutdown_timeout``). Fresh
    processes only (never a fork of an initialised R); stdin is closed, so an R prompt cannot
    wait for input; the working directory is a temporary folder, so crash reports written
    there (e.g. JVM ``hs_err_pid*.log``) are summarised and then removed with it. Output is
    redacted."""
    import json
    import sys
    import threading
    import time
    req = {"name": name, "lib_loc": [os.fspath(p) for p in lib_loc] if lib_loc else None,
           "r_home": r_home, "smoke": smoke,
           "environment": None if environment is None else
           {"path": str(environment.path), "isolated": environment.isolated}}
    with tempfile.TemporaryDirectory(prefix="omopbridge-probe-") as tmp:
        started = time.monotonic()
        proc = subprocess.Popen([sys.executable, "-c", _PROBE_CHILD, json.dumps(req)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, cwd=tmp,
                                env=_subprocess_env(r_home),
                                start_new_session=os.name == "posix")   # own process group

        messages: Dict[str, Any] = {}
        got_result = threading.Event()
        err_lines: List[str] = []

        def read_out() -> None:
            for line in proc.stdout:                       # type: ignore[union-attr]
                if line.startswith("OMB_PROBE "):
                    kind, _, payload = line[len("OMB_PROBE "):].partition(" ")
                    try:
                        messages[kind] = json.loads(payload)
                    except ValueError:
                        continue
                    if kind == "result":
                        got_result.set()

        def read_err() -> None:
            for line in proc.stderr:                       # type: ignore[union-attr]
                err_lines.append(line)
                del err_lines[:-200]

        def drain(read: Any, stream: Any) -> None:
            with stream:             # closed by its only reader: closing it elsewhere could block
                read()

        readers = [(threading.Thread(target=drain, args=(read, stream), daemon=True), stream)
                   for read, stream in ((read_out, proc.stdout), (read_err, proc.stderr))]
        outcome = None
        try:
            for t, _ in readers:
                t.start()
            deadline = started + timeout
            while not got_result.is_set() and proc.poll() is None and time.monotonic() < deadline:
                got_result.wait(0.05)
            if got_result.is_set():
                try:
                    proc.wait(timeout=shutdown_timeout)
                except subprocess.TimeoutExpired:
                    outcome = "shutdown_hang"
            elif proc.poll() is None:
                outcome = "timeout"
        finally:                     # also on an unexpected error or Ctrl-C
            _kill_process_tree(proc)
            for t, stream in readers:
                if t.ident is None:  # never started, so nothing else will close it
                    stream.close()
                else:
                    t.join(timeout=5)
        reports = []
        for f in sorted(Path(tmp).glob("hs_err_pid*.log")):
            head = [l.strip() for l in f.read_text(errors="replace").splitlines()[:12] if l.startswith("#")]
            reports.append(redact(f"{f.name}: " + " | ".join(h.lstrip("# ") for h in head if h.strip("# "))))
    result = messages.get("result")
    code = proc.returncode
    if outcome is None:
        if result is not None and result.get("ok") and code == 0:
            outcome = "ok"
        elif code is not None and code < 0 and not (result or {}).get("ok"):
            outcome = "crashed"
        elif result is not None and result.get("ok"):
            outcome = "ok" if code == 0 else "error"     # loaded, but exited abnormally
        else:
            outcome = "error"
    return {"package": name, "outcome": outcome, "result": result,
            "dependencies": messages.get("dependencies"),
            "exit_code": None if outcome in ("timeout", "shutdown_hang") else code,
            "signal": _signal_name(code) if outcome == "crashed" else None,
            "seconds": round(time.monotonic() - started, 2),
            "stderr_tail": redact("".join(err_lines))[-2000:], "crash_reports": reports,
            "smoke": smoke}


_KV_R = r"""
# R packages installed without an Environment (the managed library, ADR 0015) are visible here
# too, last, so tools installed there (renv, remotes, pak) work for installation and lockfiles
local({
  home <- Sys.getenv("OMB_HOME")
  lib <- file.path(home, "library", sprintf("R-%s.%s-%s", R.version$major,
                                             sub("[.].*$", "", R.version$minor), R.version$arch))
  if (nzchar(home) && dir.exists(lib)) .libPaths(c(.libPaths(), lib))
})
.omb_kv_out <- function(x) {
  vals <- vapply(x, function(v) utils::URLencode(enc2utf8(paste(as.character(v), collapse = "\n")),
                                                  reserved = TRUE), "")
  paste0(names(x), "\t", vals)
}
"""

_INFO_R = _KV_R + r"""
tools <- c("remotes", "pak", "BiocManager", "renv", "bit64", "pkgbuild")
ver <- function(p) { d <- suppressWarnings(utils::packageDescription(p)); if (is.list(d)) d$Version else "" }
info <- list(
  version = paste(R.version$major, R.version$minor, sep = "."),
  version_string = R.version.string,
  platform = R.version$platform,
  home = normalizePath(R.home()),
  system_library = normalizePath(.Library),
  site_libraries = .Library.site,
  lib_paths = .libPaths(),
  user_library = Sys.getenv("R_LIBS_USER"))
for (t in tools) info[[paste0("tool_", t)]] <- ver(t)
cat(.omb_kv_out(info), sep = "\n")
"""


@dataclass(frozen=True)
class RInstallation:
    """An R installation discovered on disk (queried in a subprocess, not embedded).

    You get these from ``find_r_installations`` and similar functions.

    Attributes
    ----------
    home : str
        R's home folder.
    version, platform : str
    rscript : str
        Its ``Rscript`` program.
    system_library : str
        The library holding R's own packages.
    lib_paths : tuple of str
        Where R looks for packages by default.
    user_library : str
        The user's own library, or ``""``.
    tools : dict of str to str
        Related tools and packages found, such as installers.
    """

    home: str
    version: str
    platform: str
    rscript: str
    system_library: str
    lib_paths: Tuple[str, ...] = ()
    user_library: str = ""
    tools: Dict[str, str] = field(default_factory=dict, compare=False, hash=False)

    @property
    def minor(self) -> str:
        """The version without its last part, e.g. ``'4.5'``."""
        return ".".join(self.version.split(".")[:2])

    @property
    def arch(self) -> str:
        """The processor type, e.g. ``'aarch64'``."""
        return self.platform.split("-")[0]

    @property
    def compatible_with_python(self) -> bool:
        """True if this R and this Python are for the same processor type."""
        return _same_arch(self.arch, platform.machine())

    def to_dict(self) -> Dict[str, Any]:
        """All of this as a dictionary. Paths can include your home folder."""
        out = asdict(self)
        out.update(minor=self.minor, arch=self.arch,
                   compatible_with_python=self.compatible_with_python)
        return out


def _same_arch(r_arch: str, py_machine: str) -> bool:
    canon = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64", "amd64": "x86_64",
             "i386": "x86", "i686": "x86", "x86": "x86"}
    return canon.get(r_arch.lower(), r_arch.lower()) == canon.get(py_machine.lower(), py_machine.lower())


def _rscript_for(home: Path) -> Optional[Path]:
    for rel in ("bin/Rscript", "bin/Rscript.exe", "bin/x64/Rscript.exe"):
        candidate = home / rel
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def run_rscript(r_home: Optional[str], args: Sequence[str], *, timeout: float = 120.0,
                code: Optional[str] = None,
                env: Optional[Dict[str, Optional[str]]] = None,
                merge_output: bool = False) -> subprocess.CompletedProcess:
    """Run Rscript from ``r_home`` (or PATH) without user/site profiles. ``merge_output`` sends
    stderr into stdout so that an installation log keeps R's lines in the order they were written."""
    if r_home:
        rscript = _rscript_for(Path(r_home))
        if rscript is None:
            raise RuntimeSelectionError(f"no Rscript executable under R home {r_home!r}")
        exe = str(rscript)
    else:
        exe = shutil.which("Rscript") or ""
        if not exe:
            raise RuntimeSelectionError("Rscript not found on PATH; install R or pass r_home=")
    cmd = [exe, "--no-init-file", "--no-site-file"]
    cmd += ["-e", code] if code is not None else []
    cmd += list(args)
    child = _subprocess_env(r_home)
    child["OMB_HOME"] = str(_omopbridge_home())
    for key, value in (env or {}).items():
        if value is None:
            child.pop(key, None)
        else:
            child[key] = value
    if merge_output:
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              timeout=timeout, env=child)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=child)


@functools.lru_cache(maxsize=None)
def _query_installation(home: str) -> RInstallation:
    path = Path(home)
    if not path.is_dir() or _rscript_for(path) is None:
        raise RuntimeSelectionError(f"{home!r} is not an R installation (expected bin/Rscript under "
                                    "R_HOME; find it with `R RHOME`)")
    try:
        out = run_rscript(home, [], code=_INFO_R, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeSelectionError(f"R at {home!r} could not be started: {exc}") from exc
    if out.returncode != 0:
        raise RuntimeSelectionError(f"R at {home!r} failed to start: {redact(out.stderr.strip()[-500:])}")
    info = _decode_kv(out.stdout)
    if os.path.realpath(info["home"]) != os.path.realpath(home):
        # e.g. a copied or linked folder whose Rscript runs another R: never use that R in its place
        raise RuntimeSelectionError(f"{home!r} is not a complete R installation: its Rscript runs the R "
                                    f"at {info['home']!r}. Select that R, or reinstall R at {home!r}.")
    tools = {k[5:]: v for k, v in info.items() if k.startswith("tool_") and v}
    return RInstallation(home=info["home"], version=info["version"], platform=info["platform"],
                         rscript=str(_rscript_for(path)), system_library=info["system_library"],
                         lib_paths=tuple(p for p in info.get("lib_paths", "").split("\n") if p),
                         user_library=info.get("user_library", ""), tools=tools)


def r_installation(r_home: PathLike) -> RInstallation:
    """Describe the R installation at ``r_home`` (validated by starting it).

    Parameters
    ----------
    r_home : str or path

    Returns
    -------
    RInstallation

    Raises
    ------
    RuntimeSelectionError
        If there is no working R there.
    """
    return _query_installation(os.path.realpath(os.fspath(r_home)))


def default_r_home() -> Optional[str]:
    """R_HOME if set, else ``R RHOME`` of the R on PATH.

    An R_HOME that is set is returned even if it is not an R installation, so the caller reports it:
    another R is never substituted for the one the environment names."""
    home = os.environ.get("R_HOME")
    if home:
        return home
    exe = shutil.which("R")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "RHOME"], capture_output=True, text=True, timeout=30,
                             env=_subprocess_env(None))
    except (OSError, subprocess.TimeoutExpired):
        return None
    home = out.stdout.strip()
    return home if out.returncode == 0 and home else None


def find_r_installations() -> List[RInstallation]:
    """Discover R installations: R_HOME/PATH first, then standard locations.

    Each is started briefly, in a separate process, to check it. R installations that do not work are
    left out.

    Returns
    -------
    list of RInstallation

    Examples
    --------
    >>> from omopbridge import find_r_installations
    >>> [(i.version, i.compatible_with_python) for i in find_r_installations()]  # doctest: +SKIP
    """
    candidates: List[str] = []
    default = default_r_home()
    if default:
        candidates.append(default)
    patterns = ["/Library/Frameworks/R.framework/Versions/*/Resources", "/opt/R/*/lib/R",
                "/opt/R/*/lib64/R", "/usr/lib/R", "/usr/lib64/R", "/usr/local/lib/R",
                "/opt/homebrew/Cellar/r/*/lib/R", "/usr/local/Cellar/r/*/lib/R",
                "C:/Program Files/R/R-*"]
    for pattern in patterns:
        candidates.extend(sorted(glob.glob(pattern), reverse=True))
    seen, found = set(), []
    for home in candidates:
        real = os.path.realpath(home)
        if real in seen or _rscript_for(Path(real)) is None:
            continue
        seen.add(real)
        try:
            found.append(r_installation(real))
        except RuntimeSelectionError:
            continue
    return found


def select_r(r_home: Optional[PathLike] = None,
             r_version: Union[None, str, VersionSpec] = None) -> Optional[RInstallation]:
    """Validate an explicit R selection before the embedded runtime starts.

    Most people need ``configure``, which calls this and then starts R.

    Parameters
    ----------
    r_home : str or path, optional
    r_version : str or VersionSpec, optional

    Returns
    -------
    RInstallation or None
        None when nothing was requested (rpy2's default discovery applies).

    Raises
    ------
    RuntimeSelectionError
        If no suitable R is found, or it does not match this Python's processor type.
    """
    spec = _spec(r_version)
    if r_home is None and spec is None:
        return None
    if r_home is not None:
        inst = r_installation(r_home)
        if spec and not spec.satisfied_by(inst.version):
            raise RuntimeSelectionError(f"R at {inst.home} is version {inst.version}, which does "
                                        f"not satisfy r_version {spec}")
        if not inst.compatible_with_python:
            raise RuntimeSelectionError(
                f"R at {inst.home} is built for {inst.arch} but Python runs on "
                f"{platform.machine()}; rpy2 cannot load it. Use a matching R or Python.")
        return inst
    found = find_r_installations()
    for inst in found:
        if spec.satisfied_by(inst.version) and inst.compatible_with_python:
            return inst
    listing = ", ".join(f"{i.version} ({i.arch}) at {i.home}" for i in found) or "none"
    raise RuntimeSelectionError(f"no installed R satisfies r_version {spec} for "
                                f"{platform.machine()} Python. Found: {listing}")


_BUILD_TOOLS_R = r"""
d <- tempfile("omb-build"); dir.create(d); f <- file.path(d, "probe.c")
writeLines("void omb_probe(int *x) { *x = 1; }", f)
out <- suppressWarnings(system2(file.path(R.home("bin"), "R"), c("CMD", "SHLIB", shQuote(f)),
                                stdout = TRUE, stderr = TRUE))
ok <- file.exists(file.path(d, paste0("probe", .Platform$dynlib.ext)))
cat(if (ok) "ok" else "fail", out, sep = "\n")
"""


@functools.lru_cache(maxsize=None)
def check_build_tools(r_home: Optional[str] = None) -> Tuple[bool, str]:
    """Compile *and link* a tiny shared object with R (as pkgbuild/pak do).

    Pure-R packages install without build tools; packages with compiled code, and
    pak's source builds, need this to succeed. Returns (ok, compiler output).
    """
    try:
        out = run_rscript(r_home or default_r_home(), [], code=_BUILD_TOOLS_R, timeout=180)
    except (OSError, subprocess.TimeoutExpired, RuntimeSelectionError) as exc:
        return False, str(exc)
    lines = out.stdout.strip().splitlines()
    return bool(lines) and lines[0] == "ok", "\n".join(lines[1:])[-1500:]


# -- package metadata on disk ------------------------------------------------------------
def _parse_dcf(text: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    key = None
    for line in text.splitlines():
        if line[:1] in (" ", "\t") and key:
            fields[key] += "\n" + line.strip()
        elif ":" in line:
            key, _, value = line.partition(":")
            key = key.strip()
            fields[key] = value.strip()
    return fields


def read_description(path: PathLike) -> Optional[Dict[str, str]]:
    """DESCRIPTION fields of an installed package dir, source dir or .tar.gz archive."""
    p = Path(path)
    if p.is_dir():
        d = p / "DESCRIPTION"
        return _parse_dcf(d.read_text(encoding="utf-8", errors="replace")) if d.is_file() else None
    if p.is_file() and tarfile.is_tarfile(p):
        with tarfile.open(p) as tar:
            for member in tar.getmembers():
                parts = member.name.split("/")
                if len(parts) == 2 and parts[1] == "DESCRIPTION" and member.isfile():
                    data = tar.extractfile(member)
                    return _parse_dcf(data.read().decode("utf-8", "replace")) if data else None
    return None


def installed_packages(library: PathLike) -> Dict[str, str]:
    """{package: version} for a library directory (read from disk, no R needed)."""
    lib = Path(library)
    out = {}
    if lib.is_dir():
        for d in sorted(lib.iterdir()):
            desc = read_description(d) if d.is_dir() else None
            if desc and "Package" in desc and "Version" in desc:
                out[desc["Package"]] = desc["Version"]
    return out


# -- provenance ---------------------------------------------------------------------------
PROVENANCE_FILE = ".omopbridge-provenance.json"  # R ignores library entries without DESCRIPTION
_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")


def _is_sha(ref: str) -> bool:
    return bool(_SHA.match(ref))


def content_hash(path: PathLike) -> str:
    """sha256 of an archive, or of a source tree (relative paths + file hashes; .git skipped)."""
    import hashlib
    p = Path(path)
    if p.is_file():
        return hashlib.sha256(p.read_bytes()).hexdigest()
    h = hashlib.sha256()
    for f in sorted(x for x in p.rglob("*") if x.is_file() and ".git" not in x.relative_to(p).parts):
        h.update(f.relative_to(p).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def read_provenance(library: PathLike) -> Dict[str, Dict[str, Any]]:
    """Installation records OMOPBridge wrote for a library ({} when there are none)."""
    import json
    f = Path(library) / PROVENANCE_FILE
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    except ValueError:
        return {}


def write_provenance(library: PathLike, entries: Dict[str, Dict[str, Any]]) -> None:
    import datetime
    import json
    data = read_provenance(library)
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    for name, entry in entries.items():
        data[name] = {**entry, "recorded_at": stamp}
    text = redact(json.dumps(data, indent=2, sort_keys=True))
    (Path(library) / PROVENANCE_FILE).write_text(text, encoding="utf-8")


def _norm_url(url: Optional[str]) -> str:
    u = (url or "").strip().rstrip("/")
    return u[:-4] if u.endswith(".git") else u


def _origin(desc: Dict[str, str], record: Optional[Dict[str, Any]] = None) -> str:
    rtype = desc.get("RemoteType")
    if rtype:
        where = desc.get("RemoteUrl") or "/".join(
            x for x in (desc.get("RemoteUsername"), desc.get("RemoteRepo")) if x)
        return redact(f"{rtype} {where} @ {(desc.get('RemoteSha') or '?')[:12]}")
    if record:
        return f"{record.get('source')} ({record.get('path') or ', '.join(record.get('repos', []))})"
    return f"repository {desc['Repository']}" if desc.get("Repository") else "an unrecorded source"


def package_provenance(path: PathLike, desc: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Where an installed package came from, as far as it can be established.

    ``kind`` is ``git`` (Remote* fields with a commit), ``repository`` (DESCRIPTION
    Repository, e.g. CRAN), ``bioconductor``, ``base`` (ships with R), ``recorded``
    (only OMOPBridge's installation record knows) or ``unknown``.
    """
    p = Path(path)
    desc = desc if desc is not None else (read_description(p) or {})
    record = read_provenance(p.parent).get(desc.get("Package", p.name))
    remote = {k[6:].lower(): redact(v) for k, v in desc.items()
              if k.startswith("Remote") and k not in ("RemotePkgRef",) and v}
    if desc.get("Priority") == "base":
        kind = "base"
    elif desc.get("RemoteSha") and (desc.get("RemoteType") or "").lower() in (
            "github", "gitlab", "git", "xgit", "git2r", "bitbucket"):
        kind = "git"
    elif desc.get("biocViews") and desc.get("git_last_commit"):
        kind = "bioconductor"
    elif desc.get("Repository"):
        kind = "repository"
    elif record:
        kind = "recorded"
    else:
        kind = "unknown"
    return {"kind": kind, "repository": desc.get("Repository"), "remote": remote or None,
            "built": desc.get("Built"), "packaged": desc.get("Packaged"),
            "record": record, "source": "reflection"}


def provenance_mismatch(desc: Dict[str, str], *, source: Optional[str] = None,
                        repository: Optional[str] = None, ref: Optional[str] = None,
                        path: Optional[PathLike] = None,
                        record: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Why an installed copy does not match an explicitly requested origin (None if it does).

    Version numbers alone never establish identity: a Git request must match the
    host repository and commit, and a local request must match the recorded
    content hash of the same source.
    """
    if source is None:
        return None
    rtype = (desc.get("RemoteType") or "").lower()
    sha = (desc.get("RemoteSha") or "").lower()
    if source in GIT_SOURCES:
        types = {"github": ("github",), "gitlab": ("gitlab",), "git": ("git", "xgit", "git2r")}[source]
        if rtype not in types:
            return f"{source} source {redact(repository or '')} (installed copy: {_origin(desc, record)})"
        if repository:
            if source == "git":
                if _norm_url(desc.get("RemoteUrl")) != _norm_url(repository):
                    return f"repository {redact(repository)} (installed copy: {_origin(desc, record)})"
            else:
                want = [x.lower() for x in repository.strip("/").split("/")[:2]]
                have = [(desc.get("RemoteUsername") or "").lower(), (desc.get("RemoteRepo") or "").lower()]
                if want != have:
                    return f"repository {repository} (installed copy: {_origin(desc, record)})"
        if ref:
            if _is_sha(ref):
                if not sha.startswith(ref.lower()):
                    return f"commit {ref} (installed copy is at {sha[:12] or 'an unknown commit'})"
            elif ref != desc.get("RemoteRef"):
                return f"ref {ref!r} (installed copy: ref {desc.get('RemoteRef')!r} at {sha[:12]})"
        return None
    if source == "local" and path is not None:
        src = read_description(path) or {}
        if src.get("Version") != desc.get("Version"):
            return f"version {src.get('Version')} from {path}"
        if not record or record.get("source") != "local" or not record.get("sha256"):
            return f"local source {path} (installed copy: {_origin(desc, record)}; contents unverifiable)"
        if record["sha256"] != content_hash(path):
            return (f"the contents of {path} (they differ from the source the installed copy was "
                    f"built from: {record.get('path')})")
        return None
    if source == "r-universe" and repository:
        host = repository if "://" in repository else f"{repository}.r-universe.dev"
        repo_field = desc.get("Repository") or ""
        if host.split("://")[-1].rstrip("/") not in repo_field:
            return f"r-universe {repository} (installed copy: {_origin(desc, record)})"
    return None


# -- installation ---------------------------------------------------------------------
_INSTALL_R = _KV_R + r"""
local({
  `%or%` <- function(a, b) if (is.null(a) || !length(a) || is.na(a[1L]) || !nzchar(a[1L])) b else a
  args <- commandArgs(trailingOnly = TRUE)
  lines <- readLines(args[[1L]], encoding = "UTF-8", warn = FALSE)
  lines <- lines[nzchar(lines)]
  req <- stats::setNames(lapply(sub("^[^\t]*\t?", "", lines), function(v) {
    v <- utils::URLdecode(v); Encoding(v) <- "UTF-8"; v }), sub("\t.*$", "", lines))
  seen <- character()
  result <- tryCatch(withCallingHandlers({
    name <- req$name; source <- req$source
    dir.create(req$lib, recursive = TRUE, showWarnings = FALSE)
    lib <- normalizePath(req$lib, mustWork = TRUE)
    protected <- unique(normalizePath(c(.Library, .Library.site, R.home("library")), mustWork = FALSE))
    if (lib %in% protected)
      stop("refusing to install into the R system library '", lib,
           "'; use an isolated library (lib=... or an Environment)")
    if (file.access(lib, 2L) != 0L) stop("library '", lib, "' is not writable")
    # installer tools (remotes, pak, BiocManager) may also be in the target library itself
    tool_libs <- unique(c(.libPaths(), lib))
    has <- function(p) nzchar(system.file(package = p, lib.loc = tool_libs))
    repos <- strsplit(req$repos %or% "", "\n", fixed = TRUE)[[1L]]
    repos <- repos[nzchar(repos)]
    if (!length(repos)) repos <- c(CRAN = "https://cloud.r-project.org")
    options(repos = repos)
    # R's standard identification: package managers (Posit) serve a ready-built package only when it
    # matches this R version and platform, and the source otherwise
    options(HTTPUserAgent = sprintf("R/%s R (%s)", getRversion(),
                                    paste(getRversion(), R.version["platform"], R.version["arch"], R.version["os"])))
    type <- req$type %or% getOption("pkgType")
    deps <- if (identical(req$dependencies, "TRUE")) NA else FALSE
    isolated <- identical(req$isolated, "TRUE")
    search <- if (isolated) unique(c(lib, .Library.site, .Library)) else unique(c(lib, tool_libs))
    version <- req$version %or% ""
    versioned <- nzchar(version)
    anonymous <- identical(req$auth, "none")
    if (anonymous) Sys.unsetenv(c("GITHUB_PAT", "GITHUB_TOKEN", "GH_TOKEN", "GITLAB_PAT", "GITLAB_TOKEN"))
    git_args <- function(host) {
      a <- list(git_ref(), host = host, lib = lib, upgrade = "never", dependencies = deps,
                quiet = FALSE, repos = repos, type = type, force = TRUE)
      if (anonymous) a["auth_token"] <- list(NULL)
      a
    }
    snapshot <- function() {
      ip <- utils::installed.packages(lib.loc = lib, noCache = TRUE)
      stats::setNames(ip[, "Version"], ip[, "Package"])
    }
    local_missing <- function() {
      path <- req$path
      dfile <- if (dir.exists(path)) file.path(path, "DESCRIPTION") else {
        tmp <- tempfile(); utils::untar(path, exdir = tmp)
        list.files(tmp, pattern = "^DESCRIPTION$", recursive = TRUE, full.names = TRUE)[1L]
      }
      d <- read.dcf(dfile)
      fields <- intersect(c("Depends", "Imports", "LinkingTo"), colnames(d))
      pk <- unlist(lapply(d[1L, fields], function(f) trimws(sub("\\(.*$", "", strsplit(f, ",")[[1L]]))))
      pk <- setdiff(pk[nzchar(pk) & !is.na(pk)],
                    c("R", rownames(utils::installed.packages(lib.loc = .Library, priority = "base"))))
      pk[!vapply(pk, function(p) nzchar(system.file(package = p, lib.loc = search)), logical(1))]
    }
    need <- function(cands, why) {
      for (cand in cands) if (identical(cand, "utils") || has(cand)) return(cand)
      stop(why)
    }
    backend <- req$backend %or% "auto"
    if (!identical(backend, "auto")) {
      if (!identical(backend, "utils") && !has(backend))
        stop(sprintf("backend '%s' is not installed in R; install.packages('%s') or use backend='auto'",
                     backend, backend))
      if (identical(backend, "utils") && identical(source, "local") && isTRUE(is.na(deps))) {
        miss <- local_missing()
        if (length(miss)) stop("missing dependencies: ", paste(miss, collapse = ", "),
          ". backend='utils' cannot resolve dependencies for local sources; install them first ",
          "or use backend='auto' with repos= so remotes/pak can")
      }
    } else {
      backend <- switch(source,
        cran = , repository = , `r-universe` = if (versioned) need(c("remotes", "pak"),
          "installing a specific version needs the 'remotes' or 'pak' R package: install.packages('remotes')") else "utils",
        github = , gitlab = , git = need(c("remotes", "pak"),
          "Git installs need the 'remotes' or 'pak' R package: install.packages('remotes')"),
        bioconductor = need(c("BiocManager", "pak"),
          "Bioconductor installs need 'BiocManager' or 'pak': install.packages('BiocManager')"),
        local = {
          miss <- if (isTRUE(is.na(deps))) local_missing() else character()
          if (!length(miss)) "utils" else need(c("remotes", "pak"), paste0(
            "missing dependencies: ", paste(miss, collapse = ", "),
            ". Install them first, or install the 'remotes' R package to resolve them"))
        },
        stop("unknown source '", source, "'"))
    }
    if (!identical(backend, "utils")) loadNamespace(backend, lib.loc = tool_libs)
    .libPaths(search)
    before <- snapshot()
    git_ref <- function() paste0(req$repository,
      if (nzchar(req$subdir %or% "")) paste0("/", req$subdir) else "",
      if (nzchar(req$ref %or% "")) paste0("@", req$ref) else "")
    switch(backend,
      utils = if (identical(source, "local")) {
        utils::install.packages(req$path, lib = lib, repos = NULL, type = "source", quiet = FALSE)
      } else {
        utils::install.packages(name, lib = lib, repos = repos, type = type, dependencies = deps, quiet = FALSE)
      },
      remotes = switch(source,
        cran = , repository = , `r-universe` = remotes::install_version(name,
          version = if (versioned) version else NULL, repos = repos, type = "source", lib = lib,
          upgrade = "never", dependencies = deps, quiet = FALSE, force = TRUE),
        github = do.call(remotes::install_github, git_args(req$host %or% "api.github.com")),
        gitlab = do.call(remotes::install_gitlab, git_args(req$host %or% "gitlab.com")),
        git = remotes::install_git(req$repository, ref = if (nzchar(req$ref %or% "")) req$ref else NULL,
          subdir = if (nzchar(req$subdir %or% "")) req$subdir else NULL, lib = lib, upgrade = "never",
          dependencies = deps, quiet = FALSE, repos = repos, type = type, force = TRUE),
        local = remotes::install_local(req$path, lib = lib, upgrade = "never", dependencies = deps,
          quiet = FALSE, repos = repos, type = type, force = TRUE),
        bioconductor = remotes::install_bioc(name, lib = lib, upgrade = "never", dependencies = deps,
          quiet = FALSE, force = TRUE)),
      pak = {
        ref <- switch(source,
          cran = , repository = , `r-universe` = if (versioned)
            paste0(name, "@", gsub("\\s+|==", "", version)) else name,
          github = paste0("github::", git_ref()), gitlab = paste0("gitlab::", git_ref()),
          git = paste0("git::", req$repository, if (nzchar(req$ref %or% "")) paste0("@", req$ref) else ""),
          local = paste0("local::", req$path), bioconductor = paste0("bioc::", name))
        pak::pkg_install(ref, lib = lib, upgrade = FALSE, ask = FALSE, dependencies = deps)
      },
      BiocManager = BiocManager::install(name, lib = lib, update = FALSE, ask = FALSE,
                                         dependencies = deps, quiet = FALSE),
      stop("unknown backend '", backend, "'"))
    failed <- grep("non-zero exit status|cannot open URL|is not available", seen, value = TRUE)
    if (length(failed)) stop(paste(unique(failed), collapse = "\n"))
    after <- snapshot()
    if (!(name %in% names(after)))
      stop("'", name, "' was not installed into ", lib,
           if (length(seen)) paste0(":\n", paste(unique(seen), collapse = "\n")) else "")
    d <- utils::packageDescription(name, lib.loc = lib, fields = c("Version", "RemoteType",
      "RemoteRef", "RemoteSha", "RemoteRepo", "RemoteUsername", "RemoteHost", "RemoteUrl", "Repository"))
    added <- setdiff(names(after), names(before))
    common <- intersect(names(after), names(before))
    changed <- common[after[common] != before[common]]
    list(status = "ok", backend = backend, library = lib, version = d$Version,
         remote_type = d$RemoteType %or% "", remote_ref = d$RemoteRef %or% "",
         remote_sha = d$RemoteSha %or% "", remote_host = d$RemoteHost %or% "",
         remote_url = d$RemoteUrl %or% "",
         repository = d$Repository %or% "",
         added = paste0(added, "=", after[added]),
         changed = paste0(changed, "=", before[changed], "->", after[changed]))
  }, warning = function(w) {
    seen <<- c(seen, conditionMessage(w))
    invokeRestart("muffleWarning")
  }), error = function(e) list(status = "error", message = conditionMessage(e)))
  result$warnings <- unique(seen)
  writeLines(.omb_kv_out(result), args[[2L]], useBytes = TRUE)
})
"""


@dataclass
class InstallResult:
    """Outcome of an explicit installation (JSON-compatible via ``to_dict``).

    Attributes
    ----------
    package, version, library, source : str
    status : str
        ``"installed"`` or ``"already-installed"``.
    backend : str
        The R tool that installed it, e.g. ``"remotes"``.
    r_home : str
    remote : dict
        Where it came from, e.g. the Git commit.
    added : dict
        Packages newly installed, with their versions.
    changed : dict
        Packages whose version changed, as ``(old, new)``.
    warnings : list of str
    log : str
        The end of R's output, redacted.
    """

    package: str
    version: str
    library: str
    source: str
    status: str                      # "installed" or "already-installed"
    backend: str = ""
    r_home: str = ""
    remote: Dict[str, str] = field(default_factory=dict)
    added: Dict[str, str] = field(default_factory=dict)
    changed: Dict[str, Tuple[str, str]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    log: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """All of this as a dictionary."""
        return asdict(self)


def _pairs(text: str) -> Dict[str, str]:
    out = {}
    for line in text.split("\n"):
        if "=" in line:
            k, _, v = line.partition("=")
            out[k] = v
    return out


def _resolve_source(source: Optional[str], path: Optional[PathLike], repos: Any) -> str:
    if source is None:
        source = "local" if path is not None else ("repository" if repos else "cran")
    source = {"bioc": "bioconductor", "runiverse": "r-universe", "universe": "r-universe",
              "archive": "local", "path": "local"}.get(source.lower(), source.lower())
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}")
    return source


def _repos_list(repos: Any) -> List[str]:
    if repos is None:
        return []
    if isinstance(repos, str):
        return [repos]
    if isinstance(repos, dict):
        return list(repos.values())
    return [str(r) for r in repos]


def _active_environment() -> Optional["Environment"]:
    from . import runtime
    rt = runtime._RUNTIME
    return getattr(rt, "environment", None) if rt is not None else None


def _target_library(lib: Optional[PathLike], environment: Optional["Environment"]) -> Path:
    if lib is not None:
        return Path(lib).expanduser().absolute()
    if environment is None:
        from . import runtime
        rt = runtime._RUNTIME
        environment = getattr(rt, "environment", None) if rt is not None else None
    if environment is not None:
        return environment.library
    raise PackageInstallError(
        "installation needs an explicit target library: pass lib='/path/to/library' or "
        "environment=Environment('name'). OMOPBridge never installs into R's default libraries "
        "implicitly.")


def _omopbridge_home() -> Path:
    return Path(os.environ.get("OMOPBRIDGE_HOME", "~/.omopbridge")).expanduser()


def _managed_library(inst: "RInstallation") -> Path:
    """The default library for packages installed without an Environment: one per R minor
    version and architecture, under ``$OMOPBRIDGE_HOME`` (``~/.omopbridge``). Imports find it
    when no Environment is active; R's own libraries always come first."""
    return _omopbridge_home() / "library" / f"R-{inst.minor}-{inst.arch}"


# Linux releases for which Posit Package Manager builds CRAN packages, by /etc/os-release
_POSIT_LINUX = {"ubuntu": {"focal", "jammy", "noble"}, "debian": {"bullseye", "bookworm"}}
POSIT_CRAN = "https://packagemanager.posit.co/cran/__linux__/{release}/latest"


def _posit_linux_repository(os_release: str = "/etc/os-release") -> Optional[str]:
    """Posit Package Manager's CRAN repository for this Linux release, or None where it has none
    (other systems and releases keep CRAN). Posit serves a ready-built package when one matches
    the R version and platform the installer reports, and the source otherwise."""
    if platform.system() != "Linux":
        return None
    try:
        fields = dict(line.rstrip("\n").split("=", 1) for line in open(os_release, encoding="utf-8")
                      if "=" in line)
    except OSError:
        return None
    clean = {k: v.strip('"') for k, v in fields.items()}
    release = clean.get("VERSION_CODENAME", "")
    for family in [clean.get("ID", "")] + clean.get("ID_LIKE", "").split():
        if release in _POSIT_LINUX.get(family, ()):
            return POSIT_CRAN.format(release=release)
    family = {clean.get("ID", "")} | set(clean.get("ID_LIKE", "").split())
    major = clean.get("VERSION_ID", "").split(".")[0]
    if family & {"rhel", "centos"} and clean.get("ID") != "fedora" and major in ("8", "9"):
        return POSIT_CRAN.format(release=f"rhel{major}")
    return None


def _found_on_search_path(name: str, inst: "RInstallation", spec: Optional["VersionSpec"],
                          extra: Sequence[Path]) -> Optional[Tuple[Path, Dict[str, str]]]:
    """The first installed copy of ``name`` that R's default library path (or ``extra``) holds,
    if it satisfies ``spec``; None when there is none, or the first copy does not satisfy it."""
    for lib in [*inst.lib_paths, *map(str, extra)]:
        desc = read_description(Path(lib) / name)
        if desc and desc.get("Package") == name:
            return (Path(lib), desc) if spec is None or spec.satisfied_by(desc.get("Version", "0")) else None
    return None


def _runtime_r_home() -> Optional[str]:
    from . import runtime
    rt = runtime._RUNTIME
    return rt.r_home if rt is not None else None


def install_package(name: Optional[str] = None, *, source: Optional[str] = None,
                    version: Union[None, str, VersionSpec] = None,
                    repository: Optional[str] = None, ref: Optional[str] = None,
                    path: Optional[PathLike] = None, subdir: Optional[str] = None,
                    repos: Any = None, host: Optional[str] = None,
                    lib: Optional[PathLike] = None, environment: Optional["Environment"] = None,
                    backend: str = "auto", dependencies: bool = True, update: bool = False,
                    isolated: Optional[bool] = None, r_home: Optional[PathLike] = None,
                    auth: str = "auto", timeout: float = 3600.0) -> InstallResult:
    """Explicitly install an R package into an isolated library, in a separate R process.

    Without ``lib`` or ``environment`` (and no active Environment), the package goes into
    OMOPBridge's managed library, ``$OMOPBRIDGE_HOME/library`` (``~/.omopbridge/library``), which
    imports then find; a package R can already load in a suitable version is not installed again.
    An existing copy in the target library is only replaced with ``update=True``;
    dependencies already present are never upgraded. System libraries are refused.

    On supported Linux releases (Ubuntu, Debian, Red Hat-family), when no repository is given,
    packages come from Posit Package Manager, which has ready-built copies for the R version and
    platform where they exist, and the source otherwise. A new CRAN release can take time to
    appear there; pass ``repos="https://cloud.r-project.org"`` for CRAN itself.

    Parameters
    ----------
    name : str, optional
        The R package. Not needed for GitHub, GitLab or local sources, which tell us.
    source : str, optional
        ``"cran"`` (default), ``"repository"`` (a CRAN-like repository in ``repos``),
        ``"r-universe"``, ``"github"``, ``"gitlab"``, ``"git"``, ``"bioconductor"`` or ``"local"``.
    version : str or VersionSpec, optional
        An exact version or constraint, verified after installation.
    repository : str, optional
        ``"owner/repo"`` for GitHub and GitLab, ``"owner"`` for r-universe, or a URL for ``"git"``.
    ref : str, optional
        A Git branch, tag or commit.
    path : str or path, optional
        A local source directory or .tar.gz.
    subdir : str, optional
        The package's folder within a Git repository.
    repos : str, list or dict, optional
        Package repository URLs. Given repositories always take precedence.
    host : str, optional
        The GitHub or GitLab server, if not the public one.
    lib : str or path, optional
        The library to install into. By default, the active Environment's, or the managed library.
    environment : Environment, optional
        Install into this Environment.
    backend : {"auto", "utils", "remotes", "pak", "BiocManager"}, default "auto"
        The R tool to install with.
    dependencies : bool, default True
        Also install missing dependencies.
    update : bool, default False
        Replace a copy already in the library.
    isolated : bool, optional
        Ignore the user's own R library while installing. By default, as the Environment does.
    r_home : str or path, optional
        The R to install for.
    auth : {"auto", "none"}, default "auto"
        Credentials are read by R itself (GITHUB_PAT/GITLAB_PAT, gitcreds) and never passed through
        or logged; ``"none"`` installs public repositories anonymously.
    timeout : float, default 3600
        Seconds before giving up.

    Returns
    -------
    InstallResult

    Raises
    ------
    PackageInstallError
        If it failed, was refused, or a different copy is already installed.
    PackageVersionError
        If the source offers no matching version.
    VersionConflictError
        If the package is already loaded in this process.
    ValueError
        For options that do not fit together.

    Examples
    --------
    >>> from omopbridge import Environment, install_package
    >>> install_package("fortunes")  # doctest: +SKIP
    >>> install_package("fortunes", repos="https://cloud.r-project.org")  # CRAN itself  # doctest: +SKIP
    >>> study = Environment("my-study")  # doctest: +SKIP
    >>> install_package("praise", version="1.0.0", environment=study)  # doctest: +SKIP
    """
    if auth not in ("auto", "none"):
        raise ValueError("auth must be 'auto' (R's configured credentials) or 'none'")
    spec = _spec(version)
    repo_list = _repos_list(repos)
    source = _resolve_source(source, path, repo_list)
    if backend not in BACKENDS:
        raise ValueError(f"backend must be one of {BACKENDS}")
    if environment is not None:
        repo_list = repo_list or list(environment.repos)
    local_path = None
    local_version: Optional[str] = None
    if source == "local":
        if path is None:
            raise ValueError("source='local' needs path= (package directory or archive)")
        local_path = Path(path).expanduser().absolute()
        desc = read_description(local_path)
        if desc is None or "Package" not in desc:
            raise PackageInstallError(f"{local_path} is not an R package source directory or "
                                      "archive (no DESCRIPTION found)")
        if name is not None and name != desc["Package"]:
            raise PackageInstallError(f"{local_path} contains package {desc['Package']!r}, "
                                      f"not {name!r}")
        name = desc["Package"]
        if spec and not spec.satisfied_by(desc.get("Version", "0")):
            raise PackageVersionError(f"{local_path} contains {name} {desc.get('Version')}, which "
                                      f"does not satisfy version {spec}", name=name)
        local_version = desc.get("Version")
    if repository and _USERINFO.search(repository):
        raise ValueError("credentials embedded in a repository URL are refused: they would be "
                         "recorded in DESCRIPTION, lockfiles and logs. Use a Git credential "
                         "helper or GITHUB_PAT/GITLAB_PAT instead.")
    if source == "git":
        if not repository or "://" not in repository and not repository.startswith("git@"):
            raise ValueError("source='git' needs repository='<git URL>' (https://, ssh:// or file://)")
        if not name:
            raise ValueError("source='git' needs the package name (name=...)")
    elif source in ("github", "gitlab"):
        if not repository or repository.count("/") < 1:
            raise ValueError(f"source={source!r} needs repository='owner/repo'")
        name = name or repository.rstrip("/").split("/")[-1]
    elif source == "r-universe":
        if not repository and not repo_list:
            raise ValueError("source='r-universe' needs repository='owner' (or a universe URL)")
        if repository:
            url = repository if "://" in repository else f"https://{repository}.r-universe.dev"
            repo_list = [url] + [r for r in repo_list if r != url]
        if not any("cloud.r-project.org" in r or "cran" in r.lower() for r in repo_list):
            repo_list.append(DEFAULT_CRAN)  # universes host the package; CRAN provides deps
    elif source == "repository" and not repo_list:
        raise ValueError("source='repository' needs repos=['https://my.repo/...']")
    elif ref is not None:
        raise ValueError("ref= applies only to github/gitlab/git sources")
    if not name:
        raise ValueError("name is required")

    managed = lib is None and environment is None and _active_environment() is None
    home = os.fspath(r_home) if r_home else (environment.r.home if environment is not None
                                             else _runtime_r_home() or default_r_home())
    if managed:
        inst = r_installation(home) if home else None
        if inst is None:
            raise PackageInstallError("no R installation found: install R, or pass r_home=")
        target = _managed_library(inst)
        explicit_origin = bool(repository or ref or local_path) or source not in ("cran", "bioconductor")
        found = None if update or explicit_origin else _found_on_search_path(name, inst, spec, [target])
        if found is not None:                 # R can already load a suitable copy: nothing to do
            where, desc = found
            return InstallResult(package=name, version=desc.get("Version", ""), library=str(where),
                                 source=source, status="already-installed", r_home=inst.home,
                                 remote=_remote_fields(desc))
    else:
        target = _target_library(lib, environment)
    if isolated is None:
        isolated = environment.isolated if environment is not None else False
    if not repo_list and source == "cran":    # nothing chosen: Posit's ready-built packages on Linux
        posit = _posit_linux_repository()
        if posit:
            repo_list = [posit]

    existing = read_description(target / name)
    if existing and not update:
        current = existing.get("Version", "")
        record = read_provenance(target).get(name)
        mismatch = None if spec is None or spec.satisfied_by(current) else f"version {spec}"
        mismatch = mismatch or provenance_mismatch(
            existing, source=source if (repository or ref or local_path) else None,
            repository=repository, ref=ref, path=local_path, record=record)
        if mismatch is None:
            return InstallResult(package=name, version=current, library=str(target), source=source,
                                 status="already-installed", r_home=home or "",
                                 remote=_remote_fields(existing))
        if mismatch.startswith("version "):
            raise PackageInstallError(
                f"{name} {current} is installed in {target}, but {mismatch} was requested. "
                "Pass update=True to install the requested version if the repositories have it "
                "(the installation fails if no such version is available), or use another "
                "library/Environment.")
        raise PackageInstallError(f"{name} {current} is already installed in {target} but "
                                  f"{mismatch} was requested. Same version numbers do not imply "
                                  "the same code: pass update=True to replace it explicitly, or "
                                  "use another library/Environment.")
    _check_not_loaded(name, target)

    request = {"name": name, "source": source, "version": spec.r_constraint() if spec else "",
               "repository": repository or "", "ref": ref or "", "subdir": subdir or "",
               "path": str(local_path) if local_path else "", "repos": repo_list,
               "host": host or "", "lib": str(target), "backend": backend,
               "dependencies": "TRUE" if dependencies else "FALSE",
               "isolated": "TRUE" if isolated else "FALSE", "auth": auth,
               "type": "source" if any(r.startswith("file:") for r in repo_list) else ""}
    with tempfile.TemporaryDirectory(prefix="omopbridge-install-") as tmp:
        script, req_file, out_file = (Path(tmp) / n for n in ("install.R", "request.txt", "result.txt"))
        script.write_text(_INSTALL_R, encoding="utf-8")
        req_file.write_text(_encode_kv(request), encoding="utf-8")
        try:
            proc = run_rscript(home, [str(script), str(req_file), str(out_file)], timeout=timeout,
                               merge_output=True)
        except subprocess.TimeoutExpired:
            raise PackageInstallError(f"installing {name} timed out after {timeout:.0f}s") from None
        log = redact((proc.stdout or "") + (proc.stderr or ""))[-8000:]
        if not out_file.exists():
            raise PackageInstallError(f"installer for {name} exited with code {proc.returncode} "
                                      f"without a result.\n--- R output (tail) ---\n{log}")
        res = _decode_kv(out_file.read_text(encoding="utf-8"))
    if res.get("status") != "ok":
        message = res.get("message", "unknown error")
        raise PackageInstallError(redact(f"installing {name} from {source} failed: {message}") +
                                  _hint(message, source, auth) + f"\n--- R output (tail) ---\n{log}")
    changed = {k: tuple(v.split("->", 1)) for k, v in _pairs(res.get("changed", "")).items()}
    result = InstallResult(
        package=name, version=res["version"], library=res["library"], source=source,
        status="installed", backend=res.get("backend", ""), r_home=home or "",
        remote={k: redact(res[k]) for k in ("remote_type", "remote_ref", "remote_sha", "remote_host",
                                            "remote_url", "repository") if res.get(k)},
        added=_pairs(res.get("added", "")), changed=changed,  # type: ignore[arg-type]
        warnings=[w for w in res.get("warnings", "").split("\n") if w], log=log)
    if spec and not spec.satisfied_by(result.version):
        raise PackageVersionError(
            f"{name} {result.version} was installed into {target} but does not satisfy "
            f"version {spec}; the source offers no matching version", name=name)
    if ref and result.remote.get("remote_sha") and _is_sha(ref) and \
            not result.remote["remote_sha"].startswith(ref.lower()):
        raise PackageVersionError(f"{name} was installed at commit {result.remote['remote_sha']} "
                                  f"but commit {ref} was requested", name=name)
    entries = {name: {"version": result.version, "source": source, "backend": result.backend,
                      "requested": {k: v for k, v in (("repository", repository), ("ref", ref),
                                                       ("subdir", subdir), ("host", host)) if v},
                      "remote": result.remote,
                      "repos": [redact(r) for r in repo_list]}}
    if local_path is not None:
        entries[name].update(path=str(local_path), sha256=content_hash(local_path))
    for dep, ver in result.added.items():
        if dep != name:
            entries[dep] = {"version": ver, "source": "dependency", "dependency_of": name,
                            "repos": [redact(r) for r in repo_list]}
    write_provenance(target, entries)
    if managed:                               # a running R without an Environment sees it at once
        from . import runtime
        if runtime._RUNTIME is not None and runtime._RUNTIME.environment is None:
            runtime._RUNTIME._add_managed_library()
    return result


def _hint(message: str, source: str, auth: str) -> str:
    """Actionable advice for common installation failures."""
    text = message.lower()
    if ("401" in text or "bad credentials" in text) and auth != "none":
        return ("\nHint: the Git host rejected the credentials R found (GITHUB_PAT/GITHUB_TOKEN or "
                "GITLAB_PAT, e.g. set in ~/.Renviron, or a gitcreds credential). Fix or remove the "
                "token, or pass auth='none' for public repositories.")
    if "403" in text and "rate limit" in text:
        return "\nHint: GitHub API rate limit reached; configure a valid GITHUB_PAT."
    if "compile" in text or "linker" in text or "tapi" in text:
        return "\nHint: compiled code could not be built; run `omopbridge doctor` (build_tools)."
    if "invalid for package" in text and "version" in text:
        return (f"\nHint: no version matching the request is available in the {source} "
                "repositories (repos=...). Check the version exists; archived CRAN versions need "
                "the 'remotes' or 'pak' R package.")
    if "not available" in text or "invalid" in text and "version" in text:
        return (f"\nHint: check the package name/version exists in the {source} repositories "
                "(repos=...); archived CRAN versions need the 'remotes' or 'pak' R package.")
    return ""


def _remote_fields(desc: Dict[str, str]) -> Dict[str, str]:
    keys = {"RemoteType": "remote_type", "RemoteRef": "remote_ref", "RemoteSha": "remote_sha",
            "RemoteHost": "remote_host", "Repository": "repository"}
    return {v: desc[k] for k, v in keys.items() if desc.get(k)}


def _check_not_loaded(name: str, target: Path) -> None:
    """Refuse to replace a package that the embedded R in this process has loaded."""
    from . import runtime
    rt = runtime._RUNTIME
    if rt is None:
        return
    status = rt.package_status(name, None)
    if status["loaded"]:
        raise VersionConflictError(
            f"{name} {status['loaded_version']} is loaded in this process's R session, so it "
            f"cannot be (re)installed into {target} safely. Install from a separate process "
            "(e.g. `python -c` / a new session) before importing it.", name=name)


# -- lockfiles (renv) ---------------------------------------------------------------------
LOCKFILE_VERSION = 1
_TOKEN_KEY = re.compile(r"(?i)(token|password|passwd|secret|credential|(^|_)pat$|^auth$)")

_LOCK_R = _KV_R + r"""
local({
  args <- commandArgs(trailingOnly = TRUE)
  lines <- readLines(args[[1L]], encoding = "UTF-8", warn = FALSE)
  lines <- lines[nzchar(lines)]
  req <- stats::setNames(lapply(sub("^[^\t]*\t?", "", lines), utils::URLdecode), sub("\t.*$", "", lines))
  split <- function(x) { v <- strsplit(x %||% "", "\n", fixed = TRUE)[[1L]]; v[nzchar(v)] }
  `%||%` <- function(a, b) if (is.null(a)) b else a
  result <- tryCatch({
    # renv may be in the library being locked or restored (env.install("renv")), or on R's paths
    if (!requireNamespace("renv", lib.loc = unique(c(req$lib, .libPaths())), quietly = TRUE))
      stop("lockfiles need the 'renv' R package, in this Environment's library or R's own: ",
           "env.install('renv') or install_package('renv')")
    options(renv.consent = TRUE, renv.verbose = FALSE)
    repos <- split(req$repos)
    if (length(repos)) options(repos = stats::setNames(sub("^[^=]*=", "", repos), sub("=.*$", "", repos)))
    if (identical(req$mode, "lock")) {
      lf <- renv::lockfile_create(type = "all", libpaths = req$lib, project = req$project,
                                  packages = split(req$packages), prompt = FALSE)
      renv::lockfile_write(lf, file = req$lockfile)
    } else {
      pk <- split(req$packages)
      renv::restore(project = req$project, library = req$lib, lockfile = req$lockfile,
                    packages = if (length(pk)) pk else NULL, prompt = FALSE, clean = FALSE,
                    repos = getOption("repos"))
    }
    list(status = "ok", renv = as.character(utils::packageVersion("renv")))
  }, error = function(e) list(status = "error", message = conditionMessage(e)))
  writeLines(.omb_kv_out(result), args[[2L]], useBytes = TRUE)
})
"""


def _renv_run(mode: str, r_home: Optional[str], request: Dict[str, Any], tmp: Path,
              timeout: float, local_dir: Optional[Path] = None) -> Dict[str, str]:
    """Run renv in a fresh Rscript with a private cache/root and no credentials in scope."""
    script, req_file, out_file = tmp / "renv.R", tmp / "request.txt", tmp / "result.txt"
    script.write_text(_LOCK_R, encoding="utf-8")
    req_file.write_text(_encode_kv({**request, "mode": mode}), encoding="utf-8")
    env: Dict[str, Optional[str]] = {v: None for v in _SECRET_VARS}
    env.update(RENV_PATHS_ROOT=str(tmp / "renv-root"), RENV_PATHS_CACHE=str(tmp / "renv-cache"),
               RENV_CONFIG_CACHE_ENABLED="FALSE", RENV_CONFIG_AUTO_SNAPSHOT="FALSE",
               RENV_PATHS_LOCAL=str(local_dir or tmp / "renv-local"))
    try:
        proc = run_rscript(r_home, [str(script), str(req_file), str(out_file)],
                           timeout=timeout, env=env, merge_output=True)
    except subprocess.TimeoutExpired:
        raise PackageInstallError(f"renv {mode} timed out after {timeout:.0f}s") from None
    log = redact((proc.stdout or "") + (proc.stderr or ""))[-8000:]
    res = _decode_kv(out_file.read_text(encoding="utf-8")) if out_file.exists() else {
        "status": "error", "message": f"exit code {proc.returncode}"}
    if res.get("status") != "ok":
        raise PackageInstallError(redact(f"renv {mode} failed: {res.get('message')}") +
                                  f"\n--- R output (tail) ---\n{log}")
    res["log"] = log
    return res


def _scrub(value: Any) -> Any:
    """Drop credential-like keys and redact URL credentials/token values, recursively."""
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items() if not _TOKEN_KEY.search(k)}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return redact(value) if isinstance(value, str) else value


def _python_info() -> Dict[str, Any]:
    import sys
    from importlib import metadata
    from . import __version__
    mods = {}
    for mod in ("rpy2", "numpy", "pandas", "cffi"):
        try:
            mods[mod] = metadata.version(mod)
        except Exception:
            pass
    return {"python": {"version": platform.python_version(), "implementation":
                       platform.python_implementation(), "machine": platform.machine(),
                       "platform": sys.platform, "packages": mods},
            "omopbridge": {"version": __version__}}


def _lock_entry(name: str, rec: Dict[str, Any], lib: Path) -> Dict[str, Any]:
    """OMOPBridge's provenance verdict for one renv record."""
    desc = read_description(lib / name) or {}
    prov = package_provenance(lib / name, desc)
    entry: Dict[str, Any] = {"version": rec.get("Version"), "renv_source": rec.get("Source"),
                             "provenance": prov["kind"]}
    if prov["kind"] == "git":
        entry.update(remote_sha=desc.get("RemoteSha"), remote_type=desc.get("RemoteType"),
                     remote_url=redact(desc.get("RemoteUrl") or ""), remote_ref=desc.get("RemoteRef"),
                     verified=rec.get("RemoteSha") == desc.get("RemoteSha"),
                     restore="renv")
    elif prov["kind"] in ("repository", "bioconductor", "base"):
        entry.update(repository=desc.get("Repository"), verified=True, restore="renv")
    else:
        record = prov["record"] or {}
        if record.get("source") == "local" and record.get("sha256"):
            entry.update(provenance="local", path=record.get("path"), sha256=record["sha256"],
                         verified=True, restore="local")
        elif record.get("source") in ("cran", "repository", "r-universe", "bioconductor",
                                      "dependency") and record.get("repos"):
            entry.update(provenance="recorded", repos=record.get("repos"), verified=True,
                         restore="renv")
        else:
            entry.update(verified=False, restore="refused",
                         reason="no Repository/Remote fields and no OMOPBridge installation "
                                "record; renv's source for it would be a guess")
    return entry


def lock(library: Union[PathLike, "Environment"], path: Optional[PathLike] = None, *,
         packages: Optional[Sequence[str]] = None, repos: Any = None,
         r_home: Optional[PathLike] = None, timeout: float = 600.0) -> Dict[str, Any]:
    """Record an isolated library as an OMOPBridge lockfile (renv lockfile + provenance).

    The renv section is a standard ``renv.lock``. OMOPBridge adds the R version and
    architecture, Python/OMOPBridge information (kept separate), and its own provenance
    verdict per package. Packages whose origin cannot be established are marked
    ``verified: false`` and are refused at restore time unless explicitly allowed.
    Credentials are never written: token-like keys are dropped and URLs redacted.

    Parameters
    ----------
    library : Environment, str or path
        What to record.
    path : str or path, optional
        Where to write the lockfile, replacing any there.
    packages : sequence of str, optional
        Record only these. By default, every package in the library.
    repos : str, list or dict, optional
        Package repository URLs to record.
    r_home : str or path, optional
    timeout : float, default 600
        Seconds before giving up.

    Returns
    -------
    dict
        The lockfile's contents. ``"unverified"`` lists packages of unknown origin.

    Raises
    ------
    PackageInstallError
        If the library is missing or empty, or renv fails.

    Notes
    -----
    A lockfile records R packages. It does not install R, Java or system libraries. It also records
    the library's location on your computer.

    See Also
    --------
    restore : rebuild a library from a lockfile.

    Examples
    --------
    >>> from omopbridge import Environment, lock
    >>> lock(Environment("my-study"), "study.lock.json")  # doctest: +SKIP
    """
    import datetime
    import json
    env = library if isinstance(library, Environment) else None
    lib = env.library if env is not None else Path(library).expanduser().absolute()
    if not lib.is_dir():
        raise PackageInstallError(f"library {lib} does not exist")
    home = os.fspath(r_home) if r_home else (env.r.home if env is not None
                                             else _runtime_r_home() or default_r_home())
    inst = r_installation(home)
    names = list(packages) if packages else sorted(installed_packages(lib))
    if not names:
        raise PackageInstallError(f"library {lib} contains no packages to lock")
    records = read_provenance(lib)
    repo_urls: List[str] = _repos_list(repos) or list(env.repos if env else ())
    for rec in records.values():
        repo_urls += [r for r in rec.get("repos", []) if r not in repo_urls]
    if DEFAULT_CRAN not in repo_urls:
        repo_urls.append(DEFAULT_CRAN)
    named = [f"{'CRAN' if u == DEFAULT_CRAN else 'REPO%d' % i}={u}" for i, u in enumerate(repo_urls, 1)]
    with tempfile.TemporaryDirectory(prefix="omopbridge-lock-") as tmp:
        t = Path(tmp)
        (t / "project").mkdir()
        _renv_run("lock", home, {"lib": str(lib), "project": str(t / "project"),
                                 "packages": names, "repos": named,
                                 "lockfile": str(t / "renv.lock")}, t, timeout)
        renv_lock = json.loads((t / "renv.lock").read_text(encoding="utf-8"))
    renv_lock = _scrub(renv_lock)
    pkgs = {n: _lock_entry(n, rec, lib) for n, rec in sorted(renv_lock.get("Packages", {}).items())}
    doc = {
        "omopbridge_lockfile": LOCKFILE_VERSION,
        "created": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "r": {"version": inst.version, "platform": inst.platform, "arch": inst.arch},
        **_python_info(),
        "library": str(lib),
        "packages": pkgs,
        "unverified": sorted(n for n, e in pkgs.items() if not e["verified"]),
        "renv": renv_lock,
    }
    if path is not None:
        Path(path).write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")
    return doc


def _protected_libraries(inst: RInstallation) -> List[str]:
    libs = [inst.system_library, *inst.lib_paths]
    if inst.user_library:
        libs.append(inst.user_library)
    return [os.path.realpath(os.path.expanduser(p)) for p in libs if p]


@dataclass
class RestoreResult:
    """Outcome of ``restore``; every package was verified against the lockfile.

    Attributes
    ----------
    library : str
    packages : dict of str to str
        Each package's version.
    verified : dict of str to str
        How each was checked: its version, Git commit or sha256.
    log : str
        The end of R's output.
    """

    library: str
    packages: Dict[str, str]
    verified: Dict[str, str]
    log: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """All of this as a dictionary."""
        return asdict(self)


def restore(lockfile: Union[PathLike, Dict[str, Any]], library: Union[PathLike, "Environment"], *,
            repos: Any = None, local_sources: Optional[Dict[str, PathLike]] = None,
            allow_unverified: bool = False, r_home: Optional[PathLike] = None,
            timeout: float = 3600.0) -> RestoreResult:
    """Restore a lockfile into an isolated library and verify the result exactly.

    Versions and Git commits are checked after renv has finished: any difference raises an error,
    so a version or commit is never substituted silently. Local packages are rebuilt only from a
    source whose sha256 matches the lock.

    Parameters
    ----------
    lockfile : str, path or dict
    library : Environment, str or path
        Where to install. It must not be R's system library or any library R uses by default
        (user/site libraries).
    repos : dict, str or list, optional
        A dict overrides repository URLs by name (e.g. ``{"CRAN": mirror}``); others are added.
    local_sources : dict of str to path, optional
        Where to find packages that came from your computer, if they have moved.
    allow_unverified : bool, default False
        Accept packages whose origin was not recorded, or local ones with no valid checksum.
    r_home : str or path, optional
    timeout : float, default 3600
        Seconds before giving up.

    Returns
    -------
    RestoreResult

    Raises
    ------
    PackageInstallError
        If the lockfile is not usable, the target is protected, or a package cannot be installed.
    PackageVersionError
        If the result does not match the lockfile exactly.

    Warns
    -----
    RWarning
        If the lockfile was made with another R version or processor type.

    Examples
    --------
    >>> from omopbridge import Environment, restore
    >>> restore("study.lock.json", Environment("my-study-copy"))  # doctest: +SKIP
    """
    import json
    import warnings
    from .exceptions import RWarning
    doc = lockfile if isinstance(lockfile, dict) else json.loads(Path(lockfile).read_text("utf-8"))
    if doc.get("omopbridge_lockfile") != LOCKFILE_VERSION:
        raise PackageInstallError("not an OMOPBridge lockfile (or an unsupported version)")
    env = library if isinstance(library, Environment) else None
    home = os.fspath(r_home) if r_home else (env.r.home if env is not None
                                             else _runtime_r_home() or default_r_home())
    inst = r_installation(home)
    lib = env.library if env is not None else Path(library).expanduser().absolute()
    if os.path.realpath(lib) in _protected_libraries(inst):
        raise PackageInstallError(f"refusing to restore into {lib}: it is one of R's own "
                                  "libraries (system, site or user). Use an isolated library.")
    lib.mkdir(parents=True, exist_ok=True)
    if doc["r"]["version"].split(".")[:2] != inst.version.split(".")[:2] or doc["r"]["arch"] != inst.arch:
        warnings.warn(f"lockfile was made with R {doc['r']['version']} ({doc['r']['arch']}); "
                      f"restoring with R {inst.version} ({inst.arch})", RWarning, stacklevel=2)
    pkgs: Dict[str, Dict[str, Any]] = doc["packages"]
    local_sources = {k: Path(v) for k, v in (local_sources or {}).items()}
    refused = [n for n, e in pkgs.items() if e["restore"] == "refused" and n not in local_sources]
    if refused and not allow_unverified:
        raise PackageInstallError(
            f"cannot restore {', '.join(refused)} faithfully: their origin was not recorded "
            "(see the lockfile's 'unverified' list). Provide local_sources={name: path} or pass "
            "allow_unverified=True to accept renv's inferred source.")
    renv_lock = json.loads(json.dumps(doc["renv"]))
    repo_map = {r["Name"]: r["URL"] for r in renv_lock.get("R", {}).get("Repositories", [])}
    if isinstance(repos, dict):
        repo_map.update(repos)
    elif repos:
        repo_map.update({f"EXTRA{i}": u for i, u in enumerate(_repos_list(repos), 1)})
    with tempfile.TemporaryDirectory(prefix="omopbridge-restore-") as tmp:
        t = Path(tmp)
        local_dir = t / "local"
        local_dir.mkdir()
        for name, entry in pkgs.items():
            src = local_sources.get(name) or (Path(entry["path"]) if entry.get("path") else None)
            if entry["restore"] != "local" and name not in local_sources:
                continue
            if src is None or not src.exists():
                raise PackageInstallError(f"local source for {name} not found ({src}); pass "
                                          "local_sources={name: path}")
            expected = entry.get("sha256")
            if entry["restore"] == "local":
                # A lockfile-designated local source is built only if it matches a recorded,
                # well-formed sha256, checked before any build or install step.
                if not (isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected)):
                    if not allow_unverified:
                        raise PackageVersionError(
                            f"the lockfile has no valid sha256 for local package {name}; refusing to "
                            "build unverified code (pass allow_unverified=True to accept it)", name=name)
                elif content_hash(src) != expected:
                    raise PackageVersionError(f"{src} does not match the locked {name} "
                                              f"{entry['version']} (sha256 differs); refusing to "
                                              "substitute different code", name=name)
            elif expected and content_hash(src) != expected:
                # an explicitly supplied local source for a package of unrecorded origin
                raise PackageVersionError(f"{src} does not match the locked {name} "
                                          f"{entry['version']} (sha256 differs); refusing to "
                                          "substitute different code", name=name)
            desc = read_description(src) or {}
            if desc.get("Version") != entry["version"]:
                raise PackageVersionError(f"{src} contains {name} {desc.get('Version')}, but the "
                                          f"lock requires {entry['version']}", name=name)
            tarball = local_dir / f"{name}_{entry['version']}.tar.gz"
            if src.is_dir():
                built = t / "build"
                built.mkdir(exist_ok=True)
                proc = subprocess.run([str(Path(inst.home) / "bin" / "R"), "CMD", "build",
                                       "--no-manual", "--no-build-vignettes", str(src)],
                                      cwd=str(built), capture_output=True, text=True,
                                      env=_subprocess_env(inst.home), timeout=timeout)
                made = list(built.glob(f"{name}_*.tar.gz"))
                if proc.returncode != 0 or not made:
                    raise PackageInstallError(f"could not build {name} from {src}: {redact(proc.stderr[-1000:])}")
                shutil.copy(made[0], tarball)
            else:
                shutil.copy(src, tarball)
            rec = renv_lock["Packages"][name]
            renv_lock["Packages"][name] = {k: rec[k] for k in ("Package", "Version", "Requirements",
                                                                "Depends", "Imports", "LinkingTo")
                                           if k in rec}
            renv_lock["Packages"][name]["Source"] = "Local"
        renv_lock.setdefault("R", {})["Repositories"] = [{"Name": k, "URL": v} for k, v in repo_map.items()]
        (t / "renv.lock").write_text(json.dumps(renv_lock, indent=2), encoding="utf-8")
        (t / "project").mkdir()
        res = _renv_run("restore", inst.home, {
            "lib": str(lib), "project": str(t / "project"), "lockfile": str(t / "renv.lock"),
            "packages": sorted(pkgs), "repos": [f"{k}={v}" for k, v in repo_map.items()]},
            t, timeout, local_dir=local_dir)
    verified: Dict[str, str] = {}
    problems = []
    for name, entry in pkgs.items():
        desc = read_description(lib / name)
        if desc is None:
            problems.append(f"{name}: not installed")
            continue
        if desc.get("Version") != entry["version"]:
            problems.append(f"{name}: lock {entry['version']}, restored {desc.get('Version')}")
            continue
        if entry.get("remote_sha"):
            if desc.get("RemoteSha") != entry["remote_sha"]:
                problems.append(f"{name}: lock commit {entry['remote_sha']}, restored "
                                f"{desc.get('RemoteSha')}")
                continue
            verified[name] = f"commit {entry['remote_sha']}"
        elif entry["restore"] == "local" or name in local_sources:
            digest = entry.get("sha256") or content_hash(local_sources[name])
            verified[name] = f"sha256 {digest}"
        else:
            verified[name] = "version" if entry["verified"] else "version (origin unverified)"
    if problems:
        raise PackageVersionError("restore did not reproduce the lockfile exactly:\n  " +
                                  "\n  ".join(problems), name=", ".join(sorted(pkgs)))
    def record(n: str) -> Dict[str, Any]:
        e = pkgs[n]
        kind = "local" if (e["restore"] == "local" or n in local_sources) else (
            "repository" if e["provenance"] == "recorded" else "restore")
        out = {"version": e["version"], "source": kind, "restored_from_lock": True,
               **{k: e[k] for k in ("remote_sha", "remote_url", "sha256", "path", "repos") if e.get(k)}}
        if n in local_sources:
            out.update(path=str(local_sources[n]), sha256=content_hash(local_sources[n]))
        if not e["verified"] and n not in local_sources:
            out["source"] = "unverified"
        return out
    write_provenance(lib, {n: record(n) for n in pkgs})
    return RestoreResult(library=str(lib), packages={n: e["version"] for n, e in pkgs.items()},
                         verified=verified, log=res.get("log", ""))


# -- environments -----------------------------------------------------------------------
def environments_root() -> Path:
    return _omopbridge_home() / "environments"


class Environment:
    """A named, isolated R package library bound to an R installation.

    The library lives at ``<path>/library/R-<major.minor>-<arch>`` because compiled
    packages are specific to an R minor version and architecture. Activate it before importing
    packages (``env.activate()`` or ``import_package(..., environment=env)``); one R installation
    per process.

    Parameters
    ----------
    name : str, optional
        Give a name, a path or both. A name alone is kept under ``$OMOPBRIDGE_HOME/environments``
        (``~/.omopbridge/environments`` by default).
    path : str or path, optional
        Where to keep it.
    r_home : str or path, optional
        The R installation to use.
    r_version : str or VersionSpec, optional
        A version the R must satisfy.
    isolated : bool, default True
        Hide the user's R library: only this library and R's system library are visible.
    repos : str, list or dict, optional
        Package repositories to install from.

    Attributes
    ----------
    name : str
    path : pathlib.Path
    isolated : bool
    repos : tuple of str

    Raises
    ------
    ValueError
        If neither ``name`` nor ``path`` is given.

    Notes
    -----
    Creating an Environment installs nothing, and packages already loaded stay loaded when you
    activate one.

    Examples
    --------
    >>> from omopbridge import Environment
    >>> study = Environment("my-study")  # doctest: +SKIP
    >>> study.install("praise")  # doctest: +SKIP
    >>> praise = study.import_package("praise")  # doctest: +SKIP
    """

    def __init__(self, name: Optional[str] = None, *, path: Optional[PathLike] = None,
                 r_home: Optional[PathLike] = None, r_version: Union[None, str, VersionSpec] = None,
                 isolated: bool = True, repos: Any = None):
        if name is None and path is None:
            raise ValueError("give an environment name or path")
        self.path = Path(path).expanduser().absolute() if path else environments_root() / str(name)
        self.name = name or self.path.name
        self.r_home = os.fspath(r_home) if r_home else None
        self.r_version = _spec(r_version)
        self.isolated = isolated
        self.repos = tuple(_repos_list(repos))
        self._r: Optional[RInstallation] = None

    @property
    def r(self) -> RInstallation:
        """The R installation this environment uses. Reading it can start R briefly, to check it."""
        if self._r is None:
            selected = select_r(self.r_home, self.r_version)
            if selected is None:
                home = _runtime_r_home() or default_r_home()
                if not home:
                    raise RuntimeSelectionError("no R installation found; install R or pass r_home=")
                selected = r_installation(home)
            self._r = selected
        return self._r

    @property
    def library(self) -> Path:
        """The folder holding its packages. Reading it creates the folder if needed."""
        lib = self.path / "library" / f"R-{self.r.minor}-{self.r.arch}"
        lib.mkdir(parents=True, exist_ok=True)
        return lib

    def install(self, name: Optional[str] = None, **options: Any) -> InstallResult:
        """Install into this environment's library.

        Parameters
        ----------
        name : str, optional
            The R package.
        **options
            As in ``install_package``.

        Returns
        -------
        InstallResult
        """
        return install_package(name, environment=self, **options)

    def installed(self) -> Dict[str, str]:
        """The packages in this environment, with their versions.

        Returns
        -------
        dict of str to str
        """
        return installed_packages(self.library)

    def lock(self, path: Optional[PathLike] = None, **options: Any) -> Dict[str, Any]:
        """Write/return a lockfile for this environment.

        Parameters
        ----------
        path : str or path, optional
            Where to write it.
        **options
            As in ``lock``.

        Returns
        -------
        dict
        """
        return lock(self, path, **options)

    def restore(self, lockfile: Union[PathLike, Dict[str, Any]], **options: Any) -> "RestoreResult":
        """Restore a lockfile into this environment's library.

        Parameters
        ----------
        lockfile : str, path or dict
        **options
            As in ``restore``.

        Returns
        -------
        RestoreResult
        """
        return restore(lockfile, self, **options)

    def activate(self):
        """Start (or join) the embedded runtime with this R and library.

        Returns
        -------
        Runtime

        Raises
        ------
        RuntimeStateError
            If this process already runs a different R.
        """
        from .runtime import configure
        return configure(environment=self)

    def import_package(self, name: str, **options: Any):
        """Activate this environment and import a package from it.

        Parameters
        ----------
        name : str
            The R package.
        **options
            As in ``omopbridge.import_package``.

        Returns
        -------
        Package
        """
        from .runtime import import_package
        return import_package(name, environment=self, **options)

    def info(self) -> Dict[str, Any]:
        """This environment's settings and packages.

        Returns
        -------
        dict
            Paths can include your home folder.
        """
        return {"name": self.name, "path": str(self.path), "library": str(self.library),
                "isolated": self.isolated, "r_home": self.r.home, "r_version": self.r.version,
                "repos": [redact(r) for r in self.repos], "packages": self.installed()}

    @staticmethod
    def list(root: Optional[PathLike] = None) -> List[str]:
        """Names of existing environments.

        Parameters
        ----------
        root : str or path, optional
            Where to look. By default, ``$OMOPBRIDGE_HOME/environments``.

        Returns
        -------
        list of str
        """
        base = Path(root) if root else environments_root()
        return sorted(p.name for p in base.iterdir() if (p / "library").is_dir()) if base.is_dir() else []

    def __repr__(self) -> str:
        return f"Environment({self.name!r}, path={str(self.path)!r}, isolated={self.isolated})"


__all__ = ["Environment", "InstallResult", "RInstallation", "RestoreResult", "VersionSpec",
           "check_build_tools", "content_hash", "lock", "package_provenance", "provenance_mismatch",
           "read_provenance", "restore",
           "find_r_installations",
           "install_package", "installed_packages", "r_installation", "read_description",
           "select_r"]
