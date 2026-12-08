"""OMOPBridge side of the cohort_constructor benchmark: the calls in reference.R, made
through OMOPBridge's Python proxies (chained with RObject.pipe) in an independent process."""
from validation.bridge import Recorder

from omopbridge import import_package

rec = Recorder.from_argv()
p = rec.params
cc, cg, omock, og, dplyr = (import_package(n) for n in
                            ("CohortConstructor", "CodelistGenerator", "omock", "omopgenerics", "dplyr"))
cdm = omock.mockCdmFromDataset("GiBleed", source="duckdb")
rec.record_inputs(cdm, p["input_tables"])
drugs = cg.getDrugIngredientCodes(cdm, name=p["drugs"], nameStyle="{concept_name}")
arthritis = {"arthritis": [int(c) for c in p["arthritis"]]}
gi_bleed = {"gi_bleed": [int(c) for c in p["gi_bleed"]]}
window = [float(w) for w in p["window"]]
age = [[float(a) for a in p["age_range"]]]
prior = int(p["min_prior_observation"])     # JSON integer, as R reads it

exposures = cc.conceptCohort(cdm, conceptSet=drugs, name="drug_exposures", exit="event_end_date")
rec.record("exposures_members", dplyr.collect(exposures))
rec.record("exposures_counts", og.cohortCount(exposures))
rec.record("exposures_settings", og.settings(exposures))

s1 = exposures.pipe(cc.requireDemographics, ageRange=age, minPriorObservation=prior, name="step1")
rec.record("step1_demographics_members", dplyr.collect(s1))
s2 = s1.pipe(cc.requireConceptIntersect, conceptSet=arthritis, window=window, name="step2")
rec.record("step2_arthritis_members", dplyr.collect(s2))
s3 = s2.pipe(cc.requireConceptIntersect, conceptSet=gi_bleed, window=window, intersections=[0.0, 0.0], name="step3")
rec.record("step3_no_gi_bleed_members", dplyr.collect(s3))
eligible = s3.pipe(cc.requireIsFirstEntry, name="eligible")
rec.record("eligible_members", dplyr.collect(eligible))
rec.record("eligible_counts", og.cohortCount(eligible))
rec.record("eligible_settings", og.settings(eligible))
rec.record("eligible_attrition", og.attrition(eligible))

fo = (exposures
      .pipe(cc.requireIsFirstEntry, name="first_observed")
      .pipe(cc.requireDemographics, ageRange=age, minPriorObservation=prior, name="first_observed")
      .pipe(cc.requireConceptIntersect, conceptSet=arthritis, window=window, name="first_observed")
      .pipe(cc.requireConceptIntersect, conceptSet=gi_bleed, window=window, intersections=[0.0, 0.0],
            name="first_observed"))
rec.record("first_observed_members", dplyr.collect(fo))
rec.record("first_observed_counts", og.cohortCount(fo))
rec.record("first_observed_attrition", og.attrition(fo))
og.cdmDisconnect(cdm)
rec.write()
