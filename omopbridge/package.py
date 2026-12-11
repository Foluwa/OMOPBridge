"""Dynamic package and function proxies: naming, discovery and dispatch."""
from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import conversion, introspection
from .exceptions import AmbiguousNameError, ArgumentError, ExportNotFoundError
from .objects import RObject
from .runtime import plain

_CONVERT_MODES = ("auto", "preserve", "native", "numpy", "pandas")


class Package:
    """Proxy for an installed R package namespace.

    ``pkg.fn`` resolves an exact export or its unique snake_case alias;
    ``pkg['exact.name']`` resolves only the exact R name. Attributes defined on
    this class (``name``, ``version``, ``describe``...) take precedence over R
    exports of the same name: use ``pkg['version']`` for those.

    ``import_package`` returns these; you do not create them.

    Attributes
    ----------
    name : str
        The R package.
    version : str
        The loaded version.
    path : str
        Where it is installed.

    Examples
    --------
    >>> from omopbridge import import_package
    >>> stats = import_package("stats")  # doctest: +SKIP
    >>> stats.t_test([1, 2, 3, 4])  # R's t.test  # doctest: +SKIP
    >>> stats["t.test"]([1, 2, 3, 4])  # doctest: +SKIP

    For R's own documentation of a function:

    >>> help(stats.t_test)  # doctest: +SKIP
    """

    def __init__(self, runtime: Any, name: str, lib_loc: Optional[List[str]] = None):
        self._runtime = runtime
        self.name = name
        self._lib_loc = lib_loc
        info = plain(runtime.run("package_info", runtime.strs([name])))
        exports = info["exports"]
        exports = [] if exports is None else (exports if isinstance(exports, list) else [exports])
        self.version: str = info["version"]
        self.path: str = info["path"]
        self._exports: Tuple[str, ...] = tuple(sorted(exports))
        self._export_set = frozenset(self._exports)
        aliases: Dict[str, List[str]] = {}
        for export in self._exports:
            alias = introspection.python_name(export)
            if alias and alias != export:
                aliases.setdefault(alias, []).append(export)
        self._aliases = aliases
        self._functions: Dict[str, "RFunction"] = {}
        self._is_function: Optional[Dict[str, bool]] = None

    # -- discovery -------------------------------------------------------------
    def list_exports(self) -> List[str]:
        """All exported names (functions and other objects), sorted."""
        return list(self._exports)

    def list_functions(self) -> List[str]:
        """Exported names that are functions, sorted."""
        if self._is_function is None:
            rt = self._runtime
            flags = plain(rt.run("is_function_export", rt.strs([self.name]),
                                 rt.strs(list(self._exports))))
            flags = [] if flags is None else (flags if isinstance(flags, list) else [flags])
            self._is_function = dict(zip(self._exports, flags))
        return [n for n in self._exports if self._is_function.get(n)]

    def aliases(self) -> Dict[str, str]:
        """Unambiguous snake_case alias -> exact R name.

        Returns
        -------
        dict of str to str
        """
        return {a: names[0] for a, names in self._aliases.items()
                if len(names) == 1 and a not in self._export_set}

    def resolve(self, name: str) -> str:
        """Map an exact R name or a unique alias to the exact R name.

        Parameters
        ----------
        name : str

        Returns
        -------
        str

        Raises
        ------
        ExportNotFoundError
            If the package exports no such name. Close matches are suggested.
        AmbiguousNameError
            If the alias matches more than one R name.
        """
        if name in self._export_set:
            return name
        candidates = self._aliases.get(name, [])
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            raise AmbiguousNameError(
                f"{name!r} is an alias for several {self.name} exports {candidates}; "
                f"use the exact name, e.g. {self.name}[{candidates[0]!r}]")
        close = difflib.get_close_matches(name, list(self._exports) + list(self._aliases), n=3)
        hint = f" Did you mean {', '.join(close)}?" if close else ""
        raise ExportNotFoundError(f"R package {self.name!r} has no export {name!r}.{hint}")

    def describe(self, name: str) -> Dict[str, Any]:
        """JSON-compatible metadata for an export (by exact name or alias).

        Shorter than ``function_metadata``, and without R's documentation.

        Parameters
        ----------
        name : str

        Returns
        -------
        dict
            For a function, its ``"parameters"`` among others.

        Raises
        ------
        ExportNotFoundError, AmbiguousNameError
            As in ``resolve``.
        """
        exact = self.resolve(name)
        value = self._raw(exact)
        if not _is_function(value, self._runtime):
            return {"schema_version": introspection.SCHEMA_VERSION, "package": self.name,
                    "package_version": self.version, "name": exact,
                    "python_name": introspection.python_name(exact), "kind": "data",
                    "parameters": [], "provenance": "introspection"}
        return introspection.describe_function(self, exact, value)

    def metadata(self) -> Dict[str, Any]:
        """Package-level JSON-compatible metadata.

        Returns
        -------
        dict
            The package's name and version, and every export with its kind.
        """
        functions = set(self.list_functions())
        return {
            "schema_version": introspection.SCHEMA_VERSION,
            "package": {"name": self.name, "version": self.version},
            "exports": [{"name": n, "python_name": introspection.python_name(n),
                         "kind": "function" if n in functions else "data"} for n in self._exports],
            "provenance": "introspection",
        }

    def function_metadata(self, name: str, *, documentation: bool = True) -> Dict[str, Any]:
        """Structured, provenance-labelled metadata for one function (schema 1.0).

        Parameters
        ----------
        name : str
            Exact R name or alias.
        documentation : bool, default True
            Include text from the function's R help page.

        Returns
        -------
        dict
            Including ``"signature"``, ``"parameters"`` and ``"documentation"``.

        Raises
        ------
        ExportNotFoundError
            If there is no such export, or it is not a function.
        AmbiguousNameError
            If the alias matches more than one R name.

        Notes
        -----
        ``required`` means "has no default". R evaluates arguments lazily, so a call that omits one
        fails only if the function uses it.
        """
        exact = self.resolve(name)
        value = self._raw(exact)
        if not _is_function(value, self._runtime):
            raise ExportNotFoundError(f"{self.name}::{exact} is not a function")
        return introspection.function_metadata(self, exact, value, documentation=documentation)

    def package_info(self) -> Dict[str, Any]:
        """DESCRIPTION-derived package facts and installation provenance (reflection).

        Returns
        -------
        dict
            Name, version, location, DESCRIPTION fields, where the package came from, and a check of its
            dependencies. System requirements are reported, never claimed satisfied.
        """
        from .environment import package_provenance, read_description
        desc = read_description(self.path) or {}
        keep = ("Title", "Description", "License", "Depends", "Imports", "LinkingTo", "Suggests",
                "URL", "BugReports", "Maintainer", "Packaged", "Built", "NeedsCompilation",
                "biocViews", "SystemRequirements")
        return {
            "name": self.name, "version": self.version,
            "path": self.path, "library": str(Path(self.path).parent),
            "description": {k: desc[k] for k in keep if k in desc},
            "provenance": package_provenance(self.path, desc),
            # dependency closure check (cached): declared system requirements are reported,
            # never claimed satisfied
            "dependencies": self._runtime.dependency_report(self.name, self._lib_loc),
            "source": "reflection",
        }

    def export_metadata(self, path: Any = None, *, functions: bool = True,
                        documentation: bool = True) -> Dict[str, Any]:
        """Complete JSON-compatible package metadata for external applications.

        Includes package facts and provenance, every export, and (``functions=True``)
        ``function_metadata`` for every exported function.

        Parameters
        ----------
        path : str or path, optional
            Also write the JSON (UTF-8) to this file, replacing any there.
        functions : bool, default True
            Include every function's metadata.
        documentation : bool, default True
            Include text from the R help pages.

        Returns
        -------
        dict
        """
        import json
        from . import __version__
        fnames = self.list_functions()
        doc: Dict[str, Any] = {
            "schema_version": introspection.METADATA_SCHEMA_VERSION,
            "generator": {"name": "omopbridge", "version": __version__},
            "r_version": self._runtime.r_version,
            "package": self.package_info(),
            "exports": [{"name": n, "python_name": introspection.python_name(n),
                         "kind": "function" if n in fnames else "data"} for n in self._exports],
            "aliases": self.aliases(),
            "functions": {n: self.function_metadata(n, documentation=documentation)
                          for n in fnames} if functions else None,
            "datasets": self.list_datasets(),
        }
        if path is not None:
            Path(path).write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")
        return doc

    def list_datasets(self) -> List[str]:
        """Datasets shipped with the package (``utils::data(package=)``)."""
        rt = self._runtime
        lib = rt.backend.null() if self._lib_loc is None else rt.strs(self._lib_loc)
        items = plain(rt.run("datasets", rt.strs([self.name]), lib))
        items = [] if items is None else (items if isinstance(items, list) else [items])
        return sorted(item.split(" (")[0] for item in items)

    def dataset(self, name: str, *, convert: str = "preserve") -> Any:
        """Load a package dataset without attaching it anywhere.

        Parameters
        ----------
        name : str
            One of ``list_datasets``.
        convert : {"auto", "preserve", "native", "numpy", "pandas"}, default "preserve"
            How to return it; see ``RFunction.invoke``.

        Returns
        -------
        object
            By default an RObject.

        Raises
        ------
        ExportNotFoundError
            If the package has no such dataset.
        """
        rt = self._runtime
        lib = rt.backend.null() if self._lib_loc is None else rt.strs(self._lib_loc)
        items = plain(rt.run("datasets", rt.strs([self.name]), lib)) or []
        items = items if isinstance(items, list) else [items]
        item = name
        for entry in items:
            obj, _, file = entry.partition(" (")
            if obj == name:
                item = file.rstrip(")") or obj
                break
        else:
            raise ExportNotFoundError(f"R package {self.name!r} has no dataset {name!r}")
        with rt.session():   # conversion reads R memory: keep it under the lock
            value = rt.run("load_dataset", rt.strs([self.name]), rt.strs([item]), rt.strs([name]), lib)
            return _convert_result(value, rt, convert)

    # -- access ----------------------------------------------------------------
    def _raw(self, exact: str) -> Any:
        rt = self._runtime
        return rt.run("get_export", rt.strs([self.name]), rt.strs([exact]))

    def _get(self, exact: str) -> Any:
        fn = self._functions.get(exact)
        if fn is not None:
            return fn
        value = self._raw(exact)
        rt = self._runtime
        if _is_function(value, rt):
            fn = self._functions[exact] = RFunction(self, exact, value)
            return fn
        return conversion.from_r(value, rt)

    def __getitem__(self, name: str) -> Any:
        if name not in self._export_set:
            raise ExportNotFoundError(f"R package {self.name!r} has no export {name!r} "
                                      "(item access requires the exact R name)")
        return self._get(name)

    def __getattr__(self, attr: str) -> Any:
        if attr.startswith("_"):
            raise AttributeError(attr)
        return self._get(self.resolve(attr))

    def __dir__(self) -> List[str]:
        names = {n for n in self._exports if n.isidentifier()} | set(self.aliases())
        return sorted(set(super().__dir__()) | names)

    def __repr__(self) -> str:
        return f"<R package {self.name} {self.version}>"


class RFunction:
    """Callable proxy for an exported R function.

    Positional and keyword arguments are converted centrally and passed to the
    original R function; omitted arguments stay omitted so R evaluates defaults.
    Keyword names may be exact R names or unique snake_case aliases.

    You get these from a package (``dplyr.filter``). ``help(dplyr.filter)`` shows the function's
    own R documentation.

    Raises
    ------
    ArgumentError
        When called with an argument the R function does not have.
    AmbiguousNameError
        When an alias matches more than one argument.
    RExecutionError
        When R signals an error.
    KeyboardInterrupt
        When Ctrl-C stops R (main thread only). Partial effects are not undone.

    Warns
    -----
    RWarning
        For each R warning, following R's ``options(warn=)``.
    """

    def __init__(self, package: Package, name: str, value: Any):
        self._package = package
        self._name = name
        self._value = value
        self.__name__ = introspection.python_name(name) or name
        self.__qualname__ = f"{package.name}::{name}"
        self._formals: Any = None
        self._formals_loaded = False
        self._method_args: Optional[List[str]] = None

    @property
    def r_name(self) -> str:
        """The exact R name."""
        return self._name

    def __omopbridge_sexp__(self, rt: Any) -> Any:
        """The R function itself, so it can be passed to other R functions."""
        if rt is not self._package._runtime:
            from .exceptions import InvalidHandleError
            raise InvalidHandleError("this R function belongs to another runtime")
        return self._value

    @property
    def __doc__(self) -> str:  # type: ignore[override]
        rt = self._package._runtime
        text = introspection.help_text(self._package.name, self._name, rt)
        sig = self.__signature__
        header = f"{self._package.name}::{self._name}{sig if sig else '(...)'}"
        return header + ("\n\n" + text if text else "")

    @property
    def __signature__(self) -> Any:
        return introspection.signature(self._load_formals())

    def _load_formals(self) -> Any:
        if not self._formals_loaded:
            self._formals = introspection.formals(self._value, self._package._runtime)
            self._formals_loaded = True
        return self._formals

    def describe(self) -> Dict[str, Any]:
        """JSON-compatible metadata for this function; see ``Package.describe``.

        Returns
        -------
        dict
        """
        return self._package.describe(self._name)

    def __repr__(self) -> str:
        return f"<R function {self._package.name}::{self._name}>"

    # -- argument handling -----------------------------------------------------
    def _resolve_keyword(self, key: str, formal_names: Optional[List[str]], has_dots: bool) -> str:
        if formal_names is None:  # no introspectable formals: pass through unchanged
            return key
        if key in formal_names:
            return key
        if key.endswith("_") and key[:-1] in formal_names:  # keyword escape, e.g. in_
            return key[:-1]
        matches = [f for f in formal_names if f != "..." and introspection.python_name(f) == key]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise AmbiguousNameError(f"argument {key!r} matches {matches} of {self.__qualname__}; "
                                     "pass the exact R name with **{...}")
        if has_dots:
            info = self._load_formals()
            if info and info["s3_generic"]:
                if self._method_args is None:
                    self._method_args = introspection.s3_method_arguments(
                        self._package.name, self._name, self._package._runtime)
                if key in self._method_args:
                    return key
                matches = sorted({f for f in self._method_args if introspection.python_name(f) == key})
                if len(matches) == 1:
                    return matches[0]
                if len(matches) > 1:
                    raise AmbiguousNameError(
                        f"argument {key!r} matches method arguments {matches} of "
                        f"{self.__qualname__}; pass the exact R name with **{{...}}")
            return key  # forwarded through R's ...
        valid = ", ".join(f for f in formal_names)
        raise ArgumentError(f"{self.__qualname__}() has no argument {key!r} (arguments: {valid})")

    def _match(self, kwargs: Mapping[str, Any]) -> List[Tuple[str, Any]]:
        info = self._load_formals()
        formal_names = None if info is None else [p["name"] for p in info["parameters"]]
        if info is not None and info["type"] != "closure" and not formal_names:
            formal_names = None
        has_dots = formal_names is None or "..." in formal_names
        out: List[Tuple[str, Any]] = []
        used: Dict[str, str] = {}
        for key, value in kwargs.items():
            r_key = self._resolve_keyword(key, formal_names, has_dots)
            if r_key in used:
                raise ArgumentError(f"{self.__qualname__}() got {used[r_key]!r} and {key!r} "
                                    f"for the same R argument {r_key!r}")
            used[r_key] = key
            out.append((r_key, value))
        return out

    # -- invocation ------------------------------------------------------------
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.invoke(args, kwargs)

    def invoke(self, args: Sequence[Any] = (), kwargs: Optional[Mapping[str, Any]] = None, *,
               convert: str = "auto") -> Any:
        """Call with explicit options kept apart from R arguments.

        Use it to choose the conversion, or to pass an R argument whose name Python does not allow.

        Parameters
        ----------
        args : sequence, optional
            Positional arguments.
        kwargs : mapping, optional
            Named arguments.
        convert : {"auto", "preserve", "native", "numpy", "pandas"}, default "auto"
            ``"auto"``: lossless plain values become Python, others RObject.
            ``"preserve"``: always RObject (NULL becomes None).
            The others convert as ``RObject.to_python`` does.

        Returns
        -------
        object

        Raises
        ------
        ValueError
            For an unknown ``convert``.
        ArgumentError, AmbiguousNameError, RExecutionError
            As when calling the function.

        Examples
        --------
        >>> from omopbridge import import_package, r
        >>> base = import_package("base")  # doctest: +SKIP
        >>> values = r.vector([1, 2, None], "double")  # doctest: +SKIP
        >>> base.mean.invoke([values], {"na.rm": True})  # doctest: +SKIP
        1.5
        """
        pairs = [("", a) for a in args] + self._match(kwargs or {})
        return invoke_r(self._package._runtime, self._package.name, self._name, None, pairs, convert)


def invoke_r(rt: Any, package: Optional[str], name: str, fun: Any, pairs: Sequence[Tuple[str, Any]],
             convert: str) -> Any:
    """The one invocation path for R functions: package exports (``package``/``name``) and
    R function values (``fun``, a backend handle, e.g. an R6 method). Converts arguments
    centrally (``r.missing`` omitted, ``r.expr`` spliced), captures R errors and warnings,
    and converts the result per ``convert``."""
    if convert not in _CONVERT_MODES:
        raise ValueError(f"convert must be one of {_CONVERT_MODES}")
    names, values, kinds = [], [], []
    with rt.session():
        for key, value in pairs:
            names.append(key)
            if value is conversion.missing:
                kinds.append("missing")
                values.append(rt.backend.null())
            elif isinstance(value, RObject) and value._expression:
                kinds.append("code")
                values.append(rt.check_owned(value))
            else:
                kinds.append("value")
                values.append(conversion.to_r(value, rt))
        result = rt.call(package, name, fun, names, values, kinds)
        return _convert_result(result, rt, convert)   # conversion reads R memory: under the lock


def _is_function(value: Any, rt: Any) -> bool:
    return bool(plain(rt.run("is_function", value)))


def _convert_result(value: Any, rt: Any, convert: str) -> Any:
    if convert == "auto":
        return conversion.from_r(value, rt)
    obj = conversion.wrap(value, rt)
    if convert == "preserve" or obj is None:
        return obj
    return obj.to_python(converter=convert)
