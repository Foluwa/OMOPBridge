# Native R reference for the treatment_patterns benchmark (see spec.json).
source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()
suppressMessages(suppressWarnings({
  library(TreatmentPatterns)
  cdm <- omock::mockCdmFromDataset("GiBleed", source = "duckdb")
  DBI::dbExecute(CDMConnector::cdmCon(cdm), paste("SET threads TO", p$duckdb_threads))
  omb_record_inputs(cdm, p$input_tables)
  drugs <- CodelistGenerator::getDrugIngredientCodes(cdm, name = p$event_ingredients, nameStyle = "{concept_name}")
  omb_record("event_codelists", drugs)
  cdm <- CDMConnector::generateConceptCohortSet(cdm, conceptSet = drugs, name = "events", limit = "all",
                                                end = "event_end_date")
  cdm <- CDMConnector::generateConceptCohortSet(cdm, conceptSet = list(viral_sinusitis = as.integer(p$target_concept)),
                                                name = "targets", limit = "all", end = "observation_period_end_date")
  cdm <- omopgenerics::bind(cdm$targets, cdm$events, name = "cohort_table")
  omb_record("cohort_table", dplyr::collect(cdm$cohort_table))
  st <- omopgenerics::settings(cdm$cohort_table)
  cohorts <- data.frame(cohortId = st$cohort_definition_id, cohortName = st$cohort_name,
                        type = ifelse(st$cohort_name == "viral_sinusitis", "target", "event"))
  omb_record("cohorts", cohorts)
  a <- p$analysis
  out <- computePathways(cohorts = cohorts, cohortTableName = "cohort_table", cdm = cdm,
                         analysisId = 1, description = "benchmark",
                         minEraDuration = a$minEraDuration, filterTreatments = a$filterTreatments,
                         eraCollapseSize = a$eraCollapseSize, combinationWindow = a$combinationWindow,
                         minPostCombinationDuration = a$minPostCombinationDuration,
                         maxPathLength = a$maxPathLength, concatTargets = a$concatTargets)
  omb_record("treatment_history", dplyr::collect(out$treatmentHistory))
  omb_record("treatment_history_final", dplyr::collect(out$treatmentHistoryFinal))
  # Stable patient key: TreatmentPatterns' personId is a surrogate assigned in row
  # order; targetCohorts maps it to the CDM subject_id (subject_id_origin).
  map <- dplyr::distinct(dplyr::select(out$targetCohorts, personId, subject_id_origin))
  omb_record("person_map_check", dplyr::collect(dplyr::summarise(map, rows = dplyr::n(),
    persons = dplyr::n_distinct(personId), subjects = dplyr::n_distinct(subject_id_origin))))
  for (nm in c("treatmentHistory", "treatmentHistoryFinal")) {
    h <- dplyr::collect(dplyr::select(dplyr::inner_join(out[[nm]], map, by = "personId"),
                                      -personId, -sortOrder))
    omb_record(paste0(nm, "_by_subject"), h)
    s <- dplyr::summarise(dplyr::group_by(dplyr::arrange(h, subject_id_origin, targetCohortId, n_target, eventSeq),
                                          subject_id_origin, targetCohortId, n_target),
                          sequence = paste(eventCohortName, collapse = " -> "),
                          events = dplyr::n(), .groups = "drop")
    omb_record(paste0(nm, "_sequences"), s)
  }
  res <- export(out, minCellCount = p$min_cell_count)
  for (f in p$exported) omb_record(f, res[[f]])
  Andromeda::close(out)
  omopgenerics::cdmDisconnect(cdm)
}))
omb_write()
