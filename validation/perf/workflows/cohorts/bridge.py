"""cohorts: CDMConnector concept cohorts; lazy SQL build, database compute, collect, convert."""
from validation.perf_recorder import PerfRecorder
rec = PerfRecorder.from_argv(); p = rec.params
with rec.phase("runtime_init"):
    from omopbridge import import_package, r
    base = import_package("base")
with rec.phase("load_packages"):
    cdmc, og, dplyr, dbplyr = (import_package(n) for n in ("CDMConnector", "omopgenerics", "dplyr", "dbplyr"))
with rec.phase("connect"):
    con, cdm = rec.connect(p)
DBI = import_package("DBI")
cdm = rec.step("generate_concept_cohorts", lambda: cdmc.generateConceptCohortSet(
    cdm, conceptSet={"target": int(p["concepts"]["target_drug"]), "outcome": int(p["concepts"]["outcome_condition"])},
    name="perf_cohorts", limit="first", end="observation_period_end_date"))
counts = rec.step("cohort_count", lambda: og.cohortCount(cdm["perf_cohorts"]))


def build():
    q = dplyr.count(dplyr.filter(cdm["person"], r.expr("year_of_birth >= 1900")),
                    r.expr("gender_concept_id"), r.expr("year_of_birth"), name="n")
    dbplyr.sql_render(q)
    return q


query = rec.step("lazy_sql_build", build)
stored = rec.step("database_compute", lambda: dplyr.compute(query, name="perf_demo", temporary=False, overwrite=True))
person = rec.step("collect", lambda: dplyr.collect(cdm["person"]))
frame = rec.step("convert_to_pandas", lambda: person.to_pandas())
rec.size("collected_rows", len(frame)); rec.size("collected_columns", frame.shape[1])
rec.output("cohort_count", counts)
rec.output("cohort_attrition", og.attrition(cdm["perf_cohorts"]))
rec.output("demo_counts", dplyr.collect(stored))
rec.output("person_rows", base.data_frame(n=len(frame)))
DBI.dbDisconnect(con, shutdown=True)
rec.write()
