# Native R reference for the patient_profiles benchmark (see spec.json).
source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()
suppressMessages({
  library(PatientProfiles)
  cdm <- omock::mockCdmFromDataset("GiBleed", source = "duckdb")
  omb_record_inputs(cdm, p$input_tables)
  cdm <- CDMConnector::generateConceptCohortSet(
    cdm, conceptSet = lapply(p$concepts, as.integer), name = "conditions",
    end = "observation_period_end_date")
  omb_record("cohort_members", dplyr::collect(cdm$conditions))
  omb_record("cohort_counts", omopgenerics::cohortCount(cdm$conditions))
  omb_record("cohort_attrition", omopgenerics::attrition(cdm$conditions))
  x <- addDemographics(cdm$conditions,
                       ageGroup = lapply(seq_len(nrow(p$age_group)), function(i) p$age_group[i, ]))
  x <- addCohortIntersectFlag(x, targetCohortTable = "conditions", window = list(c(-Inf, -1)))
  x <- addCohortIntersectCount(x, targetCohortTable = "conditions", window = list(c(1, Inf)))
  x <- addTableIntersectCount(x, tableName = "visit_occurrence", window = list(c(-365, -1)))
  x <- addConceptIntersectFlag(x, conceptSet = list(acetaminophen = as.integer(p$acetaminophen)),
                               window = list(c(-30, 30)))
  x <- addInObservation(x, indexDate = "cohort_end_date")
  x <- addDateOfBirth(x)
  x <- dplyr::collect(x)
  omb_record("profiles", x)
  s <- summariseResult(x, group = list("cohort_definition_id"), strata = list("sex"))
  omb_record("summary", s)
  omb_record("summary_settings", omopgenerics::settings(s))
  omopgenerics::cdmDisconnect(cdm)
})
omb_write()
