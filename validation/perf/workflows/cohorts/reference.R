# cohorts: CDMConnector concept cohorts; lazy SQL build, database compute, collect.
source(Sys.getenv("OMB_PERF_R")); p <- ombp_params()
ombp_phase("load_packages", suppressMessages({
  loadNamespace("CDMConnector"); loadNamespace("omopgenerics"); loadNamespace("dplyr"); loadNamespace("dbplyr")
}))
db <- ombp_phase("connect", suppressMessages(ombp_connect(p)))
cdm <- db$cdm
library(dplyr, warn.conflicts = FALSE)
cdm <- ombp_step("generate_concept_cohorts", function() suppressMessages(CDMConnector::generateConceptCohortSet(
  cdm, conceptSet = list(target = p$concepts$target_drug, outcome = p$concepts$outcome_condition),
  name = "perf_cohorts", limit = "first", end = "observation_period_end_date")))
counts <- ombp_step("cohort_count", function() omopgenerics::cohortCount(cdm$perf_cohorts))
query <- ombp_step("lazy_sql_build", function() {
  q <- cdm$person |> filter(year_of_birth >= 1900) |> count(gender_concept_id, year_of_birth, name = "n")
  dbplyr::sql_render(q); q })
stored <- ombp_step("database_compute", function() compute(query, name = "perf_demo", temporary = FALSE, overwrite = TRUE))
person <- ombp_step("collect", function() collect(cdm$person))
ombp_size("collected_rows", nrow(person)); ombp_size("collected_columns", ncol(person))
ombp_output("cohort_count", counts)
ombp_output("cohort_attrition", omopgenerics::attrition(cdm$perf_cohorts))
ombp_output("demo_counts", collect(stored))
ombp_output("person_rows", data.frame(n = nrow(person)))
DBI::dbDisconnect(db$con, shutdown = TRUE)
ombp_write()
