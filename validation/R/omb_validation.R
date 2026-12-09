# Native R side of the OMOPBridge validation framework (ADR 0009).
#
# Reference scripts source this file:
#   source(Sys.getenv("OMB_VALIDATION_R"))
#   params <- omb_params()
#   omb_record("name", data_frame_or_vector)
#   omb_write()
# The canonical encoding must stay identical to validation/bridge.py.

omb_params <- function() {
  p <- jsonlite::fromJSON(commandArgs(trailingOnly = TRUE)[[1L]], simplifyVector = TRUE)
  .omb$out <- commandArgs(trailingOnly = TRUE)[[2L]]
  .omb$params <- p
  p
}

.omb <- new.env()
.omb$results <- list()
.omb$started <- Sys.time()

omb_encode <- function(x) {
  if (inherits(x, "integer64")) {
    v <- as.character(x); v[is.na(x)] <- NA_character_; return(v)
  }
  # explicit zero padding: format(x, "%Y") does not pad years < 1000 on Linux (glibc)
  if (inherits(x, "Date")) return(ifelse(is.na(x), NA_character_,
    sprintf("%04d-%s", as.integer(format(x, "%Y")), format(x, "%m-%d"))))
  if (inherits(x, "POSIXct")) return(omb_encode(unclass(as.numeric(x))))
  if (is.factor(x)) return(as.character(x))
  if (is.double(x)) {
    v <- ifelse(is.nan(x), "NaN", ifelse(is.infinite(x), ifelse(x > 0, "Inf", "-Inf"),
                                         sprintf("%.17g", x)))
    v[is.na(x) & !is.nan(x)] <- NA_character_
    return(unname(v))
  }
  if (is.list(x)) stop("list columns are not supported; record them as separate tables")
  unname(as.vector(x))
}

omb_canon <- function(x) {
  if (inherits(x, "tbl_lazy")) stop("collect lazy tables explicitly before recording")
  named <- function(l) if (length(l)) l else structure(list(), names = character(0))
  if (is.null(x)) {
    return(list(kind = "NULL", object_class = "NULL", columns = character(0),
                classes = named(list()), nrow = 0L, data = named(list())))
  }
  if (is.list(x) && !is.data.frame(x)) return(omb_canon_list(x))
  kind <- if (is.data.frame(x)) "data.frame" else "vector"
  object_class <- class(x)
  if (!is.data.frame(x)) x <- data.frame(value = I(x), check.names = FALSE)
  x <- as.data.frame(x, stringsAsFactors = FALSE)
  if (inherits(x$value, "AsIs")) class(x$value) <- setdiff(class(x$value), "AsIs")
  list(kind = kind, object_class = object_class, columns = names(x),
       classes = named(lapply(x, function(col) setdiff(class(col), "AsIs"))),
       nrow = nrow(x), data = named(lapply(x, omb_encode)))
}

# A list of atomic vectors (e.g. a codelist): one row per (element, position, value);
# an empty element is one row with position 0 and value NA, so it is not lost.
omb_canon_list <- function(x) {
  nms <- names(x); if (is.null(nms)) nms <- rep(NA_character_, length(x))
  if (!all(vapply(x, is.atomic, TRUE))) stop("only lists of atomic vectors are supported")
  cls <- unique(lapply(Filter(length, x), function(e) class(e)))
  if (length(cls) > 1L) stop("list elements must share one class")
  value_class <- if (length(cls)) cls[[1L]] else "logical"
  rows <- lapply(seq_along(x), function(i) {
    e <- x[[i]]
    if (!length(e)) return(list(name = nms[[i]], position = 0L, value = omb_encode(e[NA_integer_])))
    list(name = rep(nms[[i]], length(e)), position = seq_along(e), value = omb_encode(e))
  })
  list(kind = "list", object_class = class(x), columns = c("name", "position", "value"),
       classes = list(name = "character", position = "integer", value = value_class),
       nrow = sum(lengths(lapply(rows, `[[`, "position"))),
       data = list(name = unlist(lapply(rows, `[[`, "name")),
                   position = unlist(lapply(rows, `[[`, "position")),
                   value = do.call(c, lapply(rows, `[[`, "value"))))
}

omb_record <- function(name, x) {
  .omb$results[[name]] <- omb_canon(x)
  invisible(x)
}

# Input equivalence: record whole CDM tables (collected) as "input_<table>".
omb_record_inputs <- function(cdm, tables) {
  for (t in tables) omb_record(paste0("input_", t), dplyr::collect(cdm[[t]]))
  invisible(cdm)
}

omb_environment <- function() {
  ns <- sort(loadedNamespaces())
  list(side = "native R", r_version = R.version.string, platform = R.version$platform,
       tz = Sys.timezone(), tz_env = Sys.getenv("TZ"), locale = Sys.getlocale("LC_COLLATE"),
       rng_kind = paste(RNGkind(), collapse = "/"),
       packages = stats::setNames(lapply(ns, function(p) as.character(utils::packageVersion(p))), ns),
       package_provenance = omb_provenance(ns))
}

# Where each loaded package came from (Phase 5F run manifests). URLs are reduced to
# scheme://host/path by the runner's redaction; no credentials are recorded.
omb_provenance <- function(ns) {
  fields <- c("Repository", "RemoteType", "RemoteRepo", "RemoteUsername", "RemoteRef", "RemoteSha", "Packaged")
  stats::setNames(lapply(ns, function(p) {
    d <- suppressWarnings(utils::packageDescription(p, fields = fields))
    d <- d[!is.na(d)]
    lib <- sub(path.expand("~"), "~", dirname(system.file(package = p)), fixed = TRUE)  # no home path
    c(list(library = lib), as.list(d))
  }), ns)
}

omb_write <- function() {
  doc <- list(results = .omb$results, environment = omb_environment(),
              seconds = as.numeric(difftime(Sys.time(), .omb$started, units = "secs")))
  writeLines(jsonlite::toJSON(doc, na = "null", digits = NA, auto_unbox = FALSE, null = "null"),
             .omb$out, useBytes = TRUE)
}
