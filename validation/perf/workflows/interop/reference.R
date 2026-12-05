# interop: per-call overhead (1,000 trivial calls) and the person table round trip.
# The conversion steps exist only on the OMOPBridge side (R needs no conversion).
source(Sys.getenv("OMB_PERF_R")); p <- ombp_params()
ombp_phase("load_packages", suppressMessages({ loadNamespace("CDMConnector"); loadNamespace("dplyr") }))
db <- ombp_phase("connect", suppressMessages(ombp_connect(p))); cdm <- db$cdm
ombp_step("call_overhead_1000", function() { for (i in 1:1000) base::identity(1L); NULL })
person <- ombp_step("collect", function() dplyr::collect(cdm$person))
ombp_size("collected_rows", nrow(person))
ombp_output("person_summary", data.frame(n = nrow(person), sum_year = sum(as.numeric(person$year_of_birth))))
DBI::dbDisconnect(db$con, shutdown = TRUE)
ombp_write()
