"""Embedded R runtime: discovery, initialisation, serialised execution and diagnostics."""
from __future__ import annotations

import os
import platform
import re
import threading
import warnings
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Sequence

from .exceptions import (InvalidHandleError, PackageLoadError, PackageNotFoundError,
                         RExecutionError, RuntimeStateError, RuntimeUnavailableError, RWarning)

# Embedded R is single-threaded: every interaction goes through this lock.
_LOCK = threading.RLock()
_RUNTIME: Optional["Runtime"] = None

_PACKAGE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9.]*[A-Za-z0-9]$")

# R-side helpers. They live in a private environment and are never attached.
_HELPERS = r"""
local({
  h <- new.env(parent = baseenv())

  # Call a function with arguments bound to symbols in a fresh environment, so
  # R sees `pkg::fn(x = x)` rather than inlined data (readable calls, cheap
  # error deparsing, and normal promise/default semantics). "code" arguments
  # are spliced into the call unevaluated (r.expr), "missing" leaves a gap.
  h$call <- function(head_pkg, head_name, fun, arg_names, arg_values, arg_kinds) {
    env <- new.env(parent = globalenv())
    n <- length(arg_values)
    args <- vector("list", n)
    for (i in seq_len(n)) {
      kind <- arg_kinds[[i]]
      if (identical(kind, "missing")) {
        args[i] <- list(quote(expr = ))
      } else if (identical(kind, "code")) {
        args[i] <- list(arg_values[[i]])
      } else {
        sym <- if (nzchar(arg_names[[i]])) arg_names[[i]] else paste0(".arg", i)
        assign(sym, arg_values[[i]], envir = env)
        args[i] <- list(as.name(sym))
      }
    }
    names(args) <- arg_names
    head <- if (is.null(fun)) {
      call("::", as.name(head_pkg), as.name(head_name))
    } else {
      assign(".fn", fun, envir = env)
      as.name(".fn")
    }
    cl <- as.call(c(list(head), args))
    warns <- character()
    out <- withCallingHandlers(
      tryCatch(list(ok = TRUE, value = eval(cl, env)),
               error = function(e) list(
                 ok = FALSE,
                 message = conditionMessage(e),
                 call = if (is.null(conditionCall(e))) "" else
                   paste(deparse(conditionCall(e), nlines = 3L), collapse = "\n"),
                 classes = class(e))),
      warning = function(w) {
        warns <<- c(warns, conditionMessage(w))
        invokeRestart("muffleWarning")
      })
    out$warnings <- warns
    out
  }

  h$protect <- function(fun, ...) {
    tryCatch(list(ok = TRUE, value = fun(...)),
             error = function(e) list(ok = FALSE, message = conditionMessage(e),
                                      call = "", classes = class(e), warnings = character()))
  }

  h$load_namespace <- function(name, lib_loc) {
    res <- tryCatch({
      if (is.null(lib_loc)) loadNamespace(name) else loadNamespace(name, lib.loc = lib_loc)
      list(ok = TRUE, message = "")
    }, error = function(e) list(ok = FALSE, message = conditionMessage(e)))
    res$installed <- length(find.package(name, lib.loc = lib_loc, quiet = TRUE)) > 0L
    res
  }

  h$package_info <- function(name) {
    ns <- asNamespace(name)
    list(exports = getNamespaceExports(ns),
         version = unname(getNamespaceVersion(ns)),
         path = if (identical(name, "base")) system.file(package = "base") else
           getNamespaceInfo(ns, "path"))
  }

  h$is_function_export <- function(name, exports) {
    ns <- asNamespace(name)
    vapply(exports, function(n) isTRUE(tryCatch(is.function(getExportedValue(ns, n)),
                                                error = function(e) FALSE)),
           logical(1), USE.NAMES = FALSE)
  }

  h$get_export <- function(name, export) getExportedValue(asNamespace(name), export)

  is_empty_symbol <- function(v) is.name(v) && identical(deparse(v), "")

  h$formals_info <- function(fn) {
    f <- if (is.primitive(fn)) {
      a <- args(fn)
      if (is.null(a)) return(NULL)
      formals(a)
    } else formals(fn)
    s3 <- isTRUE(tryCatch(as.logical(utils::isS3stdGeneric(fn))[1L], error = function(e) FALSE))
    s4 <- isTRUE(tryCatch(methods::is(fn, "genericFunction"), error = function(e) FALSE))
    list(
      names = if (is.null(f)) character() else names(f),
      missing = vapply(f, is_empty_symbol, logical(1), USE.NAMES = FALSE),
      defaults = vapply(f, function(v) if (is_empty_symbol(v)) "" else
        paste(deparse(v), collapse = "\n"), "", USE.NAMES = FALSE),
      literal = vapply(f, function(v) !is_empty_symbol(v) &&
        (is.null(v) || (is.atomic(v) && length(v) == 1L)), logical(1), USE.NAMES = FALSE),
      type = typeof(fn), s3_generic = s3, s4_generic = s4)
  }

  h$s3_method_args <- function(generic, pkg) {
    ns <- asNamespace(pkg)
    m <- tryCatch(suppressWarnings(utils::.S3methods(generic.function = generic, envir = ns)),
                  error = function(e) character())
    res <- character()
    for (meth in as.character(m)) {
      cls <- substring(meth, nchar(generic) + 2L)
      f <- tryCatch(utils::getS3method(generic, cls, envir = ns), error = function(e) NULL)
      if (is.function(f)) res <- c(res, names(formals(f)))
    }
    unique(setdiff(res, "..."))
  }

  h$help_text <- function(pkg, topic) {
    tryCatch({
      hp <- do.call(utils::help, list(topic, package = pkg, help_type = "text"))
      if (!length(hp)) return(NULL)
      rd <- utils:::.getHelpFile(hp)
      paste(utils::capture.output(tools::Rd2txt(rd, options = list(underline_titles = FALSE))),
            collapse = "\n")
    }, error = function(e) NULL, warning = function(w) NULL)
  }

  h$datasets <- function(pkg, lib_loc) {
    d <- suppressWarnings(utils::data(package = pkg, lib.loc = lib_loc))$results
    if (!NROW(d)) character() else as.character(d[, "Item"])
  }

  h$load_dataset <- function(pkg, item, object, lib_loc) {
    e <- new.env(parent = emptyenv())
    utils::data(list = item, package = pkg, lib.loc = lib_loc, envir = e)
    if (!exists(object, envir = e, inherits = FALSE))
      stop(sprintf("dataset '%s' not found in package '%s'", object, pkg))
    get(object, envir = e, inherits = FALSE)
  }

  h$inspect <- function(x) {
    type <- typeof(x)
    atomic <- type %in% c("logical", "integer", "double", "character", "complex")
    na <- if (!atomic) logical() else if (type %in% c("double", "complex"))
      is.na(unclass(x)) & !is.nan(unclass(x)) else is.na(unclass(x))
    df <- is.data.frame(x)
    list(
      type = type,
      classes = as.character(oldClass(x)),
      s4 = isS4(x),
      attrs = names(attributes(x)),
      length = if (type %in% c("environment", "S4", "closure", "builtin", "special")) 0L else length(unclass(x)),
      names = if (type %in% c("environment", "S4")) NULL else names(unclass(x)),
      dim = if (df) NULL else attr(x, "dim", exact = TRUE),
      na = na,
      levels = if (is.factor(x)) levels(x) else NULL,
      ordered = is.ordered(x),
      tzone = attr(x, "tzone", exact = TRUE),
      data_frame = df,
      auto_rownames = if (df) .row_names_info(x) < 0L else NA,
      rownames = if (df && .row_names_info(x) >= 0L) as.character(row.names(x)) else NULL)
  }

  h$make_data_frame <- function(cols, col_names, nrow, row_names) {
    names(cols) <- col_names
    attr(cols, "row.names") <- if (is.null(row_names)) .set_row_names(nrow) else row_names
    class(cols) <- "data.frame"
    cols
  }

  h$timezone <- function() { tz <- Sys.timezone(); if (is.na(tz)) "" else tz }

  h$print <- function(x) paste(utils::capture.output(print(x)), collapse = "\n")

  h$element <- function(x, key) {
    if (is.character(key)) {
      if (is.environment(x)) {
        if (!exists(key, envir = x, inherits = FALSE)) return(list(found = FALSE))
        return(list(found = TRUE, value = get(key, envir = x, inherits = FALSE)))
      }
      if (!(key %in% names(x))) return(list(found = FALSE))
      return(list(found = TRUE, value = x[[key]]))
    }
    if (key < 1L || key > length(x)) return(list(found = FALSE))
    list(found = TRUE, value = x[[key]])
  }

  h$class <- function(x) class(x)
  h$is_function <- function(x) is.function(x)
  h$attribute <- function(x, name) attr(x, name, exact = TRUE)
  h$slot <- function(x, name) methods::slot(x, name)
  h$slot_names <- function(x) methods::slotNames(x)
  h$set_attr <- function(x, name, value) { attr(x, name) <- value; x }
  h$parse1 <- function(text) {
    e <- parse(text = text, keep.source = FALSE)
    if (length(e) != 1L) stop("r.expr() expects exactly one R expression")
    e[[1L]]
  }
  h$eval_text <- function(text) eval(parse(text = text, keep.source = FALSE), globalenv())
  h$formula <- function(text) stats::as.formula(text, env = globalenv())
  h$session <- function() list(
    version = R.version.string, home = R.home(), lib_paths = .libPaths(),
    platform = R.version$platform, bit64 = requireNamespace("bit64", quietly = TRUE))
  h
})
"""


class Runtime:
    """The embedded R runtime used by this Python process.

    There is exactly one embedded R per process; obtain it with :func:`configure`.
    Calls are serialised with a process-wide lock. Do not fork after initialisation.
    """

    def __init__(self) -> None:
        try:
            import rpy2.rinterface as ri
            import rpy2.robjects as ro
            from rpy2.robjects import conversion, default_converter
            import rpy2.robjects.packages  # noqa: F401  (attribute ro.packages)
            from rpy2.rinterface_lib.embedded import RRuntimeError
        except Exception as exc:  # rpy2 raises various types when R is absent
            raise RuntimeUnavailableError(
                "OMOPBridge requires R and rpy2. Install R (https://cran.r-project.org), "
                "then `python -m pip install rpy2`. If R is installed but not found, "
                "set R_HOME. Underlying error: " + str(exc)) from exc
        self.ri, self.ro = ri, ro
        self.conversion = conversion
        self.converter = default_converter
        self.RRuntimeError = RRuntimeError
        self.pid = os.getpid()
        with self.session():
            self._h = ro.r(_HELPERS)
        self._helpers: Dict[str, Any] = {}

    # -- execution primitives -------------------------------------------------
    @contextmanager
    def session(self) -> Iterator["Runtime"]:
        """Serialise access to R and use rpy2's neutral (non-pandas) converter."""
        if os.getpid() != self.pid:
            raise RuntimeStateError(
                "The embedded R runtime was initialised in another process (fork). "
                "Use a fresh process (multiprocessing 'spawn') for parallel R work.")
        with _LOCK, self.conversion.localconverter(self.converter):
            yield self

    def helper(self, name: str):
        fn = self._helpers.get(name)
        if fn is None:
            fn = self._helpers[name] = self._h[name]
        return fn

    def _quoted(self, value: Any) -> Any:
        """rpy2 inlines argument values into the call it evaluates, so a language
        object or symbol would be *evaluated* instead of passed. Wrap those in
        quote() so helpers always receive the object itself."""
        ri = self.ri
        if isinstance(value, ri.Sexp) and value.typeof in (
                ri.RTYPES.LANGSXP, ri.RTYPES.SYMSXP, ri.RTYPES.PROMSXP):
            as_call = self._helpers.get("as.call")
            if as_call is None:
                as_call = self._helpers["as.call"] = ri.baseenv["as.call"]
            return as_call(ri.ListSexpVector([ri.SexpSymbol("quote"), value]))
        return value

    def run(self, name: str, *args: Any) -> Any:
        """Run an internal helper, translating R errors to RExecutionError."""
        with self.session():
            try:
                return self.helper(name)(*[self._quoted(a) for a in args])
            except self.RRuntimeError as exc:
                raise RExecutionError(str(exc).strip(), r_message=str(exc).strip()) from None

    def call(self, package: Optional[str], name: str, fun: Any,
             arg_names: Sequence[str], arg_values: Sequence[Any], arg_kinds: Sequence[str]):
        """Invoke an R function and return the raw R result.

        R errors raise :class:`RExecutionError` with the original condition message,
        call and classes; R warnings are re-issued as :class:`RWarning`.
        """
        ri, ro = self.ri, self.ro
        label = f"{package}::{name}" if package else name
        with self.session():
            res = self.helper("call")(
                ri.NULL if package is None else ro.StrVector([package]),
                ro.StrVector([name]),
                ri.NULL if fun is None else fun,
                ro.StrVector(list(arg_names)),
                ri.ListSexpVector(list(arg_values)),
                ro.StrVector(list(arg_kinds)))
            fields = dict(zip(res.names, res))
            for message in fields.get("warnings", ()):
                warnings.warn(f"{label}: {message}", RWarning, stacklevel=4)
            if not bool(fields["ok"][0]):
                message = str(fields["message"][0])
                r_call = str(fields["call"][0])
                where = f" in {r_call}" if r_call else ""
                raise RExecutionError(f"R error{where}: {message}", r_message=message, r_call=r_call,
                                      r_classes=[str(c) for c in fields["classes"]], function=label)
            return fields.get("value", ri.NULL)

    def check_owned(self, obj: Any) -> Any:
        if obj._runtime is not self:
            raise InvalidHandleError("This R object belongs to a different runtime")
        return obj._value

    # -- packages ---------------------------------------------------------------
    def import_package(self, name: str, *, lib_loc: Optional[Sequence[str]] = None):
        """Load an installed R package namespace and return its :class:`Package` proxy."""
        from .package import Package
        if not isinstance(name, str) or not _PACKAGE_NAME.match(name):
            raise PackageNotFoundError(f"{name!r} is not a valid R package name", name=str(name))
        lib = None
        if lib_loc is not None:
            paths = [lib_loc] if isinstance(lib_loc, (str, os.PathLike)) else list(lib_loc)
            lib = self.ro.StrVector([os.fspath(p) for p in paths])
        res = plain(self.run("load_namespace", self.ro.StrVector([name]), lib or self.ri.NULL))
        if not res["ok"]:
            if not res["installed"]:
                where = " in " + ", ".join(lib) if lib is not None else ""
                raise PackageNotFoundError(
                    f"R package {name!r} is not installed{where}. Install it with R "
                    f"(install.packages({name!r})) or pass lib_loc=...", name=name)
            raise PackageLoadError(f"R package {name!r} failed to load: {res['message']}", name=name)
        return Package(self, name, None if lib is None else list(lib))

    # -- diagnostics ------------------------------------------------------------
    def info(self) -> Dict[str, Any]:
        """Runtime details useful for bug reports and reproducibility records."""
        from importlib import import_module
        session = plain(self.run("session"))
        optional = {}
        for mod in ("numpy", "pandas"):
            try:
                optional[mod] = import_module(mod).__version__
            except ImportError:
                optional[mod] = None
        return {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "omopbridge": _distribution_version("omopbridge"),
            "rpy2": _distribution_version("rpy2"),
            "rpy2_cffi_mode": os.environ.get("RPY2_CFFI_MODE"),
            "r_version": session["version"],
            "r_home": session["home"],
            "r_platform": session["platform"],
            "r_lib_paths": _as_list(session["lib_paths"]),
            "bit64_available": session["bit64"],
            **optional,
        }


def _distribution_version(name: str) -> Optional[str]:
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:
        return None


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def plain(sexp: Any) -> Any:
    """Convert simple helper results (NULL, atomic vectors, named lists) to Python.

    Internal use only: length-one vectors become scalars, NA becomes None. User
    values go through :mod:`omopbridge.conversion`, which applies the full policy.
    """
    rt = configure()
    with rt.session():
        return _plain(sexp, rt.ri)


def _plain(sexp: Any, ri: Any) -> Any:
    if sexp is ri.NULL or sexp is None:
        return None
    t = sexp.typeof
    if t == ri.RTYPES.VECSXP:
        names = sexp.names
        items = [_plain(v, ri) for v in sexp]
        if names is not ri.NULL and all(names):
            return dict(zip(list(names), items))
        return items
    na = (ri.NA_Logical, ri.NA_Integer, ri.NA_Character)
    if t in (ri.RTYPES.LGLSXP, ri.RTYPES.INTSXP, ri.RTYPES.REALSXP, ri.RTYPES.STRSXP):
        conv = {ri.RTYPES.LGLSXP: bool, ri.RTYPES.INTSXP: int,
                ri.RTYPES.REALSXP: float, ri.RTYPES.STRSXP: str}[t]
        vals = [None if any(v is m for m in na) else conv(v) for v in sexp]
        return vals[0] if len(vals) == 1 else vals
    return sexp


def configure() -> Runtime:
    """Initialise (once) and return the process-wide embedded R runtime."""
    global _RUNTIME
    if _RUNTIME is None:
        with _LOCK:
            if _RUNTIME is None:
                _RUNTIME = Runtime()
    return _RUNTIME


def diagnostics() -> Dict[str, Any]:
    """Initialise R if needed and report Python, rpy2 and R environment details."""
    return configure().info()


def import_package(name: str, *, lib_loc: Optional[Sequence[str]] = None):
    """Import an installed R package as a dynamic Python proxy.

    No wrapper or registry entry is needed: exports and signatures are discovered
    from the live R namespace. ``lib_loc`` searches additional library paths first.
    """
    return configure().import_package(name, lib_loc=lib_loc)


class R:
    """Explicit R helpers: typed vectors, NA, formulas, expressions and evaluation.

    ``r.expr`` and ``r.eval`` run R code and are trusted-code features: never
    pass untrusted input to them.
    """

    _NA = {"logical": "NA", "integer": "NA_integer_", "double": "NA_real_", "real": "NA_real_",
           "numeric": "NA_real_", "character": "NA_character_", "complex": "NA_complex_"}

    @property
    def missing(self):
        """Sentinel for an omitted argument (``f(1, r.missing, 3)`` is R ``f(1, , 3)``)."""
        from .conversion import missing
        return missing

    def vector(self, values: Any, kind: str):
        """Typed R vector; ``None`` elements become NA. Kinds: logical, integer, double,
        character, complex, list, integer64 (exact 64-bit), date, datetime."""
        from .conversion import vector
        from .objects import RObject
        rt = configure()
        vals = list(values) if isinstance(values, (list, tuple, range)) else [values]
        with rt.session():
            return RObject(vector(vals, kind, rt), rt)

    def na(self, kind: str = "logical"):
        """A typed missing value (NA), e.g. ``r.na('integer')``."""
        if kind == "integer64":
            return self.vector([None], "integer64")
        if kind not in self._NA:
            raise ValueError(f"kind must be one of {sorted(self._NA)} or 'integer64'")
        return self.eval(self._NA[kind], convert="preserve")

    def formula(self, text: str):
        """An R formula (environment: R global environment)."""
        from .objects import RObject
        rt = configure()
        return RObject(rt.run("formula", rt.ro.StrVector([text])), rt)

    def expr(self, text: str):
        """An unevaluated R expression spliced into a call (for non-standard/tidy
        evaluation), e.g. ``dplyr.filter(df, r.expr('x > 1'))``."""
        from .objects import RObject
        rt = configure()
        return RObject(rt.run("parse1", rt.ro.StrVector([text])), rt, expression=True)

    def eval(self, text: str, *, convert: str = "auto"):
        """Evaluate trusted R code in the global environment."""
        from .package import _convert_result
        rt = configure()
        return _convert_result(rt.run("eval_text", rt.ro.StrVector([text])), rt, convert)


r = R()

__all__ = ["R", "Runtime", "configure", "diagnostics", "import_package", "r"]
