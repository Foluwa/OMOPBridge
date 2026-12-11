"""Command line (also ``python -m omopbridge``).

* ``doctor``: runtime and tooling diagnostics;
* ``metadata``: package/function metadata as JSON (for external applications);
* ``compare``: a compatibility report between two metadata snapshots;
* ``lock`` / ``restore``: reproducible isolated libraries (renv).

Diagnostics run R and the embedded-runtime probe in subprocesses, so the doctor
still reports useful findings when rpy2 cannot load R.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional

from .environment import (RInstallation, check_build_tools, default_r_home, find_r_installations,
                          r_installation, redact, run_rscript)
from .exceptions import RuntimeSelectionError

OK, WARN, ERROR = "ok", "warn", "error"


def _check(name: str, status: str, detail: str, hint: str = "") -> Dict[str, str]:
    return {"check": name, "status": status, "detail": detail, "hint": hint}


def _module_version(name: str) -> Optional[str]:
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:
        return None


def _embedded_probe(r_home: Optional[str]) -> Dict[str, Any]:
    code = ("import json, omopbridge; rt = omopbridge.configure(r_home=%r); "
            "print(json.dumps({'r_home': rt.r_home, 'r_version': rt.r_version}))" % r_home)
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timed out"}
    if out.returncode != 0:
        return {"ok": False, "error": (out.stderr.strip().splitlines() or ["exit %d" % out.returncode])[-1]}
    return {"ok": True, **json.loads(out.stdout.strip().splitlines()[-1])}


def _package_checks(name: str, r_home: Optional[str], environment: Any, smoke: Optional[str],
                    timeout: float) -> List[Dict[str, str]]:
    from .environment import Environment, _probe_package
    env = Environment(environment) if isinstance(environment, str) else environment
    rec = _probe_package(name, r_home=r_home or default_r_home(), environment=env, smoke=smoke,
                         timeout=timeout)
    out: List[Dict[str, str]] = []
    deps = rec.get("dependencies") or {}
    if deps:
        issues = deps.get("issues") or []
        out.append(_check(f"package:{name}:dependencies", ERROR if issues else OK,
                          "; ".join(f"{i['kind']} {i['dependency']} {i.get('required') or ''} "
                                    f"(installed {i.get('installed') or 'no'}; path "
                                    f"{' -> '.join(i.get('path') or [])})" for i in issues)
                          or f"{deps.get('checked_packages')} package(s) in the required closure, "
                             "all present with compatible versions",
                          "import_package(..., install=True) with an Environment installs missing "
                          "required dependencies; versions are never upgraded implicitly" if issues else ""))
        for pkg, text in sorted((deps.get("system_requirements") or {}).items()):
            out.append(_check(f"package:{name}:system_requirements:{pkg}", WARN,
                              f"unknown (declared, not checkable here): {text}",
                              "check these outside OMOPBridge if the package fails to load"))
        if deps.get("optional_missing"):
            out.append(_check(f"package:{name}:optional", OK, "missing optional (Suggests): " +
                              ", ".join(deps["optional_missing"])))
    elif rec["outcome"] != "ok":
        out.append(_check(f"package:{name}:installed", ERROR, "probe produced no dependency report",
                          "is the package installed in the selected library/Environment?"))
    child = rec.get("result") or {}
    detail = {"ok": f"loaded{' and smoke test passed' if smoke else ''} in an isolated embedded "
                    f"process ({rec['seconds']} s)",
              "error": f"{child.get('type', 'error')}: {(child.get('message') or '').splitlines()[0] if child.get('message') else 'exit %s' % rec['exit_code']}",
              "crashed": f"native crash ({rec['signal']})" + (f"; {rec['crash_reports'][0]}" if rec["crash_reports"] else ""),
              "timeout": f"no result within {timeout:.0f} s",
              "shutdown_hang": "loaded, but the process could not exit (an exit finalizer did not return)"}[rec["outcome"]]
    out.append(_check(f"package:{name}:embedded_load", OK if rec["outcome"] == "ok" else ERROR, redact(detail),
                      "" if rec["outcome"] == "ok" else "see docs/validation/reports/package-health-audit.md; "
                      "loading compatibility only, not functional validation"))
    return out


def doctor(r_home: Optional[str] = None, *, library: Optional[str] = None,
           network: bool = False, package: Optional[str] = None, environment: Any = None,
           smoke: Optional[str] = None, timeout: float = 300.0) -> Dict[str, Any]:
    """Collect runtime and dependency diagnostics with actionable hints.

    ``package``: also check one R package in an isolated probe process (the same mechanism
    as ``import_package(..., verify=True)``): its required dependencies, its declared system
    requirements (reported as unknown), and whether it loads in the embedded R (and runs
    the optional ``smoke`` R expression) without an error, crash, timeout or shutdown hang.
    ``environment``: an :class:`Environment` (or its name) whose libraries to use."""
    checks: List[Dict[str, str]] = []
    py_ok = sys.version_info >= (3, 9)
    checks.append(_check("python", OK if py_ok else ERROR,
                         f"{platform.python_version()} ({platform.machine()}) at {sys.executable}",
                         "" if py_ok else "OMOPBridge needs Python >= 3.9"))
    rpy2_version = _module_version("rpy2")   # metadata only: the doctor never imports rpy2 here
    checks.append(_check("rpy2", OK if rpy2_version else ERROR, rpy2_version or "not installed",
                         "" if rpy2_version else "python -m pip install rpy2"))
    mode = os.environ.get("RPY2_CFFI_MODE")
    checks.append(_check("rpy2_cffi_mode", OK, mode or "(default)",
                         "" if mode else "if rpy2 fails to load R, try RPY2_CFFI_MODE=ABI"))

    installs: List[RInstallation] = find_r_installations()
    checks.append(_check("r_installations", OK if installs else ERROR,
                         "; ".join(f"R {i.version} {i.arch} at {i.home}" for i in installs) or "none found",
                         "" if installs else "install R from https://cran.r-project.org or set R_HOME"))
    selected: Optional[RInstallation] = None
    try:
        home = r_home or default_r_home()
        selected = r_installation(home) if home else None
    except RuntimeSelectionError as exc:
        checks.append(_check("selected_r", ERROR, str(exc),
                             "pass --r-home with a directory printed by `R RHOME`"))
    if selected is not None:
        arch_ok = selected.compatible_with_python
        checks.append(_check("selected_r", OK if arch_ok else ERROR,
                             f"R {selected.version} ({selected.platform}) at {selected.home}",
                             "" if arch_ok else f"R is {selected.arch} but Python is "
                             f"{platform.machine()}; use matching architectures"))
        checks.append(_check("r_system_library", OK, f"{selected.system_library} (protected: "
                             "OMOPBridge never installs here)"))
        user = selected.user_library
        user_state = (OK, f"{user}") if user and os.path.isdir(user) else \
            (WARN, f"{user or '(unset)'} does not exist")
        checks.append(_check("r_user_library", user_state[0], user_state[1],
                             "" if user_state[0] == OK else "optional: environments provide "
                             "isolated libraries"))
        checks.append(_check("r_lib_paths", OK, os.pathsep.join(selected.lib_paths)))
        for tool, purpose in (("remotes", "versions, GitHub/GitLab, local dependencies"),
                              ("pak", "alternative installer"), ("BiocManager", "Bioconductor"),
                              ("renv", "lockfiles: omopbridge lock/restore"), ("bit64", "integer64 arithmetic")):
            have = selected.tools.get(tool)
            checks.append(_check(f"r_package:{tool}", OK if have else WARN,
                                 have or "not installed", "" if have else
                                 f"optional ({purpose}): install.packages('{tool}')"))
        cc = run_rscript(selected.home, [], code="cat(system2(file.path(R.home('bin'), 'R'), "
                         "c('CMD', 'config', 'CC'), stdout = TRUE, stderr = FALSE))", timeout=60).stdout.strip()
        compiler = cc.split()[0] if cc else ""
        found = bool(compiler) and bool(shutil.which(compiler))
        checks.append(_check("c_compiler", OK if found else WARN, cc or "unknown",
                             "" if found else "needed for packages with compiled code "
                             "(macOS: xcode-select --install)"))
        built, output = check_build_tools(selected.home)
        last = [line for line in output.splitlines() if "error" in line.lower()][:2]
        checks.append(_check("build_tools", OK if built else WARN,
                             "compiled and linked a test shared library" if built else
                             "R CMD SHLIB failed: " + (" | ".join(last) or output[-300:]),
                             "" if built else "packages with C/C++/Fortran code and pak source "
                             "builds will fail; pure-R packages still install. Repair the toolchain "
                             "(macOS: reinstall Command Line Tools: xcode-select --install)"))
    for tool in ("make", "git"):
        path = shutil.which(tool)
        checks.append(_check(f"tool:{tool}", OK if path else WARN, path or "not found",
                             "" if path else f"install {tool} for source/Git package builds"))
    if library:
        writable = os.path.isdir(library) and os.access(library, os.W_OK)
        protected = selected is not None and os.path.realpath(library) == os.path.realpath(
            selected.system_library)
        checks.append(_check("target_library", ERROR if protected or not writable else OK, library,
                             "system library is refused; choose an isolated library" if protected
                             else ("" if writable else "create it or choose a writable directory")))
    if rpy2_version and selected is not None:
        probe = _embedded_probe(r_home)
        checks.append(_check("embedded_r", OK if probe["ok"] else ERROR,
                             f"R {probe.get('r_version')} at {probe.get('r_home')}" if probe["ok"]
                             else redact(probe["error"]),
                             "" if probe["ok"] else "check R_HOME, architecture and RPY2_CFFI_MODE"
                             + ("; on Linux, if libR.so cannot be opened, add R's lib folder: "
                                "export LD_LIBRARY_PATH=\"$(R RHOME)/lib:$LD_LIBRARY_PATH\""
                                if sys.platform.startswith("linux") else "")))
    if package:
        checks.extend(_package_checks(package, r_home, environment, smoke, timeout))
    for mod in ("numpy", "pandas"):
        v = _module_version(mod)
        checks.append(_check(f"python:{mod}", OK if v else WARN, v or "not installed",
                             "" if v else f"optional: python -m pip install {mod}"))
    if network:
        import urllib.request
        for label, url in (("cran", "https://cloud.r-project.org/src/contrib/PACKAGES.rds"),
                           ("github", "https://api.github.com"),
                           ("bioconductor", "https://bioconductor.org/config.yaml")):
            try:
                urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=10)
                checks.append(_check(f"network:{label}", OK, url))
            except Exception as exc:
                checks.append(_check(f"network:{label}", WARN, f"{url}: {exc}",
                                     "remote installs need network access (proxy: https_proxy)"))
    status = ERROR if any(c["status"] == ERROR for c in checks) else (
        WARN if any(c["status"] == WARN for c in checks) else OK)
    return {"status": status, "checks": checks,
            "r_installations": [i.to_dict() for i in installs]}


def _print_report(report: Dict[str, Any]) -> None:
    marks = {OK: "[ok]  ", WARN: "[warn]", ERROR: "[FAIL]"}
    for c in report["checks"]:
        print(f"{marks[c['status']]} {c['check']}: {c['detail']}")
        if c["hint"] and c["status"] != OK:
            print(f"         -> {c['hint']}")
    print(f"\noverall: {report['status']}")


def _run(args: argparse.Namespace) -> int:
    from . import compatibility
    from .environment import lock, restore
    from .exceptions import OMOPBridgeError
    try:
        if args.command == "metadata":
            snap = compatibility.snapshot(args.package, lib_loc=args.lib, r_home=args.r_home,
                                          documentation=not args.no_docs)
            text = json.dumps(snap, indent=2, sort_keys=True)
            if args.output:
                with open(args.output, "w", encoding="utf-8") as fh:
                    fh.write(text)
            else:
                print(text)
            return 0
        if args.command == "compare":
            report = compatibility.compare(compatibility.load_snapshot(args.old),
                                           compatibility.load_snapshot(args.new))
            print(report.to_json() if args.json else report.to_markdown())
            return 1 if args.strict and report.breaking else 0
        if args.command == "lock":
            doc = lock(args.library, args.output, r_home=args.r_home)
            print(f"locked {len(doc['packages'])} package(s) to {args.output}"
                  + (f"; unverified: {', '.join(doc['unverified'])}" if doc["unverified"] else ""))
            return 0
        res = restore(args.lockfile, args.library, r_home=args.r_home,
                      allow_unverified=args.allow_unverified)
        for name, how in sorted(res.verified.items()):
            print(f"{name} {res.packages[name]}: {how}")
        return 0
    except (OMOPBridgeError, ValueError, OSError) as exc:
        print(f"error: {redact(str(exc))}", file=sys.stderr)
        return 1


def _cli_environment(args: argparse.Namespace) -> Any:
    if not args.environment:
        return None
    from .environment import Environment
    return Environment(args.environment, isolated=not args.not_isolated)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="omopbridge", description="OMOPBridge utilities")
    sub = parser.add_subparsers(dest="command", required=True)
    doc = sub.add_parser("doctor", help="diagnose R, rpy2 and package tooling")
    doc.add_argument("--r-home", help="R installation to check (default: R_HOME or `R RHOME`)")
    doc.add_argument("--library", help="a target library to check for installation")
    doc.add_argument("--network", action="store_true", help="also check repository reachability")
    doc.add_argument("--json", action="store_true", help="machine-readable output")
    doc.add_argument("--package", help="also check this R package in an isolated probe process")
    doc.add_argument("--environment", help="OMOPBridge Environment name whose library to use")
    doc.add_argument("--not-isolated", action="store_true",
                     help="with --environment: also see the user R library (Environment(isolated=False))")
    doc.add_argument("--smoke", help="R expression to run after loading --package")
    doc.add_argument("--timeout", type=float, default=300.0, help="probe timeout in seconds")
    meta = sub.add_parser("metadata", help="export package metadata as JSON")
    meta.add_argument("package")
    meta.add_argument("--lib", action="append", help="library to load from (repeatable)")
    meta.add_argument("--r-home")
    meta.add_argument("--no-docs", action="store_true", help="skip Rd documentation")
    meta.add_argument("--output", "-o", help="write to this file instead of stdout")
    cmp_ = sub.add_parser("compare", help="compare two metadata snapshots")
    cmp_.add_argument("old")
    cmp_.add_argument("new")
    cmp_.add_argument("--json", action="store_true")
    cmp_.add_argument("--strict", action="store_true", help="exit 1 on breaking changes")
    lk = sub.add_parser("lock", help="write a lockfile for an isolated library")
    lk.add_argument("library")
    lk.add_argument("output")
    lk.add_argument("--r-home")
    rs = sub.add_parser("restore", help="restore a lockfile into an isolated library")
    rs.add_argument("lockfile")
    rs.add_argument("library")
    rs.add_argument("--r-home")
    rs.add_argument("--allow-unverified", action="store_true")
    args = parser.parse_args(argv)
    if args.command != "doctor":
        return _run(args)
    report = doctor(args.r_home, library=args.library, network=args.network, package=args.package,
                    environment=_cli_environment(args), smoke=args.smoke, timeout=args.timeout)
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        _print_report(report)
    return 1 if report["status"] == ERROR else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
