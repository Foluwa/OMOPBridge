"""OMOPBridge side of the vis_omop_results benchmark: the calls in reference.R,
made through OMOPBridge's Python proxies in an independent process.
Filter conditions are R expressions (non-standard evaluation), spliced with r.expr."""
from validation.bridge import Recorder

from omopbridge import import_package, r

rec = Recorder.from_argv()
p = rec.params
vor, base = import_package("visOmopResults"), import_package("base")
pres = dict(convert="preserve")
res = vor.mockSummarisedResult()
rec.record("input_result", res)
rec.record("input_settings", vor.settings(res))
rec.record("filter_group", vor.filterGroup(res, r.expr('cohort_name == "cohort1"')))
rec.record("filter_strata", vor.filterStrata(res, r.expr('sex == "Female"')))
rec.record("filter_settings", vor.filterSettings(res, r.expr('result_type == "mock_summarised_result"')))
rec.record("split_group", vor.splitGroup(res))
rec.record("split_strata", vor.splitStrata(res))
rec.record("split_all", vor.splitAll(res))
rec.record("unite_strata", vor.uniteStrata(vor.splitStrata(res), cols=["age_group", "sex"]))
rec.record("add_settings", vor.addSettings(res))
rec.record("tidy", vor.tidy(res))
rec.record("pivot_estimates", vor.pivotEstimates(res, pivotEstimatesBy="estimate_name"))
rec.record("format_value", vor.formatEstimateValue(res, decimals=base.c(**p["decimals"])))
named = base.c(**p["estimate_name"])  # named character vector, as unlist() in R
rec.record("format_name", vor.formatEstimateName(vor.formatEstimateValue(res), estimateName=named))
rec.record("format_min_cell", vor.formatMinCellCount(res))
rec.record("format_header", vor.formatHeader(vor.formatEstimateName(vor.formatEstimateValue(res), estimateName=named),
                                             header=["Cohort", "cohort_name"]))
rec.record("vis_omop_table", vor.visOmopTable(res, estimateName=named, header=["cohort_name"], type="tibble"))
rec.record("vis_table", vor.visTable(vor.tidy(res), type="tibble"))
rec.record("plot_bar_class", base["class"].invoke([vor.barPlot(
    vor.filterStrata(res, r.expr('sex != "overall"')), x="sex", y="count", facet="cohort_name",
    colour="sex")], {}, **pres))
rec.record("gt_class", base["class"].invoke([vor.visOmopTable(res, estimateName=named, type="gt")], {}, **pres))
rec.write()
