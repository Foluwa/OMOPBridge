"""Embedded R runtime: discovery, initialisation, serialised execution and diagnostics."""
from __future__ import annotations

import os
import platform
import re
import signal
import threading
import warnings
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Sequence

from .backend import BackendRError, BackendUnavailableError, RBackend
from .exceptions import (InvalidHandleError, PackageInstallError, PackageLoadError,
                         PackageNotFoundError, PackageVersionError, RExecutionError,
                         RuntimeSelectionError, RuntimeStateError, RuntimeUnavailableError,
                         VersionConflictError, RWarning)

# _LOCK only serialises creation of the runtime. Once R is running, every interaction with
# R (calls, conversion, reads of R-owned memory, construction of R vectors) happens inside
# Runtime.session(), which holds Runtime.lock: the backend's own process-wide re-entrant
# lock (for rpy2, rinterface_lib.openrlib.rlock), so OMOPBridge and the backend's internally
# locked operations share one lock and cannot deadlock on lock ordering. Threading model:
# see Runtime docstring. The backend contract: omopbridge.backend (ADR 0011).
_LOCK = threading.RLock()
_RUNTIME: Optional["Runtime"] = None
_TLS = threading.local()   # per-thread session depth (nested sessions are cheap)
_FORKED_CHILD = False      # set in a forked child (see _no_r_release_in_forked_child)


def _after_fork_in_child() -> None:
    """os.register_at_fork(after_in_child=...): a forked child must never use R or release R
    objects it inherited from the parent. Mark the process (every session then raises
    RuntimeStateError, including a nested one entered from a session that was active when
    the process forked) and let the backend disable its own release of inherited objects
    (which would otherwise happen during the child's garbage collection or shutdown)."""
    global _FORKED_CHILD
    _FORKED_CHILD = True
    backend = getattr(Runtime, "_fork_backend", None)
    if backend is not None:
        try:
            backend.disable_release_in_forked_child()
        except Exception:   # nothing safer is possible in a child
            pass

# R's own wording when input is needed in a non-interactive session (menu(), select.list(),
# askYesNo-based helpers and rlang/cli prompts all report it this way).
_NEEDS_INPUT = re.compile(r"non-?interactive|interactively|interactive session|without setting a mirror",
                          re.IGNORECASE)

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
    h$capture(eval(cl, env))
  }

  # Evaluate user code once: its value or error, and its warnings, as one record. Warnings
  # R would report are collected for Python. Where options() hide them (warn < 0), make them
  # errors (warn >= 2) or replace them (warning.expression), R's own handling goes ahead.
  h$capture <- function(expr) {
    warns <- character(); wclasses <- character()
    out <- withCallingHandlers(
      tryCatch(list(ok = TRUE, value = expr),
               error = function(e) h$error_record(e),
               interrupt = function(e) h$interrupt_record()),
      warning = function(w) {
        level <- getOption("warn")
        if (isTRUE(level < 0) || isTRUE(level >= 2) || !is.null(getOption("warning.expression"))) return()
        warns <<- c(warns, conditionMessage(w))
        wclasses <<- c(wclasses, paste(class(w), collapse = ","))
        invokeRestart("muffleWarning")
      })
    out$warnings <- warns
    out$warning_classes <- wclasses
    out
  }

  h$interrupt_record <- function() {
    list(ok = FALSE, interrupted = TRUE, message = "", call = "", classes = "interrupt")
  }

  h$error_record <- function(e) {
    parent <- if (is.list(e) && inherits(e$parent, "condition")) e$parent else NULL
    r <- list(ok = FALSE, message = conditionMessage(e),
              call = if (is.null(conditionCall(e))) "" else
                paste(deparse(conditionCall(e), nlines = 3L), collapse = "\n"),
              classes = class(e))
    # optional fields are added only when present (list(x = NULL) would keep a NULL element)
    if (!is.null(parent)) {
      r$parent_message <- conditionMessage(parent)
      r$parent_classes <- class(parent)
    }
    if (inherits(e, "packageNotFoundError") && is.character(e$package)) r$package <- e$package
    r
  }

  h$protect <- function(fun, ...) {
    tryCatch(list(ok = TRUE, value = fun(...)),
             error = function(e) list(ok = FALSE, message = conditionMessage(e),
                                      call = "", classes = class(e), warnings = character()))
  }

  h$load_namespace <- function(name, lib_loc) {
    res <- h$capture({
      if (is.null(lib_loc)) loadNamespace(name) else loadNamespace(name, lib.loc = lib_loc)
      TRUE
    })
    # .onLoad failures wrap the original condition as text; R's own wording names a
    # missing package in a nested loadNamespace() call
    if (!res$ok && is.null(res$interrupted) && is.null(res$package)) {
      m <- regmatches(res$message, regexec("there is no package called .([A-Za-z][A-Za-z0-9.]*).", res$message))[[1]]
      if (length(m) == 2L) res$package <- m[2]
    }
    res$installed <- length(find.package(name, lib.loc = lib_loc, quiet = TRUE)) > 0L
    res
  }

  # Library search path and directory modification times: the dependency check is cached
  # in Python until one of these directories changes (a package added, removed, replaced).
  h$lib_stamp <- function(lib_loc) {
    lp <- unique(normalizePath(c(lib_loc, .libPaths()), mustWork = FALSE))
    list(libs = lp, mtimes = as.numeric(file.mtime(lp)), r_version = as.character(getRversion()))
  }

  # Read-only check of an installed package's dependency closure, from DESCRIPTION files,
  # in the order loadNamespace() searches (requested lib_loc first, then .libPaths();
  # already-loaded namespaces win). Required at run time: Depends and Imports (recursive),
  # including "R (>= x)". Build time: LinkingTo. Optional: Suggests (direct only). Declared
  # SystemRequirements are collected, not checked. No installation, no loading.
  h$dependency_report <- function(name, lib_loc, optional) {
    lp <- unique(c(lib_loc, .libPaths()))
    descs <- new.env(parent = emptyenv())
    desc_of <- function(pkg) {
      if (exists(pkg, envir = descs, inherits = FALSE)) return(get(pkg, envir = descs))
      path <- if (pkg %in% loadedNamespaces()) getNamespaceInfo(pkg, "path") else
        find.package(pkg, lp, quiet = TRUE)[1L]
      f <- if (length(path) && !is.na(path)) file.path(path, "DESCRIPTION") else NA_character_
      d <- if (!is.na(f) && file.exists(f))
        as.list(read.dcf(f, fields = c("Version", "Depends",
          "Imports", "LinkingTo", "Suggests", "SystemRequirements"))[1L, ]) else NULL
      if (!is.null(d)) {
        d$loaded <- pkg %in% loadedNamespaces()
        files <<- c(files, normalizePath(f))
      }
      assign(pkg, d, envir = descs)
      d
    }
    parse <- function(x) {
      if (is.null(x) || is.na(x) || !nzchar(trimws(x))) return(list())
      parts <- trimws(strsplit(gsub("[[:space:]]+", " ", x), ",", fixed = TRUE)[[1L]])
      lapply(parts[nzchar(parts)], function(p) {
        m <- regmatches(p, regexec("^([A-Za-z][A-Za-z0-9.]*)[[:space:]]*(\\([[:space:]]*([<>=!]+)[[:space:]]*([^)]*[^)[:space:]])[[:space:]]*\\))?", p))[[1L]]
        if (!length(m)) list(pkg = p, op = "", ver = "") else list(pkg = m[2L], op = m[4L], ver = m[5L])
      })
    }
    ok_ver <- function(have, op, ver) {
      if (!nzchar(op)) return(TRUE)
      isTRUE(tryCatch(do.call(op, list(package_version(have), package_version(ver))),
                      error = function(e) FALSE))
    }
    issue <- function(kind, dep, op, ver, have, path) list(kind = kind, dependency = dep,
      required = if (nzchar(op)) paste(op, ver) else "", installed = have, path = path)
    issues <- list(); sysreq <- list(); optional_missing <- character(); build_missing <- character()
    files <- character()
    seen <- character(); queue <- list(list(pkg = name, path = name))
    while (length(queue)) {
      item <- queue[[1L]]; queue <- queue[-1L]
      if (item$pkg %in% seen) next
      seen <- c(seen, item$pkg)
      d <- desc_of(item$pkg)
      if (is.null(d)) next
      if (!is.null(d$SystemRequirements) && !is.na(d$SystemRequirements))
        sysreq[[item$pkg]] <- gsub("[[:space:]]+", " ", d$SystemRequirements)
      for (dep in c(parse(d$Depends), parse(d$Imports))) {
        if (identical(dep$pkg, "R")) {
          if (!ok_ver(as.character(getRversion()), dep$op, dep$ver))
            issues[[length(issues) + 1L]] <- issue("r_version", "R", dep$op, dep$ver,
                                                   as.character(getRversion()), item$path)
          next
        }
        p <- c(item$path, dep$pkg)
        dd <- desc_of(dep$pkg)
        if (is.null(dd)) {
          issues[[length(issues) + 1L]] <- issue("missing", dep$pkg, dep$op, dep$ver, "", p)
          next
        }
        if (!ok_ver(dd$Version, dep$op, dep$ver))
          issues[[length(issues) + 1L]] <- issue(if (isTRUE(dd$loaded)) "loaded_version" else "version",
                                                 dep$pkg, dep$op, dep$ver, dd$Version, p)
        # an already-loaded namespace had its own dependencies satisfied when it loaded
        if (!(dep$pkg %in% seen) && !isTRUE(dd$loaded))
          queue[[length(queue) + 1L]] <- list(pkg = dep$pkg, path = p)
      }
      if (identical(item$pkg, name) && isTRUE(optional)) {
        for (dep in parse(d$Suggests))
          if (is.null(desc_of(dep$pkg))) optional_missing <- c(optional_missing, dep$pkg)
        for (dep in parse(d$LinkingTo))
          if (is.null(desc_of(dep$pkg))) build_missing <- c(build_missing, dep$pkg)
      }
    }
    list(found = !is.null(desc_of(name)), issues = issues, system_requirements = sysreq,
         optional_missing = as.list(optional_missing), build_missing = as.list(build_missing),
         checked = length(seen), files = as.list(unique(files)))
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
      literal_class = vapply(f, function(v) if (!is_empty_symbol(v) && is.atomic(v) &&
        length(v) == 1L && !is.na(v)) class(v)[1L] else "", "", USE.NAMES = FALSE),
      type = typeof(fn), s3_generic = s3, s4_generic = s4)
  }

  # Structured Rd documentation: title, description, value and per-argument text.
  h$rd_info <- function(pkg, topic) {
    tryCatch({
      hp <- do.call(utils::help, list(topic, package = pkg, help_type = "text"))
      if (!length(hp)) return(NULL)
      rd <- utils:::.getHelpFile(hp)
      tag <- function(x) { t <- attr(x, "Rd_tag"); if (is.null(t)) "" else t }
      flat <- function(x) {
        out <- if (is.list(x)) paste(vapply(x, flat, ""), collapse = "") else
          paste(as.character(x), collapse = "")
        if (tag(x) %in% c("\\dots", "\\ldots")) "..." else out
      }
      clean <- function(x) trimws(gsub("[[:space:]]+", " ", flat(x)))
      section <- function(name) {
        hit <- Filter(function(x) identical(tag(x), name), rd)
        if (length(hit)) clean(hit[[1L]]) else ""
      }
      arg_names <- character(); arg_text <- character()
      for (sec in Filter(function(x) identical(tag(x), "\\arguments"), rd))
        for (item in Filter(function(x) identical(tag(x), "\\item"), sec)) {
          if (length(item) < 2L) next
          nm <- trimws(strsplit(clean(item[[1L]]), ",", fixed = TRUE)[[1L]])
          arg_names <- c(arg_names, nm); arg_text <- c(arg_text, rep(clean(item[[2L]]), length(nm)))
        }
      list(topic = section("\\name"), title = section("\\title"),
           description = section("\\description"), value = section("\\value"),
           arg_names = arg_names, arg_text = arg_text)
    }, error = function(e) NULL, warning = function(w) NULL)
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
      # strings R refuses to translate to text (Encoding "bytes"): reading them element by
      # element aborts the embedded R, so conversion refuses them (Phase 5G.2 finding)
      bytes_encoded = type == "character" && any(Encoding(unclass(x)) == "bytes"),
      auto_rownames = if (df) .row_names_info(x) < 0L else NA,
      rownames = if (df && .row_names_info(x) >= 0L) as.character(row.names(x)) else NULL)
  }

  # Bulk character transfer (Phase 5G.2): one UTF-8 byte buffer, packed into an integer
  # vector in native byte order (readable as one buffer), plus each element's byte length.
  # NA elements are sent as "" (the caller applies inspect's NA mask).
  h$utf8_pack <- function(x) {
    y <- enc2utf8(unclass(x))
    y[is.na(y)] <- ""
    raw <- charToRaw(paste(y, collapse = ""))
    pad <- (4L - length(raw) %% 4L) %% 4L
    list(data = readBin(c(raw, as.raw(rep(0L, pad))), "integer", n = (length(raw) + pad) %/% 4L,
                        size = 4L, endian = .Platform$endian),
         nbytes = length(raw), n = nchar(y, type = "bytes"))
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
  # Safe value binding for r.expr() (Pythonic analytics extension): values (converted by
  # OMOPBridge's conversion policy) are injected where the expression says !!name, using
  # rlang's quasiquotation, never string interpolation. Every bound value must be used.
  h$bind_expr <- function(e, vals) {
    if (!requireNamespace("rlang", quietly = TRUE))
      stop("binding values into r.expr() needs the R package 'rlang'")
    used <- all.names(e)
    unused <- setdiff(names(vals), used)
    if (length(unused)) stop("bound value(s) not used in the expression (reference them as !!name): ",
                             paste(unused, collapse = ", "))
    env <- list2env(vals, parent = baseenv())
    eval(call("expr", e), envir = list2env(list(expr = rlang::expr), parent = env))
  }

  h$parse1 <- function(text) {
    e <- parse(text = text, keep.source = FALSE)
    if (length(e) != 1L) stop("r.expr() expects exactly one R expression")
    e[[1L]]
  }
  h$eval_text <- function(text) {
    out <- h$capture(eval(parse(text = text, keep.source = FALSE), globalenv()))
    # a call that is only this helper's own code says nothing about the user's
    if (!out$ok && grepl("^(eval\\()?parse\\(text = text, keep.source = FALSE\\)", out$call)) out$call <- ""
    out
  }
  h$formula <- function(text) stats::as.formula(text, env = globalenv())
  h$package_status <- function(name, lib_loc) {
    libs <- if (is.null(lib_loc)) .libPaths() else lib_loc
    found <- character(); versions <- character()
    for (l in libs) {
      d <- file.path(l, name, "DESCRIPTION")
      if (file.exists(d)) {
        found <- c(found, normalizePath(l))
        versions <- c(versions, tryCatch(read.dcf(d, "Version")[1L, 1L], error = function(e) NA))
      }
    }
    loaded <- name %in% loadedNamespaces()
    list(loaded = loaded,
         loaded_version = if (loaded) unname(getNamespaceVersion(name)) else NULL,
         loaded_path = if (loaded && name != "base") getNamespaceInfo(name, "path") else NULL,
         libs = found, versions = versions)
  }

  h$set_lib_paths <- function(paths) { .libPaths(paths); .libPaths() }

  # The managed library (packages installed without an Environment): after the user's own
  # libraries, before R's site and system libraries, so a copy the user installed wins.
  h$add_managed_library <- function(home) {
    lib <- file.path(home, "library", sprintf("R-%s.%s-%s", R.version$major,
                                               sub("[.].*$", "", R.version$minor), R.version$arch))
    if (dir.exists(lib)) {
      own <- setdiff(.libPaths(), normalizePath(c(.Library.site, .Library), mustWork = FALSE))
      .libPaths(unique(c(own, normalizePath(lib))))
    }
    .libPaths()
  }

  h$session <- function() list(
    version = R.version.string, home = R.home(), lib_paths = .libPaths(),
    platform = R.version$platform, bit64 = requireNamespace("bit64", quietly = TRUE),
    interactive = interactive())
  h
})
"""


_INTERRUPTED = "the R call was interrupted; its effects so far were not rolled back"


_background_warned = False


def _warn_if_background_thread() -> None:
    """Warn, once per process, before R runs outside the main thread. Called holding the R
    lock, which keeps concurrent callers from warning twice. The warning counts as given only
    once it returns, so a filter that turns it into an error keeps doing so."""
    global _background_warned
    if _background_warned or threading.current_thread() is threading.main_thread():
        return
    warnings.warn(
        "Embedded R is executing outside the main thread. Interrupting this operation may crash or "
        "deadlock Python. Use RSession for background or concurrent analytical workloads.",
        RuntimeWarning, stacklevel=_caller_stacklevel())
    _background_warned = True


class _Interruptible:
    """While R runs in the main thread, make Ctrl-C interrupt R.

    Python's default handler raises KeyboardInterrupt, which during R code lands inside rpy2's
    callback and is lost. So, for one R call, Ctrl-C sets R's own interrupt flag instead, and R
    stops at its next interrupt check. Only Python's default handler is replaced, and it is
    put back when the call ends; any other handler, and calls from other threads, are left
    alone. R's flag never outlives the call, so it cannot stop a later one."""

    def __init__(self, backend: Any) -> None:
        self.backend, self.count, self.unnoticed, self._active = backend, 0, False, False

    def _handler(self, signum: int, frame: Any) -> None:
        if not self._active or not self.backend.set_interrupt_pending(True):
            signal.default_int_handler(signum, frame)      # raises KeyboardInterrupt
        self.count += 1

    def __enter__(self) -> "_Interruptible":
        if threading.current_thread() is threading.main_thread() and \
                signal.getsignal(signal.SIGINT) is signal.default_int_handler:
            self._installed, self._active = self._handler, True
            try:
                signal.signal(signal.SIGINT, self._installed)
            except ValueError:                 # Python allows no handlers here: call R as before
                self._active = False
            except BaseException:
                self._active = False
                self._restore()
                raise
        return self

    def _restore(self) -> None:
        if signal.getsignal(signal.SIGINT) is self._installed:   # else R code chose another
            signal.signal(signal.SIGINT, signal.default_int_handler)

    def __exit__(self, *exc: Any) -> None:
        if not self._active:
            return
        try:
            self._restore()                    # first, so that no later Ctrl-C can be missed
            self.unnoticed = bool(self.count) and self.backend.interrupt_pending()
        finally:
            self._active = False               # were it still installed, the handler just raises
            self.backend.set_interrupt_pending(False)


class Runtime:
    """The embedded R runtime used by this Python process.

    There is exactly one embedded R per process; obtain it with ``configure``.
    Most people never need it: ``import_package`` and ``r`` use it for you.

    R is reached only through ``self.backend`` (an ``omopbridge.backend.RBackend``;
    the only production backend is rpy2, see ADR 0011).

    **Threading model.** R is single-threaded and rpy2 is not thread-safe.
    OMOPBridge serialises every R interaction made through its API (function calls,
    result conversion, object inspection, element access, vector construction) with
    one re-entrant process-wide lock, shared with the backend. Using OMOPBridge from several
    threads is therefore *serialised*, not parallel. One upstream limitation remains:
    rpy2 releases an R object (``R_ReleaseObject``) when Python drops its last reference,
    on whatever thread that happens, without a lock. OMOPBridge defers the release of
    objects it hands out (``RObject``) to a point where the lock is held, but rpy2
    objects you obtain through the ``.native``/``.rpy2`` escape hatches are not covered. For parallel R
    work, use separate processes (multiprocessing with the 'spawn' start method).

    **Fork safety.** Do not fork after R has started. In a forked child, every R
    interaction through this runtime raises ``RuntimeStateError``, and inherited
    handles are never released from the child.

    **Interrupting.** Ctrl-C stops R only during a call on the main thread, and only while
    Python's default signal handler is in place; notebook cells that use ``await`` replace it.
    Pressing it while R sleeps or waits in another thread can crash or lock up Python. Use
    ``RSession`` for background work.
    """

    def __init__(self, r_home: Optional[str] = None, interactive: Optional[bool] = None) -> None:
        from ._rpy2_backend import Rpy2Backend
        self.backend: RBackend = Rpy2Backend()   # the one production backend (ADR 0011)
        external = self.backend.already_started()
        if r_home:
            # the backend locates R through R_HOME when it starts; must precede the start.
            if self.backend.already_started():
                raise RuntimeStateError(f"{self.backend.name} already initialised an embedded R in "
                                        "this process; R cannot be selected any more. Use a new process.")
            os.environ["R_HOME"] = _declared_r_home(r_home)
        elif os.environ.get("R_HOME") and not external:
            # An inherited R_HOME spelled differently from the home R declares (a trailing slash, a
            # symlink) makes R's start-up script print a warning that rpy2 3.5 reads as the R home.
            # Only the spelling changes: _declared_r_home never selects a different installation.
            os.environ["R_HOME"] = _declared_r_home(os.environ["R_HOME"])
        ld_before = os.environ.get("LD_LIBRARY_PATH")
        try:
            self.backend.start(interactive=bool(interactive))
        except BackendUnavailableError as exc:
            raise RuntimeUnavailableError(str(exc)) from exc.__cause__
        _keep_library_path_order(ld_before)
        self.lock = self.backend.lock         # the backend's process-wide re-entrant R lock (see _LOCK)
        self._pending: List[Any] = []         # R handles released later, under the lock
        if hasattr(os, "register_at_fork") and not getattr(Runtime, "_fork_hook", False):
            os.register_at_fork(after_in_child=_after_fork_in_child)
            Runtime._fork_hook = True
        Runtime._fork_backend = self.backend
        if not self.backend.fork_guard_available():
            warnings.warn(f"{self.backend.name}: cannot verify that forked child processes never "
                          "release inherited R objects with this backend version; do not fork "
                          "after R has started", RuntimeWarning, stacklevel=2)
        self.pid = os.getpid()
        self._started_externally = external
        self._interactive_requested = interactive
        self.console = None
        self.set_console(os.environ.get("OMOPBRIDGE_R_CONSOLE", "stream"))
        with self.session():
            try:
                self._h = self.backend.eval_source(_HELPERS)
            except BackendRError as exc:
                raise RExecutionError(str(exc).strip(), r_message=str(exc).strip()) from None
        self._helpers: Dict[str, Any] = {}
        session = plain(self.run("session"), self)
        self.r_home: str = os.path.realpath(session["home"])
        self.r_version: str = session["version"].split()[2]
        #: R's actual interactive mode (interactive()). OMOPBridge starts R non-interactive
        #: unless configure(interactive=True) was given before R started; an R started earlier
        #: outside OMOPBridge keeps its own mode, which is reported here, not changed.
        self.interactive: bool = bool(session.get("interactive"))
        if external and interactive is not None and bool(interactive) != self.interactive:
            warnings.warn(f"R was already started outside OMOPBridge in "
                          f"{'interactive' if self.interactive else 'non-interactive'} mode; "
                          f"interactive={bool(interactive)} cannot be applied to a running R. "
                          "Use a fresh Python process to choose the mode.", RuntimeWarning, stacklevel=3)
        self.environment: Any = None
        if r_home and self.r_home != os.path.realpath(r_home):
            raise RuntimeStateError(f"requested R at {r_home} but {self.backend.name} loaded R at "
                                    f"{self.r_home}")

    def set_console(self, mode: str = "stream") -> None:
        """Choose how R's console output reaches Python.

        R writes messages, progress and warnings that are printed rather than raised
        to its error stream in small chunks. rpy2's default logs each chunk as a
        Python ``logging`` warning prefixed with ``R callback write-console:``, which
        fragments normal progress messages.

        Nothing is suppressed. Warnings and errors raised by calls are still turned
        into ``RWarning`` and ``RExecutionError``. The environment variable
        ``OMOPBRIDGE_R_CONSOLE`` sets the initial mode.

        Parameters
        ----------
        mode : {"stream", "rpy2"}, default "stream"
            ``"stream"``: R's output goes to ``sys.stdout`` and its error stream goes to
            ``sys.stderr``, verbatim. In Jupyter these are the cell's output and stderr areas.
            ``"rpy2"``: rpy2's default handlers (the ``logging`` behaviour above).

        Raises
        ------
        ValueError
            For any other mode.
        """
        import sys
        if mode == "stream":
            def _out(s: str) -> None:
                sys.stdout.write(s)
                sys.stdout.flush()

            def _err(s: str) -> None:
                sys.stderr.write(s)
                sys.stderr.flush()
            self.backend.set_console(_out, _err)
        elif mode == "rpy2":                       # the backend's default handlers (public name)
            self.backend.set_console(None, None)
        else:
            raise ValueError(f"console mode must be 'stream' or 'rpy2', not {mode!r}")
        self.console = mode

    def use_environment(self, environment: Any) -> None:
        """Put an Environment's library first on R's library path (isolated: only it
        and R's system library). Packages already loaded stay loaded."""
        inst = environment.r
        if os.path.realpath(inst.home) != self.r_home:
            raise RuntimeStateError(
                f"Environment {environment.name!r} uses R at {inst.home}, but this process "
                f"already runs R at {self.r_home}. Embedded R cannot be switched; use a "
                "separate Python process for this environment.")
        lib = str(environment.library)
        current = _as_list(plain(self.run("set_lib_paths", self.strs([lib])), self)) \
            if environment.isolated else None
        if not environment.isolated:
            paths = [lib] + [p for p in _as_list(plain(self.run("session"), self)["lib_paths"])
                             if p != lib]
            current = _as_list(plain(self.run("set_lib_paths", self.strs(paths)), self))
        self.environment = environment
        self.lib_paths = current

    def _add_managed_library(self) -> None:
        """Make packages installed without an Environment importable (see ``install_package``)."""
        from .environment import _omopbridge_home
        self.run("add_managed_library", self.strs([str(_omopbridge_home())]))

    def package_status(self, name: str, lib_loc: Optional[Sequence[str]]) -> Dict[str, Any]:
        """Where a package is installed (in search order) and whether/which version is loaded."""
        lib = self.backend.null() if lib_loc is None else self.strs(list(lib_loc))
        st = plain(self.run("package_status", self.strs([name]), lib), self)
        st["libs"], st["versions"] = _as_list(st["libs"]), _as_list(st["versions"])
        return st

    # -- execution primitives -------------------------------------------------
    @contextmanager
    def session(self) -> Iterator["Runtime"]:
        """Hold the R lock and enter the backend's session (rpy2: its neutral converter).

        Re-entrant: a nested session on the same thread only counts depth, so wrapping
        every R-touching entry point costs almost nothing. The outermost session checks
        for a forked process, takes the lock, activates the converter and releases any
        handles whose release was deferred (see RObject.__del__)."""
        if _FORKED_CHILD:                          # forked inside or outside a session
            raise RuntimeStateError(
                "The embedded R runtime was initialised in another process (fork). "
                "Use a fresh process (multiprocessing 'spawn') for parallel R work.")
        depth = getattr(_TLS, "depth", 0)
        if depth:                                  # this thread already holds the lock
            _TLS.depth = depth + 1
            try:
                yield self
            finally:
                _TLS.depth = depth
            return
        if os.getpid() != self.pid:
            raise RuntimeStateError(
                "The embedded R runtime was initialised in another process (fork). "
                "Use a fresh process (multiprocessing 'spawn') for parallel R work.")
        with self.lock, self.backend.session():
            _TLS.depth = 1
            try:
                self._drain_pending()              # releases deferred while another thread held the lock
                yield self
            finally:
                try:
                    self._drain_pending()          # ... and those deferred during this session, on any exit
                finally:
                    _TLS.depth = 0
        self._release_late_deferrals()

    def _release_late_deferrals(self) -> None:
        """Release handles deferred after the exit drain but before the lock was released.
        Called without the lock. If the lock is busy, its holder drains when its own
        outermost session exits (RObject.__del__ also retries after queueing), so a handle
        only stays queued while a non-OMOPBridge rpy2 call holds the lock."""
        while self._pending and self.lock.acquire(blocking=False):
            try:
                self._drain_pending()
            finally:
                self.lock.release()

    def _drain_pending(self) -> None:
        """Release deferred handles. Called only with the lock held. Other threads may append
        concurrently (RObject.__del__ when it cannot take the lock): list.pop()/append() are
        atomic in CPython, so each appended handle is either released here or stays queued for
        the next drain; the list object is never replaced, so no append can be lost. A release
        failure never masks the caller's exception."""
        pending = self._pending
        while pending:
            try:
                handle = pending.pop()
            except IndexError:
                break
            try:
                del handle                         # last reference: rpy2 releases it, under the lock
            except Exception:
                pass

    def strs(self, values: Sequence[Any]) -> Any:
        """An R character vector built under the R lock (helper arguments)."""
        with self.session():
            return self.backend.vector("character", list(values), has_na=False)

    def ints(self, values: Sequence[int]) -> Any:
        """An R integer vector built under the R lock (helper arguments)."""
        with self.session():
            return self.backend.vector("integer", list(values), has_na=False)

    def helper(self, name: str):
        fn = self._helpers.get(name)
        if fn is None:
            fn = self._helpers[name] = self.backend.member(self._h, name)
        return fn

    def run(self, name: str, *args: Any) -> Any:
        """Run an internal helper, translating R errors to RExecutionError."""
        with self.session():
            try:
                return self._call_backend(self.helper(name), args)   # language args quoted
            except BackendRError as exc:
                message = str(exc).strip()
                raise RExecutionError(message + self._input_hint(message), r_message=message) from None

    def _input_hint(self, message: str) -> str:
        """Explain an R error that means "a person's answer was needed" (non-interactive R)."""
        if getattr(self, "interactive", True) or not _NEEDS_INPUT.search(message):
            return ""
        return ("\nR needed an answer from a person, but OMOPBridge runs R non-interactively so "
                "unattended work never waits for input. Pass the choice as an argument (e.g. "
                "create the output directory, set repos=, install the package explicitly), or "
                "start a new Python process with omopbridge.configure(interactive=True).")

    def call(self, package: Optional[str], name: str, fun: Any,
             arg_names: Sequence[str], arg_values: Sequence[Any], arg_kinds: Sequence[str]):
        """Invoke an R function and return the raw R result.

        R errors raise :class:`RExecutionError` with the original condition message,
        call and classes; R warnings are re-issued as :class:`RWarning`.
        """
        be = self.backend
        label = f"{package}::{name}" if package else name
        with self.session():
            res = self._call_backend(self.helper("call"), (
                be.null() if package is None else be.vector("character", [package], has_na=False),
                be.vector("character", [name], has_na=False),
                be.null() if fun is None else fun,
                be.vector("character", list(arg_names), has_na=False),
                be.vector("list", list(arg_values)),
                be.vector("character", list(arg_kinds), has_na=False)), quote=False)
            return self._outcome(record(be, res), label, label)

    def _eval_text(self, text: str) -> Any:
        """Evaluate R source in the global environment, reporting like :meth:`call`."""
        with self.session():
            return self._outcome(record(self.backend, self.run("eval_text", self.strs([text]))), "r.eval")

    def _outcome(self, fields: Dict[str, Any], label: str, function: Optional[str] = None) -> Any:
        """The value in a captured record, after re-issuing its warnings; or its error."""
        be = self.backend
        if "interrupted" in fields:                # R's own interrupt condition, never an error
            raise KeyboardInterrupt(_INTERRUPTED)
        if "warnings" in fields:
            _reissue_warnings(label, be.values(fields["warnings"]),
                              be.values(fields["warning_classes"]) if "warning_classes" in fields else ())
        self._raise_r_error(fields, function)
        return fields.get("value", be.null())

    def _call_backend(self, fn: Any, args: Sequence[Any], quote: bool = True) -> Any:
        """Call R so that Ctrl-C in the main thread interrupts it (see _Interruptible)."""
        _warn_if_background_thread()
        guard = _Interruptible(self.backend)
        try:
            with guard:
                result = self.backend.call(fn, args, quote=quote)
        except BackendRError:
            if guard.count:                        # R stopped outside a helper's own tryCatch
                raise KeyboardInterrupt(_INTERRUPTED) from None
            raise
        if guard.unnoticed:                        # R finished first: deliver it now, not later
            raise KeyboardInterrupt(_INTERRUPTED)
        return result

    def _raise_r_error(self, fields: Dict[str, Any], label: Optional[str] = None) -> None:
        """Raise the RExecutionError described by a helper's result record, if it failed."""
        be = self.backend
        if bool(be.values(fields["ok"])[0]):
            return
        message = str(be.values(fields["message"])[0])
        r_call = str(be.values(fields["call"])[0])
        where = f" in {r_call}" if r_call else ""
        cause = None
        if "parent_message" in fields:
            cause = {"message": str(be.values(fields["parent_message"])[0]),
                     "classes": [str(c) for c in be.values(fields["parent_classes"])]}
        raise RExecutionError(f"R error{where}: {message}{self._input_hint(message)}", r_message=message,
                              r_call=r_call, r_classes=[str(c) for c in be.values(fields["classes"])],
                              function=label, r_cause=cause)

    def check_owned(self, obj: Any) -> Any:
        if obj._runtime is not self:
            raise InvalidHandleError("This R object belongs to a different runtime")
        return obj._value

    # -- packages ---------------------------------------------------------------
    def import_package(self, name: str, *, lib_loc: Optional[Sequence[str]] = None,
                       version: Any = None, install: Any = False, verify: Any = False,
                       **source_options: Any):
        """Load an installed R package and return its ``Package`` proxy.

        The same as ``omopbridge.import_package``, which describes the parameters and errors, without
        ``environment``: this runtime's own is used.

        Parameters
        ----------
        name : str
            The R package.
        lib_loc, version, install, verify
            As in ``omopbridge.import_package``.
        **source_options
            Where to install from, as in ``install_package``.

        Returns
        -------
        Package
        """
        from .environment import VersionSpec, install_package
        from .package import Package
        if not isinstance(name, str) or not _PACKAGE_NAME.match(name):
            raise PackageNotFoundError(f"{name!r} is not a valid R package name", name=str(name))
        policy = {False: "never", None: "never", True: "if_missing"}.get(install, install) \
            if not isinstance(install, str) else install
        if policy not in ("never", "if_missing", "update"):
            raise ValueError("install must be False/'never', True/'if_missing' or 'update'")
        spec = version if version is None or isinstance(version, VersionSpec) else VersionSpec(version)
        paths: Optional[List[str]] = None
        if lib_loc is not None:
            raw = [lib_loc] if isinstance(lib_loc, (str, os.PathLike)) else list(lib_loc)
            paths = [os.fspath(p) for p in raw]
        origin = {k: source_options.get(k) for k in ("source", "repository", "ref", "path")
                  if source_options.get(k) is not None}
        if policy == "never" and set(source_options) - set(origin):
            raise TypeError(f"source options {sorted(set(source_options) - set(origin))} need "
                            "install=True or 'update'")

        status = self.package_status(name, paths)
        if status["loaded"]:
            if spec and not spec.satisfied_by(status["loaded_version"]):
                raise VersionConflictError(
                    f"{name} {status['loaded_version']} is already loaded in this process, but "
                    f"version {spec} was requested. One R session holds one version of a package: "
                    "run the other version in a separate Python process (e.g. its own Environment).",
                    name=name)
            if policy == "update":
                raise VersionConflictError(f"{name} is already loaded in this process and cannot "
                                           "be reinstalled here; use a separate process.", name=name)
        else:
            first = status["versions"][0] if status["versions"] else None
            satisfied = first is not None and (spec is None or spec.satisfied_by(first))
            if satisfied and origin and policy != "update":
                self._check_origin(name, status["libs"][0], origin, policy)
            if policy == "update" or not satisfied:
                if policy == "never":
                    if first is None:
                        where = " in " + ", ".join(paths) if paths else ""
                        raise PackageNotFoundError(
                            f"R package {name!r} is not installed{where}. Install it explicitly "
                            f"with install_package({name!r}, lib=...) or pass install=True with an "
                            "Environment, or pass lib_loc=...", name=name)
                    found = ", ".join(f"{v} in {l}" for l, v in zip(status["libs"], status["versions"]))
                    raise PackageVersionError(
                        f"R package {name!r} version {spec} is not installed (would load "
                        f"{first}; found: {found}). Install it explicitly: install_package("
                        f"{name!r}, version={spec.text!r}, lib=...) or import_package(..., "
                        "install=True, environment=...).", name=name)
                target = source_options.pop("lib", None) or (
                    self.environment.library if self.environment is not None else None) or (
                    paths[0] if paths else None)
                if target is None:
                    raise PackageInstallError(
                        f"cannot install {name!r}: no target library. Activate an Environment, "
                        "or pass lib=... / lib_loc=[...]")
                if _restored_from_lock(target):
                    raise PackageInstallError(
                        f"cannot install {name!r} into {target}: that library was restored from a "
                        "lockfile, so import_package() will not change it. Install explicitly and "
                        "record a new lockfile, or use another Environment.")
                install_package(name, version=spec, lib=target, update=policy == "update",
                                environment=self.environment, **source_options)
                target = os.path.realpath(os.fspath(target))
                search = paths if paths is not None else _as_list(plain(self.run("session"), self)["lib_paths"])
                if not search or os.path.realpath(search[0]) != target:
                    paths = [target] + [p for p in search if os.path.realpath(p) != target]
        report: Dict[str, Any] = {}
        if not status["loaded"]:
            report, paths = self._ensure_dependencies(name, paths, policy, source_options)
            if verify:
                self._verify(name, paths, verify, report)
        lib = None if paths is None else self.strs(paths)
        res = plain(self.run("load_namespace", self.strs([name]), lib or self.backend.null()))
        if res.get("interrupted"):
            raise KeyboardInterrupt(_INTERRUPTED)
        _reissue_warnings(f"loading {name}", _as_list(res.get("warnings")),
                          _as_list(res.get("warning_classes")))
        if not res["ok"]:
            if not res["installed"]:
                where = " in " + ", ".join(lib) if lib is not None else ""
                raise PackageNotFoundError(
                    f"R package {name!r} is not installed{where}. Install it with R "
                    f"(install.packages({name!r})) or pass lib_loc=...", name=name)
            raise _load_error(name, res, report)
        pkg = Package(self, name, None if lib is None else list(lib))
        if spec and not spec.satisfied_by(pkg.version):
            raise VersionConflictError(f"loaded {name} {pkg.version}, which does not satisfy "
                                       f"version {spec}", name=name)
        return pkg

    # -- dependency checks ----------------------------------------------------------
    def dependency_report(self, name: str, lib_loc: Optional[Sequence[str]] = None, *,
                          optional: bool = True) -> Dict[str, Any]:
        """Read-only check of an installed package's dependency closure (DESCRIPTION files).

        Returns ``issues`` (missing or incompatible required dependencies, including the R
        version, each with its dependency path), ``system_requirements`` (declared, not
        checked), ``optional_missing`` (Suggests) and ``build_missing`` (LinkingTo); the
        last two only with ``optional=True`` (imports skip them: they never block loading).
        Results without issues are cached until a library directory on the search path
        changes (a package added, removed or replaced) or R changes."""
        paths = None if lib_loc is None else [os.fspath(p) for p in lib_loc]
        lib = self.strs(paths) if paths else self.backend.null()
        stamp = plain(self.run("lib_stamp", lib))
        key = (name, tuple(paths or ()), optional)
        stamp_key = (tuple(_as_list(stamp["libs"])), tuple(_as_list(stamp["mtimes"])), stamp["r_version"])
        cache = self.__dict__.setdefault("_dependency_cache", {})
        hit = cache.get(key)
        if hit is not None and hit[0] == stamp_key and hit[2] == _file_stamps(hit[1]["files"]):
            return hit[1]
        raw = plain(self.run("dependency_report", self.strs([name]), lib,
                             self.backend.vector("logical", [optional], has_na=False)))
        issues = []
        for item in _as_list(raw.get("issues")):
            item = dict(item)
            item["path"] = _as_list(item.get("path"))
            issues.append(item)
        sysreq = dict(raw.get("system_requirements")) if isinstance(raw.get("system_requirements"), dict) else {}
        report = {"package": name, "found": bool(raw.get("found")), "issues": issues,
                  "system_requirements": sysreq,
                  # "unknown": declared, but OMOPBridge has no reliable way to check it here.
                  # "missing"/"satisfied" are reserved for a checker that can establish them.
                  "system_requirement_status": {pkg: "unknown" for pkg in sysreq},
                  "files": _as_list(raw.get("files")),
                  "optional_missing": _as_list(raw.get("optional_missing")),
                  "build_missing": _as_list(raw.get("build_missing")),
                  "checked_packages": raw.get("checked")}
        if not issues:
            cache[key] = (stamp_key, report, _file_stamps(report["files"]))
        return report

    def _ensure_dependencies(self, name: str, paths: Optional[List[str]], policy: str,
                             source_options: Dict[str, Any]):
        """Check required dependencies before loading; install missing ones only when the
        install policy allows it (never upgrades, never touches a lockfile-restored library)."""
        from .environment import VersionSpec, install_package
        report = self.dependency_report(name, paths, optional=False)
        missing = [i for i in report["issues"] if i["kind"] == "missing"]
        if missing and policy != "never":
            target = source_options.get("lib") or (
                self.environment.library if self.environment is not None else None) or (
                paths[0] if paths else None)
            if target is None:
                raise _dependency_error(name, report, policy, note="no target library to install "
                                        "into: activate an Environment or pass lib=...")
            if _restored_from_lock(target):
                raise _dependency_error(name, report, policy, note=f"the library {target} was "
                                        "restored from a lockfile, so OMOPBridge will not change it. "
                                        "Install the dependency explicitly and record a new lockfile, "
                                        "or use another Environment")
            done = set()
            for issue in missing:
                dep = issue["dependency"]
                if dep in done:
                    continue
                done.add(dep)
                install_package(dep, version=VersionSpec(issue["required"]) if issue["required"] else None,
                                lib=target, environment=self.environment,
                                repos=source_options.get("repos"))
            target = os.path.realpath(os.fspath(target))
            search = paths if paths is not None else _as_list(plain(self.run("session"), self)["lib_paths"])
            if not search or os.path.realpath(search[0]) != target:
                paths = [target] + [p for p in search if os.path.realpath(p) != target]
            report = self.dependency_report(name, paths, optional=False)
        if report["issues"]:
            raise _dependency_error(name, report, policy)
        return report, paths

    def _verify(self, name: str, paths: Optional[List[str]], verify: Any,
                report: Dict[str, Any]) -> Dict[str, Any]:
        """Load ``name`` first in an isolated probe process (see import_package ``verify``).
        Successful probes are remembered for this runtime until the package's dependency
        closure changes on disk."""
        from .environment import _probe_package
        from .exceptions import PackageVerificationError
        opts: Dict[str, Any] = {"smoke": None, "timeout": 300.0, "shutdown_timeout": 30.0}
        if isinstance(verify, str):
            opts["smoke"] = verify
        elif isinstance(verify, dict):
            unknown = set(verify) - set(opts)
            if unknown:
                raise ValueError(f"verify options must be among {sorted(opts)}; got {sorted(unknown)}")
            opts.update(verify)
        elif verify is not True:
            raise ValueError("verify must be False, True, an R expression (smoke test) or a dict")
        # everything the probe's outcome can depend on: package, libraries, R, the full verify
        # options, and the process environment variables (JAVA_HOME, PATH, R_*, ...)
        key = (name, tuple(paths or ()), self.r_home, tuple(sorted(opts.items())),
               hash(tuple(sorted(os.environ.items()))))
        stamps = _file_stamps(report.get("files") or [])
        cache = self.__dict__.setdefault("_verify_cache", {})
        if cache.get(key, (None,))[0] == stamps:
            return cache[key][1]
        rec = _probe_package(name, lib_loc=paths, r_home=self.r_home, environment=self.environment,
                             smoke=opts["smoke"], timeout=float(opts["timeout"]),
                             shutdown_timeout=float(opts["shutdown_timeout"]))
        if rec["outcome"] == "ok":
            cache[key] = (stamps, rec)
            return rec
        what = f"{name!r}" + (f" (smoke test {opts['smoke']!r})" if opts["smoke"] else "")
        child = rec.get("result") or {}
        explain = {
            "error": f"failed in the probe process: {child.get('type', 'error')}: "
                     f"{child.get('message') or 'exit code %s' % rec['exit_code']}",
            "crashed": f"crashed the probe process ({rec['signal']}): a native crash, which would "
                       "also terminate this Python process",
            "timeout": f"did not finish within {opts['timeout']:.0f} s in the probe process",
            "shutdown_hang": "loaded in the probe process, but the process could not exit within "
                             f"{opts['shutdown_timeout']:.0f} s (an R exit finalizer did not "
                             "return); loading it here could make this process hang at exit",
        }[rec["outcome"]]
        lines = [f"verification of R package {what} {explain}.",
                 f"It was NOT loaded into this runtime (probe: {rec['seconds']} s)."]
        if rec["crash_reports"]:
            lines.append("Crash report(s): " + "; ".join(rec["crash_reports"]))
        if rec["outcome"] != "error" and rec["stderr_tail"].strip():
            lines.append("Probe stderr (tail):\n" + rec["stderr_tail"][-800:])
        lines.append("Resolution: inspect the error above. import_package() without verify= "
                     "loads it in this process regardless (at your own risk); running the work "
                     "in a separate process avoids the failure affecting this one.")
        raise PackageVerificationError(
            "\n".join(lines), outcome=rec["outcome"], signal=rec["signal"],
            exit_code=rec["exit_code"], stderr_tail=rec["stderr_tail"],
            crash_reports=rec["crash_reports"], name=name,
            r_message=child.get("message", "") if rec["outcome"] == "error" else "",
            r_classes=child.get("r_classes", ()), system_requirements=report.get("system_requirements"),
            confirmed_cause=explain, suggestion="see message")

    def _check_origin(self, name: str, lib: str, origin: Dict[str, Any], policy: str) -> None:
        """Refuse an installed copy whose recorded origin differs from the requested one."""
        from .environment import (_resolve_source, provenance_mismatch, read_description,
                                  read_provenance)
        desc = read_description(os.path.join(lib, name)) or {}
        source = _resolve_source(origin.get("source"), origin.get("path"), None) \
            if origin.get("source") or origin.get("path") else (
                "github" if origin.get("repository", "").count("/") == 1 and
                "://" not in origin.get("repository", "") else "git")
        why = provenance_mismatch(desc, source=source, repository=origin.get("repository"),
                                  ref=origin.get("ref"), path=origin.get("path"),
                                  record=read_provenance(lib).get(name))
        if why:
            raise PackageVersionError(
                f"R package {name!r} {desc.get('Version')} in {lib} does not match the requested "
                f"{why}. Matching version numbers do not imply the same code. Install the "
                "requested origin explicitly (install='update', or into another library/"
                "Environment).", name=name)

    # -- diagnostics ------------------------------------------------------------
    def info(self) -> Dict[str, Any]:
        """Runtime details useful for bug reports and reproducibility records.

        Returns
        -------
        dict
            Versions of Python, OMOPBridge, rpy2, R, NumPy and pandas; R's home, platform and library
            paths; and the active Environment, if any. Paths can include your home folder.
        """
        from importlib import import_module
        session = plain(self.run("session"))
        backend_info = self.backend.info()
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
            **{k: v for k, v in backend_info.items() if k != "backend"},   # rpy2, rpy2_cffi_mode
            "r_version": session["version"],
            "r_home": session["home"],
            "environment": None if self.environment is None else {
                "name": self.environment.name, "library": str(self.environment.library),
                "isolated": self.environment.isolated},
            "r_platform": session["platform"],
            "r_lib_paths": _as_list(session["lib_paths"]),
            "bit64_available": session["bit64"],
            **optional,
            "backend": backend_info.get("backend"),
        }


_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))


def _file_stamps(files: Sequence[str]) -> tuple:
    """Modification times of the DESCRIPTION files a dependency check read: an in-place
    reinstall or upgrade of any package in the closure invalidates the cached result."""
    out = []
    for f in files:
        try:
            out.append(os.stat(f).st_mtime_ns)
        except OSError:
            out.append(None)
    return tuple(out)


def _restored_from_lock(library: Any) -> List[str]:
    from .environment import read_provenance
    return sorted(n for n, rec in read_provenance(library).items() if rec.get("restored_from_lock"))


def _describe_issue(issue: Dict[str, Any]) -> str:
    dep, req, have = issue["dependency"], issue.get("required") or "", issue.get("installed") or ""
    via = " -> ".join(issue.get("path") or [])
    if issue["kind"] == "r_version":
        return f"needs R {req}, but this is R {have} (required by {via})"
    if issue["kind"] == "missing":
        return f"required dependency {dep}{' (' + req + ')' if req else ''} is not installed (path: {via})"
    if issue["kind"] == "loaded_version":
        return (f"required dependency {dep} {req} is already loaded in this process at version "
                f"{have} (path: {via})")
    return f"required dependency {dep} {req} is installed at version {have} (path: {via})"


def _dependency_error(name: str, report: Dict[str, Any], policy: str, note: str = ""):
    from .exceptions import PackageDependencyError
    issues = report["issues"]
    kinds = {i["kind"] for i in issues}
    lines = [f"R package {name!r} cannot be loaded: " +
             ("a required dependency is missing or incompatible" if len(issues) == 1 else
              f"{len(issues)} required dependency problems") + " (checked before loading)."]
    lines += [f"  - {_describe_issue(i)}" for i in issues]
    tips = []
    names = lambda kind: sorted({i["dependency"] for i in issues if i["kind"] == kind})
    if "missing" in kinds:
        tips.append(f"install {', '.join(names('missing'))}: import_package({name!r}, install=True) "
                    "with an active Environment installs missing required dependencies, or "
                    f"install_package({names('missing')[0]!r}, lib=...)" if policy == "never" else
                    "the missing dependencies could not be installed")
    if kinds & {"version"}:
        first = next(i for i in issues if i["kind"] == "version")
        tips.append("installed dependencies are never upgraded implicitly: install the required "
                    f"version explicitly, e.g. install_package({first['dependency']!r}, "
                    f"version={first['required']!r}, update=True, lib=...), or use another Environment")
    if "loaded_version" in kinds:
        tips.append("one R session holds one version of a package: use a fresh Python process")
    if "r_version" in kinds:
        tips.append("use a newer R installation (Environment(r_version=...) or configure(r_home=...))")
    suggestion = "; ".join(([note] if note else []) + tips)
    if suggestion:
        lines.append("Resolution: " + suggestion + ".")
    first = issues[0] if issues else {}
    return PackageDependencyError(
        "\n".join(lines), name=name, dependency=first.get("dependency"),
        dependency_path=first.get("path") or (), issues=issues,
        system_requirements=report.get("system_requirements"),
        confirmed_cause=_describe_issue(first) if first else note, suggestion=suggestion)


def _load_error(name: str, res: Dict[str, Any], report: Dict[str, Any]):
    """PackageLoadError from a failed loadNamespace(): the original R message and classes,
    the confirmed cause when R names it, and declared (unchecked) system requirements of the
    dependency closure as suspected causes."""
    message = str(res.get("message", ""))
    classes = _as_list(res.get("classes"))
    sysreq = report.get("system_requirements") or {}
    confirmed = ""
    if res.get("package"):
        confirmed = f"R could not find package {res['package']!r} while loading {name!r}"
    suspected = [f"declared system requirement of {pkg} (availability unknown, not checked): {text}"
                 for pkg, text in sysreq.items()] if not confirmed else []
    lines = [f"R package {name!r} failed to load: {message}"]
    if confirmed:
        lines.append(f"Confirmed cause: {confirmed}.")
    if suspected:
        lines.append("Possible causes (unverified):")
        lines += [f"  - {s}" for s in suspected]
    suggestion = (f"install {res['package']!r} into the library being used" if confirmed else
                  "check the R error above; if it names a missing system library or runtime, "
                  "install it outside OMOPBridge")
    lines.append("Resolution: " + suggestion + ".")
    cause = None
    if res.get("parent_message") is not None:
        cause = f"{res['parent_message']} ({', '.join(_as_list(res.get('parent_classes')))})"
    return PackageLoadError(
        "\n".join(lines), name=name, r_message=message, r_classes=classes,
        r_call=str(res.get("call") or ""), dependency=res.get("package"),
        system_requirements=sysreq, confirmed_cause=confirmed,
        suspected_causes=suspected + ([f"R parent condition: {cause}"] if cause else []),
        suggestion=suggestion)


def _declared_r_home(r_home: str) -> str:
    """The home R's start-up script declares for itself, if it is the same folder as ``r_home``.

    R's ``bin/R`` script compares ``R_HOME`` with the path written in it (``R_HOME_DIR=``) and,
    if they differ as text, prints "WARNING: ignoring environment value of R_HOME" on standard
    output. On macOS that path goes through a symlink, so a resolved ``r_home`` always differs.
    The warning is noise in every child R, and rpy2 3.5 reads it as data when starting R."""
    try:
        with open(os.path.join(r_home, "bin", "R"), encoding="utf-8", errors="replace") as script:
            for line in script:
                if line.startswith("R_HOME_DIR="):
                    declared = line.split("=", 1)[1].strip().strip("'\"")
                    if declared and os.path.realpath(declared) == os.path.realpath(r_home):
                        return declared
                    break
    except OSError:
        pass
    return r_home


def _keep_library_path_order(before: Optional[str]) -> None:
    """Keep the process's original LD_LIBRARY_PATH entries first after R has started.

    Starting embedded R copies R's environment (etc/ldpaths) into os.environ, which can put
    system folders such as /usr/lib/x86_64-linux-gnu ahead of the running Python's own library
    folder. This process is unaffected (the dynamic linker read the variable at start-up), but
    every Python subprocess started afterwards (verify= probes, snapshots, user code) could load
    the system's libpython instead of its own and lose its site-packages (seen on Ubuntu 24.04).
    R's additions are kept, after the original entries."""
    after = os.environ.get("LD_LIBRARY_PATH")
    if after is None or after == before:
        return
    if before is None:                     # it was unset: restore that state exactly
        os.environ.pop("LD_LIBRARY_PATH", None)
        return
    first = [p for p in before.split(os.pathsep) if p]
    rest = [p for p in after.split(os.pathsep) if p and p not in first]
    os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(first + rest)


def _reissue_warnings(label: str, messages: Sequence[Any], classes: Sequence[Any] = ()) -> None:
    """Re-issue captured R warnings as RWarning instances carrying their R classes,
    attributed to the caller's line."""
    level = _caller_stacklevel()
    classes = list(classes)
    for i, message in enumerate(messages):
        cls = str(classes[i]).split(",") if i < len(classes) and classes[i] else []
        warnings.warn(RWarning(f"{label}: {message}", cls), stacklevel=level)


def _caller_stacklevel() -> int:
    """warnings.warn stacklevel that attributes an R warning to the first frame outside
    OMOPBridge (the user's call), however many OMOPBridge frames lie in between
    (package function proxies, RObject function calls, .invoke)."""
    import sys
    frame, level = sys._getframe(1), 1          # level 1 = the function calling warnings.warn
    while frame is not None and os.path.dirname(os.path.abspath(frame.f_code.co_filename)) == _PACKAGE_DIR:
        frame, level = frame.f_back, level + 1
    return level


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


def plain(sexp: Any, rt: Optional["Runtime"] = None) -> Any:
    """Convert simple helper results (NULL, atomic vectors, named lists) to Python.

    Internal use only: length-one vectors become scalars, NA becomes None. User
    values go through :mod:`omopbridge.conversion`, which applies the full policy.
    """
    rt = rt or configure()
    with rt.session():
        return _plain(sexp, rt.backend)


_PLAIN_ATOMIC = {"logical": bool, "integer": int, "double": float, "character": str}


def _plain(sexp: Any, be: "RBackend") -> Any:
    if sexp is None or be.is_null(sexp):
        return None
    t = be.typeof(sexp)
    if t == "list":
        names = be.names(sexp)
        items = [_plain(v, be) for v in be.iter_values(sexp)]     # iteration, as before 5G.1
        if names is not None and all(names):
            return dict(zip(names, items))
        return items
    conv = _PLAIN_ATOMIC.get(t)
    if conv is not None:
        vals = be.values(sexp, conv)
        return vals[0] if len(vals) == 1 else vals
    return sexp


def record(be: "RBackend", sexp: Any) -> Dict[str, Any]:
    """A helper's result record (named R list) as {name: element handle}."""
    return dict(zip(be.names(sexp) or [], be.iter_values(sexp)))   # iteration, as before 5G.1


def configure(*, r_home: Optional[str] = None, r_version: Any = None,
              environment: Any = None, interactive: Optional[bool] = None) -> Runtime:
    """Initialise (once) and return the process-wide embedded R runtime.

    Calling it is optional: R starts by itself when first needed. Use it first to choose which R
    to run. Once R runs, a different selection raises an error: embedded R cannot be switched, so
    use a separate Python process.

    Parameters
    ----------
    r_home : str, optional
        The R installation to use. It is validated in a subprocess *before* rpy2 starts R.
    r_version : str or VersionSpec, optional
        A version the R must satisfy, e.g. ``"4.5.2"`` or ``">= 4.4"``.
    environment : Environment, optional
        An Environment to activate. Its R is used unless ``r_home`` or ``r_version`` is given.
    interactive : bool, optional
        R starts **non-interactive** by default, so R code that would wait for a person's answer
        (``menu()``, install or directory-creation prompts) returns or fails instead of blocking
        unattended work. ``True`` restores R's interactive mode; like the R selection, it must be
        given before R starts.

    Returns
    -------
    Runtime

    Raises
    ------
    RuntimeSelectionError
        If no suitable R is installed.
    RuntimeUnavailableError
        If R or rpy2 cannot start.
    RuntimeStateError
        If R already runs with a different selection.

    Examples
    --------
    >>> import omopbridge
    >>> runtime = omopbridge.configure(r_version=">= 4.0")  # doctest: +SKIP
    """
    global _RUNTIME
    from .environment import VersionSpec, r_installation, select_r
    if environment is not None:
        r_home = r_home or environment.r_home
        r_version = r_version or environment.r_version
    spec = r_version if r_version is None or isinstance(r_version, VersionSpec) else VersionSpec(r_version)
    with _LOCK:
        if _RUNTIME is None:
            selected = select_r(r_home, spec)
            _RUNTIME = Runtime(r_home=selected.home if selected else None, interactive=interactive)
            if environment is None:
                _RUNTIME._add_managed_library()
        else:
            if r_home and os.path.realpath(r_installation(r_home).home) != _RUNTIME.r_home:
                raise RuntimeStateError(
                    f"R is already running from {_RUNTIME.r_home}; it cannot be switched to "
                    f"{r_home} inside this process. Start a new Python process.")
            if interactive is not None and bool(interactive) != _RUNTIME.interactive:
                raise RuntimeStateError(
                    f"R is already running {'interactively' if _RUNTIME.interactive else 'non-interactively'}; "
                    f"interactive={bool(interactive)} can only be chosen before R starts. "
                    "Start a new Python process.")
            if spec and not spec.satisfied_by(_RUNTIME.r_version):
                raise RuntimeStateError(
                    f"R {_RUNTIME.r_version} is already running; r_version {spec} needs a new "
                    "Python process.")
        if environment is not None and _RUNTIME.environment is not environment:
            _RUNTIME.use_environment(environment)
    return _RUNTIME


def diagnostics() -> Dict[str, Any]:
    """Report Python, rpy2 and R environment details, starting R if needed.

    Returns
    -------
    dict
        See ``Runtime.info``. Paths can include your home folder.
    """
    return configure().info()


def import_package(name: str, *, lib_loc: Optional[Sequence[str]] = None, version: Any = None,
                   install: Any = False, environment: Any = None, verify: Any = False,
                   **source_options: Any):
    """Import an installed R package as a dynamic Python proxy.

    No wrapper or registry entry is needed: exports and signatures are discovered from the live R
    namespace. Nothing is installed unless you ask.

    Parameters
    ----------
    name : str
        The R package.
    lib_loc : sequence of str, optional
        Search only these libraries. By default, R's own library path.
    version : str or VersionSpec, optional
        An exact version or constraint the package must satisfy, e.g. ``"1.0.0"`` or
        ``">= 1.0, < 2"``. It is checked before loading.
    install : bool or {"never", "if_missing", "update"}, default False
        ``True`` or ``"if_missing"`` installs the package when no installed copy satisfies the
        request; ``"update"`` reinstalls it. Either needs a target library: an active Environment,
        ``lib=`` or ``lib_loc[0]``.
    environment : Environment, optional
        An Environment to activate first.
    verify : bool, str or dict, default False
        First load the package in a fresh, isolated process with the same R, Environment and
        libraries; only if that succeeds is it loaded here. A string is an R expression to run after
        loading (a smoke test), and a dict can set ``"smoke"``, ``"timeout"`` and
        ``"shutdown_timeout"`` (seconds). A pass shows the package *loads* (and the smoke test runs)
        in this environment, not that every function works or is scientifically validated.
    **source_options
        Where to install from, as in ``install_package``. Without ``install``, only ``source``,
        ``repository``, ``ref`` and ``path`` are accepted, and a copy from elsewhere is refused.

    Returns
    -------
    Package

    Raises
    ------
    PackageNotFoundError
        If the package is not installed.
    PackageVersionError
        If no installed copy satisfies ``version``, or it came from another source.
    VersionConflictError
        If another version is already loaded. One R holds one version of a package.
    PackageDependencyError
        If a required dependency is missing or incompatible.
    PackageLoadError
        If the package is installed but R cannot load it.
    PackageVerificationError
        If ``verify`` found an error, native crash, timeout or shutdown hang.
    PackageInstallError
        If installation failed or was refused.

    Warns
    -----
    RWarning
        For warnings R gives while loading, following R's ``options(warn=)``.

    See Also
    --------
    RSession.import_package : the same, in an independent R process.

    Examples
    --------
    >>> from omopbridge import import_package
    >>> dplyr = import_package("dplyr")  # doctest: +SKIP
    >>> help(dplyr.filter)  # doctest: +SKIP
    """
    return configure(environment=environment).import_package(
        name, lib_loc=lib_loc, version=version, install=install, verify=verify, **source_options)


class R:
    """Explicit R helpers: typed vectors, NA, formulas, expressions and evaluation.

    Use the ready-made ``omopbridge.r`` rather than creating one.

    Warnings
    --------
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
        """Make an R vector of a given type.

        Needed only when the type matters: ordinary Python lists convert by themselves.

        Parameters
        ----------
        values : list, tuple, range or a single value
            ``None`` elements become NA.
        kind : str
            ``"logical"``, ``"integer"``, ``"double"``, ``"character"``, ``"complex"``, ``"list"``,
            ``"integer64"`` (exact 64-bit), ``"date"`` or ``"datetime"``.

        Returns
        -------
        RObject

        Raises
        ------
        ConversionError
            If a value does not fit the type.
        IntegerOverflowError
            If a whole number is too large for it.

        Examples
        --------
        >>> from omopbridge import r
        >>> r.vector([1, None, 3], "integer")  # doctest: +SKIP
        >>> r.vector([2**60], "integer64")  # doctest: +SKIP
        """
        from .conversion import vector
        from .objects import RObject
        rt = configure()
        vals = list(values) if isinstance(values, (list, tuple, range)) else [values]
        with rt.session():
            return RObject(vector(vals, kind, rt), rt)

    def na(self, kind: str = "logical"):
        """A typed missing value (NA), e.g. ``r.na('integer')``.

        Parameters
        ----------
        kind : str, default "logical"
            ``"logical"``, ``"integer"``, ``"double"``, ``"character"``, ``"complex"`` or
            ``"integer64"``.

        Returns
        -------
        RObject

        Raises
        ------
        ValueError
            For any other kind.
        """
        if kind == "integer64":
            return self.vector([None], "integer64")
        if kind not in self._NA:
            raise ValueError(f"kind must be one of {sorted(self._NA)} or 'integer64'")
        return self.eval(self._NA[kind], convert="preserve")

    def formula(self, text: str):
        """An R formula (environment: R global environment).

        Parameters
        ----------
        text : str
            The formula, e.g. ``"weight ~ age"``.

        Returns
        -------
        RObject

        Examples
        --------
        >>> from omopbridge import import_package, r
        >>> stats = import_package("stats")  # doctest: +SKIP
        >>> stats.lm(r.formula("y ~ x"), data={"x": [1, 2, 3], "y": [2, 4, 7]})  # doctest: +SKIP
        """
        from .objects import RObject
        rt = configure()
        return RObject(rt.run("formula", rt.strs([text])), rt)

    def expr(self, code: Any, **values: Any):
        """An unevaluated R expression spliced into a call (non-standard/tidy evaluation).

        Use it where an R function expects column names or code rather than values. Inspect an
        expression with ``str(expr)``.

        Parameters
        ----------
        code : str or RObject
            R source text, or an existing R language object (such as a previous ``r.expr`` or
            ``r.eval("quote(...)", convert="preserve")``), so expressions can be built once and reused.
        **values
            Python values to bind safely. Each is converted by OMOPBridge's conversion policy and
            injected where the expression references it as ``!!name`` (rlang quasiquotation), never by
            string formatting. A bound value never shadows a column of the same name:
            ``r.expr("cutoff == !!cutoff", cutoff=3)``. Every bound value must be referenced.

        Returns
        -------
        RObject

        Raises
        ------
        TypeError
            If ``code`` is neither text nor an R object.
        RExecutionError
            If it is not valid R, or a ``!!name`` has no value.

        Warnings
        --------
        The text is R code. Never build it from untrusted input: bind values instead.

        Examples
        --------
        >>> from omopbridge import import_package, r
        >>> dplyr = import_package("dplyr")  # doctest: +SKIP
        >>> cars = import_package("datasets").dataset("cars")  # doctest: +SKIP
        >>> dplyr.filter(cars, r.expr("speed > !!limit", limit=20))  # doctest: +SKIP

        Bound expressions compose:

        >>> r.expr("!!a & !!b", a=r.expr("x > 1"), b=r.expr("y > 1"))  # doctest: +SKIP
        """
        from .conversion import to_r
        from .objects import RObject
        rt = configure()
        with rt.session():
            if isinstance(code, RObject):
                lang = rt.check_owned(code)
            elif isinstance(code, str):
                lang = rt.run("parse1", rt.strs([code]))
            else:
                raise TypeError("r.expr() expects R source text or an R language object (RObject)")
            if values or (isinstance(code, str) and "!!" in code):   # unresolved !! fails here, not in the database
                lang = rt.run("bind_expr", lang, to_r(dict(values), rt))
            return RObject(lang, rt, expression=True)

    def eval(self, text: str, *, convert: str = "auto"):
        """Evaluate trusted R code in the global environment.

        Parameters
        ----------
        text : str
            R code.
        convert : {"auto", "preserve", "native", "numpy", "pandas"}, default "auto"
            How to return the result; see ``RFunction.invoke``.

        Returns
        -------
        object
            The value of the last expression.

        Raises
        ------
        RExecutionError
            If R signals an error, with R's message, call and condition classes.
        KeyboardInterrupt
            If Ctrl-C stops R (main thread only). Partial effects are not undone.

        Warns
        -----
        RWarning
            For each R warning, following R's ``options(warn=)``.

        Warnings
        --------
        This runs any R code it is given. Never pass it untrusted input.

        Examples
        --------
        >>> from omopbridge import r
        >>> r.eval("mean(c(1, 2, 3))")  # doctest: +SKIP
        2.0
        """
        from .package import _convert_result
        rt = configure()
        with rt.session():   # conversion reads R memory: keep it under the lock
            return _convert_result(rt._eval_text(text), rt, convert)


r = R()

__all__ = ["R", "Runtime", "configure", "diagnostics", "import_package", "r"]
