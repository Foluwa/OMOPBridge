# Workstation experiment 8a: Java-based OHDSI packages and reticulate on Linux

Status: **prepared; executed through `.github/workflows/experiment-8a.yml` (results below once available).** It needs a Linux machine; macOS arm64 cannot run these
packages inside rpy2-embedded R (see `analytical-feasibility-stage2.md`). Nothing here is
validated until it runs through OMOPBridge on Linux **and** equals an independent native-R
run on the same data.

## Why Linux
- **Java:** on macOS arm64 the JVM crashes while starting inside rpy2-embedded R (SIGBUS in
  `CodeHeap::allocate`; plain rpy2 too; native R is fine). Linux has no per-thread
  write-xor-execute rule for code memory, so the suspected cause does not apply there.
- **reticulate:** it works during the session but hangs at interpreter shutdown (rpy2's
  `endr` → `R_RunExitFinalizers`; plain rpy2 too). Whether the same order of events hangs on
  Linux is unknown.

The macOS JVM flag, code-signing and reticulate-shutdown experiments are **not** repeated. No
native-R worker is introduced to work around macOS.

## Native-R reference: already run on macOS (2026-12-08)
Native R is unaffected on macOS, so the reference scripts were checked there on a copy of the
checksummed GiBleed DuckDB file. Feasibility environment, Temurin 21.

| Step | Native R result (GiBleed) |
|---|---|
| rJava, SqlRender, DatabaseConnector | stage 2: Java 21.0.13.1; translated SQL; 2,694 persons |
| FeatureExtraction `getDbCovariateData` (celecoxib first exposure; gender, age group, conditions in days −365..−1) | 1,844 subjects, 54 covariates, 4,844 covariate rows |
| PatientLevelPrediction, R model (`setLassoLogisticRegression`, Cyclops), outcome GI bleed in days 1–365 | AUROC test 0.601, CV 0.582, train 0.617 |
| PatientLevelPrediction, Python model via reticulate (`setDecisionTree`, scikit-learn 1.6.1) | AUROC test 0.574, CV 0.504, train 0.602 |

These figures are references for the comparison, not clinical results (synthetic data). The
merged pack (`validation/feasibility/stage2.py featureextraction plp_r plp_python`) reproduced
them exactly with **its native-R side only**: the OMOPBridge side was deliberately not run on
macOS, where it would only repeat the known JVM crash. Reference values for the Linux comparison:

| Step | Native R (merged pack, macOS, 2026-12-08) |
|---|---|
| featureextraction | rows 4,844; subjects 1,844; covariates 54; checksum 1588759300.62197 |
| plp_r | population 3,151; AUROC test 0.601123772349534, CV 0.581550506516301; prediction sum 625.164067226056 |
| plp_python | population 3,151; AUROC test 0.573784940820952, CV 0.504165111875838; prediction sum 622.294593587665 |

## Environment requirements (Linux)
| Requirement | Notes |
|---|---|
| R 4.5 with a compiler toolchain, or a binary repository such as P3M | CRAN serves sources on Linux |
| JDK (Temurin 21), `JAVA_HOME` set per process | no system Java configuration needed beyond what rJava's install requires |
| R packages (`stage2_install.py`) | jsonlite, duckdb, rJava, SqlRender, DatabaseConnector, ParallelLogger, Cyclops, FeatureExtraction, PatientLevelPrediction, reticulate; plus the stage-1 packages (`stage1_install.py`) |
| Python | the project venv with rpy2; scikit-learn for `plp_python` (`RETICULATE_PYTHON` pointing at it) |
| Data | the checksummed GiBleed DuckDB file used by stage 2 |

## Procedure on Linux
1. **Environment.**
   - Install R 4.5, a JDK (Temurin 21) and the project venv on Linux.
   - Run `validation/feasibility/stage1_install.py`, then `stage2_install.py`, into the
     feasibility Environment.
   - Record the commit, R, Java and package versions.
2. **Loading compatibility.** Use the generic probe; it contains no package-specific code:
   ```bash
   omopbridge doctor --environment feasibility --not-isolated --package rJava --smoke "rJava::.jinit()"
   omopbridge doctor --environment feasibility --not-isolated --package DatabaseConnector
   omopbridge doctor --environment feasibility --not-isolated --package FeatureExtraction
   omopbridge doctor --environment feasibility --not-isolated --package PatientLevelPrediction
   omopbridge doctor --environment feasibility --not-isolated --package reticulate --smoke "reticulate::py_eval('40+2')"
   ```
   Expected classifications: ok, error, crashed (with signal), timeout or shutdown_hang.
3. **Equivalence.**
   - Run `python validation/feasibility/stage2.py rjava sql featureextraction plp_r plp_python`.
   - Each step runs in a disposable subprocess, through OMOPBridge and in native R, on its
     own copy of GiBleed.
   - Compare:
     - for rJava and SqlRender: exact equality;
     - for FeatureExtraction: covariate rows, subjects and covariates exactly;
     - for PatientLevelPrediction: the same seeds, the same split and predictions within
       floating-point tolerance.
4. **reticulate shutdown.**
   - Record whether `python -c "import omopbridge ...; reticulate::py_eval(...)"` exits
     cleanly, with plain rpy2 as the control.
   - A clean exit closes S2-2 for Linux only.

## Acceptance
| Outcome | Conclusion |
|---|---|
| All steps equal native R; clean exit | Java-based OHDSI packages and reticulate validated **on Linux** for the scripted workflows; macOS arm64 remains a documented limitation |
| JVM still crashes on Linux | upstream rpy2/JVM embedding limitation on both platforms; decide on native-R worker processes (Phase 10) |
| reticulate still hangs | document; any shutdown workaround is a separate, approved change |

Evidence (logs, crash reports and version records) goes outside the repository, with
`SHA256SUMS`, as for stage 2.
