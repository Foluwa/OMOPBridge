"""Metadata snapshots and version-to-version compatibility reports.

A snapshot is the JSON metadata of an installed package (see
``Package.export_metadata``), stored so that later versions can be compared.
Comparison reports *interface* differences only: added and removed functions and
parameters, changed defaults, newly required arguments, reordering and variadic
changes. It never establishes scientific equivalence. Identical signatures can
still compute different results, so that question is always left open.

Reports are informational by default. Nothing is translated: renamed arguments
are at most *suggested* (``possible_renames``) and are never applied, and calls
always use the installed package's current signature.
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import textwrap
import warnings
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from .exceptions import CompatibilityError, CompatibilityWarning

SNAPSHOT_VERSION = 1
SEVERITIES = ("breaking", "behavioural", "additive", "informational")
EQUIVALENCE_NOTE = ("Interface comparison only: matching signatures do not imply identical "
                    "behaviour or scientifically equivalent results.")


# -- snapshots ------------------------------------------------------------------------------
def snapshot(package: Any, *, lib_loc: Optional[Sequence[str]] = None,
             r_home: Optional[str] = None, documentation: bool = False,
             path: Optional[Union[str, "os.PathLike[str]"]] = None,
             timeout: float = 600.0) -> Dict[str, Any]:
    """Capture package metadata as a comparable snapshot.

    Parameters
    ----------
    package : Package or str
        A loaded package (captured in this process), or a package name, which is captured in a
        fresh Python process. A fresh process is needed to inspect a version other than the one
        loaded here.
    lib_loc : sequence of str, optional
        With a name: the libraries to search.
    r_home : str, optional
        With a name: another R to use.
    documentation : bool, default False
        Include the R help text.
    path : str or path, optional
        Also write the snapshot to this file.
    timeout : float, default 600
        With a name: seconds before giving up.

    Returns
    -------
    dict

    Raises
    ------
    CompatibilityError
        If the package cannot be captured.

    See Also
    --------
    compare : find what changed between two snapshots.
    """
    if isinstance(package, str):
        snap = _snapshot_subprocess(package, lib_loc, r_home, documentation, timeout)
    else:
        snap = package.export_metadata(documentation=documentation)
        snap["snapshot"] = {"version": SNAPSHOT_VERSION, "created": _now(),
                            "documentation": documentation}
    if path is not None:
        save_snapshot(snap, path)
    return snap


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _snapshot_subprocess(name: str, lib_loc: Optional[Sequence[str]], r_home: Optional[str],
                         documentation: bool, timeout: float) -> Dict[str, Any]:
    code = textwrap.dedent("""
        import json, sys
        import omopbridge as ob
        from omopbridge.compatibility import snapshot
        name, lib_loc, r_home, docs = json.loads(sys.argv[1])
        ob.configure(r_home=r_home)
        pkg = ob.import_package(name, lib_loc=lib_loc)
        sys.stdout.write("\\n" + json.dumps(snapshot(pkg, documentation=docs)))
    """)
    args = json.dumps([name, [os.fspath(p) for p in lib_loc] if lib_loc else None,
                       os.fspath(r_home) if r_home else None, documentation])
    env = dict(os.environ)
    env.pop("R_HOME", None)
    out = subprocess.run([sys.executable, "-c", code, args], capture_output=True, text=True,
                         timeout=timeout, env=env)
    if out.returncode != 0:
        from .environment import redact
        raise CompatibilityError(f"could not snapshot {name}: " +
                                 redact((out.stderr.strip().splitlines() or ["?"])[-1]))
    return json.loads(out.stdout.strip().splitlines()[-1])


def save_snapshot(snap: Dict[str, Any], path: Union[str, "os.PathLike[str]"]) -> None:
    """Write a snapshot to a JSON file.

    Parameters
    ----------
    snap : dict
    path : str or path
    """
    Path(path).write_text(json.dumps(snap, indent=2, sort_keys=True), encoding="utf-8")


def load_snapshot(path: Union[str, "os.PathLike[str]"]) -> Dict[str, Any]:
    """Read a snapshot written by ``save_snapshot``.

    Parameters
    ----------
    path : str or path

    Returns
    -------
    dict

    Raises
    ------
    CompatibilityError
        If the file is not a snapshot.
    """
    snap = json.loads(Path(path).read_text(encoding="utf-8"))
    if "package" not in snap or "exports" not in snap:
        raise CompatibilityError(f"{path} is not an OMOPBridge metadata snapshot")
    return snap


# -- comparison -------------------------------------------------------------------------------
@dataclass
class Change:
    """One difference between two versions of a package.

    Attributes
    ----------
    kind : str
        What changed, e.g. ``"function_removed"``.
    severity : str
        ``"breaking"``, ``"behavioural"``, ``"additive"`` or ``"informational"``.
    message : str
    function, parameter : str or None
        Where it changed.
    old, new : object
        The value before and after.
    """

    kind: str
    severity: str
    message: str
    function: Optional[str] = None
    parameter: Optional[str] = None
    old: Any = None
    new: Any = None


@dataclass
class CompatibilityReport:
    """Interface differences between two snapshots (JSON via ``to_dict``).

    It compares functions and their arguments only. Matching signatures do not imply identical
    behaviour or scientifically equivalent results.

    Attributes
    ----------
    package, old_version, new_version : str
    changes : list of Change
    possible_renames : list of dict
        Arguments that may have been renamed. Suggestions only.
    note : str
    """

    package: str
    old_version: str
    new_version: str
    changes: List[Change] = field(default_factory=list)
    possible_renames: List[Dict[str, Any]] = field(default_factory=list)
    note: str = EQUIVALENCE_NOTE

    @property
    def summary(self) -> Dict[str, int]:
        """How many changes there are of each severity."""
        return {s: sum(c.severity == s for c in self.changes) for s in SEVERITIES}

    @property
    def breaking(self) -> bool:
        """True if any change could break existing code."""
        return any(c.severity == "breaking" for c in self.changes)

    def by_kind(self, kind: str) -> List[Change]:
        """The changes of one kind.

        Parameters
        ----------
        kind : str
            E.g. ``"parameter_removed"``.

        Returns
        -------
        list of Change
        """
        return [c for c in self.changes if c.kind == kind]

    def to_dict(self) -> Dict[str, Any]:
        """The report as a dictionary."""
        return {"report_version": 1, "package": self.package, "old_version": self.old_version,
                "new_version": self.new_version, "summary": self.summary,
                "breaking": self.breaking, "changes": [asdict(c) for c in self.changes],
                "possible_renames": self.possible_renames, "note": self.note}

    def to_json(self, **kwargs: Any) -> str:
        """The report as JSON text.

        Parameters
        ----------
        **kwargs
            Passed to ``json.dumps``.

        Returns
        -------
        str
        """
        return json.dumps(self.to_dict(), **{"indent": 2, **kwargs})

    def to_markdown(self) -> str:
        """The report as Markdown text, for reading."""
        lines = [f"# {self.package}: {self.old_version} -> {self.new_version}", ""]
        s = self.summary
        lines.append(", ".join(f"{n} {k}" for k, n in s.items()) if self.changes
                     else "No interface changes detected.")
        for sev in SEVERITIES:
            items = [c for c in self.changes if c.severity == sev]
            if items:
                lines += ["", f"## {sev.capitalize()}", ""]
                lines += [f"- `{c.kind}`: {c.message}" for c in items]
        if self.possible_renames:
            lines += ["", "## Possible renames (suggestions only, never applied)", ""]
            lines += [f"- `{r['function']}`: `{r['old']}` -> `{r['new']}` ({r['basis']})"
                      for r in self.possible_renames]
        lines += ["", f"_{self.note}_", ""]
        return "\n".join(lines)

    def __str__(self) -> str:
        return self.to_markdown()


def _params(fn: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {p["name"]: p for p in fn.get("parameters") or []}


def _default(p: Dict[str, Any]) -> Optional[str]:
    return None if p.get("default") is None else p["default"]["expression"]


def _compare_function(name: str, old: Dict[str, Any], new: Dict[str, Any],
                      changes: List[Change], renames: List[Dict[str, Any]]) -> None:
    if not (old.get("formals_available") and new.get("formals_available")):
        return
    op, np_ = _params(old), _params(new)
    removed = [n for n in op if n not in np_]
    added = [n for n in np_ if n not in op]
    for n in removed:
        if n == "...":
            changes.append(Change("variadic_removed", "breaking", f"{name}(): `...` removed; extra "
                                  "arguments are no longer accepted", name, n))
        else:
            changes.append(Change("parameter_removed", "breaking",
                                  f"{name}(): argument `{n}` removed", name, n, _default(op[n])))
    for n in added:
        if n == "...":
            changes.append(Change("variadic_added", "additive", f"{name}(): now accepts `...`", name, n))
        elif np_[n]["required"]:
            changes.append(Change("parameter_added", "breaking", f"{name}(): new argument `{n}` "
                                  "without a default", name, n, None, None))
        else:
            changes.append(Change("parameter_added", "additive", f"{name}(): new argument `{n}` "
                                  f"(default `{_default(np_[n])}`)", name, n, None, _default(np_[n])))
    for n in (n for n in op if n in np_ and n != "..."):
        a, b = op[n], np_[n]
        if a["required"] != b["required"]:
            changes.append(Change("required_changed", "breaking" if b["required"] else "additive",
                                  f"{name}(): `{n}` " + ("no longer has a default (was "
                                  f"`{_default(a)}`)" if b["required"] else
                                  f"gained default `{_default(b)}`"), name, n,
                                  a["required"], b["required"]))
        elif _default(a) != _default(b):
            changes.append(Change("default_changed", "behavioural", f"{name}(): default of `{n}` "
                                  f"changed from `{_default(a)}` to `{_default(b)}`", name, n,
                                  _default(a), _default(b)))
    common_old = [n for n in op if n in np_]
    common_new = [n for n in np_ if n in op]
    if common_old != common_new:
        changes.append(Change("order_changed", "breaking", f"{name}(): argument order changed "
                              "(positional calls bind differently)", name, None, common_old, common_new))
    old_sig = (old.get("signature") or {}).get("text")
    new_sig = (new.get("signature") or {}).get("text")
    if old_sig != new_sig:
        changes.append(Change("signature_changed", "informational", f"{old_sig} -> {new_sig}",
                              name, None, old_sig, new_sig))
    for o in removed:
        for n in added:
            if o != "..." and n != "..." and op[o]["position"] == np_[n]["position"] and \
                    _default(op[o]) == _default(np_[n]):
                renames.append({"function": name, "old": o, "new": n, "applied": False,
                                "basis": "same position and default; unverified"})


def compare(old: Dict[str, Any], new: Dict[str, Any]) -> CompatibilityReport:
    """Compare two snapshots (or ``export_metadata()`` documents) of the same package.

    Parameters
    ----------
    old, new : dict
        From ``snapshot``.

    Returns
    -------
    CompatibilityReport

    Raises
    ------
    CompatibilityError
        If they are of different packages.

    Examples
    --------
    >>> from omopbridge import compare, snapshot
    >>> stats = snapshot("stats")  # doctest: +SKIP
    >>> compare(stats, stats).breaking  # doctest: +SKIP
    False
    """
    pkg_old, pkg_new = old["package"], new["package"]
    if pkg_old["name"] != pkg_new["name"]:
        raise CompatibilityError(f"cannot compare {pkg_old['name']} with {pkg_new['name']}")
    report = CompatibilityReport(pkg_old["name"], pkg_old["version"], pkg_new["version"])
    ch = report.changes
    ex_old = {e["name"]: e["kind"] for e in old["exports"]}
    ex_new = {e["name"]: e["kind"] for e in new["exports"]}
    for n in sorted(set(ex_old) - set(ex_new)):
        kind = "function_removed" if ex_old[n] == "function" else "export_removed"
        ch.append(Change(kind, "breaking", f"`{n}` is no longer exported", n))
    for n in sorted(set(ex_new) - set(ex_old)):
        kind = "function_added" if ex_new[n] == "function" else "export_added"
        ch.append(Change(kind, "additive", f"`{n}` is newly exported ({ex_new[n]})", n))
    for n in sorted(set(ex_old) & set(ex_new)):
        if ex_old[n] != ex_new[n]:
            ch.append(Change("kind_changed", "breaking", f"`{n}` changed from {ex_old[n]} to "
                             f"{ex_new[n]}", n, None, ex_old[n], ex_new[n]))
    fo, fn = old.get("functions") or {}, new.get("functions") or {}
    for n in sorted(set(fo) & set(fn)):
        _compare_function(n, fo[n], fn[n], ch, report.possible_renames)
    return report


def check(package: Any, baseline: Union[Dict[str, Any], str, "os.PathLike[str]"], *,
          policy: str = "report") -> CompatibilityReport:
    """Compare a loaded package with a baseline snapshot.

    Parameters
    ----------
    package : Package
    baseline : dict, str or path
        A snapshot, or a file holding one.
    policy : {"report", "warn", "strict"}, default "report"
        ``"report"`` is informational only. ``"warn"`` gives a warning when anything could affect
        existing code. ``"strict"`` raises an error on breaking changes.

    Returns
    -------
    CompatibilityReport

    Raises
    ------
    CompatibilityError
        With ``"strict"``, on breaking changes.
    ValueError
        For an unknown policy.

    Warns
    -----
    CompatibilityWarning
        With ``"warn"``, on breaking or behavioural changes.
    """
    if policy not in ("report", "warn", "strict"):
        raise ValueError("policy must be 'report', 'warn' or 'strict'")
    base = baseline if isinstance(baseline, dict) else load_snapshot(baseline)
    report = compare(base, snapshot(package))
    relevant = [c for c in report.changes if c.severity in ("breaking", "behavioural")]
    if policy == "warn" and relevant:
        warnings.warn(f"{report.package} {report.old_version} -> {report.new_version}: "
                      f"{len(relevant)} interface change(s); see the compatibility report",
                      CompatibilityWarning, stacklevel=2)
    if policy == "strict" and report.breaking:
        raise CompatibilityError(report.to_markdown())
    return report


__all__ = ["Change", "CompatibilityReport", "check", "compare", "load_snapshot", "save_snapshot",
           "snapshot"]
