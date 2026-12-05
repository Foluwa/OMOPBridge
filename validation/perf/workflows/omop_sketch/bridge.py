"""omop_sketch: snapshot (light) and clinical-record summary (heavier)."""
from validation.perf_recorder import PerfRecorder
rec = PerfRecorder.from_argv(); p = rec.params
with rec.phase("runtime_init"):
    from omopbridge import import_package, r
    base = import_package("base")
with rec.phase("load_packages"):
    cdmc, og, sketch = (import_package(n) for n in ("CDMConnector", "omopgenerics", "OmopSketch"))
with rec.phase("connect"):
    con, cdm = rec.connect(p)
snap = rec.step("summarise_snapshot", lambda: sketch.summariseOmopSnapshot(cdm))
clin = rec.step("summarise_clinical_records", lambda: sketch.summariseClinicalRecords(
    cdm, omopTableName=["condition_occurrence", "drug_exposure", "measurement"], recordsPerPerson=["mean", "sd"]))
frame = rec.step("convert_to_pandas", lambda: clin.to_pandas())
rec.size("result_rows", len(frame))
rec.output("clinical_records", clin)
import_package("DBI").dbDisconnect(con, shutdown=True)
rec.write()
