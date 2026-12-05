"""OMOPBridge side of the patient_profiles benchmark: the calls in reference.R,
made through OMOPBridge's Python proxies in an independent process."""
import math

from validation.bridge import Recorder

from omopbridge import import_package, r

rec = Recorder.from_argv()
p = rec.params
pp, cc, omock, og, dplyr = (import_package(n) for n in
                            ("PatientProfiles", "CDMConnector", "omock", "omopgenerics", "dplyr"))
cdm = omock.mockCdmFromDataset("GiBleed", source="duckdb")
rec.record_inputs(cdm, p["input_tables"])
cdm = cc.generateConceptCohortSet(cdm, conceptSet={k: int(v) for k, v in p["concepts"].items()},
                                  name="conditions", end="observation_period_end_date")
rec.record("cohort_members", dplyr.collect(cdm["conditions"]))
rec.record("cohort_counts", og.cohortCount(cdm["conditions"]))
rec.record("cohort_attrition", og.attrition(cdm["conditions"]))
x = pp.addDemographics(cdm["conditions"], ageGroup=[list(map(float, g)) for g in p["age_group"]])
x = pp.addCohortIntersectFlag(x, targetCohortTable="conditions", window=[[-math.inf, -1.0]])
x = pp.addCohortIntersectCount(x, targetCohortTable="conditions", window=[[1.0, math.inf]])
x = pp.addTableIntersectCount(x, tableName="visit_occurrence", window=[[-365.0, -1.0]])
x = pp.addConceptIntersectFlag(x, conceptSet={"acetaminophen": int(p["acetaminophen"])},
                               window=[[-30.0, 30.0]])
x = pp.addInObservation(x, indexDate="cohort_end_date")
x = pp.addDateOfBirth(x)
x = dplyr.collect(x)
rec.record("profiles", x)
s = pp.summariseResult(x, group=r.vector(["cohort_definition_id"], "list"),
                       strata=r.vector(["sex"], "list"))
rec.record("summary", s)
rec.record("summary_settings", og.settings(s))
og.cdmDisconnect(cdm)
rec.write()
