# Phase 5 execution plan: scientific fidelity, OMOP validation and scalability

Status (updated 2026-12-05):

| Subphase | State |
|---|---|
| 5A, 5B, 5D | implemented and verified (2026-12-04), including the IncidencePrevalence reference benchmark |
| 5C | **implemented and verified** (2026-12-04/05): nine analytical package benchmarks against native R, a strict spec validator, and the examples restructured into eight notebooks plus two Quarto reports; see the 5C record |
| 5E | **implemented** (2026-12-05): performance and scalability framework, and the first runs from GiBleed to 1M on the 16 GB development machine; see "5E: Scalability and performance". 10M is configured but optional (needs a larger machine). |
| 5F | **implemented** (2026-12-05): run manifests with package provenance, a validation lockfile, credential hygiene tests, validation levels per package, and a reproduction guide; see the 5F record |
| 5G | **5G.1 implemented, awaiting review** (backend contract and rpy2 isolation, `RObject.native`; ADR 0011, `docs/audits/phase5g1-implementation-report.md`). **5G.1 committed (`13f879c`); 5G.2 (bulk conversion) implemented, awaiting review** (`docs/audits/phase5g2-implementation-report.md`). Proposal: `docs/phase5g-backend-abstraction-proposal.md`; pre-5G remediation: `docs/audits/pre-phase5g-remediation.md` |
| PostgreSQL | not validated (no disposable server supplied) |
| Phase 6 | not started |

The principle throughout: OMOPBridge runs the original R packages. It does not
reimplement them. Native R (`Rscript`, same R, libraries, data and settings) is the
reference. Equivalence is shown by comparison, never assumed. The universal core stays
OMOP-free; OMOP work lives in tests, validation harnesses and docs.

## Baseline (verified before 5A)

| Suite | Result |
|---|---|
| Original regression (test_universal, test_core, test_conversion) | 43 passed |
| Offline, full | 73 passed, 10 skipped |
| With `OMOPBRIDGE_NETWORK_TESTS=1` | 81 passed, 2 skipped |

**Reconciliation of the Phase 4 counts.** Both figures describe the same 83 tests:

- *Offline:* the 10 skips are 9 network-gated tests plus 1 toolchain skip (pak).
- *With the network enabled:* the 9 network tests run. 8 pass and 1 skips for the
  toolchain (compiled GitLab package). So 73 + 8 = 81 passed, and 1 + 1 = 2 skipped.

An earlier interim figure (79 passed / 72 passed) was taken before the CLI test and the
CRAN lock test were added.

## Environment facts that shape the plan

- **Hardware.** R 4.5.2 arm64, Python 3.9.6, rpy2 3.6.9 (ABI); macOS 27.2,
  10 cores, 16 GB RAM.
- **Installed OMOP packages.** All 12 target packages are installed in the user R
  library: omopgenerics 1.4.2, omock 0.7.0, CDMConnector 2.8.0, PatientProfiles 1.6.1,
  CodelistGenerator 4.1.0, CohortCharacteristics 1.1.3, IncidencePrevalence 1.2.1,
  CohortSurvival 1.2.1, DrugUtilisation 1.3.1, visOmopResults 1.5.1,
  OmopStudyBuilder 0.1.1. Also installed: duckdb 2.0.0.9000, RPostgres 1.4.10,
  DBI 1.3.0, dplyr 1.2.1, dbplyr 2.6.0, bit64 4.8.6. They are read, never modified.
  Pinned study environments (Phase 4 `lock`/`restore`) are used for equivalence runs
  that need a frozen package set.
- **GiBleed.** omock `mockCdmFromDataset("GiBleed")`, CDM 5.3, cached at
  `~/.omopbridge/data/mockDatasets/GiBleed.zip`,
  sha256 `ab5cf8a9b2981490d8ea922fea0092bb5a87ed8318081d560021467cc28ee6fe`.
  The person count is 2,694; it was verified against the data, and matches both the
  declared count and the number of unique `person_id`s.
- **Larger public datasets via omock.** synthea-*-10k (about 10.7k persons, about
  800 MB each), delphi-100k (99,523, 1.4 GB), synthea-covid19-200k (213,953,
  1.1 GB). There is no public omock dataset at 1M or 10M patients.
- **Blocker for PostgreSQL.** No PostgreSQL server or client binaries are installed,
  and installing system software needs your approval. The PostgreSQL tests will run
  against a disposable server given by `OMOPBRIDGE_POSTGRES_URL` (for example a
  throwaway Docker container you start). Without it they skip, with that reason.

## Test separation (markers, registered in pyproject.toml)

- **Offline (default):** no marker.
- **`network`:** downloads. Enabled by `OMOPBRIDGE_NETWORK_TESTS=1`.
- **`omop`:** needs the OMOP R packages and a cached or downloadable dataset. Skips
  with an explicit reason.
- **`database`:** DuckDB in-process; PostgreSQL via `OMOPBRIDGE_POSTGRES_URL`.
- **`equivalence`:** compares with native R. A failed comparison is a test failure,
  never a skip.
- **`performance`:** benchmarks. Never run by default; they are not correctness gates.

---

## 5A: OMOP objects and datasets (implemented)

**Reuses:**

- the universal loader;
- conversion (pandas, Date/POSIXct, integer64, NA);
- `RObject` handles, attributes and classes;
- Phase 4 metadata and provenance.

**Added generically, with no OMOP code:**

- `RObject.to_pandas()`: data frames, including tibbles and subclasses such as
  `omop_table`, `cohort_table` and `summarised_result`. It is the same as
  `to_python(converter="pandas")`.
- `RObject.is_lazy_table`.
- A guard that refuses to convert lazy (`tbl_lazy`) tables, pointing to an explicit
  `dplyr::collect`.

**Finding on `.to_python()`.** For a person table it returns `{column: list}`. That is
the documented default `native` converter (ADR 0002), not a defect. It is unchanged;
`to_pandas()` is the explicit tabular path. Converting a lazy table previously fell
through to a misleading error and now says to collect explicitly. Nothing is ever
collected implicitly.

**Acceptance, verified by `tests/test_omop_5a.py`** (6 tests, compared exactly with
native R):

- Dataset identity: omock version, CDM version and sha256 are recorded. The person
  count equals the declared number of individuals and the number of unique IDs (2,694).
- CDM reference: class vector, attributes, table names and order, and the cdm name.
- Table discovery: named and positional indexing; the row counts of every table.
- Observation periods: start and end dates, person ids, and total observed days.
- Missing values: NA counts in every person column.
- `birth_datetime`: compared as instants, so the result does not depend on the time
  zone.
- Cohort table (`omock::mockCohort`, seed 1): classes, attributes, membership
  (subject, cohort, start and end dates), settings, attrition and counts. The cohort
  is passed back into omopgenerics functions as a native handle.
- `summarised_result` (`summary(cdm)`): class, columns and every row. The run-date
  field is checked against today's date, not excluded.
- DuckDB (`CDMConnector::copyCdmTo`):
  - tables stay lazy through dplyr verbs;
  - `to_pandas` and pandas/numpy conversion refuse lazy tables;
  - counting happens in the database and only one row is collected;
  - integer64 `BIGINT` above 2^53 is exact and NA is preserved;
  - the connection is disconnected and invalid afterwards.

**Suite after 5A** (6 OMOP equivalence tests and 2 generic tests added; no existing
test changed):

| Run | Passed | Skipped |
|---|---|---|
| Original regression | 43 | 0 |
| Offline | 81 | 10 (9 network-gated, 1 toolchain) |
| With the network enabled | 89 | 2 (toolchain) |

**Observed and documented.** POSIXct columns without a `tzone` attribute are shown in
the session time zone, exactly as R does. Equivalence runs pin `TZ`.

---

## 5B: Database integration

**Reuses:**

- 5A fixtures;
- `is_lazy_table` and the guard;
- the native-handle preservation of connections (DBI S4) and lazy tables;
- `redact` for connection strings.

**Plan:**

1. In-memory CDM (omock local), DuckDB (temporary file and `:memory:`), and PostgreSQL
   (disposable schema created and dropped per test session, via
   `OMOPBRIDGE_POSTGRES_URL` only).
2. Lifecycle checks:
   - connections and CDM references across several package calls;
   - `cdmDisconnect`, and `DBI::dbIsValid` afterwards;
   - a connection used after disconnect gives an informative `RExecutionError`;
   - transactions with `dbWithTransaction` and rollback on error;
   - SQL errors keep the R message and class.
3. No-collection evidence: compare `dbplyr::sql_render`/`show_query` output and the
   collected row counts. Assert the size of the result that crosses into Python (rows
   and columns), not just that the call succeeded.
4. Cohort generation in the database (`CDMConnector::generateConceptCohortSet`). The
   cohort table stays lazy, and its attributes are readable without collecting.

**Acceptance:**

- DuckDB fully green.
- PostgreSQL green when a URL is provided; otherwise an explicit skip, and the run is
  reported as *not validated*.
- No credentials in reports or logs.

**Blocker:** a PostgreSQL server (see above).

### 5B record (verified 2026-12-04)

**Implemented:**

- `tests/r/db_workflow.R`: the native R reference.
- `tests/test_omop_5b.py`: the OMOPBridge side, lazy-execution evidence, lifecycle,
  errors and transactions.
- `tests/equivalence.py`: the canonical encoding and comparator, which keeps evidence
  on failure. The method is described in ADR 0009.
- One generic core change: R function proxies can be passed as arguments to R
  functions.

**DuckDB, validated: equivalence across 23 result sets, compared exactly.**

| Area | Result sets |
|---|---|
| CDM from a connection | CDM class; table discovery; person-table classes |
| Person table | count (integer64); all 2,694 IDs; column types |
| Database-side computation | NA counts per column; observation periods by gender (join and aggregate); demographic counts (filter, mutate, count) |
| Rendered SQL | identical after schema normalisation |
| Permanent tables | `compute` table persisted in the write schema |
| Concept cohort (`generateConceptCohortSet`) | classes; membership and dates (2,279 records); counts; attrition; settings; persisted cohort tables |
| `summary(cdm)` | the summarised result |
| integer64 | `BIGINT` 9007199254740993 and NULL, exact |
| Transactions | rolled-back insert absent |
| Write schema | list of tables |
| Lifecycle | the connection is invalid after `cdmDisconnect` |

**Additional DuckDB checks:**

- Database errors keep R's message (`RExecutionError.r_message`).
- A failed transaction can be rolled back, and a commit persists.
- Temporary tables disappear and permanent tables persist across connections.
- Using a connection after it is closed raises an R error.

**Lazy execution evidence:**

- The table behind a lazy query was dropped. Afterwards, class and attribute
  inspection, `repr`, the conversion guards, Phase 4 metadata and SQL rendering all
  still worked, and only the explicit `collect` failed. So none of those operations
  ran a query.
- The rendered SQL contains `WHERE` and `GROUP BY`.
- A 1,000,000-row table grouped in DuckDB transferred 5 rows into Python.

**Upstream finding (identical in native R).** omopgenerics' `arrange.cdm_table` uses
`dbplyr::window_order()`, so `arrange()` on lazy CDM tables emits no `ORDER BY`, and
collected row order is undefined. This is recorded by a test and handled by
full-content sorting (ADR 0009). Users who need ordered output should sort after
`collect()`.

**Upstream incompatibility (native R).** duckdb 2.0.0.9000's `tbl()` rejects
`dbplyr::in_schema()`. Both sides use `DBI::Id(schema=, table=)`.

**PostgreSQL: not validated.** The test exists and runs the same workflow, but
`OMOPBRIDGE_POSTGRES_URL` was not set and no system software was installed. When run,
it uses unique `omb_*` schemas that are dropped afterwards, and credentials go only
through libpq `PG*` variables. Instructions are in the README.

**Suite after 5B:**

| Run | Passed | Skipped |
|---|---|---|
| Original regression | 43 | 0 |
| Offline | 87 | 11 |
| With the network enabled | 95 | 3 |

- *Offline skips:* 9 network-gated, 1 toolchain, 1 PostgreSQL not configured.
- *Network-enabled skips:* 2 toolchain, 1 PostgreSQL not configured.

### Quarto benchmark milestone

A mixed-language Quarto report (`examples/benchmark.qmd`; knitr and reticulate, with
OMOPBridge and rpy2 in ABI mode) ran in RStudio on GiBleed. It showed:

- R and Python executing in one document, with original omock functions run through
  OMOPBridge;
- matching person counts and unique patient counts (2,694);
- conversion to pandas, Python results shared with R, and native ggplot output.

Quarto is the official human-readable benchmark report. Phase 5B added a "Database-backed
workflow (DuckDB)" section: each side gets its own DuckDB, with native and OMOPBridge
chunks, side-by-side checks, the generated SQL, the lazy-until-collect check and
illustrative single-run timings. Its six checks feed the report's consolidated
validation summary, and all pass (rendered 2026-12-04 with RStudio's bundled Quarto).

The report is for demonstration. Formal timing and memory benchmarks (5E) run native R
and OMOPBridge in separate processes with repeated runs. No claim of superior
performance is made from single runs. OMOPy's comparison report
(fastomop/omopy `docs/comparison.md`) is the presentation reference; OMOPy is not a
dependency.

### Dataset management

- **Cache.** The cache is `~/.omopbridge/data`, configurable with
  `OMOPBRIDGE_OMOP_DATA`. It is used as omock's `OMOP_DATA_FOLDER`. Large datasets are
  downloaded only when a benchmark asks for them explicitly.
- **GiBleed.** CDM 5.3, 6.75 MB zip, sha256 `ab5cf8a9…28ee6fe`.

  | Table | Records |
  |---|---|
  | person | 2,694 |
  | observation_period | 5,343 |
  | condition_occurrence | 65,332 |
  | drug_exposure | 67,707 |
  | measurement | 44,053 |
  | procedure_occurrence | 37,409 |
  | visit_occurrence | 1,037 |
  | observation | 1,477 |
  | condition_era | 65,719 |
  | drug_era | 52,508 |

- **5E priority:**

  | Order | Dataset | Persons | Download |
  |---|---|---|---|
  | 1 | GiBleed | 2,694 | 6.75 MB |
  | 2 | `synthea-*-10k` | about 10.7k | about 800 MB |
  | 3 | `delphi-100k` | 99,523 | 1.4 GB |
  | 4 | `synthea-covid19-200k` | 213,953 | 1.1 GB |
  | 5 | generated in R | 1M | resources permitting |
  | 6 | generated in R | 10M | future stress test |

  The 1M and 10M datasets would be generated with original R tools (omock, or ID
  re-keying in DuckDB SQL); there is no Python generator. Each run records its
  dataset ID, checksum, record counts and database file size.

### Exploratory milestone: IncidencePrevalence in Jupyter (user-run)

These calls all ran interactively through OMOPBridge:

- dynamic import of IncidencePrevalence, base, dplyr, omopgenerics and ggplot2;
- `mockIncidencePrevalence(sampleSize=10000, outPre=0.3, seed=42)` (DuckDB);
- six denominator cohorts: ages 0–64 and 65–150; Male, Female and Both;
  2008-01-01 to 2018-12-31; 180 days of prior observation;
- annual incidence with `repeatedEvents=False` and `completeDatabaseIntervals=True`,
  giving a 742 × 13 result;
- pandas conversion;
- native `plotIncidence`, with the ggplot object preserved and `ggplot2.ggsave` output
  shown in Jupyter.

An initial `.to_pandas()` error disappeared after a kernel restart. It was most likely
stale modules from before `to_pandas` existed.

This was an interoperability milestone, not a scientific result. Prevalence was not
checked, and the plots are not compared (Phase 6). The 5D benchmark below is the
formal comparison. Its native R run independently reproduces 742 × 13, but the shape
is reported, not used as the expected value.

### 5D record (verified 2026-12-04)

**Framework.** `validation/` is research infrastructure at the repository root, not
part of `omopbridge`. It contains:

- `compare.py`: canonical tables, tolerances, ordered and multiset comparison,
  statuses;
- `bridge.py` and `R/omb_validation.R`: identical encoders for the two sides;
- `datasets.py`: pinned checksums and verification;
- `runner.py`: independent processes, reports and kept evidence;
- `status.json`: areas explicitly not validated;
- `benchmarks/<name>/{spec.json, reference.R, bridge.py}`.

The 5B comparison code (`tests/equivalence.py`) was absorbed into the framework and
retired; the 5B workflow now uses the shared encoders and comparator. The method is
in ADR 0009 (extended). How to add a benchmark is in `validation/README.md`, with a
PatientProfiles template that was run as written.

**IncidencePrevalence reference benchmark: EXACT, 19 of 19 result sets.**

- Each side generated `mockIncidencePrevalence(10000, 0.3, seed 42)` independently in
  its own DuckDB. TZ was UTC and the locale C.
- Inputs were compared before results: person and observation_period (10,000 each),
  outcome (3,000).
- Results:

  | Result set | Rows |
  |---|---|
  | Denominator members | 1,396 |
  | Denominator settings | 6 |
  | Denominator counts | 6 |
  | Denominator attrition | 52 |
  | Outcome members | 3,000 |
  | Outcome counts | 1 |
  | Incidence classes | 5 |
  | Incidence summarised result | 742 × 13 |
  | Incidence settings | 12 |
  | Incidence estimates (`asIncidenceResult`) | 66 |
  | Point prevalence summarised result | 610 |
  | Point prevalence settings | 12 |
  | Point prevalence estimates | 66 |
  | Period prevalence summarised result | 610 |
  | Period prevalence settings | 12 |
  | Period prevalence estimates | 66 |

- The incidence estimates cover outcome counts, person-days, person-years, rates and
  95% confidence limits. The prevalence estimates cover denominator and outcome
  counts, prevalence and 95% confidence limits.
- Every float matched bit for bit (maximum absolute difference 0) under the declared
  rtol 1e-12 and atol 0.
- Timing: about 8 s for native R and about 11 s for OMOPBridge per single run in
  separate processes, including start-up. This is illustrative only.

**Negative tests:**

- On synthetic tables: 11 corruption types × ordered and unordered, plus structural,
  class, integer64 and metadata changes. All are detected.
- On the real IncidencePrevalence outputs, 12 corruptions are each detected in
  exactly the corrupted result:
  - a missing patient, an additional patient;
  - a changed cohort start date, a changed cohort end date;
  - a changed outcome count, a changed rate (×(1+1e-9)), a changed confidence limit;
  - a duplicated row, a changed NA, a changed settings field;
  - a changed prevalence, a changed class.
- Reordered rows pass, and float noise of 2e-13 relative passes as `equivalent`.

**Encoder bug found and fixed.** R's `formatC` padded double vectors to a common width.
Values still compared equal, because they are parsed first, but the stored encoding
was wrong. It is now `sprintf("%.17g")`, and an encoder-agreement test guards it.

**Dataset integrity.** GiBleed is pinned (sha256 and size) and verified before every
OMOP test. The hash is cached and keyed by size and mtime; `OMOPBRIDGE_DATASET_VERIFY=always`
re-hashes. Missing or modified data fails and is never re-downloaded implicitly. A
one-byte corruption is detected.

**Reports.**

- `examples/validation-report.qmd` is the formal report. It reads the framework's
  JSON: coverage, the explicitly not-validated areas, the specification, data
  provenance, per-result status and differences, environments and labelled timing,
  and reproduction steps.
- `examples/benchmark.qmd` stays the interactive demonstration.

**Policy for generated report artefacts (recommended, not applied).**
`examples/benchmark.html`, `examples/benchmark.rmarkdown` and `examples/benchmark_files/`
are generated by rendering. Recommendations:

1. Render to an output directory outside the source tree (`quarto render ...
   --output-dir`), or add these to `examples/.gitignore`: `*.html`, `*.rmarkdown`,
   `*_files/`.
2. Publish formal reports as release or CI artefacts, regenerated from a recorded
   `validation-results/` run, rather than committing them.
3. Delete the current generated files only with your approval: `benchmark.rmarkdown`
   is an intermediate a completed render normally removes.

`examples/.gitignore` (created by Quarto: `/.quarto/`, `**/*.quarto_ipynb`) is
appropriate to keep.

**Readiness for 5C.** A package benchmark is a folder of three files and a short test,
with no Python bridge code. The next packages are PatientProfiles, CodelistGenerator,
CohortCharacteristics, CohortSurvival, DrugUtilisation and visOmopResults, then
OmopStudyBuilder.

## 5C: Analytical package validation

The order is the one given:

1. omopgenerics
2. omock
3. DBI
4. CDMConnector
5. PatientProfiles
6. CodelistGenerator
7. CohortCharacteristics
8. IncidencePrevalence
9. CohortSurvival
10. DrugUtilisation
11. visOmopResults
12. OmopStudyBuilder

**For each package:**

1. Phase 4 `export_metadata` is snapshotted and stored with the validation report.
   Workflows use argument names from the installed signatures and fail loudly if
   they are missing; no assumption carries across versions.
2. One representative workflow is written once in R. The same R source is executed
   natively and through OMOPBridge (the R code runs through `r.eval`, or call by call
   through the proxies). The two R objects are compared with the 5D comparator.
3. The validation level is reported per package:
   - `imported`: loads, and metadata extracted;
   - `executed`: workflow runs through OMOPBridge;
   - `equivalent`: compared with native R on GiBleed, with no unexplained
     differences;
   - `equivalent@scale`: also equivalent at larger scales.
   Import is never reported as validation.

**Workflows:**

- **CodelistGenerator:** `getCandidateCodes` / `getDescendants` (concept set
  generation).
- **CDMConnector:** `generateConceptCohortSet` (cohorts, membership, attrition).
- **PatientProfiles:** `addDemographics` (enrichment).
- **CohortCharacteristics:** `summariseCharacteristics`.
- **IncidencePrevalence:** `generateDenominatorCohortSet`, `estimateIncidence`,
  `estimatePointPrevalence`.
- **CohortSurvival:** `estimateSingleEventSurvival`.
- **DrugUtilisation:** `generateDrugUtilisationCohortSet`,
  `summariseDrugUtilisation`.
- **visOmopResults:** `visOmopTable` / `tidy` (output schema only; rendering is
  Phase 6).
- **OmopStudyBuilder:** import, metadata and one documented entry point. The level
  depends on what is executable offline.

**Blockers:**

- Some functions may need vocabulary content GiBleed lacks. These are recorded per
  package as "not executable on GiBleed", not as failures.
- OmopStudyBuilder's scope needs investigation first.

### 5C record (verified 2026-12-04)

Nine packages were validated with the 5D framework (`validation/benchmarks/<name>`).
Native R and OMOPBridge each ran in a fresh process and built their own database;
the comparison followed ADR 0009. IncidencePrevalence stays in the regression suite.
The *functions* column counts the functions compared against native R; *untested*
counts the functions listed in `spec.json` with a reason.

| Benchmark | Version | Dataset / fixture | Functions | Result sets | Exact | Equiv. | Not validated | Untested |
|---|---|---|---|---|---|---|---|---|
| patient_profiles | 1.6.1 | GiBleed, concept cohorts | 9 | 11 | 11 | 0 | 0 | 10 |
| codelist_generator | 4.1.0 | mockVocabRef (database) + GiBleed | 14 | 26 | 26 | 0 | 0 | 10 |
| cohort_characteristics | 1.1.3 | GiBleed | 8 | 18 | 16 | 2 | 0 | 5 |
| cohort_survival | 1.2.1 | mockMGUS2cdm, `set.seed(20261204)` | 7 | 16 | 16 | 0 | 0 | 6 |
| drug_utilisation | 1.3.1 | mockDrugUtilisation(1000), seed 123 | 12 | 23 | 22 | 1 | 0 | 7 |
| omop_sketch | 1.1.1 | GiBleed + missing-concept fixture | 20 | 51 | 48 | 1 | 2 | 7 |
| vis_omop_results | 1.5.1 | mockSummarisedResult | 18 | 20 | 20 | 0 | 0 | 5 |
| treatment_patterns | 3.1.2 | GiBleed, concept cohorts | 5 | 23 | 21 | 1 | 1 | 6 |
| omop_study_builder | 0.1.1 | initStudy in a temp dir | 2 | 3 | 3 | 0 | 0 | 3 |

No result failed. Every "equivalent" result differs only in floating-point
summation order: at most 4.4e-14 relative, within rtol 1e-12. Native R shows the
same variation between its own runs (`reference_repeats: 2`). Every benchmark
records its input tables, and all inputs are exact.

**Full comparisons and comparisons after exclusions.** Three result sets (each
exact) are compared after documented column exclusions (`scope: partial`):

- TreatmentPatterns `treatment_history` and `treatment_history_final`, without
  `personId` (a surrogate assigned in row order) and `sortOrder` (a row-order
  tie-breaker, `eventStartDate + eventEndDate*row_number()/n()*1e-6`).
- TreatmentPatterns `attrition`, without its wall-clock `time_stamp`.

The same TreatmentPatterns histories are also compared in full, keyed by the CDM
`subject_id` (`subject_id_origin` from `targetCohorts`), with nothing excluded.
`person_map_check` shows the mapping is one-to-one: 2,686 persons, 2,686 subjects.
The `*_sequences` results compare each subject's chronological event sequence, ordered
by `eventSeq`: 2,655 subjects, exact. Pathways, counts by sex and counts by year are
exact. So excluding `sortOrder` hides no difference in sequences or pathways.

**Not validated, reviewed individually:**

- OmopSketch `concept_display_missing_standard` and `..._missing_source` on
  unmodified GiBleed are empty in native R. Of 65,332 condition records, none has a
  concept 0 or NA. The non-empty case is validated with a fixture (every 10th standard
  concept and every 7th source concept set to 0): 77 and 79 rows, both exact.
- TreatmentPatterns `counts_age`. Five independent native R runs (single-threaded
  DuckDB) all differed from one another: 86–90 rows, 62–69 row differences. Every
  other result was identical across the five runs. The cause is in TreatmentPatterns
  `countAge`: `slice(which.min(indexYear))` per person, where 2,555 of 2,655 persons
  have several rows in their first index year with different ages, so the row
  chosen depends on row order. Its input (`treatmentHistoryFinal_by_subject`, with
  age and indexYear) is exact.

**Upstream non-reproducibility does not mask OMOPBridge discrepancies**
(`compare.apply_native_reproducibility`). For a result that fails both
OMOPBridge-vs-R and R-vs-R, the columns native R reproduces are still compared, and
a difference there keeps the result `failed`. If native R also changes which rows
exist, the stable columns are compared as sets of distinct rows, because row counts
are not reproducible. All differences are kept. The network suite showed why this is
needed: two native runs once agreed on `counts_age` row counts by chance (88 and 88),
and the earlier rule misreported OMOPBridge's 87 rows. The rule was fixed, and the run
is reproduced in `tests/test_phase5c_framework.py`.

**Discrepancies found and their origins:**

| Discrepancy | Origin | Fix |
|---|---|---|
| Dates before 1677 overflowed pandas (DrugUtilisation mock) | OMOPBridge conversion | `datetime64[s]` outside the ns range (core, with tests) |
| "R callback write-console:" prefix on every R message | OMOPBridge console | messages forwarded verbatim (`OMOPBRIDGE_R_CONSOLE`) |
| Empty Date vector recorded as numeric | validation encoder (R) | AsIs removed without unclassing |
| Named double column (`quantile`) collapsed to one value | validation encoder (Python) | names removed before the NaN mask |
| `analysis_id` integer vs double | benchmark script (Python `1` vs R `1`) | `1.0` |
| `check_names` kwarg mangled OmopSketch columns | benchmark script | `**{"check.names": False}` |
| `observation_period_id` unseeded `sample()` in `mockMGUS2cdm` | native-R nondeterminism | `set.seed` on both sides |
| OmopSketch `tableTrend` row order, CohortCharacteristics sd last digits | native-R nondeterminism | unordered comparison / tolerance (R-vs-R evidence) |
| TreatmentPatterns `personId`, `sortOrder`, `counts_age`, `time_stamp` | native-R nondeterminism | stable-key representation, exclusions with reasons, `not_validated` |

**Strict spec validation** (approved for Phase 5C): `validation/spec.py` checks every
`spec.json` before either side runs (see ADR 0009). All ten benchmark specs pass.
`tests/test_spec_validation.py` covers the valid case and every rejection rule.

**Empty-result policy applied to the 5B workflow test:** `person_types`
(`head(person, 0)`, a schema-only result) is now declared `expected_empty`.
Before Phase 5C it passed silently as an empty comparison.

**Exploratory milestone:** the exploratory OmopSketch notebook (since consolidated into
`examples/03_database_characterisation.ipynb`; the original was removed and never committed) ran OmopSketch
interactively through OMOPBridge. It is not validation evidence by itself; its
functions count as validated only through `benchmarks/omop_sketch`.

**Limitations:**

- DuckDB only; PostgreSQL is not validated.
- No CIRCE cohorts: CirceR needs Java.
- Plots, widgets and gt tables are compared by class and data, not visually.
- OmopStudyBuilder functions that need Docker, GitHub or renv are not run.
- Scales beyond GiBleed and the mocks are Phase 5E.

## 5D: Scientific equivalence framework

A reusable harness, kept outside the universal core: `omopbridge/validation/` or
`benchmarks/`, decided at implementation. It depends on core APIs only.

**Running each side:**

- **Native side:** `Rscript` runs `workflow.R` and saves each output with
  `saveRDS`, plus a JSON digest.
- **Bridge side:** a Python process runs the same `workflow.R` steps through
  OMOPBridge and saves the outputs with `saveRDS` from the returned R handles. Both
  sides are compared *in R* on the RDS files, so the comparison does not depend on
  Python conversion. Python-converted frames are also compared, to validate
  conversion.
- **Independence:** each side gets its own copy of the database (a fresh DuckDB file
  from the same source with the same checksum). Both sides use the same lockfile
  environment (Phase 4), seed, RNG kind, TZ, locale and `options()` that are
  relevant.

**Comparison rules, fixed before the runs:**

- **Exact:**
  - identifiers, counts, dates, categories and concept IDs;
  - column names and types;
  - class vectors and meaningful attributes (settings, attrition);
  - NA positions.
- **Row order:** rows are sorted by declared keys before comparing. Duplicates and
  missing or extra rows are reported, never deduplicated.
- **Floating point:** compared with `|a−b| ≤ atol + rtol·|b|`. Both sides run the
  same R code on the same machine, so bit-identical results are expected. The default
  tolerance is `rtol = 1e-12, atol = 0`, which allows only summation-order differences
  from parallel database aggregation. Any larger tolerance must be justified per
  metric in the workflow's spec, before evaluation. Estimates, confidence intervals,
  survival probabilities and person-time use these rules.
- **Results:** any unexplained difference fails the test. Both outputs and a diff
  report (JSON and Markdown) are kept under `validation-results/<run-id>/`.
- **Caveat in every report:** computational equivalence says nothing about the
  clinical or methodological correctness of the original analysis.

## 5E: Scalability and performance

### Implementation plan (2026-12-05)

**Location.** All Phase 5E code lives outside the production library:

| File | Purpose |
|---|---|
| `validation/performance.py` | the runner (`python -m validation.performance`) and statistics |
| `validation/perf_recorder.py` | timers and output recorder for the OMOPBridge side |
| `validation/R/omb_perf.R` | timers and output recorder for the native R side |
| `validation/perf/generate.R` | dataset generation |
| `validation/perf/perf.json` | configuration, checked by the strict validator |
| `validation/perf/workflows/<name>/{reference.R, bridge.py}` | the workflows |

`omopbridge/` is not modified.

**Datasets.** Built once, cached outside the repository (`OMOPBRIDGE_PERF_DATA`), and
never downloaded:

| Name | Persons | Source |
|---|---|---|
| `gibleed` | 2,694 | omock GiBleed, copied to DuckDB |
| `synth_10k`, `synth_100k`, `synth_1m` | as named | omock generators with fixed seeds, in chunks with re-keyed IDs |
| `synth_10m` | 10M | configured, off by default (requirements below) |

Each dataset has a manifest recording:
- generator, parameters and seed per chunk;
- R, omock and duckdb versions;
- rows per table and an order-independent DuckDB content hash per table;
- file size and sha256;
- generation time;
- the concepts the workflows use. These are chosen by a fixed rule, the most frequent
  drug and condition concepts, so no hand-picking.

**Workflows.** Native R and OMOPBridge make the same calls:

| Workflow | Steps |
|---|---|
| `cohorts` | CDMConnector concept cohorts and counts; a lazy SQL build, database `compute`, collect and convert |
| `patient_profiles` | PatientProfiles demographics and intersections, computed in the database, then collected and converted |
| `cohort_characteristics` | `summariseCharacteristics` |
| `incidence_prevalence` | denominators, then yearly incidence |
| `cohort_survival` | single-event survival |
| `omop_sketch` | snapshot (light) and clinical records (heavier) |
| `interop` | per-call overhead, and R↔pandas conversion of a patient-level table |

**Measurements per fresh process:**
- process wall time and peak RSS, both from `os.wait4`, the same method for both sides;
- in-process phases: runtime start, package loading, connection, and each analytical
  step repeated W times (iteration 1 = first call in a cold process, 2..W = warm
  session);
- collection, plus conversion on the OMOPBridge side.

Startup is the process wall time minus the in-process time.

**Controls:**
- repetitions in fresh processes, alternating which side runs first;
- the same dataset file, copied fresh before every run, outside the timing;
- DuckDB threads fixed in the configuration and set identically on both sides;
- `TZ`, locale and seeds fixed.

The OS page cache is warm, because the copy reads the file. **Cold-cache runs are not
claimed**: purging the cache needs admin rights, and is not done.

**Equivalence gate.** The first run on each side records the workflow's outputs.
These are compared with `validation.compare` under the existing rules. A workflow
whose outputs are not equivalent is reported as "performance not interpretable".

**Statistics:**
- per metric: n, median, IQR, min/max and CV;
- OMOPBridge minus native R: the median difference with a seeded bootstrap 95%
  interval;
- a difference is called a difference only if its interval excludes 0.

No "faster" or "slower" claims are made beyond what that interval shows.

**Reporting:**
- `validation-results/performance/<run>/{config, raw, report}.json` and `report.md`;
- a new section in `examples/validation-report.qmd`, separating scientific
  equivalence, interoperability overhead, database time, conversion, scalability and
  limitations.

**Tests:**
- unit tests for statistics, manifests, config validation, memory measurement and the
  equivalence gate;
- a small end-to-end run on GiBleed in the regression suite.

**10M patients.** The estimates below are extrapolated from measurements on
2026-12-05 (omock spends about 31 s on drugs and 20 s on measurements per 100k
persons; the DuckDB file is about 7 MB per 100k):
- about 60M rows and a 0.7–1 GB DuckDB file;
- about 1.5 h of chunked generation;
- about 20 GB of free disk;
- 32 GB RAM recommended (64 GB comfortable). Patient-level collection holds millions
  of rows in R, plus a pandas copy on the OMOPBridge side;
- 8+ cores and several hours of benchmark time.

On this machine (16 GB), 10M is configured but off by default.

**Out of scope:** PostgreSQL (no disposable server), cold OS cache, and the roadmap
items (item assignment, operators, callable closures, Shiny).

**Additions (2026-12-05, review feedback):**
- **Record density.** Every report shows clinical records per person, overall and per
  table. GiBleed has 80.6; the synthetic datasets have 4.05 (0.5 conditions, 1.55 drug
  exposures, 2 measurements). Scalability is read across the synthetic sizes, which
  share one density. At this density, 10M persons is about 40M clinical rows plus 20M
  person and observation-period rows.
- **Density as a future dimension.** An optional `records_per_person` per dataset
  (omock `recordPerson` for conditions, drugs and measurements) varies density
  independently of population. It is validated and passed to `generate.R`, but no
  enabled dataset uses it yet.
- **Consistency across repetitions.** After the timed work, every repetition
  fingerprints its outputs. The runner checks that all repetitions of a side match
  the first (`repetition_consistency` in the report). Runs recorded before this
  feature say "not recorded".
- **Startup separated from other unmeasured overhead:**
  - `process.startup_seconds`: spawn to the first measured instruction;
  - `process.shutdown_seconds`: results written to exit;
  - `process.unaccounted_in_process_seconds`: in-process time outside the timed phases
    and steps.

  Earlier runs, which can't separate these, report the combined
  `process.outside_measured_seconds`.
- **Transferable datasets.** `--import-dataset <name>.duckdb` copies a dataset
  generated elsewhere into the cache, but only if its sha256 matches the manifest.
  `--verify-datasets` re-checks the cache. The same data can then be used on several
  machines without regeneration.

### 5E record (verified 2026-12-05)

**Run `20261205T101327`** (`validation-results/performance/`), on the 16 GB macOS arm64
development machine (M4, 10 cores). The run took 51 minutes.
- **Datasets:** GiBleed, synth_10k, synth_100k and synth_1m.
- **Workflows:** 7.
- **Repetitions:** 5 fresh processes per side, or 3 for 1M; 3 iterations per process.
- **DuckDB:** 4 threads.
- **Cache:** the OS page cache was warm. No cold-cache claim is made.

**1. Scientific equivalence (the gate).** All 28 dataset × workflow results passed:
25 exact, and 3 equivalent (`cohort_characteristics`, floating-point summation order,
as in 5C). So all timings are interpretable. A separate verification run (scratch
folder, 3 repetitions) confirmed that every repetition was consistent on both sides.

**2. Analytical and database time.** The same R code runs on both sides, and step times
agree closely. Most warm-step differences are within ±3%, with intervals including 0.
- **Fixed overhead on very short steps.** For example, `cohort_count` (about 4 ms) is
  0.8–2 ms slower through OMOPBridge. That's a few calls at about 0.8 ms each,
  constant across data sizes.
- **One unexplained difference.** At 1M, `estimate_incidence` was 14% *faster*
  through OMOPBridge, with an interval excluding 0, from only n = 3 per side. The
  same R code runs on both sides, so this is attributed to system variation (order,
  thermal state, caches), not to OMOPBridge. It's reported, not claimed. Larger
  repetitions are needed.

**3. Interoperability overhead:**
- Per call: **0.79 ms** (1,000 trivial calls: 0.79–0.80 s against 0.1 ms in native R),
  flat across sizes.
- Starting embedded R (`runtime_init`): about 0.8–1.0 s.
- Package loading and connecting: +0.02–0.13 s each.
- Peak memory: **+18 to +185 MB**, from the Python interpreter, pandas and NumPy, and,
  at 1M, the pandas copy of the person table (819 MB vs 634 MB).

**4. Collection and conversion:**
- `collect` is essentially the same on both sides.
- **Conversion to pandas is OMOPBridge's main scalability cost.** For the person table
  (18 columns): 0.09 s at 2.7k rows, 2.9 s at 100k rows and **29 s at 1M rows**, about
  34,000 rows/s. Scaling is linear (log-log slope 0.99).
- Conversion from pandas: 6.7 s at 1M rows.
- Summarised results convert in 0.01–1.7 s (66k rows for CohortSurvival).

This is a known target: the bulk paths in the 5G proposal, and a future conversion
optimisation that must not change any conversion result.

**5. Scalability.** Read within one record density only. GiBleed has 80.6 records per
person and the synthetic data 4.05, so GiBleed is excluded from the slopes.
- Across 10k → 1M at 4 records per person, the database-side workflows scale strongly
  sub-linearly: incidence slope 0.15–0.18, `generate_concept_cohorts` about 0.02.
  DuckDB's fixed costs dominate at this density.
- Peak RSS slope: 0.19–0.27.
- Higher densities, and 10M patients, are future runs (`records_per_person`;
  `docs/reproducing.md` §7).

**Fixed during 5E:**
- The report recorded the configured rather than the actual repetitions (fixed).
- Scalability slopes mixed GiBleed with the synthetic datasets (fixed: slopes are now
  computed within one density group; `--refresh-report` recomputes derived sections
  without touching `raw.json`).
- Additions after review: record density, consistency across repetitions,
  startup/shutdown/unaccounted overhead split, and dataset transfer with checksum
  verification. The main run predates the overhead split, so it reports the combined
  `process.outside_measured_seconds`.

**Limitations:**
- one machine;
- warm OS cache;
- synthetic, sparse data;
- DuckDB only;
- 3–5 processes per side, so borderline differences aren't conclusions;
- 10M not run here (needs about 32 GB RAM).

## 5F: Reproducibility, reports and documentation

**Run manifest** (JSON) for every validation or benchmark run:

- R, Python and OMOPBridge versions, and the OMOPBridge git commit;
- the Phase 4 lockfile or package provenance;
- dataset IDs and checksums;
- database backend versions;
- analytical parameters, seeds and RNG kind;
- TZ and locale;
- hardware and operating system;
- benchmark configuration;
- results.

Credentials are scrubbed with `redact`/`_scrub`.

**Outputs:**

- a machine-readable report, and a Markdown summary per run;
- a README section and an ADR 0009 (validation methodology and tolerances);
- a plan record.

A "how to reproduce" guide covers a fresh checkout: restore the lockfile, fetch the
datasets by checksum, then run the markers.

**Acceptance for Phase 5 as a whole:**

- The 43 original regression tests and the Phase 4 suite stay green.
- Each package has a reported validation level.
- No claim covers an untested package, workflow or scale.

### 5F record (verified 2026-12-05)

**Run manifests:**
- Every validation and performance run records R, Python, OMOPBridge and rpy2
  versions, and the git commit.
- **New:** per-package provenance (repository, remote type and commit, library with
  the home folder shown as `~`) on both sides (`omb_provenance` in R, `_provenance` in
  `validation/bridge.py`).
- Datasets and checksums (pinned sha256; performance manifests with content hashes).
- DuckDB version and threads.
- Parameters, seeds, RNG kind, TZ and locale.
- Host and operating system.
- The validated configuration.

**Lockfile.** `validation/validation.lock.json` locks the 112 R packages used by
`validation/` (Phase 4 `lock`, all provenance verified; duckdb from r-universe). It is
restorable into an isolated library with `omopbridge restore`.

**Credential hygiene:**
- Every validation and performance report is passed through `redact()` when written.
- `tests/test_reproducibility.py` checks the lockfile's coverage and provenance, report
  scrubbing, `~` in provenance paths, and that committed notebooks, specs,
  configuration, docs and READMEs contain no credentials, tokens or home paths. The
  only allowed exception is the documented local disposable Docker URL.

**Validation level per package** (in `validation-report.qmd`, derived from results):

| Level | Packages |
|---|---|
| `equivalent@scale` (equivalent outputs up to 1M persons) | PatientProfiles, CohortCharacteristics, IncidencePrevalence, CohortSurvival, OmopSketch |
| `equivalent` | CodelistGenerator, DrugUtilisation, TreatmentPatterns (1 reviewed not-validated result), visOmopResults, OmopStudyBuilder |
| supporting, with equivalent outputs in performance workflows up to 1M | CDMConnector, omopgenerics, dplyr |
| supporting only | omock, DBI, duckdb, Andromeda, jsonlite |

No level covers untested functions; each benchmark lists them.

**Reproduction guide:** `docs/reproducing.md` (fresh checkout → environment →
restore lockfile → datasets by checksum → suites, benchmarks, performance → report).

**Phase 5 acceptance:**
- The original 43 and the Phase 4 suites stay green.
- Each package has a reported validation level.
- No claim covers an untested package, workflow or scale:
  - PostgreSQL is not validated;
  - 10M is not run;
  - visual output is not validated;
  - the limitations are listed in `validation/status.json` and the report.


## 5G (proposed): Backend abstraction and dependency isolation

**Status: approved (2026-12-05), not started.** Prerequisites: 5E and 5F complete,
benchmark evidence preserved, and a clean Git checkpoint. The full audit, architecture, migration plan, risks,
scope and acceptance criteria are in
[`phase5g-backend-abstraction-proposal.md`](phase5g-backend-abstraction-proposal.md).

Summary:

**Audit.**
- rpy2 is imported only in `runtime.py`, lazily. The other modules reach it through
  `Runtime.ri`/`Runtime.ro`: about 60 sites in `conversion.py` and about 20 in
  `package.py`, `objects.py` and `introspection.py`.
- The 29 internal R helpers, the error and warning protocol, lazy database execution,
  environments, lockfiles and compatibility are already backend-neutral.
- The rpy2-specific surface is narrow: vector constructors and NA sentinels,
  type/name introspection and raw buffers, the converter context, console callbacks,
  embedded-R detection, and the public `RObject.rpy2`.

**Proposal.**
- `backend.py`: a standard-library `Protocol` covering only the capabilities used
  today (lifecycle, evaluate/member/call, session, construction, introspection,
  console, native escape hatch).
- `_rpy2_backend.py`: the existing rpy2 code, moved; the only module that imports
  rpy2.
- The conversion policy, `RObject`, metadata, the lock and fork guard, and the R
  helpers stay OMOPBridge-owned.
- No registries, plugins or new dependencies. rpy2 remains the default and only
  backend.

**Limits.**
- Embedding semantics (one R per process, the fork guard) are inherent to embedding R.
- Bulk conversion paths must remain primitives of the contract.
- `RObject.rpy2` stays as public API.

**Acceptance.**
- An AST-enforced isolation test.
- An unchanged public API.
- Unchanged suite counts.
- All 10 validation benchmarks with unchanged statuses.
- No distinguishable performance regression, measured with `validation.performance`
  (95% interval includes 0, or a regression of at most 2%).

## Dependencies between subphases

- 5A comes first and is done.
- 5B needs 5A.
- 5D needs 5A, and should land before most of 5C so that 5C uses one comparator.
- 5C needs 5B (CDMConnector on DuckDB) and 5D.
- 5E needs 5D (equivalence at scale) and 5B.
- 5F runs across all of them and is finalised last.
- 5G (proposed) follows 5F and comes before Phase 6. It reuses 5C/5D (equivalence)
  and 5E (performance) as its acceptance evidence.

## Future generic interoperability improvements

These three gaps came up while writing the example notebooks (2026-12-05). They are
recorded here and **not implemented**: the examples use the explicit workarounds.
Each must be solved generically, through R's own semantics and existing rpy2
capabilities, never with package-specific wrappers. Each needs regression tests and
native-R equivalence checks.

1. **Python-style item assignment on R objects** (`cdm["x"] = value` for R's
   `cdm$x <- value` / `cdm[["x"]] <- value`).
   - *Today:* `RObject` has no `__setitem__`. The workaround is
     `cdm = base["[[<-"](cdm, "x", value)`, used by the DrugUtilisation benchmark.
     R's `$<-` can't be called this way, because its name argument is
     non-standard-evaluated.
   - *Generic approach:* map `obj[key] = value` to R's replacement generic `[[<-`
     (or `[<-` for slices). R's own S3/S4 dispatch then applies; for example,
     `[[<-.cdm_reference` validates and attaches cohort tables. R has copy-on-modify
     semantics, so the assignment must rebind the Python handle to the returned R
     object rather than mutate in place. The interaction with handles shared
     elsewhere needs a decision.
   - *Evidence:* `utils::methods("[[<-")` lists package methods (data.frame,
     integer64, factor, ...). rpy2's own vector objects already support item
     assignment.
2. **Operator overloading for compatible R objects** (`plot + layer`, `a == b`,
   `x * 2`).
   - *Today:* `RObject` defines no arithmetic or comparison operators, so
     `ggplot + geom_point()` raises `TypeError`. The workaround is
     `base["+"](plot, layer)`. Plain vectors are converted to Python values, so their
     operators are Python's, not R's.
   - *Generic approach:* implement Python's binary operators on `RObject` by calling
     the corresponding R function from `base`. R's `Ops` group generic then does the
     dispatch, for example `+.gg` for ggplot2 or `+.Date`.
   - *Decisions needed:* reflected operators (`2 * x`), comparison results, `==`
     against Python's identity semantics and hashing, and in-place operators.
3. **Callable R function objects** (`f = r.eval("function(x) x + 1"); f(1)`).
   - *Today:* R closures returned by `r.eval` arrive as `RObject`, which is not
     callable, although the underlying rpy2 object is (`f.rpy2(5)` returns 6).
   - *Generic approach:* return closures, builtins and specials as the same callable
     type that package exports use (`RFunction`). Calls then get the same argument
     conversion, NA and error handling, `RWarning`s and `invoke(convert=...)`
     options. Closures passed back from packages (for example, plot functions in
     lists) would benefit too.

**Acceptance for each:**
- regression tests showing R and OMOPBridge give identical results through the new
  syntax and the explicit form;
- no package-specific code;
- the README's "names and arguments" section updated;
- the example notebooks switched from the workaround to the new syntax in the phase
  that implements it.
