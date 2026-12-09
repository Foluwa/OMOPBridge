# Native R reference for the omop_study_builder benchmark (see spec.json).
source(Sys.getenv("OMB_VALIDATION_R"))
p <- omb_params()
d <- file.path(tempfile("omb_osb_"), "study")
dir.create(dirname(d))
d <- file.path(normalizePath(dirname(d)), "study")  # reviewStudy prints resolved paths
manifest <- function(dir) {
  f <- sort(list.files(dir, recursive = TRUE, all.files = TRUE))
  data.frame(path = f, size = unname(file.size(file.path(dir, f))),
             md5 = unname(tools::md5sum(file.path(dir, f))))
}
suppressWarnings({
  ret <- suppressMessages(OmopStudyBuilder::initStudy(d, studyTitle = p$title, studyLeads = p$leads,
                                                      studyDescription = p$description))
  omb_record("init_return", ret)
  omb_record("init_manifest", manifest(d))
  options(cli.width = 1000)   # no wrapping: the two sides' temporary paths differ in length
  review <- utils::capture.output(OmopStudyBuilder::reviewStudy(file.path(d, p$review_dir)), type = "message")
  omb_record("review_messages", gsub(d, "<study>", review, fixed = TRUE))
})
omb_write()
