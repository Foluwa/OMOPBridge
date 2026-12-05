# cohort_survival: single-event survival from target to outcome.
source(Sys.getenv("OMB_PERF_R")); p <- ombp_params()
ombp_phase("load_packages", suppressMessages({ for (pk in c("CDMConnector", "omopgenerics", "CohortSurvival")) loadNamespace(pk) }))
db <- ombp_phase("connect", suppressMessages(ombp_connect(p))); cdm <- db$cdm
cdm <- ombp_phase("setup_cohorts", suppressMessages(CDMConnector::generateConceptCohortSet(
  cdm, conceptSet = list(target = p$concepts$target_drug, outcome = p$concepts$outcome_condition),
  name = "perf_cohorts", limit = "first", end = "observation_period_end_date")))
surv <- ombp_step("estimate_survival", function() suppressMessages(CohortSurvival::estimateSingleEventSurvival(
  cdm, targetCohortTable = "perf_cohorts", targetCohortId = 1L, outcomeCohortTable = "perf_cohorts",
  outcomeCohortId = 2L)))
ombp_size("result_rows", nrow(surv))
ombp_output("survival", surv)
DBI::dbDisconnect(db$con, shutdown = TRUE)
ombp_write()
