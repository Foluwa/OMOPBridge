"""OMOPBridge side of the codelist_generator benchmark: the calls in reference.R,
made through OMOPBridge's Python proxies in an independent process."""
from validation.bridge import Recorder

from omopbridge import import_package

rec = Recorder.from_argv()
p = rec.params
cg, og, omock, dplyr, base = (import_package(n) for n in
                              ("CodelistGenerator", "omopgenerics", "omock", "dplyr", "base"))
mock = cg.mockVocabRef(backend="database")
for t in p["mock_input_tables"]:
    rec.record("mock_input_" + t, dplyr.collect(mock[t]))
full = cg.getCandidateCodes(mock, keywords=p["keyword"], exclude=p["exclude"], domains="Condition",
                            searchInSynonyms=True, searchNonStandard=True,
                            includeDescendants=True, includeAncestor=True)
rec.record("candidates_full", full)
std = cg.getCandidateCodes(mock, keywords=p["keyword"], domains="Condition", includeDescendants=True)
rec.record("candidates_standard", std)
rec.record("descendants", cg.getDescendants(mock, conceptId=int(p["descendants_of"]), withAncestor=True))
rec.record("mappings", cg.getMappings(std, mock, nonStandardVocabularies=p["mapping_vocabularies"]))
rec.record("mock_ingredients", cg.getDrugIngredientCodes(mock))
col = base["[["]
cl = og.newCodelist({"arthritis": col(std, "concept_id"), "full_search": col(full, "concept_id")})
rec.record("in_use", cg.subsetToCodesInUse(cl, mock))
rec.record("on_domain", cg.subsetOnDomain(cl, mock, domain="Condition"))
rec.record("by_concept", cg.stratifyByConcept(cl, mock, keepOriginal=True))
rec.record("excluded", cg.excludeConcepts(cl, mock, concepts=int(p["descendants_of"])))
rec.record("union", cg.unionCodelists(cl))
rec.record("intersect", cg.intersectCodelists(cl))
rec.record("compare", cg.compareCodelists(base["["](cl, "arthritis"), base["["](cl, "full_search")))
og.cdmDisconnect(mock)

cdm = omock.mockCdmFromDataset("GiBleed", source="duckdb")
rec.record_inputs(cdm, p["gibleed_input_tables"])
ing = cg.getDrugIngredientCodes(cdm, name=p["ingredients"], nameStyle="{concept_name}")
rec.record("ingredients", ing)
use = cg.summariseCodeUse(ing, cdm, countBy=["record", "person"], byYear=True, bySex=True)
rec.record("code_use", use)
rec.record("code_use_settings", og.settings(use))
og.cdmDisconnect(cdm)
rec.write()
