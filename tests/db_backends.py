"""Database-engine configuration shared by the database tests (kept separate from the
analytical tests themselves, so the same tests run on every configured engine).

Engines:
- ``duckdb``: always available (in-process; fresh database per test);
- ``postgres``: only when ``OMOPBRIDGE_POSTGRES_URL`` names a **disposable** server
  (``postgresql://user:password@host:port/db``). Each test gets its own uniquely named
  schemas, dropped afterwards. Never point this at an institutional database.

A future single validation runner can select engines by setting the environment; the
tests need no changes.
"""
import os
import uuid
from contextlib import contextmanager
from urllib.parse import unquote, urlparse

import pytest

POSTGRES_URL_VAR = "OMOPBRIDGE_POSTGRES_URL"


def backends():
    """pytest parameters: duckdb always; postgres skipped (with the reason) unless configured."""
    return ["duckdb", pytest.param("postgres", marks=pytest.mark.skipif(
        not os.environ.get(POSTGRES_URL_VAR),
        reason=f"PostgreSQL NOT VALIDATED: {POSTGRES_URL_VAR} is not set (disposable server only)"))]


def postgres_env():
    """libpq environment from OMOPBRIDGE_POSTGRES_URL (password never printed)."""
    u = urlparse(os.environ[POSTGRES_URL_VAR])
    if u.scheme not in ("postgres", "postgresql"):
        raise ValueError(f"{POSTGRES_URL_VAR} must be postgresql://user:pass@host:port/db")
    return {"PGHOST": u.hostname or "localhost", "PGPORT": str(u.port or 5432),
            "PGUSER": unquote(u.username or ""), "PGPASSWORD": unquote(u.password or ""),
            "PGDATABASE": (u.path or "/").lstrip("/") or "postgres"}


@contextmanager
def connection(backend, r, DBI):
    """A fresh connection with exact 64-bit integers, plus disposable data and write schemas.

    Yields (con, data_schema, write_schema). Everything created is dropped afterwards."""
    if backend == "duckdb":
        con = r.eval("DBI::dbConnect(duckdb::duckdb(), bigint = 'integer64')", convert="preserve")
        data, write = "main", "scratch"
        DBI.dbExecute(con, f"CREATE SCHEMA {write}")
        try:
            yield con, data, write
        finally:
            DBI.dbDisconnect(con, shutdown=True)
        return
    env = postgres_env()
    tag = uuid.uuid4().hex[:8]
    data, write = f"omb_data_{tag}", f"omb_write_{tag}"
    con = r.eval(
        "function(h, p, u, pw, d) DBI::dbConnect(RPostgres::Postgres(), host = h, port = as.integer(p), "
        "user = u, password = pw, dbname = d, bigint = 'integer64')", convert="preserve")
    from omopbridge import import_package
    con = import_package("base").do_call(con, {"h": env["PGHOST"], "p": env["PGPORT"], "u": env["PGUSER"],
                                                "pw": env["PGPASSWORD"], "d": env["PGDATABASE"]})
    try:
        for s in (data, write):
            DBI.dbExecute(con, f"CREATE SCHEMA {s}")
        yield con, data, write
    finally:
        try:
            for s in (data, write):
                DBI.dbExecute(con, f"DROP SCHEMA IF EXISTS {s} CASCADE")
        finally:
            DBI.dbDisconnect(con)
