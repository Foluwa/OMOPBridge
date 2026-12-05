"""cohort_characteristics: summariseCharacteristics of the target cohort."""
from validation.perf_recorder import PerfRecorder
rec = PerfRecorder.from_argv(); p = rec.params
with rec.phase("runtime_init"):
    from omopbridge import import_package, r
    base = import_package("base")
with rec.phase("load_packages"):
    cdmc, og, cc, pp = (import_package(n) for n in ("CDMConnector", "omopgenerics", "CohortCharacteristics", "PatientProfiles"))
with rec.phase("connect"):
    con, cdm = rec.connect(p)
with rec.phase("setup_cohorts"):
    cdm = cdmc.generateConceptCohortSet(
        cdm, conceptSet={"target": int(p["concepts"]["target_drug"]), "outcome": int(p["concepts"]["outcome_condition"])},
        name="perf_cohorts", limit="first", end="observation_period_end_date")
import math
res = rec.step("summarise_characteristics", lambda: cc.summariseCharacteristics(
    cdm["perf_cohorts"], cohortId=1, ageGroup={"<50": [0.0, 49.0], "50-64": [50.0, 64.0], "65+": [65.0, 150.0]},
    cohortIntersectFlag={"Outcome any time prior": {"targetCohortTable": "perf_cohorts", "targetCohortId": 2,
                                                    "window": [-math.inf, -1.0]}}))
frame = rec.step("convert_to_pandas", lambda: res.to_pandas())
rec.size("result_rows", len(frame))
rec.output("characteristics", res)
import_package("DBI").dbDisconnect(con, shutdown=True)
rec.write()
