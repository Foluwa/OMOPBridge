"""Strict validation of benchmark ``spec.json`` files (standard library only).

A benchmark spec is part of the evidence: a misspelt key must not silently change
what is compared. ``load`` rejects duplicate keys while parsing, then ``validate``
checks the result against ``SPEC`` below:

- unknown keys are rejected at every level;
- required fields must be present;
- types are checked strictly, with no coercion (``true`` is not a number, ``"1"`` is not
  an integer);
- tolerances must be finite and non-negative, and a non-default tolerance needs a
  justification;
- column exclusions and expected-empty results need non-empty reasons.

Every error names the file and the field path, e.g.
``validation/benchmarks/x/spec.json: results.counts.tolerance.rtol: must be >= 0``.
All errors are reported together. Free-form benchmark inputs (``parameters``,
``generated_data.arguments``) are passed to both sides unchanged: they are only
checked for duplicate keys and for being JSON objects.
"""
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from .compare import Tolerance


class SpecError(ValueError):
    """An invalid spec.json; ``errors`` lists every problem as ``field: message``."""

    def __init__(self, source: str, errors: List[str]):
        self.source, self.errors = source, errors
        super().__init__(f"{source}: invalid benchmark spec\n" + "\n".join(f"  {source}: {e}" for e in errors))


# Field types. A dict type is a nested object whose keys are all listed; a key ending
# in "!" is required. MAP_OF(t) is an object with free keys and values of type t.
class MAP_OF:  # noqa: N801  (reads like a type in SPEC)
    def __init__(self, value: Any):
        self.value = value


class ANY_OBJECT:  # noqa: N801  free-form JSON object (benchmark inputs)
    pass


TEXT, REASON = "text", "reason"          # any string; a non-empty string
NUMBER, INT, BOOL, NULL = "number", "int", "bool", "null"
TOLERANCE = {"rtol": NUMBER, "atol": NUMBER, "justification": REASON}

RESULT = {
    "ordered": BOOL,
    "tolerance": TOLERANCE,
    "numeric_text": {"column!": TEXT, "type_column!": TEXT, "types!": [TEXT]},
    "exclude_columns": MAP_OF(REASON),
    "expected_empty": REASON,
    "note": TEXT,
}

SPEC = {
    "name!": TEXT,
    "description!": TEXT,
    "packages!": [TEXT],
    "functions!": [TEXT],
    "results!": MAP_OF(RESULT),
    "parameters": ANY_OBJECT,
    "dataset": TEXT,
    "generated_data": {"generator!": TEXT, "seed": (INT, NULL), "seed_reason": TEXT,
                       "arguments": ANY_OBJECT, "note": TEXT, "verification": TEXT},
    "tz": TEXT,
    "locale": TEXT,
    "default_tolerance": TOLERANCE,
    "reference_repeats": INT,
    "backend": TEXT,
    "untested": [TEXT],
    "native_nondeterminism": MAP_OF(REASON),
    "runtime_note": TEXT,
    "canonical_representation": TEXT,
    "numeric_text_note": TEXT,
}

_DEFAULT = Tolerance()


def _type_ok(value: Any, kind: str) -> bool:
    if kind in (TEXT, REASON):
        return isinstance(value, str)
    if kind == BOOL:
        return isinstance(value, bool)
    if kind == INT:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == NUMBER:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == NULL:
        return value is None
    raise AssertionError(kind)


_JSON_NAMES = {TEXT: "a string", REASON: "a non-empty string", BOOL: "true or false",
               INT: "an integer", NUMBER: "a number", NULL: "null"}


def _check(value: Any, schema: Any, path: str, errors: List[str]) -> None:
    where = path or "(top level)"
    if isinstance(schema, dict):
        if not isinstance(value, dict):
            errors.append(f"{where}: must be an object")
            return
        allowed = {k.rstrip("!"): k.endswith("!") for k in schema}
        for key in value:
            if key not in allowed:
                errors.append(f"{path + '.' if path else ''}{key}: unknown key (allowed: "
                              f"{', '.join(sorted(allowed))})")
        for key, required in allowed.items():
            sub = f"{path + '.' if path else ''}{key}"
            if key in value:
                _check(value[key], schema[key + "!" if required else key], sub, errors)
            elif required:
                errors.append(f"{sub}: required field is missing")
    elif isinstance(schema, MAP_OF):
        if not isinstance(value, dict):
            errors.append(f"{where}: must be an object")
            return
        for key, item in value.items():
            if not key:
                errors.append(f"{where}: empty key")
            _check(item, schema.value, f"{path}.{key}", errors)
    elif isinstance(schema, list):
        if not isinstance(value, list):
            errors.append(f"{where}: must be a list")
            return
        for i, item in enumerate(value):
            _check(item, schema[0], f"{path}[{i}]", errors)
    elif schema is ANY_OBJECT:
        if not isinstance(value, dict):
            errors.append(f"{where}: must be an object")
    else:
        kinds = schema if isinstance(schema, tuple) else (schema,)
        if not any(_type_ok(value, k) for k in kinds):
            errors.append(f"{where}: must be {' or '.join(_JSON_NAMES[k] for k in kinds)}, "
                          f"got {json.dumps(value)}")
        elif REASON in kinds and not value.strip():
            errors.append(f"{where}: a reason is required (empty string)")


def _check_tolerance(tol: Any, path: str, errors: List[str]) -> None:
    if not isinstance(tol, dict):
        return  # already reported
    for key in ("rtol", "atol"):
        v = tol.get(key)
        if _type_ok(v, NUMBER) and not (math.isfinite(v) and v >= 0):
            errors.append(f"{path}.{key}: must be finite and >= 0, got {v}")
    differs = (tol.get("rtol", _DEFAULT.rtol), tol.get("atol", _DEFAULT.atol)) != (_DEFAULT.rtol, _DEFAULT.atol)
    if differs and "justification" not in tol:
        errors.append(f"{path}.justification: a tolerance other than the default "
                      f"(rtol {_DEFAULT.rtol}, atol {_DEFAULT.atol}) needs a justification")


def validate(spec: Any, source: str = "spec.json", folder: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """Check a parsed spec; raise :class:`SpecError` listing every problem."""
    errors: List[str] = []
    _check(spec, SPEC, "", errors)
    if isinstance(spec, dict):
        if "default_tolerance" in spec:
            _check_tolerance(spec["default_tolerance"], "default_tolerance", errors)
        results = spec.get("results")
        for name, cfg in (results.items() if isinstance(results, dict) else ()):
            if isinstance(cfg, dict) and "tolerance" in cfg:
                tol = cfg["tolerance"]
                _check_tolerance(tol, f"results.{name}.tolerance", errors)
                if isinstance(tol, dict) and "justification" not in tol:
                    errors.append(f"results.{name}.tolerance.justification: a per-result tolerance "
                                  "needs a justification")
            nt = cfg.get("numeric_text") if isinstance(cfg, dict) else None
            if isinstance(nt, dict) and isinstance(nt.get("types"), list) and not nt["types"]:
                errors.append(f"results.{name}.numeric_text.types: must list at least one type")
        if "dataset" not in spec and "generated_data" not in spec:
            errors.append("dataset: either dataset (a pinned dataset) or generated_data is required")
        if _type_ok(spec.get("reference_repeats"), INT) and spec["reference_repeats"] < 1:
            errors.append(f"reference_repeats: must be >= 1, got {spec['reference_repeats']}")
        if folder is not None and isinstance(spec.get("name"), str) and spec["name"] != Path(folder).name:
            errors.append(f"name: {spec['name']!r} does not match the benchmark folder {Path(folder).name!r}")
    if errors:
        raise SpecError(source, errors)
    return spec


def _no_duplicates(source: str):
    def hook(pairs):
        seen, dups = {}, []
        for key, value in pairs:
            if key in seen:
                dups.append(key)
            seen[key] = value
        if dups:
            raise SpecError(source, [f"{k}: duplicate key (in the object with keys "
                                     f"{', '.join(sorted(seen))})" for k in dups])
        return seen
    return hook


def _reject_constant(source: str):
    def hook(name):
        raise SpecError(source, [f"{name}: not valid JSON; numbers must be finite"])
    return hook


def load(path: Union[str, Path]) -> Dict[str, Any]:
    """Parse and validate ``path`` (a spec.json); raise :class:`SpecError` on any problem."""
    path = Path(path)
    source = str(path)
    try:
        spec = json.loads(path.read_text(), object_pairs_hook=_no_duplicates(source),
                          parse_constant=_reject_constant(source))
    except json.JSONDecodeError as e:
        raise SpecError(source, [f"line {e.lineno} column {e.colno}: invalid JSON ({e.msg})"]) from None
    return validate(spec, source, folder=path.parent)


# -- Phase 5E performance configuration (validation/perf/perf.json) ---------------------------
# Same strict rules as benchmark specs; workflow outputs use the same RESULT options.
DATASET = {"persons!": INT, "chunk_size": INT, "seed": INT, "enabled": BOOL, "note": TEXT,
           "timeout_seconds": NUMBER,
           # optional density dimension (omock recordPerson arguments), independent of persons
           "records_per_person": {"condition!": NUMBER, "drug!": NUMBER, "measurement!": NUMBER}}
WORKFLOW = {"description!": TEXT, "packages!": [TEXT], "outputs": MAP_OF(RESULT)}
PERFORMANCE = {
    "name!": TEXT, "description!": TEXT,
    "datasets!": MAP_OF(DATASET), "workflows!": MAP_OF(WORKFLOW),
    "repeats!": MAP_OF(INT), "iterations!": INT, "threads!": INT, "timeout_seconds!": NUMBER,
    "default_tolerance": TOLERANCE, "bootstrap": {"resamples!": INT, "seed!": INT},
    "notes": [TEXT],
}


def validate_performance(cfg: Any, source: str = "perf.json") -> Dict[str, Any]:
    """Check a parsed performance configuration; raise :class:`SpecError` listing every problem."""
    errors: List[str] = []
    _check(cfg, PERFORMANCE, "", errors)
    if isinstance(cfg, dict):
        if "default_tolerance" in cfg:
            _check_tolerance(cfg["default_tolerance"], "default_tolerance", errors)
        reps = cfg.get("repeats")
        if isinstance(reps, dict):
            if "default" not in reps:
                errors.append("repeats.default: required field is missing")
            for k, v in reps.items():
                if _type_ok(v, INT) and v < 2:
                    errors.append(f"repeats.{k}: must be >= 2 (no conclusions from single executions)")
                if k != "default" and isinstance(cfg.get("datasets"), dict) and k not in cfg["datasets"]:
                    errors.append(f"repeats.{k}: no such dataset")
        for key in ("iterations", "threads"):
            if _type_ok(cfg.get(key), INT) and cfg[key] < 1:
                errors.append(f"{key}: must be >= 1")
        for name, d in (cfg.get("datasets") or {}).items() if isinstance(cfg.get("datasets"), dict) else ():
            if isinstance(d, dict) and _type_ok(d.get("persons"), INT):
                if name != "gibleed" and d["persons"] < 1:
                    errors.append(f"datasets.{name}.persons: must be >= 1")
                if name != "gibleed" and not _type_ok(d.get("chunk_size"), INT):
                    errors.append(f"datasets.{name}.chunk_size: required for generated datasets")
                if name != "gibleed" and not _type_ok(d.get("seed"), INT):
                    errors.append(f"datasets.{name}.seed: required for generated datasets")
            rpp = d.get("records_per_person") if isinstance(d, dict) else None
            if isinstance(rpp, dict):
                for k, v in rpp.items():
                    if _type_ok(v, NUMBER) and not (math.isfinite(v) and v > 0):
                        errors.append(f"datasets.{name}.records_per_person.{k}: must be finite and > 0")
        for name, w in (cfg.get("workflows") or {}).items() if isinstance(cfg.get("workflows"), dict) else ():
            for out, rc in ((w or {}).get("outputs") or {}).items() if isinstance(w, dict) else ():
                if isinstance(rc, dict) and isinstance(rc.get("tolerance"), dict):
                    _check_tolerance(rc["tolerance"], f"workflows.{name}.outputs.{out}.tolerance", errors)
                    if "justification" not in rc["tolerance"]:
                        errors.append(f"workflows.{name}.outputs.{out}.tolerance.justification: required")
    if errors:
        raise SpecError(source, errors)
    return cfg


def load_performance(path: Union[str, Path]) -> Dict[str, Any]:
    """Parse and validate a performance configuration file."""
    path = Path(path)
    try:
        cfg = json.loads(path.read_text(), object_pairs_hook=_no_duplicates(str(path)),
                         parse_constant=_reject_constant(str(path)))
    except json.JSONDecodeError as e:
        raise SpecError(str(path), [f"line {e.lineno} column {e.colno}: invalid JSON ({e.msg})"]) from None
    return validate_performance(cfg, str(path))
