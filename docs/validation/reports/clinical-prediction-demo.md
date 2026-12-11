# End-to-end clinical prediction demonstration

Date: 2026-12-08. **Synthetic data only** (GiBleed). No production code was added for this
demonstration; it uses only functionality already validated. It is **not** a replication of
PatientLevelPrediction. FeatureExtraction and PatientLevelPrediction remain pending Linux
validation (workstation experiment 8a; see `docs/feasibility/analytical-feasibility-stage2.md`).

- **Code:** `validation/demos/clinical_prediction.py`.
- **Test:** `tests/test_clinical_prediction_demo.py`, parametrised over DuckDB and, when
  `OMOPBRIDGE_POSTGRES_URL` is set, a disposable PostgreSQL 17.12.
- **Notebook:** `examples/10_clinical_prediction.ipynb` (DuckDB).

## What this does and does not show
- **Computational equivalence, not clinical predictive validity.** The demo shows that running
  the R ecosystem through OMOPBridge, and handing the same data to Python, gives the same
  numbers as native R: cohorts, features, coefficients and AUC. It says nothing about whether
  the model is clinically useful. The data are synthetic. Four features and one train/test
  split are used. There is no calibration, external validation, sample-size reasoning or
  TRIPOD-style reporting. The AUC of about 0.58 is a check value, not a finding.
- **Batched retrieval, not incremental training.** The Python side reads the analytical
  table in DBI batches with a stable nullable schema, which bounds each transfer. The batches
  are then **concatenated** and the model is fitted once, in memory, on the full training
  set. Nothing is trained incrementally (no `partial_fit`, no out-of-core learning), and
  the Python process holds the whole dataset during fitting.

## Study
| Item | Definition |
|---|---|
| Target | first exposure to celecoxib (concept 1118084), followed to the end of observation |
| Outcome | gastrointestinal haemorrhage (concept 192671), flag in days 1–365 after index |
| Features | age, male sex, prior observation (years), count of condition records in days −365 to −1 |
| Split | deterministic: `subject_id %% 5 == 0` is the test set |
| Models | logistic regression, unpenalised: tidymodels (`logistic_reg`, glm engine), mlr3 (`classif.log_reg`), scikit-learn (`LogisticRegression(penalty=None)`) |

## What runs where
| Step | Where | How |
|---|---|---|
| Cohorts | database | CDMConnector `generateConceptCohortSet` |
| Features and label | database (lazy until `compute()`, verified) | PatientProfiles `addDemographics`, `addTableIntersectCount`, `addCohortIntersectFlag`; dplyr through `RObject.pipe` and `r.expr` |
| Analytical dataset | persisted once in the write schema | `compute(name = "prediction_data", temporary = FALSE)` |
| R models | R | an R function called from Python (tidymodels and yardstick); R6 methods called from Python (mlr3) |
| Python model | Python | DBI `dbSendQuery`/`dbFetch` batches → `to_pandas(nullable=True)` → scikit-learn |

## Results (OMOPBridge compared with a fresh native-R process)
| Measure | OMOPBridge | Native R |
|---|---|---|
| Train / test / events | 1,422 / 378 / 355 | identical |
| Coefficients (tidymodels) | max difference from native `glm` 4.7e-15 | — |
| Coefficients (scikit-learn) | max difference from native `glm` 4.5e-13 | — |
| Test AUC | yardstick 0.580977; mlr3 and scikit-learn 0.581000 | yardstick 0.580977 |
| DBI batches into Python | 4, stable nullable schema | — |
| PostgreSQL 17.12 | same counts and coefficients; AUCs within the tie bound | — |

Run time is about 9 seconds end to end on DuckDB, with a peak RSS of about 520 MB on a
MacBook (not a benchmark).

**AUC differences** come only from **tied predictions**: test-set outcome and non-outcome
pairs with the same predicted risk. Implementations count these ties differently. The test
computes the largest possible effect of ties (0.00028 here) and requires every AUC to be
within it of native R. The predictions themselves agree.

**The test's acceptance criteria:**
- identical counts;
- coefficients within 1e-8 of native R;
- AUC within the tie bound;
- the pipeline still lazy before `compute()`;
- a stable batch schema.

## Notes
- **numpy warnings (preserved, not suppressed).** During the scikit-learn fit, numpy reports
  `divide by zero`, `overflow` and `invalid value encountered in matmul`. They are
  reproduced **independently of OMOPBridge, R and scikit-learn** by
  `validation/demos/numpy_matmul_warnings.py`: a product of finite random arrays. That
  script's output on 2026-12-08, macOS 27.2.1 arm64:
  - numpy 2.0.2, BLAS `accelerate`;
  - inputs and result finite;
  - all three warnings raised.

  So they are spurious floating-point flags from numpy's Accelerate build. They are not
  OMOPBridge or data problems, and the coefficients still match native R to 4.5e-13. The
  demo and the test leave them visible. The notebook prints their message text without
  file paths. The `lbfgs` solver triggers them too and is less precise (1e-6), so the demo
  uses `newton-cg`.
- **Prior observation is in years,** so all features are on comparable scales.
- **scikit-learn 1.6.1** is a demonstration dependency installed in the development
  environment. It is not in `pyproject.toml`.
- The PostgreSQL run copies the GiBleed CDM into temporary schemas (`omb_demo_cdm`,
  `omb_demo_analysis`), which are dropped afterwards.
