# ADR 0013 — Support boundaries: Java-based packages and reticulate in embedded R

Status: accepted (Phase 9 closeout, 2026-12-10). Evidence:
[`docs/feasibility/analytical-feasibility-stage2.md`](../validation/reports/analytical-feasibility-stage2.md)
(macOS arm64) and [`docs/feasibility/linux-experiment-8a.md`](../validation/reports/linux-experiment-8a.md)
(Linux).

## Context
Some OHDSI packages need a Java virtual machine (through rJava: SqlRender,
DatabaseConnector, FeatureExtraction, PatientLevelPrediction, CohortDiagnostics). Others
drive Python through reticulate (for example PatientLevelPrediction's Python classifiers).
Both put a second language runtime inside the R that OMOPBridge embeds through rpy2. Both
were tested against native R in disposable processes.

## Findings, stated only for the tested configurations

| Configuration | Java-based packages through embedded R | reticulate through embedded R |
|---|---|---|
| **Linux:** GitHub-hosted `ubuntu-24.04`, R 4.6.2, Temurin 21.0.13.1, Python 3.12.16, rpy2 3.6.9 (experiment 8a, run 48294956312, commit `d2694cd`) | **work, equal to native R:** rJava 1.0-18 (JVM start), SqlRender 1.20.0, DatabaseConnector 8.0.0, FeatureExtraction 3.15.0 (4,844 covariate rows), PatientLevelPrediction 6.7.1 R model (Cyclops lasso, `threads = 1`; identical AUROC). This needs `LD_LIBRARY_PATH` to include R's `etc/ldpaths` value (README) | **not usable:** loads and evaluates Python, but the process hangs at exit; PatientLevelPrediction's scikit-learn classifier gave no result within 600 s (native R finished) |
| **macOS arm64:** the development machine, Temurin 21.0.13.1 (aarch64), rpy2 3.6.9 (stage 2, 2026-12-07; the R version is not recorded in that study's manifest) | **not usable:** the JVM crashes at start (SIGBUS in `CodeHeap::allocate`). Plain rpy2 without OMOPBridge crashes identically; native R does not | **not usable:** the process hangs at exit in `R_RunExitFinalizers` (plain rpy2 hangs identically) |

Neither limitation is an OMOPBridge defect: both reproduce with plain rpy2 and no
OMOPBridge code.

## Decision
- **Java-based packages are supported through embedded R on Linux** within the tested
  configuration above. Other distributions, R or Java versions are expected to behave
  similarly but are not claimed until tested.
- **On macOS arm64, Java-based packages are not supported through embedded R.** The
  documented alternative is native R in a separate process (`Rscript`) with the
  Environment's library, writing results to files that Python then reads. CohortDiagnostics
  (notebook 11, `validation/demos/cohortdiagnostics_results.R`) is the worked example. No
  rpy2 or JVM patching.
- **reticulate-based workflows are unsupported** in embedded R on both tested platforms.
  The guidance: use the Python model directly in Python (for example scikit-learn, as in
  the clinical prediction demonstration), or run the native R workflow with `Rscript`.
  OMOPBridge does not investigate reticulate further without a separate decision.
- **Process isolation does not change these findings.** An isolated R session (ADR 0014)
  runs the same rpy2-embedded R in another process, so the same limits apply there.
- These boundaries are re-tested only when a new platform or version is claimed.

## Phase 9 closeout
Phase 9 is closed within its agreed scope. Delivered: R modelling, forecasting (forecast,
fable, tsibble), tidymodels and mlr3, database-backed workflows, Andromeda, batched
retrieval and PostgreSQL streaming, stable nullable schemas, write-schema materialisation,
safe `r.expr` binding, `RObject.pipe`, clinical prediction with R and Python models,
FeatureExtraction and the PatientLevelPrediction R model on Linux, sparse matrix exchange
and the incremental-learning demonstration.

Conditional future work, not open items:
- **Arrow:** only if controlled measurements show a conversion bottleneck. Any support would
  be optional, evidence-based, and pass the conversion contract.
- **Out-of-core or incremental training infrastructure:** only when a concrete workflow
  shows the demonstrated pattern (batched retrieval with an incremental Python model) is
  insufficient.
- **FeatureExtraction covariates to SciPy:** an optional Linux demonstration, not missing
  functionality. The building blocks (FeatureExtraction on Linux, sparse matrix
  conversion) are validated separately.
