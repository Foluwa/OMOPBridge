"""CohortConstructor eligibility pipeline (notebook 04) on every configured database engine,
through OMOPBridge and in native R (Rscript), on the same engine and data.

DuckDB always; PostgreSQL only with a disposable server (OMOPBRIDGE_POSTGRES_URL). The
GiBleed CDM is copied into fresh schemas, which are dropped afterwards. Native R connects
through libpq environment variables, so no credential appears on a command line.
Compared: membership and dates of each stage, counts and attrition."""
import json
import os
import subprocess
import uuid

import pytest

from db_backends import backends, postgres_env

pytestmark = [pytest.mark.omop, pytest.mark.database]

# One R pipeline, run natively; the Python side below makes the same calls through OMOPBridge.
NATIVE = r'''
suppressMessages({
  library(CohortConstructor)
  a <- commandArgs(TRUE); backend <- a[1]; data <- a[2]; write <- a[3]
  mock <- omock::mockCdmFromDataset(datasetName = "GiBleed", source = "duckdb")
  if (backend == "duckdb") {
    con <- CDMConnector::cdmCon(mock); data <- "main"
    DBI::dbExecute(con, paste("CREATE SCHEMA IF NOT EXISTS", write))
  } else {
    con <- DBI::dbConnect(RPostgres::Postgres(), bigint = "integer64")
    for (s in c(data, write)) DBI::dbExecute(con, paste("CREATE SCHEMA", s))
    CDMConnector::copyCdmTo(con, mock, schema = data)
  }
  cdm <- CDMConnector::cdmFromCon(con, cdmSchema = data, writeSchema = write, cdmName = "GiBleed")
  drugs <- CodelistGenerator::getDrugIngredientCodes(cdm, name = c("acetaminophen", "naproxen"), nameStyle = "{concept_name}")
  x <- conceptCohort(cdm, conceptSet = drugs, name = "drug_exposures", exit = "event_end_date")
  e <- x |> requireDemographics(ageRange = list(c(18, 150)), minPriorObservation = 365, name = "eligible") |>
    requireConceptIntersect(conceptSet = list(arthritis = c(80180L, 80809L)), window = c(-365, 0), name = "eligible") |>
    requireConceptIntersect(conceptSet = list(gi_bleed = 192671L), window = c(-365, 0), intersections = c(0, 0), name = "eligible") |>
    requireIsFirstEntry(name = "eligible")
  m <- dplyr::collect(e); m <- m[order(m$cohort_definition_id, m$subject_id), ]
  at <- omopgenerics::attrition(e)
  out <- list(members = lapply(seq_len(nrow(m)), function(i) c(m$cohort_definition_id[i], as.character(m$subject_id[i]),
                                                            format(m$cohort_start_date[i]), format(m$cohort_end_date[i]))),
              attrition = lapply(seq_len(nrow(at)), function(i) c(at$cohort_definition_id[i], at$reason[i], at$number_subjects[i])))
  if (backend != "duckdb") for (s in c(data, write)) DBI::dbExecute(con, paste("DROP SCHEMA IF EXISTS", s, "CASCADE"))
  DBI::dbDisconnect(con)
})
cat("RESULT", jsonlite::toJSON(out, auto_unbox = FALSE), "\n")
'''


def _native(backend, data, write):
    from omopbridge import Environment
    env = {**os.environ, **(postgres_env() if backend == "postgres" else {})}
    lib = str(Environment("feasibility", isolated=False).library)
    p = subprocess.run(["Rscript", "-e", f'.libPaths(c("{lib}", .libPaths())); ' + NATIVE, backend, data, write],
                       capture_output=True, text=True, timeout=900, env=env, stdin=subprocess.DEVNULL)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, p.stderr[-2000:]
    res = json.loads(lines[-1][7:])
    return ([[int(r[0]), r[1], r[2], r[3]] for r in res["members"]],
            [[int(r[0]), r[1], int(r[2])] for r in res["attrition"]])


@pytest.mark.parametrize("backend", backends())
def test_eligibility_pipeline_matches_native_r(backend):
    from conftest import r_missing_packages
    missing = r_missing_packages(("CohortConstructor", "CodelistGenerator", "CDMConnector", "omock"))
    if missing:
        pytest.skip(f"OMOP R packages not installed: {missing}")
    from omopbridge import import_package, r
    cc, cg, omock, og, dplyr, DBI, cdmc, base = (import_package(n) for n in (
        "CohortConstructor", "CodelistGenerator", "omock", "omopgenerics", "dplyr", "DBI", "CDMConnector", "base"))
    tag = uuid.uuid4().hex[:8]
    data, write = f"omb_cc_data_{tag}", f"omb_cc_write_{tag}"
    mock = omock.mockCdmFromDataset(datasetName="GiBleed", source="duckdb")
    if backend == "duckdb":
        con, data = cdmc.cdmCon(mock), "main"
        DBI.dbExecute(con, f"CREATE SCHEMA IF NOT EXISTS {write}")
    else:
        e = postgres_env()
        mk = r.eval("function(h, p, u, pw, d) DBI::dbConnect(RPostgres::Postgres(), host = h, port = as.integer(p), "
                    "user = u, password = pw, dbname = d, bigint = 'integer64')", convert="preserve")
        con = base.do_call(mk, {"h": e["PGHOST"], "p": e["PGPORT"], "u": e["PGUSER"], "pw": e["PGPASSWORD"],
                                "d": e["PGDATABASE"]})
        for s in (data, write):
            DBI.dbExecute(con, f"CREATE SCHEMA {s}")
        cdmc.copyCdmTo(con, mock, schema=data)
    try:
        cdm = cdmc.cdmFromCon(con, cdmSchema=data, writeSchema=write, cdmName="GiBleed")
        drugs = cg.getDrugIngredientCodes(cdm, name=["acetaminophen", "naproxen"], nameStyle="{concept_name}")
        exposures = cc.conceptCohort(cdm, conceptSet=drugs, name="drug_exposures", exit="event_end_date")
        eligible = (exposures
                    .pipe(cc.requireDemographics, ageRange=[[18.0, 150.0]], minPriorObservation=365.0, name="eligible")
                    .pipe(cc.requireConceptIntersect, conceptSet={"arthritis": [80180, 80809]}, window=[-365.0, 0.0],
                          name="eligible")
                    .pipe(cc.requireConceptIntersect, conceptSet={"gi_bleed": 192671}, window=[-365.0, 0.0],
                          intersections=[0.0, 0.0], name="eligible")
                    .pipe(cc.requireIsFirstEntry, name="eligible"))
        assert "tbl_lazy" in eligible.classes                       # still a database table
        m = dplyr.collect(eligible).to_pandas().sort_values(["cohort_definition_id", "subject_id"])
        members = [[int(a), str(int(b)), str(c)[:10], str(d)[:10]] for a, b, c, d in
                   m[["cohort_definition_id", "subject_id", "cohort_start_date", "cohort_end_date"]].itertuples(index=False)]
        at = og.attrition(eligible).to_pandas()
        attrition = [[int(a), b, int(c)] for a, b, c in at[["cohort_definition_id", "reason", "number_subjects"]].itertuples(index=False)]
    finally:
        if backend != "duckdb":
            for s in (data, write):
                DBI.dbExecute(con, f"DROP SCHEMA IF EXISTS {s} CASCADE")
        DBI.dbDisconnect(con)
    native_members, native_attrition = _native(backend, f"n{data}", f"n{write}")
    assert len(members) == 143 + 41
    assert members == native_members
    assert attrition == native_attrition
