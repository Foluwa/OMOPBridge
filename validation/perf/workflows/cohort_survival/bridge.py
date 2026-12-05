"""cohort_survival: single-event survival from target to outcome."""
from validation.perf_recorder import PerfRecorder
rec = PerfRecorder.from_argv(); p = rec.params
with rec.phase("runtime_init"):
    from omopbridge import import_package, r
    base = import_package("base")
with rec.phase("load_packages"):
    cdmc, og, cs = (import_package(n) for n in ("CDMConnector", "omopgenerics", "CohortSurvival"))
with rec.phase("connect"):
    con, cdm = rec.connect(p)
with rec.phase("setup_cohorts"):
    cdm = cdmc.generateConceptCohortSet(
        cdm, conceptSet={"target": int(p["concepts"]["target_drug"]), "outcome": int(p["concepts"]["outcome_condition"])},
        name="perf_cohorts", limit="first", end="observation_period_end_date")
surv = rec.step("estimate_survival", lambda: cs.estimateSingleEventSurvival(
    cdm, targetCohortTable="perf_cohorts", targetCohortId=1, outcomeCohortTable="perf_cohorts", outcomeCohortId=2))
frame = rec.step("convert_to_pandas", lambda: surv.to_pandas())
rec.size("result_rows", len(frame))
rec.output("survival", surv)
import_package("DBI").dbDisconnect(con, shutdown=True)
rec.write()
