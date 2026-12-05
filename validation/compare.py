"""Structured comparison of native R (reference) and OMOPBridge outputs (ADR 0009).

Every recorded output is a *canonical table*: a dict with ``columns``, per-column R
``classes``, ``nrow`` and column-oriented ``data``. Vectors are recorded as
one-column tables named ``value``. The R encoder (``validation/R/omb_validation.R``)
and the Python encoder (:mod:`validation.bridge`) produce identical encodings:

==================  =================================================================
R type              canonical value
==================  =================================================================
integer64           decimal string (exact beyond 2^53)
Date                ``"YYYY-MM-DD"``
POSIXct             epoch seconds as a double string, compared exactly
double              shortest round-trip string, or ``"NaN"``, ``"Inf"``, ``"-Inf"``
factor              label (the class is recorded separately)
NA (any type)       ``None``
others              JSON scalar (integer, logical, character)
==================  =================================================================

Each table also records ``kind`` (``"NULL"``, ``"vector"`` or ``"data.frame"``) and
``object_class`` (the R class vector, e.g. ``summarised_result``). Both are compared
exactly. Empty results follow :func:`_empty_policy`.

Statuses: ``exact`` (all values identical), ``equivalent`` (only floats differ,
and every difference is within the recorded tolerance), ``failed``, ``skipped``
(could not run, with a reason) and ``not_validated`` (never executed, e.g. no
PostgreSQL configured).
"""
from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

EXACT, EQUIVALENT, FAILED, SKIPPED, NOT_VALIDATED = (
    "exact", "equivalent", "failed", "skipped", "not_validated")
FLOAT_CLASSES = ("numeric",)  # doubles; POSIXct/Date/integer64 are compared exactly
MAX_REPORTED = 50


@dataclass(frozen=True)
class Tolerance:
    """``|a - b| <= atol + rtol * |b|`` (b = reference).

    The default allows only summation-order differences, because both sides run the
    same R code on the same machine. ``atol`` is what applies near zero: with
    ``atol = 0`` a reference value of exactly 0 must be matched exactly.
    """

    rtol: float = 1e-12
    atol: float = 0.0
    justification: str = ("default: identical R code, packages and machine; only "
                          "floating-point summation order may differ")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ComparisonResult:
    name: str
    status: str
    ordered: bool = True
    tolerance: Optional[Dict[str, Any]] = None
    nrow: Tuple[Optional[int], Optional[int]] = (None, None)  # (bridge, reference)
    max_abs_diff: float = 0.0
    max_rel_diff: float = 0.0
    n_differences: int = 0
    differences: List[str] = field(default_factory=list)
    reason: str = ""
    empty: Dict[str, Optional[bool]] = field(default_factory=lambda: {"bridge": None, "reference": None})
    excluded_columns: Dict[str, str] = field(default_factory=dict)
    # "full": every column compared; "partial": compared after documented column
    # exclusions (excluded_columns) or, under native non-reproducibility, on the
    # columns native R reproduces (stable_comparison)
    scope: str = "full"
    stable_comparison: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["nrow"] = {"bridge": self.nrow[0], "reference": self.nrow[1]}
        for k in ("max_abs_diff", "max_rel_diff"):
            if math.isinf(d[k]):
                d[k] = "Inf"
        return d


def _parse_float(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, str):
        return {"NaN": math.nan, "Inf": math.inf, "-Inf": -math.inf}.get(v, None) \
            if v in ("NaN", "Inf", "-Inf") else float(v)
    return float(v)


class _Diff:
    def __init__(self, tol: Tolerance):
        self.tol = tol
        self.items: List[str] = []
        self.count = 0
        self.max_abs = 0.0
        self.max_rel = 0.0

    def add(self, msg: str) -> None:
        self.count += 1
        if len(self.items) < MAX_REPORTED:
            self.items.append(msg)

    def floats(self, a: Any, b: Any, where: str) -> None:
        if a is None or b is None:  # NA position
            if a is not b:
                self.add(f"{where}: {_show(a)} != {_show(b)} (reference; NA mismatch)")
            return
        if math.isnan(a) or math.isnan(b):
            if not (math.isnan(a) and math.isnan(b)):
                self.add(f"{where}: {a!r} != {b!r} (reference; NaN mismatch)")
            return
        if math.isinf(a) or math.isinf(b):
            if a != b:
                self.add(f"{where}: {a!r} != {b!r} (reference; infinity mismatch)")
            return
        diff = abs(a - b)
        if diff == 0:
            return
        rel = diff / abs(b) if b != 0 else math.inf
        self.max_abs, self.max_rel = max(self.max_abs, diff), max(self.max_rel, rel)
        if diff > self.tol.atol + self.tol.rtol * abs(b):
            self.add(f"{where}: {a!r} != {b!r} (reference; |diff| {diff:.3g}, rel {rel:.3g} "
                     f"> rtol {self.tol.rtol:g}, atol {self.tol.atol:g})")

    def exact(self, a: Any, b: Any, where: str) -> None:
        if type(a) is bool or type(b) is bool:
            same = type(a) is type(b) and a == b
        else:
            same = a == b
        if not same:
            self.add(f"{where}: {_show(a)} != {_show(b)} (reference)")


def _show(v: Any) -> str:
    return "NA" if v is None else repr(v)


def _norm(table: Dict[str, Any]) -> Dict[str, Any]:
    """Normalise a canonical table: floats parsed, classes as lists."""
    cols = list(table["columns"])
    classes = {c: (v if isinstance(v, list) else [v]) for c, v in table["classes"].items()}
    nrow = table["nrow"][0] if isinstance(table["nrow"], list) else table["nrow"]
    data = {}
    for c in cols:
        values = table["data"][c]
        values = values if isinstance(values, list) else [values]
        is_float = any(k in FLOAT_CLASSES for k in classes[c]) or "POSIXct" in classes[c]
        data[c] = [_parse_float(v) for v in values] if is_float else list(values)
    oc = table.get("object_class")
    return {"kind": _scalar(table.get("kind")), "object_class": None if oc is None else _as_list(oc),
            "columns": cols, "classes": classes, "nrow": int(nrow), "data": data}


def _scalar(v: Any) -> Any:
    return v[0] if isinstance(v, list) and len(v) == 1 else v


def _as_list(v: Any) -> List[Any]:
    return v if isinstance(v, list) else [v]


def compare_table(name: str, bridge: Dict[str, Any], reference: Dict[str, Any], *,
                  ordered: bool = True, tolerance: Tolerance = Tolerance(),
                  numeric_text: Optional[Dict[str, Any]] = None) -> ComparisonResult:
    """Compare two canonical tables (see the module docstring for the rules).

    ``numeric_text`` handles a character column that holds formatted numbers
    (``estimate_value`` in an omopgenerics summarised_result):
    ``{"column": "estimate_value", "type_column": "estimate_type",
    "types": ["numeric", "percentage"]}``. In rows whose type is listed, the value is
    parsed and compared as a float under ``tolerance``. Every other row (integer
    counts, dates, labels) is still compared exactly as text.
    """
    res = ComparisonResult(name, FAILED, ordered, tolerance.to_dict())
    diff = _Diff(tolerance)
    b, r = _norm(bridge), _norm(reference)
    if numeric_text:
        b, r = _split_numeric_text(b, numeric_text), _split_numeric_text(r, numeric_text)
    res.nrow = (b["nrow"], r["nrow"])
    res.empty = {"bridge": b["kind"] == "NULL" or b["nrow"] == 0,
                 "reference": r["kind"] == "NULL" or r["nrow"] == 0}
    if b["kind"] != r["kind"]:
        diff.add(f"kind {b['kind']} != {r['kind']} (reference)")
        return _finish(res, diff)
    if b["object_class"] != r["object_class"]:
        diff.add(f"object class {b['object_class']} != {r['object_class']} (reference)")
    if b["columns"] != r["columns"]:
        diff.add(f"columns {b['columns']} != {r['columns']} (reference)")
    for c in r["columns"]:
        if c in b["classes"] and b["classes"][c] != r["classes"][c]:
            diff.add(f"column {c!r}: class {b['classes'][c]} != {r['classes'][c]} (reference)")
    if diff.count:
        return _finish(res, diff)
    cols = r["columns"]
    floats = [c for c in cols if any(k in FLOAT_CLASSES for k in r["classes"][c])]
    exacts = [c for c in cols if c not in floats]
    rows_b = [tuple(b["data"][c][i] for c in cols) for i in range(b["nrow"])]
    rows_r = [tuple(r["data"][c][i] for c in cols) for i in range(r["nrow"])]
    fidx = [cols.index(c) for c in floats]
    eidx = [cols.index(c) for c in exacts]
    if ordered:
        if b["nrow"] != r["nrow"]:
            diff.add(f"{b['nrow']} rows != {r['nrow']} rows (reference)")
        pairs = list(zip(range(len(rows_b)), rows_b, rows_r))
    else:
        # multiset match on the exactly-compared columns; duplicates count separately
        key = lambda row: tuple(_key(row[i]) for i in eidx)  # noqa: E731
        cb, cr = Counter(map(key, rows_b)), Counter(map(key, rows_r))
        for k in sorted(set(cb) | set(cr), key=repr):
            if cb[k] != cr[k]:
                what = dict(zip(exacts, (_unkey(x) for x in k)))
                kind = ("missing" if cb[k] == 0 else "additional" if cr[k] == 0 else
                        "multiplicity")
                diff.add(f"{kind} row {what}: {cb[k]} in OMOPBridge, {cr[k]} in reference")
        groups_b: Dict[Any, List[tuple]] = {}
        groups_r: Dict[Any, List[tuple]] = {}
        for row in rows_b:
            groups_b.setdefault(key(row), []).append(row)
        for row in rows_r:
            groups_r.setdefault(key(row), []).append(row)
        pairs = []
        for k, rr in groups_r.items():
            bb = groups_b.get(k, [])
            if len(bb) != len(rr):
                continue  # already reported
            fsort = lambda row: tuple(_fkey(row[i]) for i in fidx)  # noqa: E731
            pairs += [(None, x, y) for x, y in zip(sorted(bb, key=fsort), sorted(rr, key=fsort))]
    for i, rb, rr in pairs:
        where = f"row {i}" if i is not None else "row " + str({c: rr[cols.index(c)] for c in exacts[:4]})
        for j in eidx:
            diff.exact(rb[j], rr[j], f"{where} {cols[j]}")
        for j in fidx:
            diff.floats(rb[j], rr[j], f"{where} {cols[j]}")
    return _finish(res, diff)


def _split_numeric_text(t: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Split a text column into its exact part and a float part named ``<column>#numeric``."""
    col, tcol, types = cfg["column"], cfg["type_column"], set(cfg["types"])
    if col not in t["columns"] or tcol not in t["columns"]:
        return t
    text, numeric = [], []
    for value, kind in zip(t["data"][col], t["data"][tcol]):
        if kind in types and value is not None:
            try:
                numeric.append(_parse_float(value)); text.append(None)
                continue
            except ValueError:
                pass
        numeric.append(None); text.append(value)
    out = dict(t, columns=list(t["columns"]) + [col + "#numeric"],
               classes=dict(t["classes"], **{col + "#numeric": ["numeric"]}),
               data=dict(t["data"], **{col: text, col + "#numeric": numeric}))
    return out


def _key(v: Any) -> Any:
    return ("\0NA",) if v is None else v


def _unkey(v: Any) -> Any:
    return None if v == ("\0NA",) else v


def _fkey(v: Any) -> Tuple[int, float]:
    if v is None:
        return (2, 0.0)
    if math.isnan(v):
        return (1, 0.0)
    return (0, v)


def _finish(res: ComparisonResult, diff: _Diff) -> ComparisonResult:
    res.n_differences, res.differences = diff.count, diff.items
    res.max_abs_diff, res.max_rel_diff = diff.max_abs, diff.max_rel
    res.status = FAILED if diff.count else (EQUIVALENT if diff.max_abs > 0 else EXACT)
    return res


def _drop(table: Dict[str, Any], columns: Dict[str, str]) -> Dict[str, Any]:
    """Remove columns excluded by the spec (each with a reason, e.g. a wall-clock
    time stamp). Absent columns are ignored; exclusions are reported per result."""
    if not columns:
        return table
    keep = [c for c in _as_list(table["columns"]) if c not in columns]
    return dict(table, columns=keep, classes={c: table["classes"][c] for c in keep},
                data={c: table["data"][c] for c in keep})


VACUOUS = ("empty on both sides: kind, classes, columns and dimensions match, but no "
           "values were compared. This is not evidence of scientific equivalence; declare "
           "expected_empty with a reason in spec.json if no rows is the expected outcome")


def _empty_policy(res: ComparisonResult, expected_empty: Optional[str]) -> ComparisonResult:
    """An empty result is neither a failure nor a validation by itself (ADR 0009).

    If the structure differs, the result has already failed. If both sides are empty
    and the spec does not say why, the result is ``not_validated``. If the spec
    declares ``expected_empty`` (a reason, e.g. "GiBleed has no death records"), the
    structural match is accepted and the reason is reported. If ``expected_empty`` is
    declared but the reference has rows, the result fails, because the spec is wrong.
    """
    if res.status == FAILED:
        return res
    ref_empty = bool(res.empty.get("reference"))
    if expected_empty and not ref_empty:
        res.status, res.n_differences = FAILED, 1
        res.differences = [f"spec declares expected_empty ({expected_empty}) but the "
                           f"reference has {res.nrow[1]} rows"]
    elif ref_empty and expected_empty:
        res.reason = "expected empty: " + expected_empty
    elif ref_empty:
        res.status, res.reason = NOT_VALIDATED, VACUOUS
    return res


def overall_status(results: Sequence[ComparisonResult]) -> str:
    statuses = {r.status for r in results}
    if not results or FAILED in statuses:
        return FAILED
    if statuses & {SKIPPED, NOT_VALIDATED}:
        return NOT_VALIDATED
    return EQUIVALENT if EQUIVALENT in statuses else EXACT


def compare_outputs(bridge: Dict[str, Any], reference: Dict[str, Any],
                    spec: Optional[Dict[str, Any]] = None) -> List[ComparisonResult]:
    """Compare every recorded table. ``spec["results"][name]`` may set ``ordered`` and a
    justified ``tolerance`` ({rtol, atol, justification})."""
    spec = spec or {}
    default = Tolerance(**spec.get("default_tolerance", {}))
    out: List[ComparisonResult] = []
    for name in reference:
        cfg = spec.get("results", {}).get(name, {})
        tol = Tolerance(**cfg["tolerance"]) if "tolerance" in cfg else default
        if cfg.get("tolerance") and not cfg["tolerance"].get("justification"):
            raise ValueError(f"tolerance for {name!r} needs a justification")
        if name not in bridge:
            out.append(ComparisonResult(name, FAILED, reason="missing from OMOPBridge output",
                                        n_differences=1,
                                        differences=["missing from OMOPBridge output"]))
            continue
        excluded = cfg.get("exclude_columns") or {}
        if any(not why for why in excluded.values()):
            raise ValueError(f"every excluded column of {name!r} needs a reason")
        b_tab, r_tab = _drop(bridge[name], excluded), _drop(reference[name], excluded)
        res = compare_table(name, b_tab, r_tab,
                            ordered=cfg.get("ordered", True), tolerance=tol,
                            numeric_text=cfg.get("numeric_text"))
        res = _empty_policy(res, cfg.get("expected_empty"))
        if excluded:
            res.excluded_columns = dict(excluded)
            res.scope = "partial"
        out.append(res)
    for name in bridge:
        if name not in reference:
            out.append(ComparisonResult(name, FAILED, n_differences=1,
                                        differences=["missing from the native R reference"]))
    return out


def _project(table: Dict[str, Any], drop: Sequence[str]) -> Dict[str, Any]:
    return _drop(table, {c: "projection" for c in drop})


def _distinct(table: Dict[str, Any]) -> Dict[str, Any]:
    """The distinct rows of a canonical table (first occurrences, original order)."""
    cols = _as_list(table["columns"])
    n = _as_list(table["nrow"])[0]
    seen, keep = set(), []
    for i in range(n):
        key = json.dumps([table["data"][c][i] for c in cols], sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            keep.append(i)
    return dict(table, nrow=[len(keep)], data={c: [table["data"][c][i] for i in keep] for c in cols})


_ROW_SET_DIFFERENCE = ("missing row", "additional row", "multiplicity row")


def apply_native_reproducibility(results: List[ComparisonResult], native: List[ComparisonResult],
                                 bridge: Dict[str, Any], reference: Dict[str, Any],
                                 repeat: Dict[str, Any],
                                 spec: Optional[Dict[str, Any]] = None) -> List[ComparisonResult]:
    """Separate upstream (native R) non-reproducibility from OMOPBridge discrepancies.

    ``native`` compares two independent native R runs (``reference`` and ``repeat``).
    For a result that fails OMOPBridge-vs-R *and* R-vs-R:

    1. If native R changes *which rows* exist (different row counts, or rows that are
       missing, additional or duplicated between the two native runs), row
       multiplicities are not reproducible. Projections are then compared as sets of
       distinct rows ("presence"), and this is recorded. Otherwise they are compared
       as multisets, as usual.
    2. Each column is checked on its own between the two native runs; columns whose
       values differ are *unstable* (with ``numeric_text``, the type column goes with
       the value column).
    3. The remaining *stable* columns must agree between the two native runs as a
       whole (otherwise nothing stable can be compared: ``not_validated``).
    4. OMOPBridge is then compared with native R on the stable columns. A difference
       there is a real discrepancy and the result stays ``failed``; agreement leaves
       the result ``not_validated`` (never a pass), naming the unstable columns and
       recording the stable comparison. All full-result differences are kept.
    """
    spec = spec or {}
    default = Tolerance(**spec.get("default_tolerance", {}))
    unstable_results = {x.name: x for x in native if x.status == FAILED}
    for res in results:
        if res.status != FAILED or res.name not in unstable_results:
            continue
        name, nat = res.name, unstable_results[res.name]
        cfg = spec.get("results", {}).get(name, {})
        tol = Tolerance(**cfg["tolerance"]) if "tolerance" in cfg else default
        nt, ordered = cfg.get("numeric_text"), cfg.get("ordered", True)
        excluded = list((cfg.get("exclude_columns") or {}).keys())
        if name not in repeat or name not in bridge:
            continue
        cols = [c for c in _as_list(reference[name]["columns"]) if c not in excluded]
        n_ref, n_rep = (_as_list(t[name]["nrow"])[0] for t in (reference, repeat))
        rows_unstable = n_ref != n_rep or any(d.startswith(_ROW_SET_DIFFERENCE) for d in nat.differences)

        def cmp(a: Dict[str, Any], b: Dict[str, Any], drop: List[str], nt_cfg: Any) -> ComparisonResult:
            a, b = _project(a, drop), _project(b, drop)
            if rows_unstable:
                a, b = _distinct(a), _distinct(b)
            return compare_table(name, a, b, ordered=ordered and not rows_unstable, tolerance=tol,
                                 numeric_text=nt_cfg)

        unstable = []
        for c in cols:
            keep = {c} | ({nt["type_column"]} if nt and c == nt["column"] else set())
            proj = [x for x in cols if x not in keep] + excluded
            cfg_nt = nt if nt and nt["column"] in keep and nt["type_column"] in keep else None
            if cmp(repeat[name], reference[name], proj, cfg_nt).status == FAILED:
                unstable.append(c)
        stable = [c for c in cols if c not in unstable]
        rows_note = (f"; native R also changes which rows exist ({n_ref} and {n_rep} rows), so stable "
                     "columns are compared as sets of distinct rows, not row counts") if rows_unstable else ""
        prefix = (f"native R is not reproducible for this result ({nat.n_differences} differences between "
                  f"two independent native R runs; unstable columns: {', '.join(unstable) or 'none singly'})"
                  + rows_note)
        drop = unstable + excluded
        cfg_nt = nt if nt and nt["column"] in stable and nt["type_column"] in stable else None
        if not stable or cmp(repeat[name], reference[name], drop, cfg_nt).status == FAILED:
            res.status = NOT_VALIDATED
            res.reason = prefix + "; no set of columns is reproducible by native R, so no OMOPBridge comparison is attributable"
            continue
        part = cmp(bridge[name], reference[name], drop, cfg_nt)
        res.scope = "partial"
        res.stable_comparison = {"columns": stable, "unstable_columns": unstable, "status": part.status,
                                 "compared_as": "distinct rows" if rows_unstable else "multiset",
                                 "n_differences": part.n_differences, "differences": part.differences,
                                 "max_abs_diff": part.max_abs_diff, "max_rel_diff": part.max_rel_diff}
        if part.status == FAILED:
            res.reason = (prefix + "; OMOPBridge also differs from native R in the stable columns "
                          f"({', '.join(stable)}): a discrepancy not explained by native non-reproducibility")
        else:
            res.status = NOT_VALIDATED
            res.reason = (prefix + f"; the stable columns ({', '.join(stable)}) were compared and are "
                          f"{part.status}; full-result differences are kept below")
    return results
