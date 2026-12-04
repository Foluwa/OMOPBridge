"""Runtime-owned handles for native R objects."""
from __future__ import annotations

from typing import Any, Iterator, List, Optional, Tuple


class RObject:
    """A native R value owned by an embedded runtime.

    Pass it back to any R function to preserve its exact classes, attributes and
    semantics (S3, S4, models, formulas, environments...). Element access returns
    preserved values; call :meth:`to_python` to convert explicitly.
    """

    __slots__ = ("_value", "_runtime", "_expression", "_info")

    def __init__(self, value: Any, runtime: Any, *, expression: bool = False):
        self._value = value
        self._runtime = runtime
        self._expression = expression  # r.expr(): spliced into calls unevaluated
        self._info: Optional[dict] = None

    # -- metadata ------------------------------------------------------------------
    def _inspect(self) -> dict:
        if self._info is None:
            from .conversion import inspect
            self._info = inspect(self._runtime.check_owned(self), self._runtime)
        return self._info

    @property
    def classes(self) -> Tuple[str, ...]:
        """Explicit class attribute (``oldClass``); empty for unclassed values."""
        return tuple(self._inspect()["classes"])

    @property
    def r_class(self) -> Tuple[str, ...]:
        """R's ``class(x)``, including implicit classes such as 'numeric' or 'matrix'."""
        return tuple(self._call("class"))

    @property
    def typeof(self) -> str:
        return self._inspect()["type"]

    @property
    def is_s4(self) -> bool:
        return bool(self._inspect()["s4"])

    @property
    def names(self) -> Optional[List[Optional[str]]]:
        return self._inspect()["names"]

    @property
    def dim(self) -> Optional[List[int]]:
        return self._inspect()["dim"]

    @property
    def attribute_names(self) -> List[str]:
        return list(self._inspect()["attrs"])

    @property
    def rpy2(self) -> Any:
        """The underlying rpy2 object (escape hatch for direct rpy2 use)."""
        return self._runtime.check_owned(self)

    def _call(self, helper: str) -> List[Any]:
        from .runtime import plain
        rt = self._runtime
        res = plain(rt.run(helper, rt.check_owned(self)))
        return [] if res is None else (res if isinstance(res, list) else [res])

    def attr(self, name: str) -> Any:
        """Return an attribute (preserved as RObject, or None if absent)."""
        from .conversion import wrap
        rt = self._runtime
        return wrap(rt.run("attribute", rt.check_owned(self), rt.ro.StrVector([name])), rt)

    def slot(self, name: str) -> Any:
        """Return an S4 slot (preserved as RObject)."""
        from .conversion import wrap
        rt = self._runtime
        return wrap(rt.run("slot", rt.check_owned(self), rt.ro.StrVector([name])), rt)

    @property
    def slot_names(self) -> List[str]:
        from .runtime import plain
        rt = self._runtime
        res = plain(rt.run("slot_names", rt.check_owned(self)))
        return [] if res is None else (res if isinstance(res, list) else [res])

    # -- element access ------------------------------------------------------------
    def __len__(self) -> int:
        return int(self._inspect()["length"])

    def __getitem__(self, key: Any) -> Any:
        """``obj['name']`` is R ``obj[['name']]``; ``obj[i]`` is 0-based ``obj[[i + 1]]``."""
        from .conversion import wrap
        from .runtime import plain
        rt = self._runtime
        if isinstance(key, str):
            r_key = rt.ro.StrVector([key])
        elif isinstance(key, int) and not isinstance(key, bool):
            n = len(self)
            index = key + n if key < 0 else key
            if not 0 <= index < n:
                raise IndexError(f"index {key} out of range for R object of length {n}")
            r_key = rt.ro.IntVector([index + 1])
        else:
            raise TypeError("RObject keys must be str (name) or int (0-based position)")
        res = rt.run("element", rt.check_owned(self), r_key)
        fields = dict(zip(res.names, res))
        if not plain(fields["found"]):
            raise KeyError(key) if isinstance(key, str) else IndexError(key)
        return wrap(fields.get("value", rt.ri.NULL), rt)

    def __iter__(self) -> Iterator[Any]:
        for i in range(len(self)):
            yield self[i]

    def __contains__(self, name: object) -> bool:
        return name in (self.names or [])

    # -- conversion ------------------------------------------------------------------
    def to_python(self, *, converter: Optional[str] = None) -> Any:
        """Convert explicitly: converter=None/'native', 'numpy' or 'pandas'."""
        from .conversion import to_python
        return to_python(self, converter)

    def __array__(self, dtype: Any = None, copy: Any = None) -> Any:
        arr = self.to_python(converter="numpy")
        return arr if dtype is None else arr.astype(dtype)

    # -- display -----------------------------------------------------------------
    def __str__(self) -> str:
        from .runtime import plain
        rt = self._runtime
        return str(plain(rt.run("print", rt.check_owned(self))))

    def __repr__(self) -> str:
        try:
            return f"RObject(classes={self.classes!r}, type={self.typeof!r})"
        except Exception:
            return "RObject(<unavailable>)"
