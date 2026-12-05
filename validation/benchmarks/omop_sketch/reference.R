# Native R reference for the omop_sketch benchmark (see spec.json).
source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()
widget_data <- function(w) {
  d <- jsonlite::fromJSON(w$x$tag$attribs$data)
  if (!length(d[[1]])) return(as.data.frame(lapply(d, function(col) character(0)), check.names = FALSE))
  as.data.frame(d, check.names = FALSE)
}
suppressMessages(suppressWarnings({
  library(OmopSketch)
  cdm <- omock::mockCdmFromDataset("GiBleed", source = "duckdb")
  omb_record_inputs(cdm, p$input_tables)
  rs <- function(name, x) { omb_record(name, x); omb_record(paste0(name, "_settings"), omopgenerics::settings(x)); x }
  snap <- rs("snapshot", summariseOmopSnapshot(cdm))
  omb_record("snapshot_table", tableOmopSnapshot(snap, type = "tibble"))
  per <- rs("person", summarisePerson(cdm))
  omb_record("person_table", tablePerson(per, type = "tibble"))
  obs <- rs("observation_period", summariseObservationPeriod(cdm))
  omb_record("observation_period_table", tableObservationPeriod(obs, type = "tibble"))
  cl <- rs("clinical_records", summariseClinicalRecords(cdm, omopTableName = p$clinical_tables,
                                                       recordsPerPerson = c("mean", "sd")))
  omb_record("clinical_records_table", tableClinicalRecords(cl, type = "tibble"))
  mi <- rs("missing_data", summariseMissingData(cdm, omopTableName = p$missing_tables))
  omb_record("missing_data_table", tableMissingData(mi, type = "tibble"))
  cc <- rs("concept_counts", summariseConceptIdCounts(cdm, omopTableName = p$concept_tables,
                                                      countBy = c("record", "person"), sex = TRUE))
  omb_record("top_concepts_table", tableTopConceptCounts(cc, top = 10, countBy = "person", type = "tibble"))
  for (mode in p$display_modes) omb_record(paste0("concept_display_", gsub(" ", "_", mode)),
                                           widget_data(tableConceptIdCounts(cc, display = mode)))
  tr <- rs("trend_yearly", summariseTrend(cdm, event = p$concept_tables, episode = "observation_period",
                                          output = c("record", "person", "person-days", "age", "sex"),
                                          interval = "years", ageGroup = lapply(p$age_group, as.numeric), sex = TRUE))
  omb_record("trend_yearly_table", tableTrend(tr, type = "tibble"))
  rs("trend_quarterly", summariseTrend(cdm, event = "condition_occurrence", output = "person",
                                       interval = "quarters", sex = TRUE))
  rs("characterisation", databaseCharacteristics(cdm, omopTableName = p$clinical_tables, sex = TRUE,
                                                 ageGroup = lapply(p$age_group, as.numeric),
                                                 interval = "years", conceptIdCounts = TRUE))
  # Native visualisations: executed; class recorded (not visual equivalence, Phase 6)
  omb_record("plot_person_class", class(plotPerson(per, variableName = "Sex")))
  omb_record("plot_observation_class", class(plotObservationPeriod(obs, variableName = "Duration in days", plotType = "boxplot")))
  omb_record("plot_trend_class", class(plotTrend(tr, output = "person", facet = "type", colour = "sex")))
  omb_record("widget_class", class(tableConceptIdCounts(cc, display = "overall")))
  omb_record("gt_class", class(tablePerson(per, type = "gt")))

  # Fixture: every 10th condition record unmapped (standard concept 0) and every 7th
  # without a source concept (source concept 0), so the "missing standard" and
  # "missing source" displays and zero counts have rows to compare
  fx <- dplyr::collect(dplyr::mutate(cdm$condition_occurrence,
    condition_concept_id = dplyr::if_else(condition_occurrence_id %% 10L == 0L, 0L, condition_concept_id),
    condition_source_concept_id = dplyr::if_else(condition_occurrence_id %% 7L == 0L, 0L,
                                                 condition_source_concept_id)))
  cdm <- omopgenerics::insertTable(cdm, name = "condition_occurrence", table = fx)
  omb_record("fixture_input_condition_occurrence", dplyr::collect(cdm$condition_occurrence))
  fcc <- rs("fixture_concept_counts", summariseConceptIdCounts(cdm, omopTableName = "condition_occurrence",
                                                               countBy = c("record", "person")))
  for (mode in p$display_modes) omb_record(paste0("fixture_concept_display_", gsub(" ", "_", mode)),
                                           widget_data(tableConceptIdCounts(fcc, display = mode)))
  rs("fixture_missing_data", summariseMissingData(cdm, omopTableName = "condition_occurrence"))
  omopgenerics::cdmDisconnect(cdm)
}))
omb_write()
