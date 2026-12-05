# Native R reference for the drug_utilisation benchmark (see spec.json).
source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()
suppressMessages(suppressWarnings({
  library(DrugUtilisation)
  set.seed(p$seed)
  cdm <- mockDrugUtilisation(numberIndividuals = p$n, source = "duckdb")
  omb_record_inputs(cdm, p$input_tables)
  cdm <- generateIngredientCohortSet(cdm, name = "dus", ingredient = p$ingredients, gapEra = p$gap_era)
  omb_record("ingredient_cohorts", dplyr::collect(cdm$dus))
  omb_record("ingredient_attrition", omopgenerics::attrition(cdm$dus))
  codes <- CodelistGenerator::getDrugIngredientCodes(cdm, name = p$ingredient)
  cdm <- generateDrugUtilisationCohortSet(cdm, name = "acet", conceptSet = codes, gapEra = p$gap_era)
  cdm[["acet"]] <- requireIsFirstDrugEntry(cdm$acet)
  omb_record("acetaminophen_cohort", dplyr::collect(cdm$acet))
  omb_record("acetaminophen_attrition", omopgenerics::attrition(cdm$acet))
  omb_record("patient_metrics", dplyr::collect(addDrugUtilisation(
    cdm$acet, gapEra = p$gap_era, ingredientConceptId = p$ingredient_id)))
  rs <- function(name, x) { omb_record(name, x); omb_record(paste0(name, "_settings"), omopgenerics::settings(x)) }
  rs("utilisation", summariseDrugUtilisation(cdm$acet, ingredientConceptId = p$ingredient_id, gapEra = p$gap_era))
  rs("indication", summariseIndication(cdm$acet, indicationCohortName = "cohort1",
                                       indicationWindow = list(p$indication_window),
                                       unknownIndicationTable = "condition_occurrence"))
  rs("treatment", summariseTreatment(cdm$acet, treatmentCohortName = "dus",
                                     window = lapply(seq_len(nrow(p$treatment_windows)), function(i) p$treatment_windows[i, ])))
  rs("ppc", summariseProportionOfPatientsCovered(cdm$acet, followUpDays = p$follow_up_days))
  rs("restart", summariseDrugRestart(cdm$acet, switchCohortTable = "dus", followUpDays = p$restart_follow_up))
  rs("dose_coverage", summariseDoseCoverage(cdm, ingredientConceptId = p$ingredient_id))
  omopgenerics::cdmDisconnect(cdm)
}))
omb_write()
