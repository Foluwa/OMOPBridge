# omop_sketch: snapshot (light) and clinical-record summary (heavier).
source(Sys.getenv("OMB_PERF_R")); p <- ombp_params()
ombp_phase("load_packages", suppressMessages({ for (pk in c("CDMConnector", "omopgenerics", "OmopSketch")) loadNamespace(pk) }))
db <- ombp_phase("connect", suppressMessages(ombp_connect(p))); cdm <- db$cdm
snap <- ombp_step("summarise_snapshot", function() suppressMessages(OmopSketch::summariseOmopSnapshot(cdm)))
clin <- ombp_step("summarise_clinical_records", function() suppressMessages(OmopSketch::summariseClinicalRecords(
  cdm, omopTableName = c("condition_occurrence", "drug_exposure", "measurement"), recordsPerPerson = c("mean", "sd"))))
ombp_size("result_rows", nrow(clin))
ombp_output("clinical_records", clin)
DBI::dbDisconnect(db$con, shutdown = TRUE)
ombp_write()
