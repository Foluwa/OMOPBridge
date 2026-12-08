# Native R reference for the cohort_constructor benchmark (see spec.json).
source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()
suppressMessages({
  library(CohortConstructor)
  cdm <- omock::mockCdmFromDataset("GiBleed", source = "duckdb")
  omb_record_inputs(cdm, p$input_tables)
  drugs <- CodelistGenerator::getDrugIngredientCodes(cdm, name = p$drugs, nameStyle = "{concept_name}")
  arthritis <- list(arthritis = as.integer(p$arthritis))
  gi_bleed <- list(gi_bleed = as.integer(p$gi_bleed))
  win <- as.numeric(p$window)
  members <- function(x) dplyr::collect(x)

  exposures <- conceptCohort(cdm, conceptSet = drugs, name = "drug_exposures", exit = "event_end_date")
  omb_record("exposures_members", members(exposures))
  omb_record("exposures_counts", omopgenerics::cohortCount(exposures))
  omb_record("exposures_settings", omopgenerics::settings(exposures))

  s1 <- requireDemographics(exposures, ageRange = list(as.numeric(p$age_range)),
                            minPriorObservation = p$min_prior_observation, name = "step1")
  omb_record("step1_demographics_members", members(s1))
  s2 <- requireConceptIntersect(s1, conceptSet = arthritis, window = win, name = "step2")
  omb_record("step2_arthritis_members", members(s2))
  s3 <- requireConceptIntersect(s2, conceptSet = gi_bleed, window = win, intersections = c(0, 0), name = "step3")
  omb_record("step3_no_gi_bleed_members", members(s3))
  eligible <- requireIsFirstEntry(s3, name = "eligible")
  omb_record("eligible_members", members(eligible))
  omb_record("eligible_counts", omopgenerics::cohortCount(eligible))
  omb_record("eligible_settings", omopgenerics::settings(eligible))
  omb_record("eligible_attrition", omopgenerics::attrition(eligible))

  fo <- requireIsFirstEntry(exposures, name = "first_observed")
  fo <- requireDemographics(fo, ageRange = list(as.numeric(p$age_range)),
                            minPriorObservation = p$min_prior_observation, name = "first_observed")
  fo <- requireConceptIntersect(fo, conceptSet = arthritis, window = win, name = "first_observed")
  fo <- requireConceptIntersect(fo, conceptSet = gi_bleed, window = win, intersections = c(0, 0),
                                name = "first_observed")
  omb_record("first_observed_members", members(fo))
  omb_record("first_observed_counts", omopgenerics::cohortCount(fo))
  omb_record("first_observed_attrition", omopgenerics::attrition(fo))
  omopgenerics::cdmDisconnect(cdm)
})
omb_write()
