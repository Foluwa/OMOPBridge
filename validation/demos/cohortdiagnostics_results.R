# CohortDiagnostics results on GiBleed in NATIVE R (Phase 8C demonstration input).
# Native R on purpose: on macOS arm64 the JVM (DatabaseConnector) cannot start inside
# rpy2-embedded R; the Shiny app itself is then launched through omopbridge.ShinyApp.
# Usage: Rscript cohortdiagnostics_results.R <gibleed.duckdb> <output folder>
# Writes <output>/MergedCohortDiagnosticsData.sqlite (minCellCount = 5, synthetic data).
args <- commandArgs(TRUE); db <- normalizePath(args[1]); out <- args[2]
dir.create(out, recursive = TRUE, showWarnings = FALSE); out <- normalizePath(out)
suppressPackageStartupMessages({library(DatabaseConnector); library(CohortGenerator); library(CohortDiagnostics)})
cds <- getCohortDefinitionSet(settingsFileName = "Cohorts.csv", jsonFolder = "cohorts",
                              sqlFolder = "sql/sql_server", packageName = "CohortDiagnostics")
details <- createConnectionDetails(dbms = "duckdb", server = db)
names <- getCohortTableNames(cohortTable = "cd_cohort")
createCohortTables(connectionDetails = details, cohortDatabaseSchema = "main", cohortTableNames = names)
generateCohortSet(connectionDetails = details, cdmDatabaseSchema = "main", cohortDatabaseSchema = "main",
                  cohortTableNames = names, cohortDefinitionSet = cds)
executeDiagnostics(cohortDefinitionSet = cds, connectionDetails = details, cohortTable = "cd_cohort",
                   cohortDatabaseSchema = "main", cdmDatabaseSchema = "main", exportFolder = file.path(out, "export"),
                   databaseId = "GiBleed", minCellCount = 5)
createMergedResultsFile(dataFolder = file.path(out, "export"),
                        sqliteDbPath = file.path(out, "MergedCohortDiagnosticsData.sqlite"), overwrite = TRUE)
cat("RESULT", file.path(out, "MergedCohortDiagnosticsData.sqlite"), "\n")
