"""incidence_prevalence: denominator cohorts, then yearly incidence of the outcome."""
from validation.perf_recorder import PerfRecorder
rec = PerfRecorder.from_argv(); p = rec.params
with rec.phase("runtime_init"):
    from omopbridge import import_package, r
    base = import_package("base")
with rec.phase("load_packages"):
    cdmc, og, ip = (import_package(n) for n in ("CDMConnector", "omopgenerics", "IncidencePrevalence"))
with rec.phase("connect"):
    con, cdm = rec.connect(p)
with rec.phase("setup_cohorts"):
    cdm = cdmc.generateConceptCohortSet(
        cdm, conceptSet={"target": int(p["concepts"]["target_drug"]), "outcome": int(p["concepts"]["outcome_condition"])},
        name="perf_cohorts", limit="first", end="observation_period_end_date")
cdm = rec.step("generate_denominator", lambda: ip.generateDenominatorCohortSet(
    cdm, name="perf_denominator", ageGroup=[[0.0, 64.0], [65.0, 150.0]], sex=["Male", "Female", "Both"]))
inc = rec.step("estimate_incidence", lambda: ip.estimateIncidence(
    cdm, denominatorTable="perf_denominator", outcomeTable="perf_cohorts", outcomeCohortId=2,
    interval="years", repeatedEvents=False))
frame = rec.step("convert_to_pandas", lambda: inc.to_pandas())
rec.size("result_rows", len(frame))
rec.output("denominator_counts", og.cohortCount(cdm["perf_denominator"]))
rec.output("incidence", inc)
import_package("DBI").dbDisconnect(con, shutdown=True)
rec.write()
