# Scientific validation

The subject of evaluation is **OMOPBridge itself**: whether researchers can use the original R ecosystem
from Python with unchanged results, reliably, reproducibly and with acceptable overhead. The OMOP analyses
used are vehicles for that question; they establish no clinical or epidemiological findings.

## Kinds of evidence

Kept separate, because they show different things:

| Kind | Shows | Where |
|---|---|---|
| Regression tests | the package behaves as specified | `tests/` (`python -m pytest`) |
| Equivalence benchmarks | OMOPBridge gives the same results as native R for specific analyses | `validation/benchmarks/`, this page |
| Conversion contract | every conversion between R and Python, case by case | [conversion-compatibility.md](conversion-compatibility.md) |
| Platform and CI runs | the above on Linux and macOS | [ci-validation.md](ci-validation.md) |
| Installation tests | a researcher can install and start it (GitHub, Colab, clean Linux) | [roadmap.md](../roadmap.md), reports |
| Demonstrations | how it is used | the notebooks and `examples/benchmark.qmd` (not formal evidence) |
| Exploratory timings | rough costs, for orientation | benchmark reports (`timing`, single runs) |
| Formal performance evaluation | overhead and scaling, with a fixed method | [ADR 0010](../decisions/0010-performance-methodology.md); larger runs [deferred](workstation-validation.md) |

## Method

[ADR 0009](../decisions/0009-equivalence-methodology.md) defines it. In short:

- **Two independent sides.** Native R runs the analysis as an R script in its own `Rscript` process; the
  same calls run through OMOPBridge's Python interface in another process. Each builds its own database
  from the same dataset, with the same R, packages, parameters, seeds, time zone and locale.
- **Datasets** are fixed by SHA-256 (`validation/datasets.py`) and verified before every run; they are
  never downloaded implicitly. Inputs are also compared (`input_*` results).
- **Comparison** uses one encoding on both sides (exact 64-bit integers, dates, timestamps as epoch
  seconds, NA). Identifiers, counts, dates, strings and column classes must match exactly. Decimal numbers
  may differ by `rtol = 1e-12`; any larger tolerance needs a written justification in the benchmark's
  `spec.json`. Columns excluded from comparison are listed with their reason.
- **Outcomes:** *exact*, *equivalent* (only decimals differ, within tolerance), *failed*, or *not
  validated*. A run that native R cannot reproduce with itself is recorded as such.
- **Environments** are reproducible: `validation/validation.lock.json` locks the R packages, and every
  run records the versions, provenance, dataset checksum and Git revision it used.

## Status

Eleven OMOP packages are compared with native R on DuckDB, with selected workflows on PostgreSQL 17:
CodelistGenerator, CohortCharacteristics, CohortConstructor, CohortSurvival, DrugUtilisation,
IncidencePrevalence, OmopSketch, OmopStudyBuilder, PatientProfiles, TreatmentPatterns, visOmopResults.
Selected functions per package are tested, not every function; each `spec.json` lists the untested ones.
What has **not** been validated is listed in [status.json](../../validation/status.json). Results from
these benchmarks are not a claim that every analysis gives the same answer.

The latest results and their history are in `validation-results/` (not in Git); `make validate-report`
shows them. Each run keeps its full report; seven historical failed runs (4-8 December 2026, since
corrected) keep their raw outputs as evidence.

## Reproducing

[reproducing.md](reproducing.md) starts from a fresh checkout. In short:

```bash
make validate BENCHMARKS="cohort_constructor"   # or all with `make validate`
make validate-report
```

Known limits on reproducibility: duckdb 2.0.0.9000 came from r-universe, which may not keep old builds;
historical timings depend on the machine and cannot be repeated exactly; TreatmentPatterns' `counts_age`
is not reproducible even between native R runs; Java-based packages need Linux.

## Reports

Individual reports in [reports/](reports/), each with its own revisions, environments and conclusions:

| Area | Reports |
|---|---|
| Audits before backend abstraction | [pre-phase5g-audit](reports/pre-phase5g-audit.md), [pre-phase5g-remediation](reports/pre-phase5g-remediation.md) |
| Backend and bulk conversion | [phase5g1-implementation-report](reports/phase5g1-implementation-report.md), [phase5g2-implementation-report](reports/phase5g2-implementation-report.md) |
| Databases | [postgresql-validation](reports/postgresql-validation.md), [pythonic-analytics-report](reports/pythonic-analytics-report.md) |
| Packages and installation | [package-health-audit](reports/package-health-audit.md) |
| Analytical feasibility, Java, reticulate | [stage 1](reports/analytical-feasibility-stage1.md), [stage 2](reports/analytical-feasibility-stage2.md), [completion](reports/analytical-feasibility-completion.md), [Linux experiment 8a](reports/linux-experiment-8a.md), [clinical prediction](reports/clinical-prediction-demo.md) |
| Output files and Shiny | [phase 6](reports/phase6-visualisation-artefacts.md), [phases 7-8](reports/phase7-8-shiny-acceptance.md) |
| Independent R sessions | [feasibility](reports/phase10-rsession-feasibility.md), [acceptance](reports/phase10-rsession-acceptance.md) |
| Errors from `r.eval` | [r-eval-condition-capture](reports/r-eval-condition-capture.md) |
