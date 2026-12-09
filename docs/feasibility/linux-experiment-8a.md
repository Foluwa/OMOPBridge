# Workstation experiment 8a: Java-based OHDSI packages and reticulate on Linux

Status: **executed on Linux (GitHub Actions, 2026-12-09)**, result below. The macOS arm64
limitations in `analytical-feasibility-stage2.md` still apply on macOS.

## Result (Linux, GitHub-hosted `ubuntu-24.04`, run 10, commit `d2694cd`)
Run: https://github.com/Foluwa/OMOPBridge/actions/runs/48294956312 (evidence artifact
`experiment-8a-evidence`: doctor probes, per-step OMOPBridge and native-R records, environment).

**Environment:**
- R 4.6.2, Temurin 21.0.13.1, Python 3.12.16, rpy2 3.6.9, scikit-learn 1.9.1;
- rJava 1.0-18, SqlRender 1.20.0, DatabaseConnector 8.0.0, duckdb 2.0.1, FeatureExtraction
  3.15.0, PatientLevelPrediction 6.7.1, Cyclops 3.7.1, reticulate 1.47.0, CDMConnector
  2.9.0 (Linux binaries);
- GiBleed from `CDMConnector::eunomiaDir`. Both sides of a run read identical copies;
  the file is rebuilt per run, so its SHA-256 differs between runs (recorded each time).

| Stage | Through OMOPBridge vs native R on the same runner |
|---|---|
| 1 · Embedded R startup | **pass** |
| 2 · rJava, JVM initialisation | **pass, equal**: Java 21.0.13.1, amd64, `addExact(2, 40)` = 42; the isolated `.jinit()` probe passes (about 1 s) |
| 3 · SqlRender, DatabaseConnector | **pass, equal**: identical PostgreSQL and SQL Server translations; 2,694 persons; first ids 1, 2, 3 |
| 4 · reticulate | **fail: shutdown hang.** It loads and evaluates Python, but the process cannot exit (an exit finalizer does not return). It is the same upstream rpy2/reticulate interaction as on macOS, where plain rpy2 hangs too |
| 5 · FeatureExtraction | **pass, equal**: 4,844 covariate rows, 1,844 subjects, 54 covariates; checksum equal within jsonlite's 15 digits |
| 6 · PatientLevelPrediction, R model (Cyclops lasso, `threads = 1`) | **pass, equal**: population 3,151; AUROC test 0.601123772349534, train 0.617175947040369, CV 0.581313832801249; prediction sum 625.122549547117 |
| 7 · PatientLevelPrediction, Python classifier (scikit-learn tree via reticulate) | **fail.** Native R finishes (AUROC test 0.573784940820952, identical to the macOS reference). Through OMOPBridge, no result within 600 s: training does not complete with reticulate inside rpy2-embedded R. The cause (interpreter lock or thread interaction) is not established |

**Conclusions:**
- **Supported on Linux:** Java-based OHDSI packages work through OMOPBridge's embedded R,
  with results equal to native R, once `LD_LIBRARY_PATH` includes R's `etc/ldpaths` value
  (see the README). This covers rJava, SqlRender, DatabaseConnector, FeatureExtraction and
  PatientLevelPrediction's R models. The macOS arm64 JVM crash is platform-specific.
- **Not supported, in embedded R on Linux or macOS:** reticulate-based workflows. These are
  PatientLevelPrediction's Python classifiers and anything else that drives Python through
  reticulate. Run them in native R, or call the Python libraries directly from Python
  (see the clinical prediction demonstration).
- **Reproducibility note:** with Cyclops' default `threads = -1`, native R's own
  cross-validation AUROC varied between runs with the same seed (0.581315560346615 vs
  0.581313832801249). With `threads = 1` it is reproducible, and OMOPBridge equals native R.

**Workflow corrections made while running** (none in OMOPBridge's production code):
- R's `etc/ldpaths` appended to `LD_LIBRARY_PATH` (replacing it loaded the system's libpython);
- Linux binaries from Posit Package Manager;
- comparisons by value, with jsonlite precision and layouts handled;
- evidence kept when a side hangs;
- honest gating (`pipefail`, `always() &&`).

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
