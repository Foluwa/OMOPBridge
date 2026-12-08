"""OMOPBridge side of the validation framework.

A benchmark's ``bridge.py`` calls the original R functions through OMOPBridge's
Python proxies, then records results::

    from validation.bridge import Recorder
    rec = Recorder.from_argv()          # parameters + output path from the runner
    ...
    rec.record("incidence", result)     # an R data frame or vector handle
    rec.write()

Values are encoded from the *Python-converted* data (``RObject.to_pandas()``), so
OMOPBridge's conversion is part of what is validated. The only thing asked of R is
which doubles are NaN, because pandas merges R's NA and NaN. The encoding is
identical to ``omb_canon()`` in validation/R/omb_validation.R.
"""
from __future__ import annotations

import json
import os
import math
import platform
import sys
import time
from typing import Any, Dict, List, Optional


def _encode_float(v: Any) -> Optional[str]:
    if v is None:
        return None
    try:
        import pandas as pd
        if pd.isna(v):
            return None
    except ImportError:
        pass
    v = float(v)
    if math.isinf(v):
        return "Inf" if v > 0 else "-Inf"
    return repr(v)


def canon(obj: Any) -> Dict[str, Any]:
    """Canonical table for an R data frame or vector handle (see validation.compare)."""
    import pandas as pd
    from omopbridge import RObject, import_package
    base = import_package("base")
    if obj is None:  # R NULL (OMOPBridge returns None for NULL)
        return {"kind": "NULL", "object_class": ["NULL"], "columns": [], "classes": {},
                "nrow": [0], "data": {}}
    if not isinstance(obj, RObject):
        raise TypeError("record R object handles (call with convert='preserve' if needed)")
    if obj.is_lazy_table:
        raise TypeError("collect lazy tables explicitly before recording")
    if base.is_list(obj) and "data.frame" not in obj.classes:
        return _canon_list(obj, base)
    kind = "data.frame" if "data.frame" in obj.classes else "vector"
    object_class = _as_list(base["class"](obj))
    if kind == "data.frame":
        classes = base.lapply(obj, base["class"]).to_python()
        frame = obj.to_pandas()
        columns = list(frame.columns)
        nan_mask = {}
        for c in columns:
            if "numeric" in _as_list(classes[c]) or "difftime" in _as_list(classes[c]):
                column = base["[["].invoke([obj, c], {}, convert="preserve")
                if base.is_double(column):
                    nan_mask[c] = base.is_nan(base.unname(column))
    else:
        classes = {"value": base["class"](obj)}
        series = obj.to_python(converter="pandas")
        frame = pd.DataFrame({"value": series.reset_index(drop=True)})
        columns = ["value"]
        nan_mask = {"value": base.is_nan(base.unname(obj))} if base.is_double(obj) else {}
    data: Dict[str, List[Any]] = {}
    for c in columns:
        cls = _as_list(classes[c])
        col = frame[c]
        if "integer64" in cls:
            vals = [None if pd.isna(v) else str(int(v)) for v in col]
        elif "Date" in cls:
            # explicit zero padding: strftime("%Y") does not pad years < 1000 on Linux (glibc)
            vals = [None if pd.isna(v) else f"{v.year:04d}-{v.month:02d}-{v.day:02d}" for v in col]
        elif "POSIXct" in cls:
            vals = [None if pd.isna(v) else repr(v.timestamp()) for v in col]
        elif "numeric" in cls or "difftime" in cls:
            mask = _as_list(nan_mask.get(c, [False] * len(col)))
            vals = ["NaN" if m else _encode_float(v) for v, m in zip(col, mask)]
        else:
            vals = [None if (v is None or (not isinstance(v, str) and pd.isna(v))) else
                    (v.item() if hasattr(v, "item") else v) for v in col]
        data[c] = vals
    return {"kind": kind, "object_class": object_class, "columns": columns, "classes": {c: _as_list(classes[c]) for c in columns},
            "nrow": [len(frame)], "data": data}


def _canon_list(obj: Any, base: Any) -> Dict[str, Any]:
    """A list of atomic vectors (e.g. a codelist): rows (name, position, value), as
    ``omb_canon_list`` in R. Each element is encoded by :func:`canon` itself."""
    n = int(base.length(obj))
    names = base.names(obj)
    names = [None] * n if names is None else _as_list(names)
    rows: Dict[str, List[Any]] = {"name": [], "position": [], "value": []}
    classes: List[List[Any]] = []
    for i in range(n):
        element = base["[["].invoke([obj, i + 1], {}, convert="preserve")
        if not isinstance(element, RObjectType()) and element is not None and not base.is_atomic(element):
            raise TypeError("only lists of atomic vectors are supported")
        enc = canon(element) if element is not None else {"nrow": [0]}
        if element is None or enc["nrow"][0] == 0:
            rows["name"].append(names[i]); rows["position"].append(0); rows["value"].append(None)
            continue
        if enc["kind"] != "vector":
            raise TypeError("only lists of atomic vectors are supported")
        classes.append(enc["classes"]["value"])
        values = enc["data"]["value"]
        rows["name"] += [names[i]] * len(values)
        rows["position"] += list(range(1, len(values) + 1))
        rows["value"] += values
    distinct = {tuple(c) for c in classes}
    if len(distinct) > 1:
        raise TypeError("list elements must share one class")
    return {"kind": "list", "object_class": _as_list(base["class"](obj)),
            "columns": ["name", "position", "value"],
            "classes": {"name": ["character"], "position": ["integer"],
                        "value": classes[0] if classes else ["logical"]},
            "nrow": [len(rows["name"])], "data": rows}


def RObjectType() -> Any:
    from omopbridge import RObject
    return RObject


def _as_list(v: Any) -> List[Any]:
    return v if isinstance(v, list) else [v]


def environment() -> Dict[str, Any]:
    import os
    from importlib.metadata import version
    from omopbridge import import_package
    base, utils = import_package("base"), import_package("utils")
    ns = sorted(base.loaded_namespaces())
    rng = base["RNGkind"]()
    return {"side": "OMOPBridge", "python": platform.python_version(),
            "omopbridge": version("omopbridge"), "rpy2": version("rpy2"),
            "r_version": base["R.version.string"],
            "tz": base["Sys.timezone"](), "tz_env": os.environ.get("TZ", ""),
            "locale": base["Sys.getlocale"]("LC_COLLATE"),
            "rng_kind": "/".join(_as_list(rng)),
            "packages": {p: base.as_character(utils.package_version(p)) for p in ns},
            "package_provenance": _provenance(ns, base, utils)}


_PROVENANCE_FIELDS = ["Repository", "RemoteType", "RemoteRepo", "RemoteUsername", "RemoteRef", "RemoteSha",
                      "Packaged"]


def _provenance(ns: List[str], base: Any, utils: Any) -> Dict[str, Any]:
    """Where each loaded package came from (as omb_provenance in R)."""
    out = {}
    for p in ns:
        d = utils.packageDescription.invoke([p], {"fields": _PROVENANCE_FIELDS}, convert="preserve").to_python()
        lib = os.path.dirname(base.system_file(package=p)).replace(os.path.expanduser("~"), "~", 1)
        entry = {"library": lib}   # home folder shown as ~
        entry.update({k: v for k, v in d.items() if v is not None})
        out[p] = entry
    return out


class Recorder:
    def __init__(self, params: Dict[str, Any], out: str):
        self.params, self.out = params, out
        self.results: Dict[str, Any] = {}
        self.started = time.perf_counter()

    @classmethod
    def from_argv(cls) -> "Recorder":
        with open(sys.argv[1], encoding="utf-8") as fh:
            params = json.load(fh)
        return cls(params, sys.argv[2])

    def record(self, name: str, obj: Any) -> Any:
        self.results[name] = canon(obj)
        return obj

    def record_inputs(self, cdm: Any, tables: List[str]) -> Any:
        """Input equivalence: record whole CDM tables as ``input_<table>`` (as in R)."""
        from omopbridge import import_package
        dplyr = import_package("dplyr")
        for t in tables:
            self.record("input_" + t, dplyr.collect(cdm[t]))
        return cdm

    def write(self) -> None:
        doc = {"results": self.results, "environment": environment(),
               "seconds": [time.perf_counter() - self.started]}
        with open(self.out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
