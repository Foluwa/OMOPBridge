# Native-R side of Phase 5E performance workflows (mirrors validation/perf_recorder.py).
#
# A workflow script calls:
#   source(Sys.getenv("OMB_PERF_R")); p <- ombp_params()
#   x <- ombp_phase("load_packages", { ... })        # one timed phase
#   x <- ombp_step("estimate", function() ...)       # repeated p$iterations times
#   ombp_size("collected_rows", nrow(df))            # sizes of materialised results
#   ombp_output("name", obj)                         # recorded only on the recording run
#   ombp_write()
# Times are wall-clock seconds from a monotonic-enough clock (Sys.time, microseconds).
.ombp <- new.env()
.ombp$t0 <- Sys.time()          # first measured instruction (start_epoch)
.ombp$phases <- list(); .ombp$steps <- list(); .ombp$sizes <- list(); .ombp$outputs <- list()
.ombp$fingerprints <- list()
source(Sys.getenv("OMB_VALIDATION_R"))   # omb_canon: the shared canonical encoder (ADR 0009)

ombp_params <- function() {
  .ombp$params <- jsonlite::fromJSON(commandArgs(TRUE)[1], simplifyVector = TRUE)
  .ombp$out <- commandArgs(TRUE)[2]
  .ombp$params
}

.ombp_now <- function() as.numeric(Sys.time())

ombp_phase <- function(name, expr) {
  t <- .ombp_now()
  value <- force(expr)
  .ombp$phases[[name]] <- .ombp_now() - t
  invisible(value)
}

ombp_step <- function(name, fn) {
  times <- numeric(0)
  for (i in seq_len(.ombp$params$iterations)) {
    t <- .ombp_now()
    value <- fn()
    times <- c(times, .ombp_now() - t)
  }
  .ombp$steps[[name]] <- times
  invisible(value)
}

ombp_size <- function(name, value) .ombp$sizes[[name]] <- as.numeric(value)

ombp_output <- function(name, obj) {
  # called after the timed steps: every repetition fingerprints its outputs (consistency
  # across repetitions); the first also keeps the full canonical table (equivalence gate)
  canon <- omb_canon(obj)
  .ombp$fingerprints[[name]] <- digest_canon(canon)
  if (isTRUE(.ombp$params$record_outputs)) .ombp$outputs[[name]] <- canon
}

digest_canon <- function(canon) {
  f <- tempfile(); on.exit(unlink(f))
  jsonlite::write_json(canon, f, auto_unbox = TRUE, digits = NA, null = "null", na = "null")
  unname(tools::md5sum(f))
}

ombp_connect <- function(p) {
  con <- DBI::dbConnect(duckdb::duckdb(), dbdir = p$database)
  DBI::dbExecute(con, sprintf("SET threads TO %d", as.integer(p$threads)))
  DBI::dbExecute(con, "CREATE SCHEMA IF NOT EXISTS results")
  cdm <- CDMConnector::cdmFromCon(con, cdmSchema = "main", writeSchema = "results", cdmName = p$dataset)
  list(con = con, cdm = cdm)
}

ombp_write <- function() {
  named <- function(l) if (length(l)) l else structure(list(), names = character(0))
  res <- list(side = "native_r", phases = named(.ombp$phases), steps = named(.ombp$steps),
              sizes = named(.ombp$sizes), outputs = named(.ombp$outputs),
              fingerprints = named(.ombp$fingerprints),
              start_epoch = as.numeric(.ombp$t0), end_epoch = .ombp_now(),
              in_process_seconds = .ombp_now() - as.numeric(.ombp$t0),
              environment = list(r_version = R.version$version.string,
                                 duckdb_threads = as.integer(.ombp$params$threads)))
  jsonlite::write_json(res, .ombp$out, auto_unbox = TRUE, digits = NA, null = "null", na = "null")
}
