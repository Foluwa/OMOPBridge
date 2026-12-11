"""Runtime-owned handles for native R objects."""
from __future__ import annotations

from typing import Any, Iterator, List, Optional, Tuple


class RObject:
    """A native R value owned by an embedded runtime.

    Pass it back to any R function to preserve its exact classes, attributes and
    semantics (S3, S4, models, formulas, environments...). Element access returns
    preserved values; call ``to_python`` to convert explicitly. ``print`` shows what R would.

    You receive these from R functions; you do not create them. Objects of an ``RSession`` behave
    the same way, but belong to that session.

    Notes
    -----
    A database table is a *lazy* RObject: a query, not data. Filter and summarise it with R
    functions, then collect the result explicitly (``dplyr.collect``).

    Examples
    --------
    >>> from omopbridge import import_package, r
    >>> stats = import_package("stats")  # doctest: +SKIP
    >>> model = stats.lm(r.formula("dist ~ speed"), data=r.eval("cars"))  # doctest: +SKIP
    >>> model.classes  # doctest: +SKIP
    ('lm',)
    >>> model["coefficients"].to_python()  # doctest: +SKIP
    """

    __slots__ = ("_value", "_runtime", "_expression", "_info")

    def __del__(self) -> None:
        """Release the R handle under the R lock (the backend itself may release without one).

        If another thread holds the lock, the handle is queued on the runtime and released
        when that thread's outermost session exits (or here, if the lock was released
        meanwhile). In a forked child the handle is never released
        (the child must not touch the parent's R). Never raises (finalizer)."""
        try:
            value, rt = self._value, self._runtime
            lock = getattr(rt, "lock", None)
            if lock is None or value is None:
                return
            import os
            if os.getpid() != rt.pid:
                rt._pending.append(value)      # inherited handle: never released in the child
            elif lock.acquire(blocking=False):
                try:
                    self._value = None
                    del value                  # last reference dropped here, under the lock
                finally:
                    lock.release()
            else:
                rt._pending.append(value)      # another thread is in R: release later
                del value
                rt._release_late_deferrals()   # in case that thread released the lock meanwhile
        except Exception:                      # interpreter shutdown, partially built objects
            pass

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
        """R's internal type, ``typeof(x)``, e.g. ``'double'`` or ``'list'``."""
        return self._inspect()["type"]

    @property
    def is_s4(self) -> bool:
        """True for S4 objects."""
        return bool(self._inspect()["s4"])

    @property
    def names(self) -> Optional[List[Optional[str]]]:
        """R's ``names(x)``, or None if it has none."""
        return self._inspect()["names"]

    @property
    def dim(self) -> Optional[List[int]]:
        """R's ``dim(x)``, e.g. ``[3, 2]``, or None if it has none."""
        return self._inspect()["dim"]

    @property
    def attribute_names(self) -> List[str]:
        """The names of its R attributes."""
        return list(self._inspect()["attrs"])

    @property
    def native(self) -> Any:
        """The backend's own object for this value (escape hatch).

        Under the default (and only production) backend this is the rpy2 object, the same
        as ``rpy2``. Its type depends on the backend and is outside OMOPBridge's API
        stability guarantees. Objects obtained here are not covered by OMOPBridge's
        locking: rpy2 releases them on whatever thread drops the last reference.
        Not available for objects of an ``RSession``.
        """
        rt = self._runtime
        return rt.backend.native(rt.check_owned(self))

    @property
    def rpy2(self) -> Any:
        """The underlying rpy2 object (escape hatch; kept for backwards compatibility).

        Same as ``native`` under the rpy2 backend.
        """
        return self.native

    def _call(self, helper: str) -> List[Any]:
        from .runtime import plain
        rt = self._runtime
        res = plain(rt.run(helper, rt.check_owned(self)))
        return [] if res is None else (res if isinstance(res, list) else [res])

    def attr(self, name: str) -> Any:
        """Return an R attribute.

        Parameters
        ----------
        name : str

        Returns
        -------
        RObject or None
            None if the attribute is absent.
        """
        from .conversion import wrap
        rt = self._runtime
        return wrap(rt.run("attribute", rt.check_owned(self), rt.strs([name])), rt)

    def slot(self, name: str) -> Any:
        """Return an S4 slot.

        Parameters
        ----------
        name : str

        Returns
        -------
        RObject or None
            None if the slot holds NULL.
        """
        from .conversion import wrap
        rt = self._runtime
        return wrap(rt.run("slot", rt.check_owned(self), rt.strs([name])), rt)

    @property
    def slot_names(self) -> List[str]:
        """The names of an S4 object's slots."""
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
        from .runtime import plain, record
        rt = self._runtime
        if isinstance(key, str):
            r_key = rt.strs([key])
        elif isinstance(key, int) and not isinstance(key, bool):
            n = len(self)
            index = key + n if key < 0 else key
            if not 0 <= index < n:
                raise IndexError(f"index {key} out of range for R object of length {n}")
            r_key = rt.ints([index + 1])
        else:
            raise TypeError("RObject keys must be str (name) or int (0-based position)")
        with rt.session():   # the result record is R memory: read it under the R lock
            res = rt.run("element", rt.check_owned(self), r_key)
            fields = record(rt.backend, res)
            if not plain(fields["found"]):
                raise KeyError(key) if isinstance(key, str) else IndexError(key)
            return wrap(fields.get("value", rt.backend.null()), rt)

    def __iter__(self) -> Iterator[Any]:
        for i in range(len(self)):
            yield self[i]

    def __contains__(self, name: object) -> bool:
        return name in (self.names or [])

    # -- calling R function values -------------------------------------------------------
    _FUNCTION_TYPES = ("closure", "builtin", "special")

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Call an R function value (a closure, builtin or special), e.g. an R6 method
        ``learner["train"](task)`` or constructor ``generator["new"](...)``, through the same
        path as package functions: arguments converted centrally (``r.missing``, ``r.expr``),
        R errors raised as RExecutionError, warnings as RWarning, results converted as
        ``convert="auto"``. Keyword names are passed to R exactly as given.
        """
        return self.invoke(args, kwargs)

    def invoke(self, args: Any = (), kwargs: Optional[dict] = None, *, convert: str = "auto") -> Any:
        """Call an R function value, choosing how the result is converted.

        Parameters
        ----------
        args : sequence, optional
            Positional arguments.
        kwargs : dict, optional
            Named arguments, with names passed to R exactly as given.
        convert : {"auto", "preserve", "native", "numpy", "pandas"}, default "auto"
            See ``RFunction.invoke``.

        Returns
        -------
        object

        Raises
        ------
        TypeError
            If this R object is not a function.
        RExecutionError
            If R signals an error.
        """
        from .package import invoke_r
        if self.typeof not in self._FUNCTION_TYPES:
            raise TypeError(f"R object of type {self.typeof!r} (classes {self.classes}) is not a function")
        rt = self._runtime
        pairs = [("", a) for a in args] + list((kwargs or {}).items())
        return invoke_r(rt, None, "<R function>", rt.check_owned(self), pairs, convert)

    # -- chaining ---------------------------------------------------------------------
    def pipe(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Pass this object to a function as its first argument, like R's ``|>``.

        ``x.pipe(f, a, k=v)`` is ``f(x, a, k=v)``: method chaining with any function, typically an R
        function from a package proxy. Nothing is evaluated or collected beyond what ``f`` itself does:
        lazy database tables stay lazy.

        Parameters
        ----------
        fn : callable
        *args, **kwargs
            Further arguments for ``fn``.

        Returns
        -------
        object
            Whatever ``fn`` returns.

        Notes
        -----
        To chain past a function that returns plain Python values, use
        ``f.invoke([...], {...}, convert="preserve")`` in a lambda.

        Examples
        --------
        >>> from omopbridge import import_package, r
        >>> dplyr = import_package("dplyr")  # doctest: +SKIP
        >>> cars = import_package("datasets").dataset("cars")  # doctest: +SKIP
        >>> (cars.pipe(dplyr.filter, r.expr("speed > 20"))
        ...      .pipe(dplyr.count, r.expr("speed")))  # doctest: +SKIP
        """
        return fn(self, *args, **kwargs)

    # -- conversion ------------------------------------------------------------------
    def to_python(self, *, converter: Optional[str] = None, nullable: bool = False) -> Any:
        """Convert this R value to Python values, NumPy or pandas.

        Parameters
        ----------
        converter : {None, "native", "numpy", "pandas"}, optional
            ``None`` or ``"native"``: Python scalars, lists and dicts. NA becomes None, dates become
            ``date``, date-times become timezone-aware ``datetime``, factors become their labels and
            integer64 becomes exact ``int``. Nested values with no Python equivalent stay RObject.
            ``"numpy"``: arrays.
            ``"pandas"``: a DataFrame or Series.
        nullable : bool, default False
            With ``"pandas"``, always use nullable ``Int32``/``boolean`` columns; see ``to_pandas``.

        Returns
        -------
        object

        Raises
        ------
        ConversionError
            If converting would lose information: a NumPy array of whole numbers with an NA, for
            example. Lazy database tables are refused by ``"numpy"`` and ``"pandas"``.
        ValueError
            For an unknown converter, or ``nullable`` without ``"pandas"``.

        Notes
        -----
        Names of atomic vectors are dropped; see ``names``. A conversion registered with
        ``register_converter`` takes precedence over the ``"native"`` rules.
        """
        from .conversion import to_python
        return to_python(self, converter, nullable)

    @property
    def is_lazy_table(self) -> bool:
        """True for lazy (database-backed) tables (``tbl_lazy``, e.g. dbplyr/CDMConnector).

        Their rows live in the database; nothing here queries or collects them.
        """
        return "tbl_lazy" in self.classes

    def to_pandas(self, *, nullable: bool = False) -> Any:
        """Convert an in-memory R data frame (incl. tibbles and subclasses) to pandas.

        Same as ``to_python(converter="pandas")`` for data frames. Lazy database tables are never
        collected implicitly: collect them explicitly in R first (e.g. ``dplyr.collect(tbl)``), which
        makes the materialisation visible.

        Parameters
        ----------
        nullable : bool, default False
            ``True`` always uses nullable ``Int32``/``boolean`` for R integer/logical columns (stable
            schemas, e.g. across DBI batches); the default uses NumPy dtypes when a column has no NA.

        Returns
        -------
        pandas.DataFrame

        Raises
        ------
        ConversionError
            For a lazy database table, or an R object that is not a data frame.

        Examples
        --------
        >>> from omopbridge import import_package
        >>> import_package("datasets").dataset("cars").to_pandas()  # doctest: +SKIP
        """
        from .exceptions import ConversionError
        if self.is_lazy_table:
            raise ConversionError(
                f"lazy database table (classes {self.classes}) is not materialised automatically; "
                "collect it explicitly, e.g. dplyr.collect(tbl).to_pandas(), ideally after "
                "filtering/summarising in the database")
        if "data.frame" not in self.classes:
            raise ConversionError(f"to_pandas() needs an R data.frame; got classes {self.classes}. "
                                  "Use to_python(converter='pandas') for vectors")
        return self.to_python(converter="pandas", nullable=nullable)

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
