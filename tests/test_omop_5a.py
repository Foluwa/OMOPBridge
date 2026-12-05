"""Phase 5A: OMOP objects and datasets through the universal loader (no OMOP-specific code).

Native R is the reference. For each check, the same quantity is computed by a native
``Rscript`` process (same R, same libraries, same dataset files, same TZ) and through
OMOPBridge, and compared *exactly*. These are counts, identifiers, dates and
categories, so no tolerance applies.

Requirements, each with an explicit skip reason:
* the OMOP R packages (omopgenerics, omock, dplyr, DBI, duckdb, CDMConnector) installed in R;
* the GiBleed dataset: cached in $OMOPBRIDGE_OMOP_DATA or ~/.omopbridge/data, or
  downloaded into a temporary folder when OMOPBRIDGE_NETWORK_TESTS=1.
"""
import datetime
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_phase4 import user_library_untouched  # noqa: F401,E402  (autouse: R libraries unchanged)

pytestmark = [pytest.mark.omop, pytest.mark.equivalence]

REQUIRED = ("omopgenerics", "omock", "dplyr", "DBI", "duckdb", "CDMConnector", "jsonlite")
GIBLEED_PERSONS = 2694  # omock::mockDatasets "number_individuals"; verified against the data below


def _r(code, data_dir, timeout=600):
    """Run native R (the reference) and return its JSON output."""
    env = {**os.environ, "OMOP_DATA_FOLDER": str(data_dir)}
    env.pop("R_HOME", None)
    out = subprocess.run([shutil.which("Rscript") or "Rscript", "--no-init-file", "-e",
                          "suppressMessages({" + code + "})"],
                         capture_output=True, text=True, env=env, timeout=timeout)
    assert out.returncode == 0, out.stderr[-3000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def omop_data(tmp_path_factory):
    from conftest import r_missing_packages
    missing = r_missing_packages(REQUIRED)   # broken R or packages that fail to load: error, not skip
    if missing:
        pytest.skip(f"OMOP R packages not installed: {', '.join(missing)}")
    for cand in (os.environ.get("OMOPBRIDGE_OMOP_DATA"), "~/.omopbridge/data"):
        if cand and (Path(cand).expanduser() / "mockDatasets" / "GiBleed.zip").is_file():
            folder = Path(cand).expanduser()
            break
    else:
        if os.environ.get("OMOPBRIDGE_NETWORK_TESTS") != "1":
            pytest.skip("GiBleed not cached (set OMOPBRIDGE_OMOP_DATA, or OMOPBRIDGE_NETWORK_TESTS=1 "
                        "to download it into a temporary folder)")
        folder = tmp_path_factory.mktemp("omopdata")
        _r('omock::downloadMockDataset("GiBleed"); cat("\\n[]")', folder)
    from validation.datasets import verify
    verify("GiBleed", folder)  # pinned sha256; corrupted or modified data fails, never re-downloaded
    os.environ["OMOP_DATA_FOLDER"] = str(folder)  # read by omock in the embedded R
    return folder


@pytest.fixture(scope="module")
def pkgs(omop_data):
    from omopbridge import import_package
    return {n: import_package(n) for n in ("omock", "omopgenerics", "dplyr", "base", "DBI",
                                           "duckdb", "CDMConnector")}


@pytest.fixture(scope="module")
def cdm(pkgs):
    return pkgs["omock"].mock_cdm_from_dataset(dataset_name="GiBleed")


REF_CDM = 'cdm <- omock::mockCdmFromDataset("GiBleed");'


def test_dataset_identity_is_recorded_and_person_count_verified(omop_data, pkgs, cdm):
    zip_path = omop_data / "mockDatasets" / "GiBleed.zip"
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    ref = _r(REF_CDM + 'm <- omock::mockDatasets[omock::mockDatasets$dataset_name == "GiBleed",];'
             'cat("\\n", jsonlite::toJSON(list(omock = as.character(packageVersion("omock")), '
             'declared = m$number_individuals, cdm_version = m$cdm_version, '
             'n = nrow(cdm$person), ids = length(unique(cdm$person$person_id))), auto_unbox = TRUE))',
             omop_data)
    p = cdm["person"].to_pandas()
    # the 2,694 figure is checked against this exact dataset version, not assumed
    assert ref["declared"] == ref["n"] == ref["ids"] == GIBLEED_PERSONS
    assert len(p) == p["person_id"].nunique() == ref["n"]
    assert pkgs["omock"].version == ref["omock"] and pkgs["omopgenerics"].cdm_version(cdm) == ref["cdm_version"]
    print(f"GiBleed: omock {ref['omock']}, CDM {ref['cdm_version']}, sha256 {digest}")


def test_cdm_reference_classes_attributes_and_table_discovery(omop_data, pkgs, cdm):
    og, base = pkgs["omopgenerics"], pkgs["base"]
    ref = _r(REF_CDM + 'cat("\\n", jsonlite::toJSON(list(cls = class(cdm), tables = names(cdm), '
             'name = omopgenerics::cdmName(cdm), person_cls = class(cdm$person), '
             'attrs = sort(setdiff(names(attributes(cdm)), "names")), '
             'rows = lapply(cdm, nrow))))', omop_data)
    assert list(cdm.classes) == ref["cls"]
    assert base.names(cdm) == ref["tables"]                       # table discovery and order
    assert og.cdm_name(cdm) == ref["name"][0]
    assert list(cdm["person"].classes) == ref["person_cls"]
    assert sorted(a for a in cdm.attribute_names if a != "names") == ref["attrs"]
    rows = {t: len(cdm[t].to_pandas()) for t in ref["tables"]}  # in-memory tables only
    assert rows == {t: n[0] for t, n in ref["rows"].items()}    # every clinical table count
    assert cdm[0].classes == cdm[ref["tables"][0]].classes       # positional == named indexing


def test_observation_periods_dates_and_missing_values(omop_data, cdm):
    ref = _r(REF_CDM + 'op <- cdm$observation_period; p <- cdm$person;'
             'cat("\\n", jsonlite::toJSON(list('
             'start = format(op$observation_period_start_date), end = format(op$observation_period_end_date),'
             'pid = op$person_id, days = sum(as.numeric(op$observation_period_end_date - '
             'op$observation_period_start_date)),'
             'na = lapply(p, function(x) sum(is.na(x))), '
             'birth = as.numeric(p$birth_datetime))))', omop_data)
    op, p = cdm["observation_period"].to_pandas(), cdm["person"].to_pandas()
    assert op["observation_period_start_date"].dt.strftime("%Y-%m-%d").tolist() == ref["start"]
    assert op["observation_period_end_date"].dt.strftime("%Y-%m-%d").tolist() == ref["end"]
    assert op["person_id"].tolist() == ref["pid"]
    days = (op["observation_period_end_date"] - op["observation_period_start_date"]).dt.days.sum()
    assert days == ref["days"][0]
    assert {c: int(p[c].isna().sum()) for c in p.columns} == {k: v[0] for k, v in ref["na"].items()}
    births = [None if pd_isna(t) else t.timestamp() for t in p["birth_datetime"]]
    assert births == [None if b == "NA" else b for b in ref["birth"]]  # instants, independent of TZ
    # native conversion keeps its documented shape: {column: list}
    native = cdm["observation_period"].to_python()
    assert isinstance(native, dict) and native["person_id"] == ref["pid"]
    assert isinstance(native["observation_period_start_date"][0], datetime.date)


def pd_isna(v):
    import pandas as pd
    return v is None or pd.isna(v)


def test_cohort_table_attributes_membership_and_attrition(omop_data, pkgs, cdm):
    omock, og = pkgs["omock"], pkgs["omopgenerics"]
    ref = _r(REF_CDM + 'cdm <- omock::mockCohort(cdm, name = "my_cohort", numberCohorts = 2, seed = 1);'
             'c <- cdm$my_cohort; c <- c[order(c$cohort_definition_id, c$subject_id, c$cohort_start_date),];'
             'cat("\\n", jsonlite::toJSON(list(cls = class(cdm$my_cohort), '
             'attrs = sort(names(attributes(cdm$my_cohort))), set = omopgenerics::settings(cdm$my_cohort), '
             'att = omopgenerics::attrition(cdm$my_cohort), cnt = omopgenerics::cohortCount(cdm$my_cohort), '
             'sid = c$subject_id, cid = c$cohort_definition_id, '
             'start = format(c$cohort_start_date), end = format(c$cohort_end_date))))', omop_data)
    cdm2 = omock.mock_cohort(cdm, name="my_cohort", number_cohorts=2, seed=1)
    coh = cdm2["my_cohort"]
    assert list(coh.classes) == ref["cls"]
    assert sorted(coh.attribute_names) == ref["attrs"]
    c = coh.to_pandas().sort_values(["cohort_definition_id", "subject_id", "cohort_start_date"],
                                    kind="mergesort")
    assert c["subject_id"].tolist() == ref["sid"] and c["cohort_definition_id"].tolist() == ref["cid"]
    assert c["cohort_start_date"].dt.strftime("%Y-%m-%d").tolist() == ref["start"]
    assert c["cohort_end_date"].dt.strftime("%Y-%m-%d").tolist() == ref["end"]
    for py, key in ((og.settings(coh), "set"), (og.attrition(coh), "att"), (og.cohort_count(coh), "cnt")):
        frame = py.to_pandas()
        assert json.loads(frame.to_json(orient="records")) == ref[key]
    # cross-package: an omock cohort passed back into omopgenerics/omock functions as a native handle
    assert og.cohort_count(cdm2["my_cohort"]).classes == og.cohort_count(coh).classes


def test_summarised_result(omop_data, pkgs, cdm):
    ref = _r(REF_CDM + 's <- summary(cdm); cat("\\n", jsonlite::toJSON(list(cls = class(s), '
             'cols = names(s), rows = s, set = omopgenerics::settings(s)), na = "null"))', omop_data)
    s = pkgs["base"].summary(cdm)
    assert list(s.classes) == ref["cls"]
    frame = s.to_pandas()
    assert frame.columns.tolist() == ref["cols"]
    rows, ref_rows = json.loads(frame.to_json(orient="records")), ref["rows"]
    today = {datetime.date.today().isoformat(),
             (datetime.date.today() - datetime.timedelta(days=1)).isoformat()}
    for row in rows + ref_rows:  # the run date is the only run-dependent value: checked, not hidden
        if row["variable_name"] == "snapshot_date":
            assert row["estimate_value"] in today
            row["estimate_value"] = "<run date>"
    assert rows == ref_rows
    assert json.loads(pkgs["omopgenerics"].settings(s).to_pandas().to_json(orient="records")) == ref["set"]


@pytest.mark.database
def test_duckdb_cdm_stays_lazy_and_integer64_is_exact(omop_data, pkgs, cdm):
    from omopbridge import ConversionError
    DBI, duckdb, dplyr, cc = pkgs["DBI"], pkgs["duckdb"], pkgs["dplyr"], pkgs["CDMConnector"]
    con = DBI.db_connect(duckdb.duckdb(), bigint="integer64")
    try:
        dcdm = cc.copy_cdm_to(con, cdm, schema="main")
        person = dcdm["person"]
        assert person.is_lazy_table
        with pytest.raises(ConversionError, match="collect"):
            person.to_pandas()                               # never materialised implicitly
        with pytest.raises(ConversionError, match="collect"):
            person.to_python(converter="pandas")
        counted = dplyr.count(person, name="n")              # computed in DuckDB
        assert counted.is_lazy_table
        n = dplyr.collect(counted).to_pandas()["n"].tolist()  # explicit, one row
        assert n == [GIBLEED_PERSONS]
        ids = dplyr.collect(dplyr.distinct(dplyr.select(person, ob_r("person_id")))).to_pandas()
        assert ids["person_id"].nunique() == GIBLEED_PERSONS
        big = DBI.db_get_query(con, "select 9007199254740993::BIGINT as id, NULL::BIGINT as m")
        frame = big.to_pandas()
        assert frame["id"].tolist() == [9007199254740993] and frame["m"].isna().all()
    finally:
        DBI.db_disconnect(con, shutdown=True)
    assert DBI.db_is_valid(con) is False


def ob_r(name):
    from omopbridge import r
    return r.expr(name)
