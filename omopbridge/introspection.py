"""Function and package metadata discovered from the live R namespace.

Nothing is learned by calling package functions. Every Phase 4 field records where
it came from (``source``):

* ``reflection``: R's own view of the object (formals, exports, DESCRIPTION);
* ``documentation``: the installed Rd help page;
* ``inferred``: derived by a stated rule (``basis``), e.g. the class of a literal default;
* ``curated``: supplied by a person through ``annotate``.

Types and constraints are never invented. When none of these sources gives one,
``type`` is ``{"value": None, "source": "unknown"}``. Defaults are R expressions
kept as deparsed text and are never evaluated.
"""
from __future__ import annotations

import inspect as _inspect
import keyword
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

SCHEMA_VERSION = "0.1"           # describe() / metadata(): Phase 2 shape, unchanged
METADATA_SCHEMA_VERSION = "1.0"  # function_metadata() / Package.export_metadata(): Phase 4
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


def _as_list(v: Any) -> List[Any]:
    return [] if v is None else (v if isinstance(v, list) else [v])


def formals(fn_sexp: Any, rt: Any) -> Optional[Dict[str, Any]]:
    """Formal arguments of an R function, or None when R exposes none (some primitives)."""
    from .runtime import plain
    data = plain(rt.run("formals_info", fn_sexp))
    if data is None:
        return None
    names = _as_list(data["names"])
    classes = _as_list(data.get("literal_class"))
    params = []
    for i, name in enumerate(names):
        missing = _as_list(data["missing"])[i]
        params.append({
            "name": name,
            "python_name": None if name == "..." else (python_name(name) or name),
            "variadic": name == "...",
            "required": bool(missing) and name != "...",
            "default": None if missing else _as_list(data["defaults"])[i],
            "default_kind": "missing" if missing else (
                "literal" if _as_list(data["literal"])[i] else "expression"),
            "type": "unknown",
            "type_source": "unknown",
            "_literal_class": classes[i] if i < len(classes) else "",
        })
    return {"parameters": params, "type": data["type"],
            "s3_generic": bool(data["s3_generic"]), "s4_generic": bool(data["s4_generic"])}


def _public(param: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in param.items() if not k.startswith("_")}


def s3_method_arguments(package: str, name: str, rt: Any) -> List[str]:
    from .runtime import plain
    return _as_list(plain(rt.run("s3_method_args", rt.strs([name]), rt.strs([package]))))


def help_text(package: str, name: str, rt: Any) -> Optional[str]:
    from .runtime import plain
    return plain(rt.run("help_text", rt.strs([package]), rt.strs([name])))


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
    """Compact Phase 2 description (kept stable; see ``function_metadata``)."""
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
        "arguments": None if info is None else [_public(p) for p in info["parameters"]],
        "variadic": bool(info and any(p["variadic"] for p in info["parameters"])),
        "s3_generic": bool(info and info["s3_generic"]),
        "s4_generic": bool(info and info["s4_generic"]),
        "provenance": "introspection",
        "compatibility_status": "untested",
    }


# -- Phase 4: structured, provenance-labelled metadata -----------------------------------
_CURATED: Dict[Tuple[str, str, str], Dict[str, Any]] = {}


def annotate(package: str, function: str, argument: str, *, type: Optional[str] = None,
             choices: Optional[Sequence[Any]] = None, note: Optional[str] = None) -> None:
    """Record curated (manually supplied) type information for one argument.

    Curated entries are reported with ``source: "curated"``, separately from what
    reflection or documentation says. They describe; they are not enforced.

    Parameters
    ----------
    package, function, argument : str
        The R names.
    type : str, optional
        The type to report. Give this, ``choices`` or both.
    choices : sequence, optional
        The allowed values.
    note : str, optional

    Raises
    ------
    ValueError
        If neither ``type`` nor ``choices`` is given.

    Examples
    --------
    >>> from omopbridge import annotate
    >>> annotate("stats", "sd", "na.rm", type="logical", choices=[True, False])
    """
    if type is None and not choices:
        raise ValueError("annotate() needs type= or choices=")
    entry: Dict[str, Any] = {"type": type}
    if choices:
        entry["choices"] = list(choices)
    if note:
        entry["note"] = note
    _CURATED[(package, function, argument)] = entry


def clear_annotations() -> None:
    _CURATED.clear()


def rd_documentation(package: str, name: str, rt: Any) -> Optional[Dict[str, Any]]:
    """Title, description, value and per-argument text from the installed Rd page."""
    from .runtime import plain
    data = plain(rt.run("rd_info", rt.strs([package]), rt.strs([name])))
    if not data:
        return None
    args: Dict[str, str] = {}
    for n, t in zip(_as_list(data.get("arg_names")), _as_list(data.get("arg_text"))):
        args.setdefault(n, t)
    return {"topic": data.get("topic") or None, "title": data.get("title") or None,
            "description": data.get("description") or None, "value": data.get("value") or None,
            "arguments": args, "source": "documentation"}


def _type_info(package: str, function: str, p: Dict[str, Any]) -> Dict[str, Any]:
    curated = _CURATED.get((package, function, p["name"]))
    if curated:
        return {"value": curated["type"], "source": "curated",
                **{k: curated[k] for k in ("choices", "note") if k in curated}}
    if p.get("_literal_class"):
        return {"value": p["_literal_class"], "source": "inferred",
                "basis": "class of the literal default; R does not enforce it"}
    return {"value": None, "source": "unknown"}


def signature_text(name: str, params: Sequence[Dict[str, Any]]) -> str:
    """``sd(x, na.rm = FALSE)``, as R usage shows it (defaults as deparsed text)."""
    parts = [p["name"] if p["default_kind"] == "missing" or p["variadic"]
             else f"{p['name']} = {p['default']}" for p in params]
    fn = name if _IDENT.match(name) else f"`{name}`"
    return f"{fn}({', '.join(parts)})"


def function_metadata(package: Any, name: str, fn_sexp: Any, *,
                      documentation: bool = True) -> Dict[str, Any]:
    """Machine-readable metadata for one exported function (schema 1.0).

    ``required`` means "has no default". R evaluates arguments lazily, so a call
    that omits one fails only if the function body uses it.
    """
    rt = package._runtime
    info = formals(fn_sexp, rt)
    docs = rd_documentation(package.name, name, rt) if documentation else None
    doc_args = (docs or {}).get("arguments", {})
    params: List[Dict[str, Any]] = []
    after_dots = False
    for pos, p in enumerate(info["parameters"] if info else []):
        doc_text = doc_args.get(p["name"])
        params.append({
            "name": p["name"],
            "python_name": p["python_name"],
            "position": pos,
            "variadic": p["variadic"],
            "keyword_only": after_dots and not p["variadic"],
            "required": p["required"],
            "default": None if p["default_kind"] == "missing" else {
                "expression": p["default"], "kind": p["default_kind"], "evaluated": False},
            "type": {"value": None, "source": "unknown"} if p["variadic"]
            else _type_info(package.name, name, p),
            "documentation": None if doc_text is None else {"text": doc_text,
                                                            "source": "documentation"},
            "source": "reflection",
        })
        after_dots = after_dots or p["variadic"]
    s3 = bool(info and info["s3_generic"])
    return {
        "schema_version": METADATA_SCHEMA_VERSION,
        "kind": "function",
        "package": package.name,
        "package_version": package.version,
        "name": name,
        "python_name": python_name(name),
        "r_type": None if info is None else info["type"],
        "formals_available": info is not None,
        "signature": None if info is None else {
            "text": signature_text(name, info["parameters"]), "source": "reflection"},
        "parameters": params,
        "variadic": any(p["variadic"] for p in params),
        "s3_generic": s3,
        "s4_generic": bool(info and info["s4_generic"]),
        "s3_method_arguments": {"names": s3_method_arguments(package.name, name, rt),
                                "source": "reflection"} if s3 else None,
        "documentation": None if docs is None else {
            k: docs[k] for k in ("topic", "title", "description", "value", "source")},
        "compatibility_status": "untested",
    }


def validate_arguments(metadata: Mapping[str, Any], values: Mapping[str, Any]) -> List[Dict[str, str]]:
    """Check argument *names* against ``Package.function_metadata`` output, without R.

    Intended for dynamic forms and pre-flight checks in external applications. Only reflection
    facts are checked: unknown names, duplicates, and arguments without defaults (a warning,
    because R evaluates lazily). Values are not judged, because R declares no types.

    Parameters
    ----------
    metadata : mapping
        From ``Package.function_metadata``.
    values : mapping
        The arguments to check. Keys may be exact R names or Python aliases.

    Returns
    -------
    list of dict
        One entry per problem, with ``"argument"``, ``"severity"``, ``"code"`` and ``"message"``.
        Empty if there are none.

    Examples
    --------
    >>> from omopbridge import import_package, validate_arguments
    >>> sd = import_package("stats").function_metadata("sd")  # doctest: +SKIP
    >>> validate_arguments(sd, {"x": [1, 2], "na_rm": True})  # doctest: +SKIP
    []
    """
    params = metadata.get("parameters") or []
    by_name = {p["name"]: p for p in params if not p["variadic"]}
    by_alias = {p["python_name"]: p for p in params if p.get("python_name")}
    variadic = any(p["variadic"] for p in params)
    issues: List[Dict[str, str]] = []
    given: Dict[str, str] = {}
    for key in values:
        p = by_name.get(key) or by_alias.get(key)
        if p is None:
            if not variadic:
                issues.append({"argument": key, "severity": "error", "code": "unknown_argument",
                               "message": f"{metadata.get('name')}() has no argument {key!r}"})
            continue
        if p["name"] in given:
            issues.append({"argument": key, "severity": "error", "code": "duplicate_argument",
                           "message": f"{key!r} and {given[p['name']]!r} both set {p['name']!r}"})
        given[p["name"]] = key
    for p in params:
        if p["required"] and p["name"] not in given:
            issues.append({"argument": p["name"], "severity": "warning", "code": "no_default",
                           "message": f"{p['name']!r} has no default; R raises an error only if "
                                      "the function uses it"})
    return issues
