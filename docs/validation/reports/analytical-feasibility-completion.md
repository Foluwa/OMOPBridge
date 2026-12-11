# Analytical feasibility: completion (incremental learning, sparse matrices, Linux pack)

Date: 2026-12-08. **No production code was changed for these experiments.** The demonstrations
are in `validation/demos/`. Evidence (results, with `SHA256SUMS`) is outside the repository
in `../OMOPBridge-evidence/analytical-feasibility-20261208/`. Synthetic data only (GiBleed).
AUC values check the pipelines; they are not clinical findings, and differences between them
are not evidence that one approach is better.

Already demonstrated earlier, and not repeated here:
- forecast, fable/tsibble, tidymodels, mlr3/mlr3db and Andromeda (stage 1);
- callable R functions and R6 methods, and R objects in list columns (G1/G2);
- database-native clinical feature preparation and the clinical prediction demo with R and
  Python models;
- PostgreSQL batch retrieval and stable nullable pandas schemas.

## 1. Incremental model training (`validation/demos/incremental_learning.py`)
The clinical prediction demo retrieves DBI batches and then **concatenates** them. This demo
trains **incrementally**, so Python never holds more than one batch:

1. Features (age, sex, prior observation in years, prior conditions) are built in the database
   with CDMConnector and PatientProfiles and persisted once. The table is then replicated K
   times **in SQL** to grow the dataset.
2. Pass 1 streams the training batches to compute means and scales. One in ten
   prior-condition counts is deliberately missing; missing values are counted, not filled.
3. Pass 2 streams them again: impute each missing value with the pass-1 mean, standardise,
   then `SGDClassifier(loss="log_loss").partial_fit`. The feature order is fixed, the batch
   order is reproducible (`ORDER BY k, subject_id`) and the seed is fixed.
4. Test batches are scored one at a time; only the scores are kept.
5. The demo drops its schemas and closes the connection, then checks that none are left.

Batch size 500; each size runs in a fresh process.

| Engine | K | Rows | Training batches | Most rows held | Batch size in memory | Stable nullable schema | Missing imputed | AUC (incremental) | AUC (full-batch reference) | Peak RSS |
|---|---|---|---|---|---|---|---|---|---|---|
| DuckDB | 1 | 1,800 | 3 | 500 | 0.018 MB | yes | 180 | 0.5743 | 0.5809 | 489 MB |
| DuckDB | 20 | 36,000 | 57 | 500 | 0.018 MB | yes | 3,600 | 0.5666 | – | 444 MB |
| DuckDB | 100 | 180,000 | 285 | 500 | 0.018 MB | yes | 18,000 | 0.5617 | – | 479 MB |
| PostgreSQL 17.12 | 1 | 1,800 | 3 | 500 | 0.018 MB | yes | 180 | 0.5744 | 0.5809 | 510 MB |
| PostgreSQL 17.12 | 20 | 36,000 | 57 | 500 | 0.018 MB | yes | 3,600 | 0.5666 | – | 505 MB |
| PostgreSQL 17.12 | 100 | 180,000 | 285 | 500 | 0.018 MB | yes | 18,000 | 0.5617 | – | 466 MB |

- **Memory:** client memory stays flat while the data grow 100-fold; peak RSS is dominated by
  R and the loaded packages. **Tested scope only:** up to 180,000 rows, four features and a
  500-row batch, on one Mac (DuckDB in-process, PostgreSQL in a local container). This shows
  that batches are not accumulated. It is not a general scalability claim. Wider tables,
  other estimators, server-side query cost and network transfer were not measured.
- **Cleanup:** both engines report 0 leftover schemas and a closed connection.
- **Full-batch reference (K=1 only):** concatenated batches, fitted once. It is the contrast,
  not the method.
- **Scope:** this is a feasibility demonstration using an existing estimator's `partial_fit`.
  It is not an OMOPBridge ML framework, and scikit-learn is not an OMOPBridge dependency.

## 2. Sparse matrices (`validation/demos/sparse_roundtrip.py`)
A `dgCMatrix` already *is* compressed sparse column storage, so existing functionality is
enough:
- **R to Python:** `methods.slot(m, "i"/"p"/"x"/"Dim")` gives NumPy arrays, which become
  `scipy.sparse.csc_matrix((x, i, p), shape=Dim)`.
- **Python to R:** `Matrix.sparseMatrix(i=..., p=..., x=..., dims=...)`.

Results for 100,000 × 2,000 at density 0.0005:
- 100,000 non-zeros; every (row, column, value) triplet identical;
- R's `identical()` is TRUE for the round-tripped matrix;
- peak RSS 282 MB, against 1.5 GB if the matrix were dense;
- column sums differ by at most 1e-14 (R accumulates in extended precision), which is not a
  data difference.

**Validated scope:** numeric `dgCMatrix`. Other classes (triplet or row storage, logical or
pattern matrices, dimnames) need their own slots or an `as(m, "CsparseMatrix")` coercion in R
first. **No sparse conversion layer** is added: no interoperability gap was demonstrated.

## 3. Linux experiment 8a (prepared, not executed)
`docs/feasibility/linux-experiment-8a.md`: stage 2 extended with FeatureExtraction and
PatientLevelPrediction (an R lasso model and a scikit-learn tree via reticulate), plus the
environment requirements and acceptance criteria. Native-R references were produced on macOS.
The OMOPBridge side waits for Linux, and nothing is claimed validated until it runs there and
equals native R.

## Status
| Item | Implementation | Validation |
|---|---|---|
| Incremental training from database batches | demonstrated (DuckDB, PostgreSQL) | done on macOS |
| Sparse matrix exchange | existing functionality, documented | done (numeric dgCMatrix) |
| Java-based OHDSI packages, reticulate through OMOPBridge | pack prepared; native references done | **outstanding: Linux workstation** |
| FeatureExtraction / PatientLevelPrediction through OMOPBridge | pack prepared | **outstanding: Linux workstation** (blocked on macOS by the JVM crash) |
