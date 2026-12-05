"""OMOPBridge side of Phase 5E performance workflows (mirrors validation/R/omb_perf.R).

A workflow script does::

    rec = PerfRecorder.from_argv(); p = rec.params
    with rec.phase("load_packages"): ...
    value = rec.step("estimate", lambda: ...)     # repeated p["iterations"] times
    rec.size("collected_rows", n)
    rec.output("name", r_object)                  # recorded only on the recording run
    rec.write()

Times are wall-clock seconds from ``time.perf_counter`` and include the Python-to-R
call path, which is exactly what an OMOPBridge user experiences.
"""
import json
import sys
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, List

_T0 = time.perf_counter()   # module import time = start of the measured in-process work
_T0_EPOCH = time.time()     # the same instant on the wall clock (start_epoch)


class PerfRecorder:
    def __init__(self, params: Dict[str, Any], out: str):
        self.params, self.out = params, out
        self.phases: Dict[str, float] = {}
        self.steps: Dict[str, List[float]] = {}
        self.sizes: Dict[str, float] = {}
        self.outputs: Dict[str, Any] = {}
        self.fingerprints: Dict[str, str] = {}

    @classmethod
    def from_argv(cls) -> "PerfRecorder":
        with open(sys.argv[1]) as f:
            params = json.load(f)
        return cls(params, sys.argv[2])

    @contextmanager
    def phase(self, name: str):
        t = time.perf_counter()
        yield
        self.phases[name] = time.perf_counter() - t

    def step(self, name: str, fn: Callable[[], Any]) -> Any:
        times, value = [], None
        for _ in range(int(self.params["iterations"])):
            t = time.perf_counter()
            value = fn()
            times.append(time.perf_counter() - t)
        self.steps[name] = times
        return value

    def size(self, name: str, value: float) -> None:
        self.sizes[name] = float(value)

    def output(self, name: str, obj: Any) -> None:
        """Called after the timed steps. Every repetition fingerprints its outputs
        (consistency across repetitions); the first also keeps the canonical table."""
        import hashlib
        from validation.bridge import canon
        table = canon(obj)
        self.fingerprints[name] = hashlib.md5(json.dumps(table, sort_keys=True, default=str).encode()).hexdigest()
        if self.params.get("record_outputs"):
            self.outputs[name] = table

    def connect(self, p: Dict[str, Any]):
        """DuckDB connection and CDM reference, configured as in omb_perf.R."""
        from omopbridge import import_package
        DBI, duckdb, cdmc = (import_package(n) for n in ("DBI", "duckdb", "CDMConnector"))
        con = DBI.dbConnect(duckdb.duckdb(), dbdir=p["database"])
        DBI.dbExecute(con, "SET threads TO %d" % int(p["threads"]))
        DBI.dbExecute(con, "CREATE SCHEMA IF NOT EXISTS results")
        cdm = cdmc.cdmFromCon(con, cdmSchema="main", writeSchema="results", cdmName=p["dataset"])
        return con, cdm

    def write(self) -> None:
        import platform
        from importlib.metadata import version
        res = {"side": "omopbridge", "phases": self.phases, "steps": self.steps, "sizes": self.sizes,
               "outputs": self.outputs, "fingerprints": self.fingerprints,
               "start_epoch": _T0_EPOCH, "end_epoch": _T0_EPOCH + (time.perf_counter() - _T0),
               "in_process_seconds": time.perf_counter() - _T0,
               "environment": {"python": platform.python_version(), "omopbridge": version("omopbridge"),
                               "rpy2": version("rpy2"), "duckdb_threads": int(self.params["threads"])}}
        with open(self.out, "w") as f:
            json.dump(res, f)
