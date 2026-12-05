"""interop: per-call overhead (1,000 trivial calls) and the person table round trip.
The conversion steps exist only on the OMOPBridge side (R needs no conversion)."""
from validation.perf_recorder import PerfRecorder
rec = PerfRecorder.from_argv(); p = rec.params
with rec.phase("runtime_init"):
    from omopbridge import import_package
    base = import_package("base")
with rec.phase("load_packages"):
    cdmc, dplyr = (import_package(n) for n in ("CDMConnector", "dplyr"))
with rec.phase("connect"):
    con, cdm = rec.connect(p)


def calls():
    for _ in range(1000):
        base.identity(1)


rec.step("call_overhead_1000", calls)
person = rec.step("collect", lambda: dplyr.collect(cdm["person"]))
frame = rec.step("convert_to_pandas", lambda: person.to_pandas())
rec.step("convert_from_pandas", lambda: base.nrow(frame))   # pandas DataFrame -> R data.frame
rec.size("collected_rows", len(frame))
rec.output("person_summary", base.data_frame(n=len(frame), sum_year=float(frame["year_of_birth"].astype(float).sum())))
import_package("DBI").dbDisconnect(con, shutdown=True)
rec.write()
