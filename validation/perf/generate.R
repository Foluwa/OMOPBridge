# Phase 5E dataset generation (native R only; run by validation.performance --generate).
#
# Usage: Rscript generate.R <name> <persons|0 for gibleed> <chunk_size> <seed> <out.duckdb> <manifest.json>
#                           [<condition_per_person> <drug_per_concept> <measurement_per_concept>]
# The optional densities control clinical records per person independently of the
# population size (defaults below). They are recorded in the manifest.
#
# gibleed: omock's GiBleed CDM copied into DuckDB.
# synth_*: omock generators with fixed seeds, built in chunks of <chunk_size> persons.
#   Chunk k uses seed + k; its person and record identifiers are offset so that they
#   stay unique (the same rule for every table). The vocabulary comes from chunk 0.
# The manifest records the generator, parameters, versions, per-table row counts and
# an order-independent content hash, file size, generation time and the concepts the
# workflows use (chosen by a fixed rule: most frequent drug and condition concepts).
suppressPackageStartupMessages({ library(DBI); library(duckdb) })
a <- commandArgs(TRUE)
name <- a[1]; persons <- as.numeric(a[2]); chunk <- as.numeric(a[3]); seed <- as.integer(a[4])
out <- a[5]; manifest <- a[6]
t0 <- Sys.time()
if (file.exists(out)) file.remove(out)
con <- dbConnect(duckdb(), dbdir = out)

CLINICAL <- list(person = "person_id", observation_period = "observation_period_id",
                 condition_occurrence = "condition_occurrence_id",
                 drug_exposure = "drug_exposure_id", measurement = "measurement_id")
dens <- if (length(a) >= 9) as.numeric(a[7:9]) else c(0.5, 0.05, 0.1)
GENERATOR <- list(condition_recordPerson = dens[1], drug_recordPerson = dens[2],
                  measurement_recordPerson = dens[3], vocabularySet = "mock")

synth_chunk <- function(n, s) {
  set.seed(s)  # some omock helpers draw identifiers with unseeded sample()
  omock::mockCdmReference(vocabularySet = GENERATOR$vocabularySet) |>
    omock::mockPerson(nPerson = n, seed = s) |>
    omock::mockObservationPeriod(seed = s) |>
    omock::mockConditionOccurrence(recordPerson = GENERATOR$condition_recordPerson, seed = s) |>
    omock::mockDrugExposure(recordPerson = GENERATOR$drug_recordPerson, seed = s) |>
    omock::mockMeasurement(recordPerson = GENERATOR$measurement_recordPerson, seed = s)
}

suppressMessages({
  if (name == "gibleed") {
    src <- omock::mockCdmFromDataset(datasetName = "GiBleed", source = "local")
    CDMConnector::copyCdmTo(con, src, schema = "main")
    chunks <- list()
  } else {
    n_chunks <- ceiling(persons / chunk)
    chunks <- vector("list", n_chunks)
    for (k in seq_len(n_chunks) - 1L) {
      n <- min(chunk, persons - k * chunk)
      cdm <- synth_chunk(n, seed + k)
      if (k == 0L) {
        CDMConnector::copyCdmTo(con, cdm, schema = "main")
        offsets <- list()
      } else {
        offsets <- lapply(CLINICAL, function(id) {
          as.numeric(dbGetQuery(con, sprintf("SELECT coalesce(max(%s), 0) AS m FROM %s",
                                             id, names(which(CLINICAL == id))))$m)
        })
        person_offset <- offsets$person
        for (t in names(CLINICAL)) {
          df <- as.data.frame(dplyr::collect(cdm[[t]]))
          if (!nrow(df)) next
          df$person_id <- df$person_id + person_offset
          if (t != "person") df[[CLINICAL[[t]]]] <- df[[CLINICAL[[t]]]] + offsets[[t]]
          dbAppendTable(con, t, df)
        }
      }
      chunks[[k + 1L]] <- list(chunk = k, persons = n, seed = seed + k)
      rm(cdm); invisible(gc())
    }
  }
})

tables <- dbListTables(con)
info <- lapply(sort(tables), function(t) {
  q <- dbGetQuery(con, sprintf(
    "SELECT count(*) AS n, CAST(coalesce(sum(hash(x)::HUGEINT) %% 18446744073709551557, 0) AS VARCHAR) AS h FROM %s x", t))
  list(rows = as.numeric(q$n), content_hash = q$h)
})
names(info) <- sort(tables)
top <- function(sql) as.integer(dbGetQuery(con, sql)[[1]])
concepts <- list(
  target_drug = top("SELECT drug_concept_id FROM drug_exposure WHERE drug_concept_id > 0 GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1"),
  outcome_condition = top("SELECT condition_concept_id FROM condition_occurrence WHERE condition_concept_id > 0 GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1"),
  second_condition = top("SELECT condition_concept_id FROM condition_occurrence WHERE condition_concept_id > 0 GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1 OFFSET 1"))
duckdb_version <- dbGetQuery(con, "SELECT version() AS v")$v
dbDisconnect(con, shutdown = TRUE)

res <- list(
  name = name, persons = info$person$rows,
  source = if (name == "gibleed") "omock::mockCdmFromDataset('GiBleed') copied to DuckDB with CDMConnector::copyCdmTo"
           else "omock generators (mockPerson, mockObservationPeriod, mockConditionOccurrence, mockDrugExposure, mockMeasurement), chunked",
  generator = if (name == "gibleed") NULL else c(GENERATOR, list(persons = persons, chunk_size = chunk, seed = seed)),
  chunks = chunks, tables = info, concepts = concepts,
  file = list(bytes = file.size(out)),   # sha256 is added by validation.performance
  versions = list(R = R.version$version.string, omock = as.character(packageVersion("omock")),
                  CDMConnector = as.character(packageVersion("CDMConnector")),
                  duckdb_r = as.character(packageVersion("duckdb")), duckdb_engine = duckdb_version),
  generation_seconds = as.numeric(difftime(Sys.time(), t0, units = "secs")),
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"))
jsonlite::write_json(res, manifest, auto_unbox = TRUE, pretty = TRUE, null = "null", digits = NA)
cat(name, ":", res$persons, "persons,", round(res$generation_seconds, 1), "s\n")
