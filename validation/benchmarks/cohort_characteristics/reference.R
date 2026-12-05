# Native R reference for the cohort_characteristics benchmark (see spec.json).
source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()
suppressMessages({
  library(CohortCharacteristics)
  cdm <- omock::mockCdmFromDataset("GiBleed", source = "duckdb")
  omb_record_inputs(cdm, p$input_tables)
  cdm <- CDMConnector::generateConceptCohortSet(
    cdm, conceptSet = lapply(p$concepts, as.integer), name = "conditions",
    end = "observation_period_end_date")
  omb_record("cohort_members", dplyr::collect(cdm$conditions))
  cohort <- PatientProfiles::addSex(cdm$conditions)
  rs <- function(name, x) { omb_record(name, x); omb_record(paste0(name, "_settings"), omopgenerics::settings(x)) }
  rs("cohort_count", summariseCohortCount(cdm$conditions))
  rs("cohort_attrition", summariseCohortAttrition(cdm$conditions))
  rs("characteristics", summariseCharacteristics(
    cohort, strata = list("sex"), ageGroup = lapply(p$age_group, as.numeric),
    tableIntersectCount = list("Visits in prior year" = list(tableName = "visit_occurrence",
                                                             window = as.numeric(p$visit_window))),
    cohortIntersectFlag = list("Conditions any time prior" = list(targetCohortTable = "conditions",
                                                                  window = c(-Inf, -1)))))
  rs("overlap", summariseCohortOverlap(cdm$conditions))
  rs("timing", summariseCohortTiming(cdm$conditions))
  rs("large_scale", summariseLargeScaleCharacteristics(
    cdm$conditions, window = lapply(seq_len(nrow(p$lsc_windows)), function(i) p$lsc_windows[i, ]),
    eventInWindow = "condition_occurrence", episodeInWindow = "drug_exposure"))
  omopgenerics::cdmDisconnect(cdm)
})
omb_write()
