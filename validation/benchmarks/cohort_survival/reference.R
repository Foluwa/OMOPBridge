# Native R reference for the cohort_survival benchmark (see spec.json).
source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()
suppressMessages(suppressWarnings({
  library(CohortSurvival)
  set.seed(p$seed)  # mockMGUS2cdm draws observation_period_id with an unseeded sample()
  cdm <- mockMGUS2cdm()
  omb_record_inputs(cdm, p$input_tables)
  x <- addCohortSurvival(cdm$mgus_diagnosis, cdm, outcomeCohortTable = "death_cohort")
  omb_record("survival_cohort", dplyr::collect(x))
  s <- estimateSingleEventSurvival(cdm, targetCohortTable = "mgus_diagnosis",
                                   outcomeCohortTable = "death_cohort", strata = list(p$strata))
  omb_record("single_event", s)
  omb_record("single_event_settings", omopgenerics::settings(s))
  a <- asSurvivalResult(s)
  omb_record("single_event_survival", a)
  for (at in c("events", "summary", "attrition")) omb_record(paste0("single_event_", at), attr(a, at))
  omb_record("risk_table", riskTable(s, type = "tibble"))
  cr <- estimateCompetingRiskSurvival(cdm, targetCohortTable = "mgus_diagnosis",
                                      outcomeCohortTable = "progression",
                                      competingOutcomeCohortTable = "death_cohort",
                                      strata = list(p$strata))
  omb_record("competing_risk", cr)
  omb_record("competing_risk_settings", omopgenerics::settings(cr))
  omb_record("competing_risk_survival", asSurvivalResult(cr))
  omopgenerics::cdmDisconnect(cdm)
}))
omb_write()
