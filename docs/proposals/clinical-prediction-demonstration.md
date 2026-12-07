# Proposal: end-to-end clinical prediction demonstration

Status: **proposal (2026-12-07), not started.** Starts after Phase 5G.1 is accepted and the
analytical feasibility study (master plan §20 "Implementation sequence", step 6) has run.
Principles: master plan §8a. No production functionality is added for this demonstration
unless the feasibility study identifies a generic gap (Phase 9).

## Goal
Show, on synthetic OMOP data, a complete prediction study driven from Python:
- R packages do the cohort, outcome and feature work inside the database;
- the analytical dataset is persisted in the write schema;
- an established R model and a comparable Python model are trained on the *same*
  dataset definition;
- predictive performance, overhead, memory and reproducibility are compared against
  a native-R run of the same R steps.

## Workflow and current feasibility (existing functionality only)

| Step | Proposed tools | Feasible today? | Evidence / gap |
|---|---|---|---|
| 1. Target cohort | CDMConnector, CohortConstructor or `generateConceptCohortSet` | **Yes** | concept cohorts verified in the 5B tests and the cohort benchmarks (DuckDB) |
| 2. Outcome cohort(s) and time-at-risk | the same cohort tools; PatientProfiles intersections | **Yes** | PatientProfiles benchmark (11 result sets exact) |
| 3. Patient-level features | PatientProfiles (demographics, intersections), or FeatureExtraction | **Partly** | PatientProfiles: yes, in the database. FeatureExtraction: not installed; needs DatabaseConnector and **Java (absent)** |
| 4. Persist the analytical dataset in the write schema | `dplyr.compute(..., temporary=False)` / `CDMConnector` helpers | **Yes (DuckDB)** | `compute()` into the write schema verified in `test_omop_5b.py`; PostgreSQL not validated |
| 5. Established R model | PatientLevelPrediction, or tidymodels/mlr3 (logistic regression, gradient boosting) | **Not yet** | PLP, tidymodels and mlr3 not installed; whether their model objects survive as `RObject` handles is unverified (feasibility study) |
| 6. Comparable Python model | scikit-learn / XGBoost / PyTorch on the persisted dataset | **Partly** | retrieval works (`collect().to_pandas()`), whole table only: about 35k rows/s, R and pandas copies in memory; **no batched retrieval**. Python ML libraries are optional and not part of OMOPBridge |
| 7. Evaluation: AUC, calibration, overhead, memory, reproducibility | R (PLP/yardstick) and Python (scikit-learn metrics); the Phase 5E performance framework; native-R equivalence harness | **Partly** | performance and equivalence frameworks exist; prediction-metric comparison not built |

**Can be built today without new production code:**
- steps 1, 2 and 4;
- step 3 with PatientProfiles;
- step 6 with whole-table retrieval on small data (GiBleed, synthetic 100k).

**Needs the feasibility study first:**
- step 5 (R modelling packages: installation in an isolated Environment, object
  preservation);
- FeatureExtraction-based features.

**Likely generic gaps (to confirm, then Phase 9):**
- batched or chunked retrieval of database tables for large ML datasets;
- efficient retrieval of sparse covariates (FeatureExtraction/Andromeda);
- possibly a size estimate before a transfer.

## Design rules for consistency between the R and Python models
- One dataset definition, persisted once in the write schema. Both models read that
  table. The Python side retrieves it explicitly; the R side uses it in place.
- The same train/test split, materialised as a column in the database table with a
  recorded seed, not re-drawn in each language.
- The same outcome definition, time-at-risk and feature set, documented in a manifest
  (dataset SHA, row counts, split counts).
- Native-R reference: run steps 1–5 with `Rscript` and compare the persisted dataset
  and the R model outputs exactly, under the Phase 5C equivalence rules.

## Measurements
- **Predictive:** AUC with bootstrap CIs, calibration (slope and intercept), Brier score,
  for both models.
- **Computational:** wall time per step, conversion and retrieval throughput, peak RSS
  (Phase 5E framework, fresh processes, interleaved and on mains power).
- **Reproducibility:** repeated runs give identical datasets and R model outputs;
  Python model variance is reported with fixed seeds.

## Data and environment
- **Data:** synthetic only (GiBleed, omock synthetic 100k and 1M); DuckDB first,
  PostgreSQL after step 5 of the implementation sequence.
- **Environment:** packages in an isolated OMOPBridge Environment (binary installs), with
  Java and libtorch only if the feasibility study needs them (approval required).

## Blockers
- No Java runtime (DatabaseConnector, hence FeatureExtraction/PLP).
- The R modelling packages are not installed.
- No container runtime (for PostgreSQL).
- Batched retrieval does not exist.
- Valid performance measurement needs mains power and an open lid.
