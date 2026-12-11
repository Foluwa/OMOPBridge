# OMOPBridge validation framework

This is research infrastructure for showing that executing the original R packages
through OMOPBridge gives the same results as native R. It is not part of the
`omopbridge` package, has no package-specific Python bridge code, and contains no
analytical logic. Methodology: [ADR 0009](../docs/decisions/0009-equivalence-methodology.md).

```
validation/
  spec.py           strict spec.json validation (unknown/duplicate keys, types, reasons)
  compare.py        canonical tables, tolerances, ordered and unordered comparison, statuses
  bridge.py         OMOPBridge-side encoder (Recorder) for bridge.py scripts
  R/omb_validation.R native-R encoder (omb_params, omb_record, omb_write)
  datasets.py       pinned checksums and cache verification (never downloads)
  runner.py         runs both sides in fresh processes, compares, writes reports
  status.json       areas explicitly NOT validated, shown in every report
  benchmarks/<name>/{spec.json, reference.R, bridge.py}
```

## Run

```bash
python -m validation.runner incidence_prevalence     # or no argument: all benchmarks (RPY2_CFFI_MODE: see the main README)
quarto render examples/validation-report.qmd --output-dir /tmp/omb-report
```

Every run writes `validation-results/<benchmark>/<run-id>/`, with these files:

- `params.json`;
- `reference.json` and `bridge.json` (both outputs, always kept);
- `reference.log` and `bridge.log` (redacted);
- `report.json` (machine-readable);
- `report.md`.

`latest.json` points to the newest run.

## How it works

The runner gives both sides the same parameters, `TZ`, `LC_ALL`, dataset folder and
seed. Each side runs in a freshly started process and builds its own database:
`Rscript reference.R` for native R, and `python bridge.py` for OMOPBridge. Each side
records canonical tables. `compare.compare_outputs` then compares them:

- exact for identifiers, counts, integers and integer64, strings, logicals, dates,
  datetimes, classes, column names and NA positions;
- `|a−b| ≤ atol + rtol·|b|` for doubles, with NaN and ±Inf matched explicitly;
- unordered results as multisets, so duplicates, missing rows and extra rows still
  fail.

Statuses are `exact`, `equivalent` (float differences within tolerance), `failed`,
`skipped` and `not_validated`. Every result records its tolerance and its maximum
absolute and relative differences.

## Adding a benchmark (example: PatientProfiles)

No Python bridge code is needed. Write the same workflow twice: once in R, and once
as Python calls through OMOPBridge's proxies.

`validation/benchmarks/patient_profiles/spec.json`

```json
{
  "name": "patient_profiles",
  "description": "addDemographics at observation start, GiBleed in DuckDB",
  "packages": ["PatientProfiles", "CDMConnector", "omock"],
  "functions": ["PatientProfiles::addDemographics"],
  "dataset": "GiBleed",
  "parameters": {"age_group": [[0, 17], [18, 64], [65, 150]]},
  "tz": "UTC", "locale": "C",
  "results": {"demographics": {"ordered": false}}
}
```

`reference.R`

```r
source(Sys.getenv("OMB_VALIDATION_R")); p <- omb_params()
suppressMessages({
  con <- DBI::dbConnect(duckdb::duckdb())
  cdm <- CDMConnector::copyCdmTo(con, omock::mockCdmFromDataset("GiBleed"), schema = "main")
  x <- PatientProfiles::addDemographics(cdm$observation_period,
         indexDate = "observation_period_start_date",
         ageGroup = lapply(seq_len(nrow(p$age_group)), function(i) p$age_group[i, ]))
  omb_record("demographics", dplyr::collect(x))
})
omb_write()
```

`bridge.py`

```python
from validation.bridge import Recorder
from omopbridge import import_package
rec = Recorder.from_argv(); p = rec.params
DBI = import_package("DBI")
duckdb = import_package("duckdb")
cdm_connector = import_package("CDMConnector")
omock = import_package("omock")
patient_profiles = import_package("PatientProfiles")
dplyr = import_package("dplyr")
con = DBI.dbConnect(duckdb.duckdb())
cdm = cdm_connector.copyCdmTo(con, omock.mockCdmFromDataset("GiBleed"), schema="main")
x = patient_profiles.addDemographics(cdm["observation_period"], indexDate="observation_period_start_date",
                                     ageGroup=[list(map(float, g)) for g in p["age_group"]])
rec.record("demographics", dplyr.collect(x))
rec.write()
```

Then run `python -m validation.runner patient_profiles`, and add a test such as
`tests/test_benchmark_incidence_prevalence.py` that asserts the status and corrupts
the outputs. Datasets must be pinned in `validation/datasets.py`. A tolerance looser
than the default needs a `justification` in `spec.json`, or the runner refuses it.
Remove the area from `status.json` only after a benchmark passes.

This example was run as written on 2026-12-04, and its one result was exact. It is a
template only. The real PatientProfiles benchmark is
`benchmarks/patient_profiles/`.

## Spec options (Phase 5C; see ADR 0009)

| Key | Meaning |
|---|---|
| `results.<name>.ordered` | `false` compares rows as a multiset |
| `results.<name>.tolerance` | looser than the default only with `justification` |
| `results.<name>.numeric_text` | compares number-typed text estimates (`summarised_result`) as doubles |
| `results.<name>.exclude_columns` | `{column: reason}`; reason required, and listed in reports |
| `results.<name>.expected_empty` | reason why no rows is the expected outcome; otherwise empty-on-both-sides is `not_validated` |
| `reference_repeats` | `2` runs native R twice; results R cannot reproduce become `not_validated` |
| `untested`, `backend` | functions not covered (with reasons), database backend |

Specs are validated strictly before either side runs (`validation/spec.py`, standard
library only). The validator rejects:

- unknown and duplicate keys at any level;
- wrong types, with no coercion;
- `NaN` and `Infinity`;
- negative or non-finite tolerances;
- non-default tolerances without a justification;
- exclusions and expected-empty results without a reason.

Every error names the file and the field. `parameters` is passed through unchanged.

Record input tables with `rec.record_inputs(cdm, [...])` and
`omb_record_inputs(cdm, c(...))`. The report then states input equivalence.

## Performance benchmarks (Phase 5E)

The methodology is in [ADR 0010](../docs/decisions/0010-performance-methodology.md).

```bash
python -m validation.performance --quick --generate        # GiBleed, 2 repeats: a smoke run
python -m validation.performance --generate-only            # build the enabled datasets
python -m validation.performance                            # all enabled datasets x workflows
python -m validation.performance --datasets synth_1m --workflows cohorts,incidence_prevalence
```

- `perf/perf.json` sets the datasets, workflows, repetitions, iterations, threads and
  per-output comparison rules. It is checked by the same strict validator as
  `spec.json` files.
- Each workflow lives in `perf/workflows/<name>/{reference.R, bridge.py}`, with the
  same calls on both sides. The recorders are `R/omb_perf.R` and `perf_recorder.py`.
- Datasets are generated by `perf/generate.R` and cached in `$OMOPBRIDGE_PERF_DATA`
  (default `~/.cache/omopbridge/perf`), with manifests. They are never downloaded.
- Results go to `validation-results/performance/<run>/`
  (`config.json`, `raw.json`, `report.json`, `report.md`, `logs/`), and
  `examples/validation-report.qmd` shows the latest run.
- Timings are interpretable only when the workflow's outputs pass the equivalence gate.
