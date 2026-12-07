"""Stage 2 feasibility installs into the isolated environment library (binaries only).
Requires JAVA_HOME (a user-owned JDK; see docs/feasibility/analytical-feasibility-stage2.md)."""
import os
from omopbridge import Environment
assert os.environ.get("JAVA_HOME"), "set JAVA_HOME to a user-owned JDK first"
env = Environment("feasibility", isolated=False)
for pkg in ["rJava", "SqlRender", "DatabaseConnector", "ParallelLogger", "Cyclops", "FeatureExtraction",
            "PatientLevelPrediction"]:
    try:
        res = env.install(pkg)
        print(f"{pkg:24s} OK  {getattr(res, 'version', res)}")
    except Exception as e:
        print(f"{pkg:24s} ERR {type(e).__name__}: {str(e).splitlines()[0][:160]}")
