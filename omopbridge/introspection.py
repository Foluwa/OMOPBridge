"""Function metadata discovered from the live R namespace (never by calling the function)."""
from __future__ import annotations

import inspect as _inspect
import keyword
import re
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = "0.1"
_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9._]*$")


def python_name(r_name: str) -> Optional[str]:
    """snake_case alias for an R name, or None if no sensible identifier exists.

    ``t.test`` -> ``t_test``; ``generateConceptCohortSet`` -> ``generate_concept_cohort_set``;
    ``readRDS`` -> ``read_rds``. Python keywords gain a trailing underscore.
    """
    if not _IDENT.match(r_name):
        return None
    s = r_name.replace(".", "_")
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    s = re.sub(r"_+", "_", s).lower()
    if not s.isidentifier():
        return None
    return s + "_" if keyword.iskeyword(s) else s


class RDefault:
    """An unevaluated R default expression, shown in Python signatures."""

    def __init__(self, text: str):
        self.text = text

    def __repr__(self) -> str:
        return self.text


def formals(fn_sexp: Any, rt: Any) -> Optional[Dict[str, Any]]:
    """Formal arguments of an R function, or None when R exposes none (some primitives)."""
    from .runtime import plain
    info = rt.run("formals_info", fn_sexp)
    data = plain(info)
    if data is None:
        return None

    def as_list(v: Any) -> List[Any]:
        return [] if v is None else (v if isinstance(v, list) else [v])

    names = as_list(data["names"])
    params = []
    for i, name in enumerate(names):
        missing = as_list(data["missing"])[i]
        params.append({
            "name": name,
            "python_name": None if name == "..." else (python_name(name) or name),
            "variadic": name == "...",
            "required": bool(missing) and name != "...",
            "default": None if missing else as_list(data["defaults"])[i],
            "default_kind": "missing" if missing else (
                "literal" if as_list(data["literal"])[i] else "expression"),
            "type": "unknown",
            "type_source": "unknown",
        })
    return {"parameters": params, "type": data["type"],
            "s3_generic": bool(data["s3_generic"]), "s4_generic": bool(data["s4_generic"])}


def s3_method_arguments(package: str, name: str, rt: Any) -> List[str]:
    from .runtime import plain
    res = plain(rt.run("s3_method_args", rt.ro.StrVector([name]), rt.ro.StrVector([package])))
    return [] if res is None else (res if isinstance(res, list) else [res])


def help_text(package: str, name: str, rt: Any) -> Optional[str]:
    from .runtime import plain
    return plain(rt.run("help_text", rt.ro.StrVector([package]), rt.ro.StrVector([name])))


def signature(info: Optional[Dict[str, Any]]) -> Optional[_inspect.Signature]:
    """A Python signature mirroring R formals (R defaults shown unevaluated)."""
    if info is None:
        return None
    P = _inspect.Parameter
    params, seen, after_dots = [], set(), False
    for p in info["parameters"]:
        if p["variadic"]:
            params += [P("args", P.VAR_POSITIONAL), P("kwargs", P.VAR_KEYWORD)]
            after_dots = True
            continue
        pname = p["python_name"]
        if not pname or not pname.isidentifier() or pname in seen:
            return None
        seen.add(pname)
        default = P.empty if p["default_kind"] == "missing" else RDefault(p["default"])
        params.append(P(pname, P.KEYWORD_ONLY if after_dots else P.POSITIONAL_OR_KEYWORD,
                        default=default))
    if after_dots:  # VAR_KEYWORD must be last
        kw = [p for p in params if p.kind == P.VAR_KEYWORD]
        params = [p for p in params if p.kind != P.VAR_KEYWORD] + kw
        if {"args", "kwargs"} & seen:
            return None
    try:
        return _inspect.Signature(params)
    except ValueError:
        return None


def describe_function(package: Any, name: str, fn_sexp: Any) -> Dict[str, Any]:
    info = formals(fn_sexp, package._runtime)
    kind = "function" if info is None or info["type"] == "closure" else "primitive"
    return {
        "schema_version": SCHEMA_VERSION,
        "package": package.name,
        "package_version": package.version,
        "name": name,
        "python_name": python_name(name),
        "kind": kind,
        "parameters": [] if info is None else [p["name"] for p in info["parameters"]],
        "arguments": None if info is None else info["parameters"],
        "variadic": bool(info and any(p["variadic"] for p in info["parameters"])),
        "s3_generic": bool(info and info["s3_generic"]),
        "s4_generic": bool(info and info["s4_generic"]),
        "provenance": "introspection",
        "compatibility_status": "untested",
    }
