"""OMOPBridge side of the treatment_patterns benchmark: the calls in reference.R,
made through OMOPBridge's Python proxies in an independent process."""
from validation.bridge import Recorder

from omopbridge import import_package

rec = Recorder.from_argv()
p = rec.params
tp, cg, cdmc, og, omock, dplyr, base, andromeda = (import_package(n) for n in (
    "TreatmentPatterns", "CodelistGenerator", "CDMConnector", "omopgenerics", "omock", "dplyr",
    "base", "Andromeda"))
cdm = omock.mockCdmFromDataset("GiBleed", source="duckdb")
import_package("DBI").dbExecute(cdmc.cdmCon(cdm), "SET threads TO %d" % p["duckdb_threads"])
rec.record_inputs(cdm, p["input_tables"])
drugs = cg.getDrugIngredientCodes(cdm, name=p["event_ingredients"], nameStyle="{concept_name}")
rec.record("event_codelists", drugs)
cdm = cdmc.generateConceptCohortSet(cdm, conceptSet=drugs, name="events", limit="all", end="event_end_date")
cdm = cdmc.generateConceptCohortSet(cdm, conceptSet={"viral_sinusitis": int(p["target_concept"])},
                                    name="targets", limit="all", end="observation_period_end_date")
cdm = og.bind(cdm["targets"], cdm["events"], name="cohort_table")
rec.record("cohort_table", dplyr.collect(cdm["cohort_table"]))
st = og.settings(cdm["cohort_table"]).to_pandas()
cohorts = base.data_frame(
    cohortId=[int(i) for i in st["cohort_definition_id"]], cohortName=list(st["cohort_name"]),
    type=["target" if n == "viral_sinusitis" else "event" for n in st["cohort_name"]])
rec.record("cohorts", cohorts)
a = p["analysis"]
out = tp.computePathways(cohorts=cohorts, cohortTableName="cohort_table", cdm=cdm,
                         analysisId=1.0, description="benchmark", **a)
rec.record("treatment_history", dplyr.collect(out["treatmentHistory"]))
rec.record("treatment_history_final", dplyr.collect(out["treatmentHistoryFinal"]))
from omopbridge import r  # noqa: E402
E = r.expr
pmap = dplyr.distinct(dplyr.select(out["targetCohorts"], E("personId"), E("subject_id_origin")))
rec.record("person_map_check", dplyr.collect(dplyr.summarise(
    pmap, rows=E("dplyr::n()"), persons=E("dplyr::n_distinct(personId)"),
    subjects=E("dplyr::n_distinct(subject_id_origin)"))))
for nm in ("treatmentHistory", "treatmentHistoryFinal"):
    h = dplyr.collect(dplyr.select(dplyr.inner_join(out[nm], pmap, by="personId"),
                                   E("-personId"), E("-sortOrder")))
    rec.record(nm + "_by_subject", h)
    s = dplyr.summarise(dplyr.group_by(dplyr.arrange(h, E("subject_id_origin"), E("targetCohortId"),
                                                     E("n_target"), E("eventSeq")),
                                       E("subject_id_origin"), E("targetCohortId"), E("n_target")),
                        sequence=E('paste(eventCohortName, collapse = " -> ")'),
                        events=E("dplyr::n()"), **{".groups": "drop"})
    rec.record(nm + "_sequences", s)
res = tp.export(out, minCellCount=p["min_cell_count"])
for f in p["exported"]:
    rec.record(f, res[f])
andromeda.close(out)
og.cdmDisconnect(cdm)
rec.write()
