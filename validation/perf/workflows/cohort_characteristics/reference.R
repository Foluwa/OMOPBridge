# cohort_characteristics: summariseCharacteristics of the target cohort.
source(Sys.getenv("OMB_PERF_R")); p <- ombp_params()
ombp_phase("load_packages", suppressMessages({ for (pk in c("CDMConnector", "omopgenerics", "CohortCharacteristics", "PatientProfiles")) loadNamespace(pk) }))
db <- ombp_phase("connect", suppressMessages(ombp_connect(p))); cdm <- db$cdm
cdm <- ombp_phase("setup_cohorts", suppressMessages(CDMConnector::generateConceptCohortSet(
  cdm, conceptSet = list(target = p$concepts$target_drug, outcome = p$concepts$outcome_condition),
  name = "perf_cohorts", limit = "first", end = "observation_period_end_date")))
res <- ombp_step("summarise_characteristics", function() suppressMessages(CohortCharacteristics::summariseCharacteristics(
  cdm$perf_cohorts, cohortId = 1L, ageGroup = list("<50" = c(0, 49), "50-64" = c(50, 64), "65+" = c(65, 150)),
  cohortIntersectFlag = list("Outcome any time prior" = list(targetCohortTable = "perf_cohorts", targetCohortId = 2L,
                                                            window = c(-Inf, -1))))))
ombp_size("result_rows", nrow(res))
ombp_output("characteristics", res)
DBI::dbDisconnect(db$con, shutdown = TRUE)
ombp_write()
