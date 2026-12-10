"""Run a benchmark's unmodified ``bridge.py`` with OMOPBridge executing in an RSession.

Validation infrastructure only (not part of the package, and not a package-level switch):
in this one validation process, ``omopbridge.import_package``, ``omopbridge.r`` and
``omopbridge.RObject`` are bound to a fresh :class:`omopbridge.RSession` before the script
runs. The benchmark's own code and the Recorder are unchanged. This process never starts
its own embedded R; that is checked and recorded next to the bridge output.

Usage: python -m validation.rsession_bridge <bridge.py> <params.json> <out.json>
"""
import json
import runpy
import sys


def main() -> None:
    script, params, out = sys.argv[1:4]
    import omopbridge
    from omopbridge import runtime, session
    s = omopbridge.RSession()
    omopbridge.import_package, omopbridge.r = s.import_package, s.r
    omopbridge.RObject = session._SessionObject
    sys.argv = [script, params, out]
    try:
        runpy.run_path(script, run_name="__main__")
    finally:
        record = {"execution": "RSession", "session_pid": s.info()["pid"],
                  "session_r_version": s.info()["r_version"],
                  "embedded_r_started_in_parent": runtime._RUNTIME is not None,
                  "rpy2_loaded_in_parent": any(m.startswith("rpy2") for m in sys.modules),
                  "stopped_cleanly": None}
        record["stopped_cleanly"] = s.stop()
        with open(out + ".execution.json", "w") as f:
            json.dump(record, f, indent=1)


if __name__ == "__main__":
    main()
