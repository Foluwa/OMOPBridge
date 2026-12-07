"""Pythonic analytics extension (docs/proposals/pythonic-analytics-extension.md):
RObject.pipe, safe value binding in r.expr, reusable R language objects, database-side
materialisation in an explicit write schema, and the DBI batched-retrieval pattern.

Results are compared with native R run separately (Rscript) on the same data and query."""
import datetime as dt
import json

import pandas as pd
import pytest

from conftest import r_missing_packages, run_r
from omopbridge import RExecutionError, RObject, import_package, r

pytestmark = pytest.mark.database
NEEDED = ("DBI", "duckdb", "dplyr", "dbplyr", "rlang", "bit64")


@pytest.fixture(scope="module")
def pk():
    missing = r_missing_packages(NEEDED)
    if missing:
        pytest.skip(f"optional R packages not installed: {missing}")
    return {n: import_package(n) for n in ("DBI", "dplyr", "dbplyr", "base")}


DATA_R = ('data.frame(id = 1:6, yob = c(1940L, 1960L, 1980L, NA, 1975L, 1990L), '
          'name = c("O\'Brien", "a", "b", NA, "c", "d"), cutoff = 1:6, '
          'd = as.Date(c("2000-01-01", "2010-01-01", "2020-01-01", NA, "2015-06-01", "2021-01-01")), '
          'big = bit64::as.integer64(c("9007199254740993", "1", "2", "3", "4", "5")))')


@pytest.fixture()
def db(pk):
    con = r.eval("local({con <- DBI::dbConnect(duckdb::duckdb(), bigint = 'integer64'); DBI::dbExecute(con, 'CREATE SCHEMA scratch'); "
                 f"DBI::dbWriteTable(con, 'p', {DATA_R}); con}})", convert="preserve")
    yield con, pk["dplyr"].tbl(con, "p")
    pk["DBI"].dbDisconnect(con, shutdown=True)


def ids(pk, q):
    return pk["dplyr"].collect(q).to_pandas()["id"].tolist()


def native_ids(filter_code):
    """The same filter in a fresh native R process on the same data (independent reference)."""
    out = run_r(f"suppressMessages(library(dplyr)); x <- {DATA_R}; cat(jsonlite::toJSON(x %>% filter({filter_code}) %>% pull(id)))")
    return json.loads(out)


# -- 1. pipe -----------------------------------------------------------------------------------
def test_pipe_chains_any_function_and_keeps_queries_lazy(pk, db):
    con, t = db
    q = (t.pipe(pk["dplyr"].filter, r.expr("yob >= !!y", y=1960))
          .pipe(pk["dplyr"].select, r.expr("id"), r.expr("yob")))
    assert q.is_lazy_table                                         # nothing executed yet
    nested = pk["dplyr"].select(pk["dplyr"].filter(t, r.expr("yob >= 1960L")), r.expr("id"), r.expr("yob"))
    sql = lambda x: str(pk["base"].as_character(pk["dbplyr"].sql_render(x)))
    assert sql(q) == sql(nested)                                   # identical to nested calls
    assert ids(pk, q) == native_ids("yob >= 1960")
    assert RObject.pipe(t, lambda x, n: n, 5) == 5                 # any callable, plain Python too
    assert r.eval("c(3, 1, 2)", convert="preserve").pipe(pk["base"].sort) == [1.0, 2.0, 3.0]  # not dplyr-specific


# -- 2. safe value binding ---------------------------------------------------------------------
@pytest.mark.parametrize("expr, values, native, sql_part", [
    ("yob >= !!cutoff", {"cutoff": 1960}, "yob >= 1960L", "yob >= 1960"),
    ("cutoff == !!cutoff", {"cutoff": 3}, "cutoff == 3L", "cutoff = 3"),               # column/value collision
    ("name == !!who", {"who": "O'Brien"}, 'name == "O\'Brien"', "'O''Brien'"),          # quotes escaped by dbplyr
    ("d >= !!since", {"since": dt.date(2015, 1, 1)}, 'd >= as.Date("2015-01-01")', "'2015-01-01'"),
    ("yob %in% !!years", {"years": [1940, 1990]}, "yob %in% c(1940L, 1990L)", "IN (1940, 1990)"),
    ("is.na(yob) | yob < !!y", {"y": 1950}, "is.na(yob) | yob < 1950L", "IS NULL"),
])
def test_bound_values_match_native_r_and_translate_to_sql(pk, db, expr, values, native, sql_part):
    con, t = db
    q = pk["dplyr"].filter(t, r.expr(expr, **values))
    assert sql_part in str(pk["base"].as_character(pk["dbplyr"].sql_render(q)))
    assert ids(pk, q) == native_ids(native)


def test_bound_integer64_and_missing_values(pk, db):
    con, t = db
    q = pk["dplyr"].filter(t, r.expr("big == !!b", b=r.vector([2**53 + 1], "integer64")))
    assert "9007199254740993" in str(pk["base"].as_character(pk["dbplyr"].sql_render(q)))
    assert ids(pk, q) == [1]                                       # exact 64-bit comparison
    assert ids(pk, pk["dplyr"].filter(t, r.expr("yob == !!m", m=r.na("integer")))) == []   # NA: SQL NULL, like R


def test_binding_is_never_string_interpolation(pk, db):
    con, t = db
    hostile = "x') OR (1 = 1"                                      # would break out of a formatted string
    q = pk["dplyr"].filter(t, r.expr("name == !!v", v=hostile))
    assert ids(pk, q) == []                                        # compared as a literal value
    assert str(r.expr("name == !!v", v=hostile)) == 'name == "x\') OR (1 = 1"'


def test_binding_errors_are_explicit(pk):
    with pytest.raises(RExecutionError, match="not used"):
        r.expr("yob > !!x", x=1, typo=2)                          # every bound value must be referenced
    with pytest.raises(RExecutionError):
        r.expr("yob > !!undefined")                                # unbound reference
    with pytest.raises(TypeError):
        r.expr(42)


# -- 3. reusable language objects --------------------------------------------------------------
def test_expressions_are_reusable_and_composable(pk, db):
    con, t = db
    older = r.expr("yob < !!y", y=1970)
    named = r.expr("!is.na(name)")
    both = r.expr("!!a & !!b", a=older, b=named)                  # composition
    assert str(both) == "yob < 1970L & !is.na(name)"
    assert ids(pk, pk["dplyr"].filter(t, both)) == native_ids("yob < 1970L & !is.na(name)")
    assert ids(pk, pk["dplyr"].filter(t, older)) == ids(pk, pk["dplyr"].filter(t, older))   # reused, unchanged
    quoted = r.eval("quote(cutoff > 4L)", convert="preserve")      # a language object built in R
    assert ids(pk, pk["dplyr"].filter(t, r.expr(quoted))) == native_ids("cutoff > 4L")


# -- 4. database-side materialisation ----------------------------------------------------------
def _tables(pk, con, schema):
    q = f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{schema}' ORDER BY 1"
    return pk["DBI"].dbGetQuery(con, q).to_pandas()["table_name"].tolist()


def test_materialisation_targets_the_explicit_write_schema_and_refuses_overwrite(pk, db):
    con, t = db
    dplyr, dbplyr, DBI = pk["dplyr"], pk["dbplyr"], pk["DBI"]
    q = dplyr.filter(t, r.expr("yob >= !!y", y=1960))
    assert _tables(pk, con, "scratch") == []                       # nothing materialised by building q
    feat = dplyr.compute(q, name=dbplyr.in_schema("scratch", "feat"), temporary=False)
    assert feat.is_lazy_table and _tables(pk, con, "scratch") == ["feat"]
    assert "feat" not in _tables(pk, con, "main")                  # not the default schema
    with pytest.raises(RExecutionError):                           # existing table: refused by default
        dplyr.compute(q, name=dbplyr.in_schema("scratch", "feat"), temporary=False)
    dplyr.compute(q, name=dbplyr.in_schema("scratch", "feat"), temporary=False, overwrite=True)   # explicit
    back = dplyr.collect(dplyr.tbl(con, DBI.Id(schema="scratch", table="feat"))).to_pandas()
    assert back["id"].tolist() == native_ids("yob >= 1960L")


# -- 5. DBI batched retrieval (documented pattern) ---------------------------------------------
def test_dbi_batch_pattern_types_cleanup_and_early_termination(pk, db):
    con, t = db
    DBI = pk["DBI"]
    res = DBI.dbSendQuery(con, "SELECT id, yob, d, big FROM p ORDER BY id")
    batches = []
    try:
        while not DBI.dbHasCompleted(res):
            batches.append(DBI.dbFetch(res, n=4).to_pandas())
    finally:
        DBI.dbClearResult(res)
    assert [len(b) for b in batches] == [4, 2]
    # The pandas policy applies per batch: an integer column is nullable Int32 in a batch that
    # contains NA and NumPy int32 in one that does not (documented; integer64 is always Int64).
    assert [str(b["yob"].dtype) for b in batches] == ["Int32", "int32"]
    assert all(str(b["d"].dtype) == "datetime64[ns]" and str(b["big"].dtype) == "Int64" for b in batches)
    assert str(pd.concat(batches)["yob"].dtype) == "Int32"         # concatenation restores the nullable type
    assert pd.concat(batches)["id"].tolist() == [1, 2, 3, 4, 5, 6]
    assert int(batches[0]["big"].iloc[0]) == 2**53 + 1             # integer64 exact
    res = DBI.dbSendQuery(con, "SELECT * FROM p")                  # early termination + exception
    with pytest.raises(RuntimeError):
        try:
            DBI.dbFetch(res, n=2)
            raise RuntimeError("stop after one batch")
        finally:
            DBI.dbClearResult(res)
    assert DBI.dbGetQuery(con, "SELECT count(*) AS n FROM p").to_pandas()["n"].tolist() == [6]   # still usable


def test_duckdb_driver_default_returns_bigint_as_double_r_side(pk):
    """Documented R-side limitation, independent of OMOPBridge: the duckdb R driver returns
    BIGINT as double unless the connection uses bigint = "integer64"; IDs above 2**53
    then lose precision inside R. Connect with bigint = "integer64" for exact IDs."""
    DBI = pk["DBI"]
    for opt, exact in (("", False), (', bigint = "integer64"', True)):
        con = r.eval(f'local({{con <- DBI::dbConnect(duckdb::duckdb(){opt}); '
                     'DBI::dbExecute(con, "CREATE TABLE t AS SELECT 9007199254740993::BIGINT AS big"); con})',
                     convert="preserve")
        col = DBI.dbGetQuery(con, "SELECT big FROM t")["big"]
        is64 = "integer64" in (col.classes or ())                  # R's own class of the column
        got = DBI.dbGetQuery(con, "SELECT big FROM t").to_pandas()["big"].iloc[0]
        assert is64 is exact                                       # default: a plain double inside R
        assert (int(got) == 2**53 + 1) is exact
        DBI.dbDisconnect(con, shutdown=True)


@pytest.mark.omop
def test_notebook_09_aggregate_matches_native_r(pk):
    """The demonstration's join/aggregate with Python-bound values equals native R."""
    missing = r_missing_packages(("omock", "CDMConnector"))
    if missing:
        pytest.skip(f"OMOP R packages not installed: {missing}")
    dplyr = pk["dplyr"]
    cdm = import_package("omock").mockCdmFromDataset(datasetName="GiBleed", source="duckdb")
    recent = cdm["person"].pipe(dplyr.filter, r.expr("year_of_birth > !!y", y=1950))
    gi = cdm["condition_occurrence"].pipe(dplyr.filter, r.expr("condition_concept_id == !!c", c=192671))
    got = (recent.pipe(dplyr.inner_join, gi, by="person_id")
                 .pipe(dplyr.mutate, decade=r.expr("floor(year_of_birth / 10) * 10"))
                 .pipe(dplyr.count, r.expr("gender_concept_id"), r.expr("decade"), name="n_events"))
    got = dplyr.collect(got).to_pandas().sort_values(["gender_concept_id", "decade"]).reset_index(drop=True)
    native = json.loads(run_r(
        'suppressMessages({cdm <- omock::mockCdmFromDataset(datasetName = "GiBleed", source = "duckdb")}); '
        'x <- cdm$person |> dplyr::filter(year_of_birth > 1950L) |> dplyr::inner_join('
        'cdm$condition_occurrence |> dplyr::filter(condition_concept_id == 192671L), by = "person_id") |> '
        'dplyr::mutate(decade = floor(year_of_birth / 10) * 10) |> '
        'dplyr::count(gender_concept_id, decade, name = "n_events") |> dplyr::collect() |> '
        'dplyr::arrange(gender_concept_id, decade); cat(jsonlite::toJSON(x))'))
    assert got[["gender_concept_id", "decade", "n_events"]].values.tolist() == \
        [[d["gender_concept_id"], d["decade"], d["n_events"]] for d in native]
