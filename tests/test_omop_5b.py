"""Phase 5B: database integration (DuckDB; PostgreSQL when explicitly configured).

Side A (reference) is native R running tests/r/db_workflow.R in its own Rscript
process and database. Side B makes the same calls through OMOPBridge's Python
proxies, in this process and against an independent database built from the same
dataset files. Both record canonical tables and are compared by the shared validation
framework (validation/, ADR 0009): exact for discrete values, rtol 1e-12 for floats. Only explicitly collected, already-reduced results
cross into Python.

PostgreSQL runs only against a disposable server named by OMOPBRIDGE_POSTGRES_URL.
Every schema it creates has a unique omb_* name and is dropped afterwards. The
credentials are handed to libpq through PG* variables, so they never appear in code,
arguments, logs or reports.
"""
import json
import os
import shutil
import subprocess
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest

from validation import EQUIVALENT, EXACT, FAILED, compare_outputs, overall_status
from validation.bridge import canon
from omopbridge import ConversionError, RExecutionError, import_package, r
from test_omop_5a import omop_data  # noqa: F401  (shared dataset fixture)
from test_phase4 import user_library_untouched  # noqa: F401  (autouse: R libraries unchanged)

pytestmark = [pytest.mark.omop, pytest.mark.database, pytest.mark.equivalence]
WORKFLOW = Path(__file__).parent / "r" / "db_workflow.R"
ROOT = Path(__file__).resolve().parents[1]
R_HELPERS = ROOT / "validation" / "R" / "omb_validation.R"
GIBLEED_PERSONS = 2694


@pytest.fixture(scope="module")
def P(omop_data):  # noqa: F811
    names = ("omock", "omopgenerics", "dplyr", "dbplyr", "base", "utils", "DBI", "duckdb",
             "CDMConnector")
    return {n: import_package(n) for n in names}


@pytest.fixture(scope="module")
def source_cdm(P):
    return P["omock"].mock_cdm_from_dataset(dataset_name="GiBleed")


# -- PostgreSQL configuration ---------------------------------------------------------------
def _pg_env():
    url = os.environ.get("OMOPBRIDGE_POSTGRES_URL")
    if not url:
        return None
    u = urlparse(url)
    if u.scheme not in ("postgres", "postgresql"):
        raise ValueError("OMOPBRIDGE_POSTGRES_URL must be postgresql://user:pass@host:port/db")
    env = {"PGHOST": u.hostname or "localhost", "PGPORT": str(u.port or 5432),
           "PGDATABASE": (u.path or "/").lstrip("/") or "postgres"}
    if u.username:
        env["PGUSER"] = unquote(u.username)
    if u.password:
        env["PGPASSWORD"] = unquote(u.password)
    return env


@contextmanager
def _environ(extra):
    old = {k: os.environ.get(k) for k in extra}
    os.environ.update(extra)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


BACKENDS = ["duckdb", pytest.param("postgres", marks=pytest.mark.skipif(
    not os.environ.get("OMOPBRIDGE_POSTGRES_URL"),
    reason="PostgreSQL NOT VALIDATED: OMOPBRIDGE_POSTGRES_URL is not set (see README: "
           "disposable Docker PostgreSQL)"))]


def _connect(P, backend, dbfile):
    if backend == "duckdb":
        return P["DBI"].db_connect(P["duckdb"].duckdb(), dbdir=str(dbfile), bigint="integer64")
    rpostgres = import_package("RPostgres")
    return P["DBI"].db_connect(rpostgres.postgres(), bigint="integer64")


def _drop_schemas(P, backend, schemas):
    """Remove only the uniquely named schemas this test created (PostgreSQL)."""
    if backend != "postgres":
        return
    con = _connect(P, backend, None)
    try:
        for s in schemas:
            assert s.startswith("omb_")
            P["DBI"].db_execute(con, f"DROP SCHEMA IF EXISTS {s} CASCADE")
    finally:
        P["DBI"].db_disconnect(con)


def _schemas(backend, side):
    if backend == "duckdb":
        return "main", "results"
    tag = uuid.uuid4().hex[:10]
    return f"omb_{side}_{tag}_cdm", f"omb_{side}_{tag}_res"


# -- side A: native R ------------------------------------------------------------------------
def run_native(backend, cdm_schema, write_schema, dbfile, tmp, data_dir, pg):
    params = tmp / "native-params.json"
    params.write_text(json.dumps({"backend": backend, "cdm_schema": cdm_schema,
                                  "write_schema": write_schema, "dbfile": str(dbfile or "-")}))
    env = {**os.environ, "OMOP_DATA_FOLDER": str(data_dir), "OMB_VALIDATION_R": str(R_HELPERS),
           **(pg or {})}
    env.pop("R_HOME", None)
    out = tmp / "native.json"
    proc = subprocess.run([shutil.which("Rscript") or "Rscript", "--no-init-file", str(WORKFLOW),
                           str(params), str(out)], capture_output=True, text=True, env=env,
                          timeout=1200)
    assert proc.returncode == 0, proc.stderr[-3000:]
    return json.loads(out.read_text())["results"]


# -- side B: the same calls through OMOPBridge -------------------------------------------------
def run_bridge(P, backend, cdm_schema, write_schema, dbfile, source):
    DBI, dplyr, dbplyr, base, utils, og, cc = (P[k] for k in (
        "DBI", "dplyr", "dbplyr", "base", "utils", "omopgenerics", "CDMConnector"))
    e = r.expr
    R = lambda fn, *a: fn.invoke(list(a), {}, convert="preserve")  # noqa: E731  keep R handles
    res = {}
    rec = lambda name, obj: res.__setitem__(name, canon(obj))  # noqa: E731
    con = _connect(P, backend, dbfile)
    for s in sorted({cdm_schema, write_schema} - {"main"}):
        DBI.db_execute(con, f"CREATE SCHEMA {s}")
    cc.copy_cdm_to(con, source, schema=cdm_schema)
    cdm = cc.cdm_from_con(con, cdm_schema=cdm_schema, write_schema=write_schema, cdm_name="GiBleed")
    rec("cdm_classes", R(base["class"], cdm))
    rec("tables", R(base["sort"], R(base["names"], cdm)))
    person = cdm["person"]
    rec("person_classes", R(base["class"], person))
    rec("person_count", dplyr.collect(dplyr.count(person)))
    rec("person_ids", dplyr.collect(dplyr.select(person, e("person_id"))))
    rec("person_types", dplyr.collect(utils.head(person, 0)))
    rec("na_counts", dplyr.collect(dplyr.summarise(person, e(
        "dplyr::across(dplyr::everything(), ~ sum(as.integer(is.na(.x)), na.rm = TRUE))"))))
    joined = dplyr.inner_join(person, cdm["observation_period"], by="person_id")
    obs = dplyr.summarise(
        dplyr.group_by(joined, e("gender_concept_id")),
        n_persons=e("dplyr::n_distinct(person_id)"), n_periods=e("dplyr::n()"),
        first_start=e("min(observation_period_start_date, na.rm = TRUE)"),
        last_end=e("max(observation_period_end_date, na.rm = TRUE)"))
    rec("obs_by_gender", dplyr.collect(obs))
    demo = dplyr.count(
        dplyr.mutate(dplyr.filter(person, e("year_of_birth >= 1950")),
                     decade=e("floor(year_of_birth / 10) * 10")),
        e("gender_concept_id"), e("decade"), name="n")
    assert demo.is_lazy_table  # still a query: nothing has been executed for it yet
    rec("demo_sql", R(base.as_character, dbplyr.sql_render(demo)))
    rec("demo", dplyr.collect(demo))
    kept = dplyr.compute(demo, name="omb_demo", temporary=False)
    rec("demo_persisted", dplyr.collect(kept))
    cdm = cc.generate_concept_cohort_set(cdm, concept_set={"gi_bleed": 192671, "celecoxib": 1118084},
                                         name="gi")
    gi = cdm["gi"]
    rec("cohort_classes", R(base["class"], gi))
    rec("cohort_members", dplyr.collect(gi))
    rec("cohort_count", og.cohort_count(gi))
    rec("attrition", og.attrition(gi))
    rec("settings", og.settings(gi))
    rec("summary", base.summary(cdm))
    DBI.db_execute(con, f"CREATE TABLE {write_schema}.omb_big (id BIGINT)")
    DBI.db_execute(con, f"INSERT INTO {write_schema}.omb_big VALUES (9007199254740993), (NULL)")
    DBI.db_begin(con)
    DBI.db_execute(con, f"INSERT INTO {write_schema}.omb_big VALUES (1)")
    DBI.db_rollback(con)
    rec("big", dplyr.collect(dplyr.tbl(con, DBI.id(schema=write_schema, table="omb_big"))))
    tables = DBI.db_get_query(con, "SELECT table_name FROM information_schema.tables WHERE "
                                   f"table_schema = '{write_schema}' AND table_type = 'BASE TABLE'")
    rec("write_tables", R(base["sort"], R(base["[["], tables, "table_name")))
    cc.cdm_disconnect(cdm)
    rec("valid_after_disconnect", R(DBI.db_is_valid, con))
    return res


# Results whose row order is undefined *upstream*: omopgenerics' arrange.cdm_table maps
# arrange() on lazy CDM tables to dbplyr::window_order(), so the SQL has no ORDER BY in
# native R either (see test_upstream_cdm_arrange_has_no_order_by). They are compared as
# multisets: duplicates, missing and extra rows still fail (ADR 0009).
SPEC = {"results": {k: {"ordered": False} for k in (
    "person_ids", "obs_by_gender", "demo", "demo_persisted", "cohort_members", "attrition",
    "cohort_count", "settings", "summary")}}
# head(person, 0) by construction: compares the person table's column names and types
# only. Declared so the empty-result policy (ADR 0009, Phase 5C) accepts the schema match.
SPEC["results"]["person_types"] = {"expected_empty": "head(person, 0): schema and column types only"}


def _normalise(res, cdm_schema, write_schema):
    """Make the two independent databases comparable: schema names in SQL and the run date
    (checked to be today, then masked)."""
    import datetime
    out = json.loads(json.dumps(res))
    sql = out["demo_sql"]["data"]["value"]
    sql[0] = sql[0].replace(cdm_schema, "<cdm>").replace(write_schema, "<write>")
    days = {datetime.date.today().isoformat(),
            (datetime.date.today() - datetime.timedelta(days=1)).isoformat()}
    s = out["summary"]["data"]
    for i, name in enumerate(s["variable_name"]):
        if name == "snapshot_date":
            assert s["estimate_value"][i] in days
            s["estimate_value"][i] = "<run date>"
    return out


@pytest.mark.parametrize("backend", BACKENDS)
def test_database_workflow_equivalence(backend, P, source_cdm, omop_data, tmp_path):  # noqa: F811
    pg = _pg_env() if backend == "postgres" else None
    a_cdm, a_write = _schemas(backend, "r")
    b_cdm, b_write = _schemas(backend, "py")
    try:
        with _environ(pg or {}):
            ref = run_native(backend, a_cdm, a_write, tmp_path / "native.duckdb" if backend == "duckdb"
                             else None, tmp_path, omop_data, pg)
            got = run_bridge(P, backend, b_cdm, b_write, tmp_path / "bridge.duckdb", source_cdm)
    finally:
        if pg:
            with _environ(pg):
                _drop_schemas(P, backend, [a_cdm, a_write, b_cdm, b_write])
    ref, got = _normalise(ref, a_cdm, a_write), _normalise(got, b_cdm, b_write)
    results = compare_outputs(got, ref, SPEC)
    failed = [x for x in results if x.status == FAILED]
    if failed:
        keep = Path(os.environ.get("OMOPBRIDGE_VALIDATION_DIR", ROOT / "validation-results")) / \
            f"5b-{backend}-{uuid.uuid4().hex[:8]}"
        keep.mkdir(parents=True)
        (keep / "reference.json").write_text(json.dumps(ref))
        (keep / "bridge.json").write_text(json.dumps(got))
        (keep / "report.json").write_text(json.dumps([x.to_dict() for x in results], indent=2))
        pytest.fail(f"{len(failed)} result(s) differ; evidence in {keep}: " +
                    "; ".join(f"{x.name}: {x.differences[:3]}" for x in failed))
    assert len(results) == 20 and overall_status(results) in (EXACT, EQUIVALENT)
    assert next(x for x in results if x.name == "person_ids").nrow == (GIBLEED_PERSONS, GIBLEED_PERSONS)
    # sanity: the comparison covered real content, not empty results
    d = ref
    assert d["person_count"]["data"]["n"] == [str(GIBLEED_PERSONS)]  # integer64 count
    assert d["person_ids"]["nrow"] == [GIBLEED_PERSONS]
    assert all(n > 0 for n in d["cohort_count"]["data"]["number_records"])
    assert d["big"]["data"]["id"] == ["9007199254740993", None]       # rolled-back row absent
    assert {"gi", "gi_attrition", "gi_set", "omb_demo", "omb_big"} <= set(d["write_tables"]["data"]["value"])
    assert "GROUP BY" in d["demo_sql"]["data"]["value"][0]
    assert d["valid_after_disconnect"]["data"]["value"] == [False]
    if pg:
        assert pg.get("PGPASSWORD", "\0") not in json.dumps(got)


def test_upstream_cdm_arrange_has_no_order_by(P, source_cdm, tmp_path):
    """Records the upstream behaviour behind UNORDERED, identically in native R and here."""
    DBI, dplyr, dbplyr, base, cc = (P[k] for k in ("DBI", "dplyr", "dbplyr", "base", "CDMConnector"))
    con = _connect(P, "duckdb", tmp_path / "order.duckdb")
    try:
        cc.copy_cdm_to(con, source_cdm, schema="main")
        cdm = cc.cdm_from_con(con, cdm_schema="main", write_schema="main")
        on_cdm = base.as_character(dbplyr.sql_render(dplyr.arrange(cdm["person"], r.expr("person_id"))))
        plain = base.as_character(dbplyr.sql_render(dplyr.arrange(dplyr.tbl(con, "person"),
                                                                   r.expr("person_id"))))
        assert "ORDER BY" not in on_cdm and "ORDER BY" in plain
    finally:
        DBI.db_disconnect(con, shutdown=True)  # release DuckDB's file lock for native R
    native = subprocess.run(
            ["Rscript", "--no-init-file", "-e",
             'con <- DBI::dbConnect(duckdb::duckdb(), dbdir = commandArgs(TRUE)[1]);'
             'cdm <- CDMConnector::cdmFromCon(con, "main", "main");'
             'cat(grepl("ORDER BY", dbplyr::sql_render(dplyr::arrange(cdm$person, person_id))))',
             str(tmp_path / "order.duckdb")], capture_output=True, text=True)
    assert native.stdout.strip().endswith("FALSE"), native.stderr[-2000:]


# -- lazy execution evidence (bridge side) -------------------------------------------------
def test_inspection_never_executes_queries(P, source_cdm, tmp_path):
    """Drop the table behind a lazy reference: everything that does not run a query must
    still work, and the first real query must fail. So inspection, metadata and conversion
    guards never touched the database."""
    DBI, dplyr, dbplyr, base, cc = (P[k] for k in ("DBI", "dplyr", "dbplyr", "base", "CDMConnector"))
    con = _connect(P, "duckdb", tmp_path / "lazy.duckdb")
    try:
        DBI.db_execute(con, "CREATE TABLE big AS SELECT range AS id, range % 7 AS grp "
                            "FROM range(2000000)")
        lazy = dplyr.tbl(con, "big")
        query = dplyr.summarise(dplyr.group_by(dplyr.filter(lazy, r.expr("id %% 2 == 0")),
                                               r.expr("grp")), n=r.expr("dplyr::n()"))
        sql = base.as_character(dbplyr.sql_render(query))
        assert "WHERE" in sql and "GROUP BY" in sql      # filter + aggregation pushed down
        DBI.db_execute(con, "DROP TABLE big")             # the data is gone from here on
        assert query.is_lazy_table and lazy.is_lazy_table
        assert "tbl_lazy" in repr(query) and query.attribute_names
        with pytest.raises(ConversionError, match="collect"):
            query.to_pandas()
        with pytest.raises(ConversionError, match="collect"):
            lazy.to_python(converter="pandas")
        assert dplyr.function_metadata("collect")["name"] == "collect"   # Phase 4 metadata
        assert base.as_character(dbplyr.sql_render(query)) == sql      # rendering is offline
        with pytest.raises(RExecutionError, match="big"):
            dplyr.collect(query)                         # the first execution hits the DB
    finally:
        DBI.db_disconnect(con, shutdown=True)


def test_only_reduced_results_cross_into_python(P, tmp_path):
    DBI, dplyr, base = P["DBI"], P["dplyr"], P["base"]
    con = _connect(P, "duckdb", tmp_path / "reduce.duckdb")
    try:
        DBI.db_execute(con, "CREATE TABLE t AS SELECT range AS id, range % 5 AS g FROM range(1000000)")
        q = dplyr.arrange(dplyr.count(dplyr.tbl(con, "t"), r.expr("g"), name="n"), r.expr("g"))
        out = dplyr.collect(q).to_pandas()
        assert out.shape == (5, 2) and out["n"].tolist() == [200000] * 5
        assert int(base.nrow(dplyr.collect(q))) == 5
    finally:
        DBI.db_disconnect(con, shutdown=True)


def test_connection_lifecycle_errors_and_transactions(P, tmp_path):
    DBI, dplyr, duckdb = P["DBI"], P["dplyr"], P["duckdb"]
    con = _connect(P, "duckdb", tmp_path / "life.duckdb")
    DBI.db_execute(con, "CREATE TABLE t (x INTEGER)")
    with pytest.raises(RExecutionError) as err:          # database errors keep R's message
        DBI.db_get_query(con, "SELECT * FROM no_such_table")
    assert "no_such_table" in err.value.r_message
    DBI.db_begin(con)
    DBI.db_execute(con, "INSERT INTO t VALUES (1)")
    with pytest.raises(RExecutionError):
        DBI.db_execute(con, "INSERT INTO t VALUES ('not a number')")
    DBI.db_rollback(con)                                 # failed transaction rolled back
    assert int(DBI.db_get_query(con, "SELECT count(*) AS n FROM t").to_pandas()["n"][0]) == 0
    DBI.db_begin(con)
    DBI.db_execute(con, "INSERT INTO t VALUES (2)")
    DBI.db_commit(con)
    assert int(DBI.db_get_query(con, "SELECT count(*) AS n FROM t").to_pandas()["n"][0]) == 1
    DBI.db_execute(con, "CREATE TEMPORARY TABLE tmp AS SELECT 1 AS y")
    assert DBI.db_exists_table(con, "tmp") is True
    DBI.db_disconnect(con, shutdown=True)
    assert DBI.db_is_valid(con) is False
    with pytest.raises(RExecutionError):                 # use after close is an R error
        DBI.db_get_query(con, "SELECT 1")
    con2 = _connect(P, "duckdb", tmp_path / "life.duckdb")   # permanent data persisted,
    try:                                                     # temporary table did not
        assert DBI.db_exists_table(con2, "t") is True and DBI.db_exists_table(con2, "tmp") is False
        assert dplyr.collect(dplyr.tbl(con2, "t")).to_pandas()["x"].tolist() == [2]
    finally:
        DBI.db_disconnect(con2, shutdown=True)
