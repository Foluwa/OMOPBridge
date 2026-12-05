"""OMOPBridge side of the cohort_survival benchmark: the calls in reference.R,
made through OMOPBridge's Python proxies in an independent process."""
from validation.bridge import Recorder

from omopbridge import import_package, r

rec = Recorder.from_argv()
p = rec.params
cs, og, dplyr, base = (import_package(n) for n in ("CohortSurvival", "omopgenerics", "dplyr", "base"))
base.set_seed(p["seed"])  # mockMGUS2cdm draws observation_period_id with an unseeded sample()
cdm = cs.mockMGUS2cdm()
rec.record_inputs(cdm, p["input_tables"])
x = cs.addCohortSurvival(cdm["mgus_diagnosis"], cdm, outcomeCohortTable="death_cohort")
rec.record("survival_cohort", dplyr.collect(x))
strata = r.vector([p["strata"]], "list")
s = cs.estimateSingleEventSurvival(cdm, targetCohortTable="mgus_diagnosis",
                                   outcomeCohortTable="death_cohort", strata=strata)
rec.record("single_event", s)
rec.record("single_event_settings", og.settings(s))
a = cs.asSurvivalResult(s)
rec.record("single_event_survival", a)
for at in ("events", "summary", "attrition"):
    rec.record("single_event_" + at, base.attr(a, at))
rec.record("risk_table", cs.riskTable(s, type="tibble"))
cr = cs.estimateCompetingRiskSurvival(cdm, targetCohortTable="mgus_diagnosis",
                                      outcomeCohortTable="progression",
                                      competingOutcomeCohortTable="death_cohort", strata=strata)
rec.record("competing_risk", cr)
rec.record("competing_risk_settings", og.settings(cr))
rec.record("competing_risk_survival", cs.asSurvivalResult(cr))
og.cdmDisconnect(cdm)
rec.write()
