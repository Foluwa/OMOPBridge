"""OMOPBridge side of the cohort_characteristics benchmark: the calls in reference.R,
made through OMOPBridge's Python proxies in an independent process."""
import math

from validation.bridge import Recorder

from omopbridge import import_package, r

rec = Recorder.from_argv()
p = rec.params
cc, pp, cdmc, omock, og, dplyr = (import_package(n) for n in (
    "CohortCharacteristics", "PatientProfiles", "CDMConnector", "omock", "omopgenerics", "dplyr"))
cdm = omock.mockCdmFromDataset("GiBleed", source="duckdb")
rec.record_inputs(cdm, p["input_tables"])
cdm = cdmc.generateConceptCohortSet(cdm, conceptSet={k: int(v) for k, v in p["concepts"].items()},
                                    name="conditions", end="observation_period_end_date")
rec.record("cohort_members", dplyr.collect(cdm["conditions"]))
cohort = pp.addSex(cdm["conditions"])


def rs(name, x):
    rec.record(name, x)
    rec.record(name + "_settings", og.settings(x))


rs("cohort_count", cc.summariseCohortCount(cdm["conditions"]))
rs("cohort_attrition", cc.summariseCohortAttrition(cdm["conditions"]))
rs("characteristics", cc.summariseCharacteristics(
    cohort, strata=r.vector(["sex"], "list"),
    ageGroup={k: [float(a) for a in v] for k, v in p["age_group"].items()},
    tableIntersectCount={"Visits in prior year": {"tableName": "visit_occurrence",
                                                  "window": [float(w) for w in p["visit_window"]]}},
    cohortIntersectFlag={"Conditions any time prior": {"targetCohortTable": "conditions",
                                                       "window": [-math.inf, -1.0]}}))
rs("overlap", cc.summariseCohortOverlap(cdm["conditions"]))
rs("timing", cc.summariseCohortTiming(cdm["conditions"]))
rs("large_scale", cc.summariseLargeScaleCharacteristics(
    cdm["conditions"], window=[[float(a) for a in w] for w in p["lsc_windows"]],
    eventInWindow="condition_occurrence", episodeInWindow="drug_exposure"))
og.cdmDisconnect(cdm)
rec.write()
