"""Stage 2 feasibility installs into the isolated environment library.
Requires JAVA_HOME (a user-owned JDK; see docs/validation/reports/analytical-feasibility-stage2.md).
On macOS these are CRAN binaries; on Linux (experiment 8a, docs/validation/reports/linux-experiment-8a.md)
CRAN serves sources, so a working compiler toolchain (or a binary repository such as P3M) is
needed. jsonlite (result records), duckdb (DatabaseConnector's DuckDB driver) and reticulate
(PatientLevelPrediction's Python models; scikit-learn in the Python environment) are listed
explicitly so an empty environment gets everything the steps use."""
import os
from omopbridge import Environment
assert os.environ.get("JAVA_HOME"), "set JAVA_HOME to a user-owned JDK first"
env = Environment("feasibility", isolated=False)
for pkg in ["jsonlite", "duckdb", "rJava", "SqlRender", "DatabaseConnector", "ParallelLogger", "Cyclops",
            "FeatureExtraction", "PatientLevelPrediction", "reticulate"]:
    try:
        res = env.install(pkg)
        print(f"{pkg:24s} OK  {getattr(res, 'version', res)}")
    except Exception as e:
        print(f"{pkg:24s} ERR {type(e).__name__}: {str(e).splitlines()[0][:160]}")
