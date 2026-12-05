# patient_profiles: PatientProfiles enrichment computed in the database, then collected.
source(Sys.getenv("OMB_PERF_R")); p <- ombp_params()
ombp_phase("load_packages", suppressMessages({ for (pk in c("CDMConnector", "omopgenerics", "PatientProfiles", "dplyr")) loadNamespace(pk) }))
db <- ombp_phase("connect", suppressMessages(ombp_connect(p))); cdm <- db$cdm
cdm <- ombp_phase("setup_cohorts", suppressMessages(CDMConnector::generateConceptCohortSet(
  cdm, conceptSet = list(target = p$concepts$target_drug, outcome = p$concepts$outcome_condition),
  name = "perf_cohorts", limit = "first", end = "observation_period_end_date")))
profiles <- ombp_step("add_profiles_compute", function() suppressMessages(cdm$perf_cohorts |>
  PatientProfiles::addDemographics(ageGroup = list(c(0, 49), c(50, 64), c(65, 150))) |>
  PatientProfiles::addCohortIntersectFlag(targetCohortTable = "perf_cohorts", targetCohortId = 2L,
                                          window = list(c(1, Inf)), nameStyle = "outcome_after") |>
  PatientProfiles::addTableIntersectCount(tableName = "condition_occurrence", window = list(c(-365, -1)),
                                          nameStyle = "prior_conditions") |>
  dplyr::compute(name = "perf_profiles", temporary = FALSE, overwrite = TRUE)))
df <- ombp_step("collect", function() dplyr::collect(profiles))
ombp_size("collected_rows", nrow(df)); ombp_size("collected_columns", ncol(df))
ombp_output("profile_counts", dplyr::collect(dplyr::count(profiles, cohort_definition_id, sex, age_group, outcome_after)))
ombp_output("prior_conditions_total", dplyr::collect(dplyr::summarise(profiles, total = sum(prior_conditions, na.rm = TRUE), n = dplyr::n())))
DBI::dbDisconnect(db$con, shutdown = TRUE)
ombp_write()
