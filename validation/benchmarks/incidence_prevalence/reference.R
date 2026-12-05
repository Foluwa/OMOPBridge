# Native R reference for the incidence_prevalence benchmark (see spec.json).
source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()
suppressMessages({
  library(IncidencePrevalence)
  set.seed(p$seed)
  cdm <- mockIncidencePrevalence(sampleSize = p$sample_size, outPre = p$out_pre, seed = p$seed)
  omb_record("input_person", dplyr::collect(cdm$person))
  omb_record("input_observation_period", dplyr::collect(cdm$observation_period))
  omb_record("input_outcome", dplyr::collect(cdm$outcome))

  cdm <- generateDenominatorCohortSet(
    cdm, name = "denominator", cohortDateRange = as.Date(p$cohort_date_range),
    ageGroup = lapply(seq_len(nrow(p$age_groups)), function(i) p$age_groups[i, ]),
    sex = p$sex, daysPriorObservation = p$days_prior_observation)
  omb_record("denominator_members", dplyr::collect(cdm$denominator))
  omb_record("denominator_settings", omopgenerics::settings(cdm$denominator))
  omb_record("denominator_counts", omopgenerics::cohortCount(cdm$denominator))
  omb_record("denominator_attrition", omopgenerics::attrition(cdm$denominator))
  omb_record("outcome_members", dplyr::collect(cdm$outcome))
  omb_record("outcome_counts", omopgenerics::cohortCount(cdm$outcome))

  inc <- estimateIncidence(cdm, denominatorTable = "denominator", outcomeTable = "outcome",
                           interval = p$interval, repeatedEvents = p$repeated_events,
                           completeDatabaseIntervals = p$complete_database_intervals)
  omb_record("incidence_classes", class(inc))
  omb_record("incidence_result", inc)
  omb_record("incidence_settings", omopgenerics::settings(inc))
  omb_record("incidence_estimates", asIncidenceResult(inc))

  pp <- estimatePointPrevalence(cdm, denominatorTable = "denominator", outcomeTable = "outcome",
                                interval = p$interval)
  omb_record("point_prevalence_result", pp)
  omb_record("point_prevalence_settings", omopgenerics::settings(pp))
  omb_record("point_prevalence_estimates", asPrevalenceResult(pp))

  per <- estimatePeriodPrevalence(cdm, denominatorTable = "denominator", outcomeTable = "outcome",
                                  interval = p$interval,
                                  completeDatabaseIntervals = p$complete_database_intervals)
  omb_record("period_prevalence_result", per)
  omb_record("period_prevalence_settings", omopgenerics::settings(per))
  omb_record("period_prevalence_estimates", asPrevalenceResult(per))
  omopgenerics::cdmDisconnect(cdm)
})
omb_write()
