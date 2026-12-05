# Phase 5B native R reference: a database-backed CDM workflow (validation framework).
#
# tests/test_omop_5b.py makes the same calls through OMOPBridge against an independent
# database, and both sides record canonical tables (validation/R/omb_validation.R).
# Usage: Rscript db_workflow.R <params.json> <out.json>
# params: backend (duckdb|postgres), cdm_schema, write_schema, dbfile.
# PostgreSQL credentials come only from the libpq variables (PGHOST, PGUSER, ...).

source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()

suppressMessages({
  src <- omock::mockCdmFromDataset("GiBleed")
  con <- if (identical(p$backend, "duckdb")) {
    DBI::dbConnect(duckdb::duckdb(), dbdir = p$dbfile, bigint = "integer64")
  } else {
    DBI::dbConnect(RPostgres::Postgres(), bigint = "integer64")
  }
  for (s in unique(c(p$cdm_schema, p$write_schema)))
    if (s != "main") DBI::dbExecute(con, paste0("CREATE SCHEMA ", s))
  invisible(CDMConnector::copyCdmTo(con, src, schema = p$cdm_schema))
  cdm <- CDMConnector::cdmFromCon(con, cdmSchema = p$cdm_schema, writeSchema = p$write_schema,
                                  cdmName = "GiBleed")
  omb_record("cdm_classes", class(cdm))
  omb_record("tables", sort(names(cdm)))
  omb_record("person_classes", class(cdm$person))
  omb_record("person_count", dplyr::collect(dplyr::count(cdm$person)))
  omb_record("person_ids", dplyr::collect(dplyr::select(cdm$person, person_id)))
  omb_record("person_types", dplyr::collect(head(cdm$person, 0)))
  omb_record("na_counts", dplyr::collect(dplyr::summarise(cdm$person, dplyr::across(
    dplyr::everything(), ~ sum(as.integer(is.na(.x)), na.rm = TRUE)))))
  obs <- cdm$person |>
    dplyr::inner_join(cdm$observation_period, by = "person_id") |>
    dplyr::group_by(gender_concept_id) |>
    dplyr::summarise(n_persons = dplyr::n_distinct(person_id), n_periods = dplyr::n(),
                     first_start = min(observation_period_start_date, na.rm = TRUE),
                     last_end = max(observation_period_end_date, na.rm = TRUE))
  omb_record("obs_by_gender", dplyr::collect(obs))
  demo <- cdm$person |>
    dplyr::filter(year_of_birth >= 1950) |>
    dplyr::mutate(decade = floor(year_of_birth / 10) * 10) |>
    dplyr::count(gender_concept_id, decade, name = "n")
  omb_record("demo_sql", as.character(dbplyr::sql_render(demo)))
  omb_record("demo", dplyr::collect(demo))
  kept <- dplyr::compute(demo, name = "omb_demo", temporary = FALSE)
  omb_record("demo_persisted", dplyr::collect(kept))

  cdm <- CDMConnector::generateConceptCohortSet(
    cdm, conceptSet = list(gi_bleed = 192671L, celecoxib = 1118084L), name = "gi")
  omb_record("cohort_classes", class(cdm$gi))
  omb_record("cohort_members", dplyr::collect(cdm$gi))
  omb_record("cohort_count", omopgenerics::cohortCount(cdm$gi))
  omb_record("attrition", omopgenerics::attrition(cdm$gi))
  omb_record("settings", omopgenerics::settings(cdm$gi))
  omb_record("summary", summary(cdm))

  DBI::dbExecute(con, paste0("CREATE TABLE ", p$write_schema, ".omb_big (id BIGINT)"))
  DBI::dbExecute(con, paste0("INSERT INTO ", p$write_schema, ".omb_big VALUES (9007199254740993), (NULL)"))
  DBI::dbBegin(con)
  DBI::dbExecute(con, paste0("INSERT INTO ", p$write_schema, ".omb_big VALUES (1)"))
  DBI::dbRollback(con)
  # dbplyr::in_schema() fails in duckdb 2.0.0.9000's tbl(); DBI::Id works on both backends
  omb_record("big", dplyr::collect(dplyr::tbl(con, DBI::Id(schema = p$write_schema, table = "omb_big"))))
  omb_record("write_tables", sort(DBI::dbGetQuery(con, paste0(
    "SELECT table_name FROM information_schema.tables WHERE table_schema = '", p$write_schema,
    "' AND table_type = 'BASE TABLE'"))$table_name))
  CDMConnector::cdmDisconnect(cdm)
  omb_record("valid_after_disconnect", DBI::dbIsValid(con))
})
omb_write()
