"""OMOPBridge side of the incidence_prevalence benchmark: the same calls as reference.R,
made through OMOPBridge's Python proxies in an independent process."""
import datetime

from validation.bridge import Recorder

from omopbridge import import_package

rec = Recorder.from_argv()
p = rec.params
ip, og, dplyr, base = (import_package(n) for n in ("IncidencePrevalence", "omopgenerics",
                                                   "dplyr", "base"))
base.set_seed(p["seed"])
cdm = ip.mockIncidencePrevalence(sampleSize=p["sample_size"], outPre=p["out_pre"], seed=p["seed"])
rec.record("input_person", dplyr.collect(cdm["person"]))
rec.record("input_observation_period", dplyr.collect(cdm["observation_period"]))
rec.record("input_outcome", dplyr.collect(cdm["outcome"]))

cdm = ip.generateDenominatorCohortSet(
    cdm, name="denominator", cohortDateRange=[datetime.date.fromisoformat(d) for d in p["cohort_date_range"]],
    ageGroup=[list(map(float, g)) for g in p["age_groups"]], sex=p["sex"],
    daysPriorObservation=p["days_prior_observation"])
rec.record("denominator_members", dplyr.collect(cdm["denominator"]))
rec.record("denominator_settings", og.settings(cdm["denominator"]))
rec.record("denominator_counts", og.cohortCount(cdm["denominator"]))
rec.record("denominator_attrition", og.attrition(cdm["denominator"]))
rec.record("outcome_members", dplyr.collect(cdm["outcome"]))
rec.record("outcome_counts", og.cohortCount(cdm["outcome"]))

inc = ip.estimateIncidence(cdm, denominatorTable="denominator", outcomeTable="outcome",
                           interval=p["interval"], repeatedEvents=p["repeated_events"],
                           completeDatabaseIntervals=p["complete_database_intervals"])
rec.record("incidence_classes", base["class"].invoke([inc], {}, convert="preserve"))
rec.record("incidence_result", inc)
rec.record("incidence_settings", og.settings(inc))
rec.record("incidence_estimates", ip.asIncidenceResult(inc))

pp = ip.estimatePointPrevalence(cdm, denominatorTable="denominator", outcomeTable="outcome",
                                interval=p["interval"])
rec.record("point_prevalence_result", pp)
rec.record("point_prevalence_settings", og.settings(pp))
rec.record("point_prevalence_estimates", ip.asPrevalenceResult(pp))

per = ip.estimatePeriodPrevalence(cdm, denominatorTable="denominator", outcomeTable="outcome",
                                  interval=p["interval"],
                                  completeDatabaseIntervals=p["complete_database_intervals"])
rec.record("period_prevalence_result", per)
rec.record("period_prevalence_settings", og.settings(per))
rec.record("period_prevalence_estimates", ip.asPrevalenceResult(per))
og.cdmDisconnect(cdm)
rec.write()
