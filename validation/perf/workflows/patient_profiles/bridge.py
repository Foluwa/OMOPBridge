"""patient_profiles: PatientProfiles enrichment computed in the database, then collected and converted."""
from validation.perf_recorder import PerfRecorder
rec = PerfRecorder.from_argv(); p = rec.params
with rec.phase("runtime_init"):
    from omopbridge import import_package, r
    base = import_package("base")
with rec.phase("load_packages"):
    cdmc, og, pp, dplyr = (import_package(n) for n in ("CDMConnector", "omopgenerics", "PatientProfiles", "dplyr"))
with rec.phase("connect"):
    con, cdm = rec.connect(p)
with rec.phase("setup_cohorts"):
    cdm = cdmc.generateConceptCohortSet(
        cdm, conceptSet={"target": int(p["concepts"]["target_drug"]), "outcome": int(p["concepts"]["outcome_condition"])},
        name="perf_cohorts", limit="first", end="observation_period_end_date")
import math


def profiles_compute():
    x = pp.addDemographics(cdm["perf_cohorts"], ageGroup=[[0.0, 49.0], [50.0, 64.0], [65.0, 150.0]])
    x = pp.addCohortIntersectFlag(x, targetCohortTable="perf_cohorts", targetCohortId=2,
                                  window=[[1.0, math.inf]], nameStyle="outcome_after")
    x = pp.addTableIntersectCount(x, tableName="condition_occurrence", window=[[-365.0, -1.0]],
                                  nameStyle="prior_conditions")
    return dplyr.compute(x, name="perf_profiles", temporary=False, overwrite=True)


profiles = rec.step("add_profiles_compute", profiles_compute)
collected = rec.step("collect", lambda: dplyr.collect(profiles))
frame = rec.step("convert_to_pandas", lambda: collected.to_pandas())
rec.size("collected_rows", len(frame)); rec.size("collected_columns", frame.shape[1])
rec.output("profile_counts", dplyr.collect(dplyr.count(profiles, r.expr("cohort_definition_id"), r.expr("sex"),
                                                       r.expr("age_group"), r.expr("outcome_after"))))
rec.output("prior_conditions_total", dplyr.collect(dplyr.summarise(
    profiles, total=r.expr("sum(prior_conditions, na.rm = TRUE)"), n=r.expr("dplyr::n()"))))
import_package("DBI").dbDisconnect(con, shutdown=True)
rec.write()
