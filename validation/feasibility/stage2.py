"""Stage-2 analytical feasibility (rJava, SqlRender, DatabaseConnector, FeatureExtraction,
PatientLevelPrediction). Every step runs in a disposable subprocess (a JVM or reticulate
crash cannot take the caller down), once through OMOPBridge and once in native R, each on
its own temporary copy of the GiBleed DuckDB file. Usage: stage2.py STEP [STEP ...]
Requires JAVA_HOME (user-owned JDK) and the feasibility environment (stage2_install.py)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

GIBLEED = Path(os.path.expanduser("~/.cache/omopbridge/perf/gibleed.duckdb"))

PY_HEAD = textwrap.dedent('''
    import json, sys
    from omopbridge import Environment, import_package, r
    Environment("feasibility", isolated=False).activate()
    base = import_package("base")
    DB = sys.argv[1]
    def out(d): print("RESULT " + json.dumps(d, default=str))
''')
R_HEAD = '.libPaths(c(LIB, .libPaths())); DB <- commandArgs(TRUE)[1]; out <- function(x) cat("RESULT", jsonlite::toJSON(x, auto_unbox = TRUE, digits = NA), "\\n")'

STEPS = {
    "rjava": (
        '''rj = import_package("rJava"); rj[".jinit"]()
out({"java_version": base.as_character(rj[".jcall"]("java/lang/System", "S", "getProperty", "java.version")),
     "arch": base.as_character(rj[".jcall"]("java/lang/System", "S", "getProperty", "os.arch")),
     "sum": base.as_numeric(rj[".jcall"]("java/lang/Math", "I", "addExact", base.as_integer(2), base.as_integer(40)))})''',
        '''library(rJava); .jinit(); out(list(java_version = .jcall("java/lang/System", "S", "getProperty", "java.version"),
  arch = .jcall("java/lang/System", "S", "getProperty", "os.arch"), sum = .jcall("java/lang/Math", "I", "addExact", 2L, 40L)))'''),
    "sql": (
        '''sr = import_package("SqlRender"); dc = import_package("DatabaseConnector")
sql = "SELECT TOP 5 person_id FROM @schema.person ORDER BY person_id;"
pg = sr.translate(sr.render(sql, schema="cdm"), targetDialect="postgresql")
ss = sr.translate(sr.render(sql, schema="cdm"), targetDialect="sql server")
details = dc.createConnectionDetails(dbms="duckdb", server=DB)
con = dc.connect(details)
n = dc.renderTranslateQuerySql(con, "SELECT COUNT(*) AS n FROM @cdm_schema.person;", cdm_schema="main")
ids = dc.querySql(con, "SELECT person_id FROM main.person ORDER BY person_id LIMIT 3")
dc.disconnect(con)
out({"pg": str(pg), "sqlserver": str(ss), "con_classes": list(con.classes), "n": n.to_pandas().iloc[0, 0],
     "ids": ids.to_pandas().iloc[:, 0].tolist()})''',
        '''library(SqlRender); library(DatabaseConnector); sql <- "SELECT TOP 5 person_id FROM @schema.person ORDER BY person_id;"
pg <- translate(render(sql, schema = "cdm"), targetDialect = "postgresql"); ss <- translate(render(sql, schema = "cdm"), targetDialect = "sql server")
con <- connect(createConnectionDetails(dbms = "duckdb", server = DB))
n <- renderTranslateQuerySql(con, "SELECT COUNT(*) AS n FROM @cdm_schema.person;", cdm_schema = "main"); ids <- querySql(con, "SELECT person_id FROM main.person ORDER BY person_id LIMIT 3")
disconnect(con); out(list(pg = as.character(pg), sqlserver = as.character(ss), n = n[1, 1], ids = ids[[1]]))'''),
}


def run(step):
    py_body, r_body = STEPS[step]
    results = {}
    for side in ("omopbridge", "native_r"):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "gibleed.duckdb")
            shutil.copy(GIBLEED, db)                       # never touch the checksummed original
            if side == "omopbridge":
                cmd = [sys.executable, "-c", PY_HEAD + py_body, db]
            else:
                from omopbridge import Environment
                lib = str(Environment("feasibility", isolated=False).library)
                cmd = ["Rscript", "-e", f'LIB <- "{lib}"; {R_HEAD}; suppressPackageStartupMessages({{{r_body}}})', db]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
            lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
            results[side] = json.loads(lines[-1][7:]) if (p.returncode == 0 and lines) else \
                {"error": f"exit {p.returncode}: {(p.stderr or p.stdout)[-1500:]}"}
    return results


if __name__ == "__main__":
    for step in sys.argv[1:]:
        print(step, json.dumps(run(step), default=str)[:3000], flush=True)
