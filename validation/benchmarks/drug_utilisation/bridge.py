"""OMOPBridge side of the drug_utilisation benchmark: the calls in reference.R,
made through OMOPBridge's Python proxies in an independent process."""
from validation.bridge import Recorder

from omopbridge import import_package

rec = Recorder.from_argv()
p = rec.params
du, cg, og, dplyr, base = (import_package(n) for n in
                           ("DrugUtilisation", "CodelistGenerator", "omopgenerics", "dplyr", "base"))
base.set_seed(p["seed"])
cdm = du.mockDrugUtilisation(numberIndividuals=p["n"], source="duckdb")
rec.record_inputs(cdm, p["input_tables"])
cdm = du.generateIngredientCohortSet(cdm, name="dus", ingredient=p["ingredients"], gapEra=p["gap_era"])
rec.record("ingredient_cohorts", dplyr.collect(cdm["dus"]))
rec.record("ingredient_attrition", og.attrition(cdm["dus"]))
codes = cg.getDrugIngredientCodes(cdm, name=p["ingredient"])
cdm = du.generateDrugUtilisationCohortSet(cdm, name="acet", conceptSet=codes, gapEra=p["gap_era"])
# R `cdm$acet <- x` assigns through `[[<-` (cdm_reference method); RObject has no item assignment
cdm = base["[[<-"](cdm, "acet", du.requireIsFirstDrugEntry(cdm["acet"]))
rec.record("acetaminophen_cohort", dplyr.collect(cdm["acet"]))
rec.record("acetaminophen_attrition", og.attrition(cdm["acet"]))
rec.record("patient_metrics", dplyr.collect(du.addDrugUtilisation(
    cdm["acet"], gapEra=p["gap_era"], ingredientConceptId=p["ingredient_id"])))


def rs(name, x):
    rec.record(name, x)
    rec.record(name + "_settings", og.settings(x))


rs("utilisation", du.summariseDrugUtilisation(cdm["acet"], ingredientConceptId=p["ingredient_id"],
                                              gapEra=p["gap_era"]))
rs("indication", du.summariseIndication(cdm["acet"], indicationCohortName="cohort1",
                                        indicationWindow=[[float(w) for w in p["indication_window"]]],
                                        unknownIndicationTable="condition_occurrence"))
rs("treatment", du.summariseTreatment(cdm["acet"], treatmentCohortName="dus",
                                      window=[[float(a) for a in w] for w in p["treatment_windows"]]))
rs("ppc", du.summariseProportionOfPatientsCovered(cdm["acet"], followUpDays=p["follow_up_days"]))
rs("restart", du.summariseDrugRestart(cdm["acet"], switchCohortTable="dus",
                                      followUpDays=p["restart_follow_up"]))
rs("dose_coverage", du.summariseDoseCoverage(cdm, ingredientConceptId=p["ingredient_id"]))
og.cdmDisconnect(cdm)
rec.write()
