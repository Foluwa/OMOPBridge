# incidence_prevalence: denominator cohorts, then yearly incidence of the outcome.
source(Sys.getenv("OMB_PERF_R")); p <- ombp_params()
ombp_phase("load_packages", suppressMessages({ for (pk in c("CDMConnector", "omopgenerics", "IncidencePrevalence")) loadNamespace(pk) }))
db <- ombp_phase("connect", suppressMessages(ombp_connect(p))); cdm <- db$cdm
cdm <- ombp_phase("setup_cohorts", suppressMessages(CDMConnector::generateConceptCohortSet(
  cdm, conceptSet = list(target = p$concepts$target_drug, outcome = p$concepts$outcome_condition),
  name = "perf_cohorts", limit = "first", end = "observation_period_end_date")))
cdm <- ombp_step("generate_denominator", function() suppressMessages(IncidencePrevalence::generateDenominatorCohortSet(
  cdm, name = "perf_denominator", ageGroup = list(c(0, 64), c(65, 150)), sex = c("Male", "Female", "Both"))))
inc <- ombp_step("estimate_incidence", function() suppressMessages(IncidencePrevalence::estimateIncidence(
  cdm, denominatorTable = "perf_denominator", outcomeTable = "perf_cohorts", outcomeCohortId = 2L,
  interval = "years", repeatedEvents = FALSE)))
ombp_size("result_rows", nrow(inc))
ombp_output("denominator_counts", omopgenerics::cohortCount(cdm$perf_denominator))
ombp_output("incidence", inc)
DBI::dbDisconnect(db$con, shutdown = TRUE)
ombp_write()
