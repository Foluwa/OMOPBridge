"""OMOPBridge side of the omop_sketch benchmark: the calls in reference.R,
made through OMOPBridge's Python proxies in an independent process."""
from validation.bridge import Recorder

from omopbridge import import_package, r

rec = Recorder.from_argv()
p = rec.params
os_, og, omock, dplyr, base, jsonlite = (import_package(n) for n in (
    "OmopSketch", "omopgenerics", "omock", "dplyr", "base", "jsonlite"))
klass = base["class"]
age_group = {k: [float(a) for a in v] for k, v in p["age_group"].items()}


def widget_data(w):
    d = jsonlite.fromJSON(w["x"]["tag"]["attribs"]["data"])
    if not len(d[0]):
        return base.as_data_frame(base.lapply(d, r.eval("function(col) character(0)", convert="preserve")),
                                  **{"check.names": False})
    return base.as_data_frame(d, **{"check.names": False})


def rs(name, x):
    rec.record(name, x)
    rec.record(name + "_settings", og.settings(x))
    return x


cdm = omock.mockCdmFromDataset("GiBleed", source="duckdb")
rec.record_inputs(cdm, p["input_tables"])
snap = rs("snapshot", os_.summariseOmopSnapshot(cdm))
rec.record("snapshot_table", os_.tableOmopSnapshot(snap, type="tibble"))
per = rs("person", os_.summarisePerson(cdm))
rec.record("person_table", os_.tablePerson(per, type="tibble"))
obs = rs("observation_period", os_.summariseObservationPeriod(cdm))
rec.record("observation_period_table", os_.tableObservationPeriod(obs, type="tibble"))
cl = rs("clinical_records", os_.summariseClinicalRecords(cdm, omopTableName=p["clinical_tables"],
                                                         recordsPerPerson=["mean", "sd"]))
rec.record("clinical_records_table", os_.tableClinicalRecords(cl, type="tibble"))
mi = rs("missing_data", os_.summariseMissingData(cdm, omopTableName=p["missing_tables"]))
rec.record("missing_data_table", os_.tableMissingData(mi, type="tibble"))
cc = rs("concept_counts", os_.summariseConceptIdCounts(cdm, omopTableName=p["concept_tables"],
                                                       countBy=["record", "person"], sex=True))
rec.record("top_concepts_table", os_.tableTopConceptCounts(cc, top=10, countBy="person", type="tibble"))
for mode in p["display_modes"]:
    rec.record("concept_display_" + mode.replace(" ", "_"), widget_data(os_.tableConceptIdCounts(cc, display=mode)))
tr = rs("trend_yearly", os_.summariseTrend(cdm, event=p["concept_tables"], episode="observation_period",
                                           output=["record", "person", "person-days", "age", "sex"],
                                           interval="years", ageGroup=age_group, sex=True))
rec.record("trend_yearly_table", os_.tableTrend(tr, type="tibble"))
rs("trend_quarterly", os_.summariseTrend(cdm, event="condition_occurrence", output="person",
                                         interval="quarters", sex=True))
rs("characterisation", os_.databaseCharacteristics(cdm, omopTableName=p["clinical_tables"], sex=True,
                                                   ageGroup=age_group, interval="years",
                                                   conceptIdCounts=True))
pres = dict(convert="preserve")
rec.record("plot_person_class", klass.invoke([os_.plotPerson(per, variableName="Sex")], {}, **pres))
rec.record("plot_observation_class", klass.invoke([os_.plotObservationPeriod(
    obs, variableName="Duration in days", plotType="boxplot")], {}, **pres))
rec.record("plot_trend_class", klass.invoke([os_.plotTrend(tr, output="person", facet="type", colour="sex")], {}, **pres))
rec.record("widget_class", klass.invoke([os_.tableConceptIdCounts(cc, display="overall")], {}, **pres))
rec.record("gt_class", klass.invoke([os_.tablePerson(per, type="gt")], {}, **pres))

fx = dplyr.collect(dplyr.mutate(
    cdm["condition_occurrence"],
    condition_concept_id=r.expr("dplyr::if_else(condition_occurrence_id %% 10L == 0L, 0L, condition_concept_id)"),
    condition_source_concept_id=r.expr(
        "dplyr::if_else(condition_occurrence_id %% 7L == 0L, 0L, condition_source_concept_id)")))
cdm = og.insertTable(cdm, name="condition_occurrence", table=fx)
rec.record("fixture_input_condition_occurrence", dplyr.collect(cdm["condition_occurrence"]))
fcc = rs("fixture_concept_counts", os_.summariseConceptIdCounts(cdm, omopTableName="condition_occurrence",
                                                                countBy=["record", "person"]))
for mode in p["display_modes"]:
    rec.record("fixture_concept_display_" + mode.replace(" ", "_"),
               widget_data(os_.tableConceptIdCounts(fcc, display=mode)))
rs("fixture_missing_data", os_.summariseMissingData(cdm, omopTableName="condition_occurrence"))
og.cdmDisconnect(cdm)
rec.write()
