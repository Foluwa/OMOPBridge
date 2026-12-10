"""Phase 10 CP1 feasibility experiments X1-X6 for the RSession prototype (proto.py).

Usage: python validation/feasibility/rsession/cp1.py x1 [x2 ...]
Results: JSON per experiment in $OMB_CP1_OUT (default ../OMOPBridge-evidence/phase10-cp1/).
Destructive cases (crashes, kills, parent death) run in disposable processes on synthetic
data only. Timings are indicative, not performance evidence (ADR 0010).
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
OUT = os.environ.get("OMB_CP1_OUT") or os.path.join(ROOT, "..", "OMOPBridge-evidence", "phase10-cp1")
PY = sys.executable
PRELUDE = f"import sys, os, json, time, warnings, threading\nsys.path.insert(0, {HERE!r})\nimport proto\n"


def run_py(code, *, python=PY, timeout=600, env=None, cwd=ROOT):
    """Run code in a fresh interpreter; return the last 'RESULT {json}' line, and stderr."""
    p = subprocess.run([python, "-c", PRELUDE + textwrap.dedent(code)], capture_output=True, text=True,
                       timeout=timeout, cwd=cwd, env=env or dict(os.environ), stdin=subprocess.DEVNULL)
    lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
    if not lines:
        return {"error": f"no result (exit {p.returncode})", "stderr": p.stderr[-3000:], "stdout": p.stdout[-1500:]}
    return json.loads(lines[-1][7:])


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie still answers kill(0); check its state
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


def group_alive(pgid):
    out = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,stat="], capture_output=True, text=True).stdout
    return [int(l.split()[0]) for l in out.splitlines() if len(l.split()) >= 3 and int(l.split()[1]) == pgid
            and not l.split()[2].startswith("Z")]


# ============================================================================ X1
def build_toy(lib, version):
    src = tempfile.mkdtemp(prefix="ombtoy-")
    os.makedirs(os.path.join(src, "R"))
    with open(os.path.join(src, "DESCRIPTION"), "w") as f:
        f.write(f"Package: ombtoy\nVersion: {version}\nTitle: Toy\nDescription: Toy.\nLicense: MIT\n"
                "Authors@R: person('A', 'B', role = c('aut', 'cre'), email = 'a@b.c')\n")
    with open(os.path.join(src, "NAMESPACE"), "w") as f:
        f.write("export(toy_version)\n")
    with open(os.path.join(src, "R", "toy.R"), "w") as f:
        f.write(f"toy_version <- function() {{ Sys.sleep(2); '{version}' }}\n")
    os.makedirs(lib, exist_ok=True)
    p = subprocess.run(["R", "CMD", "INSTALL", f"--library={lib}", src], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr[-2000:]


def x1(python=PY):
    r = {"python": python}
    r["a_no_parent_r"] = run_py("""
        t = time.time(); s = proto.RSession(relay=False); start = time.time() - t
        base = s.import_package("base")
        out = {"startup_s": round(start, 2), "parent_rpy2_loaded": any(m.startswith("rpy2") for m in sys.modules),
               "child": {k: s.info()[k] for k in ("python", "rpy2", "pandas", "numpy", "r_version")},
               "same_omopbridge": s.info()["omopbridge_file"] == os.path.realpath(__import__("omopbridge").__file__),
               "r_ok": base.identical(1, 1)}
        out["stop"] = s.stop(); print("RESULT " + json.dumps(out))
    """, python=python)
    r["b_parent_r_running_inherits"] = run_py("""
        import omopbridge as ob
        env = ob.Environment("feasibility", isolated=False)
        rt = ob.configure(environment=env)
        local = ob.r.eval("1:3", convert="preserve")
        s = proto.RSession(relay=False)
        base = s.import_package("base")
        out = {"parent_r_home": rt.r_home, "child_r_home": s.info()["r_home"],
               "env_library": str(env.library), "child_first_lib": s.info()["lib_paths"][0]}
        try:
            base.sum(local)
        except Exception as e:
            out["local_object_into_session"] = [type(e).__name__, str(e)]
        rem = s.r.eval("1:3", convert="preserve")
        try:
            ob.import_package("base").sum(rem)
        except Exception as e:
            out["session_object_into_embedded"] = [type(e).__name__, str(e)]
        try:
            ob.r.expr("!!x", x=rem)
        except Exception as e:
            out["session_object_into_local_expr"] = [type(e).__name__, str(e)]
        s2 = proto.RSession(relay=False)
        try:
            s2.import_package("base").sum(rem)
        except Exception as e:
            out["object_into_other_session"] = [type(e).__name__, str(e)]
        try:
            s.r.expr("!!x", x=local)
        except Exception as e:
            out["local_object_into_session_expr"] = [type(e).__name__, str(e)]
        try:
            s.import_package("base").sum([1, [rem]])
        except Exception as e:
            out["nested_own_object_ok?"] = [type(e).__name__, str(e)]
        else:
            out["nested_own_object_ok?"] = "accepted (own session object nested in a list)"
        try:
            s2.import_package("base").length({"a": [rem]})
        except Exception as e:
            out["nested_foreign_object"] = [type(e).__name__, str(e)]
        import pickle
        try:
            pickle.dumps(rem)
        except Exception as e:
            out["pickle_proxy"] = [type(e).__name__, str(e)]
        out["stop"] = [s.stop(), s2.stop()]
        print("RESULT " + json.dumps(out))
    """, python=python)
    r["c_conflict_before_launch"] = run_py("""
        import omopbridge as ob
        out = {}
        try:
            proto.RSession(environment=ob.Environment("x", r_home="/Library/Frameworks/R.framework/Resources"),
                           r_home="/opt/nonexistent/R")
        except Exception as e:
            out["conflict"] = [type(e).__name__, str(e)[:300]]
        try:
            proto.RSession(r_home="/opt/nonexistent/R")
        except Exception as e:
            out["invalid_r_home"] = [type(e).__name__, str(e)[:300]]
        out["parent_rpy2_loaded"] = any(m.startswith("rpy2") for m in sys.modules)
        print("RESULT " + json.dumps(out))
    """, python=python)
    faults = {}
    for fault, extra in (("startup_crash", ""), ("startup_hang", ", startup_timeout=5"), ("startup_warning", "")):
        faults[fault] = run_py(f"""
            os.environ["OMB_PROTO_FAULT"] = {fault!r}
            pids = set(); orig = proto.subprocess.Popen
            class P(orig):
                def __init__(self, *a, **k):
                    super().__init__(*a, **k); pids.add(self.pid)
            proto.subprocess.Popen = P
            out = {{}}
            if {fault!r} == "startup_warning":
                warnings.simplefilter("error")
            t = time.time()
            try:
                proto.RSession(relay=False{extra})
                out["error"] = None
            except BaseException as e:
                out["error"] = [type(e).__name__, str(e)[:300], getattr(e, "stage", None), getattr(e, "cause", None),
                                getattr(e, "signal", None), getattr(e, "cleanup_ok", None)]
            out["seconds"] = round(time.time() - t, 2)
            time.sleep(0.5)
            out["child_pids"] = list(pids)
            print("RESULT " + json.dumps(out))
        """, python=python)
        faults[fault]["child_alive_after"] = [alive(p) for p in faults[fault].get("child_pids", [])]
    r["d_startup_failures"] = faults
    r["e_environment_mismatch"] = run_py("""
        real = proto._versions
        def fake():
            v = real(); v["numpy"] = "0.0-different"; return v
        proto._versions = fake
        try:
            proto.RSession(relay=False); out = {"error": None}
        except Exception as e:
            out = {"error": [type(e).__name__, str(e)[:200], e.cause, e.cleanup_ok]}
        print("RESULT " + json.dumps(out))
    """, python=python)
    # two versions of one package side by side, concurrently
    tmp = tempfile.mkdtemp(prefix="omb-x1-")
    for v in ("1.0", "2.0"):
        build_toy(os.path.join(tmp, f"env{v}", "library", "R-4.5-aarch64"), v)
    r["f_two_versions_parallel"] = run_py(f"""
        import omopbridge as ob
        from concurrent.futures import ThreadPoolExecutor
        envs = [ob.Environment(path={tmp!r} + "/env" + v, isolated=True) for v in ("1.0", "2.0")]
        with ThreadPoolExecutor(2) as pool, proto.RSession(envs[0], relay=False) as a, proto.RSession(envs[1], relay=False) as b:
            pa, pb = a.import_package("ombtoy"), b.import_package("ombtoy")
            t = time.time()
            fa, fb = pool.submit(pa.toy_version), pool.submit(pb.toy_version)
            out = {{"versions": [fa.result(), fb.result()], "wall_s_two_2s_calls": round(time.time() - t, 2),
                   "package_versions": [pa.version, pb.version]}}
        print("RESULT " + json.dumps(out))
    """, python=python)
    # notebook: persistent usage across cells without a with block (a real Jupyter kernel)
    from queue import Empty
    from jupyter_client.manager import start_new_kernel
    cells = (
        f"import sys; sys.path.insert(0, {HERE!r}); import proto\nomb = proto.RSession(relay=True)",
        'omock = omb.import_package("omock")\ndplyr = omb.import_package("dplyr")',
        'cdm = omock.mockCdmFromDataset(datasetName="GiBleed")',
        'result = dplyr.count(cdm["person"], omb.r.expr("gender_concept_id"))\nprint(repr(result), result.is_lazy_table)',
        'df = dplyr.collect(result).to_pandas()\nprint(df.to_dict("list"))',
        'print("stop:", omb.stop())\ntry:\n    df2 = dplyr.collect(result)\nexcept Exception as e:\n    print("after stop:", type(e).__name__)',
    )
    t = time.time()
    km, kc = start_new_kernel(kernel_name="python3", cwd=ROOT)
    texts, errors = [], []
    try:
        for src in cells:
            mid = kc.execute(src)
            while True:
                try:
                    msg = kc.get_iopub_msg(timeout=600)
                except Empty:
                    errors.append("timeout"); break
                if msg["parent_header"].get("msg_id") != mid:
                    continue
                if msg["msg_type"] == "stream":
                    texts.append(msg["content"]["text"])
                elif msg["msg_type"] == "error":
                    errors.append(msg["content"]["ename"] + ": " + msg["content"]["evalue"])
                elif msg["msg_type"] == "status" and msg["content"]["execution_state"] == "idle":
                    break
    finally:
        kc.stop_channels(); km.shutdown_kernel(now=True)
    r["g_notebook_cells"] = {"errors": errors, "seconds": round(time.time() - t, 1),
                             "kernel_python": km.kernel_spec.argv[0] if km.kernel_spec else None,
                             "outputs": "".join(texts)[-1500:]}
    return r


# ============================================================================ X2
CONTRACT = """
    sys.path.insert(0, os.path.join(%(root)r, "tests"))
    import conversion_contract as cc, omopbridge as ob
    mode = %(mode)r
    if mode.startswith("session"):
        s = proto.RSession(relay=False)
        class Adapter:
            import_package = staticmethod(s.import_package)
            r = s.r
            def __getattr__(self, name):
                return getattr(ob, name)
            if mode == "session_typemapped":       # judge behaviour, not class identity (ADR 0014)
                RObject = proto._Proxy
        adapter = Adapter()
        cc._om = lambda: adapter
    res = {}
    for case in cc.CASES:
        if case.status == cc.NOT_VALIDATED:
            res[case.id] = ["not validated", case.status]; continue
        try:
            case.check(); res[case.id] = ["pass", case.status]
        except Exception as e:
            msg = str(e).replace(os.path.expanduser("~"), "~")[:300]
            res[case.id] = ["skip" if "not installed" in msg.lower() else "fail", case.status,
                            type(e).__name__, msg]
    print("RESULT " + json.dumps(res))
"""


def x2(python=PY):
    r = {"python": python}
    emb = run_py(CONTRACT % {"root": ROOT, "mode": "embedded"}, python=python, timeout=1800)
    ses = run_py(CONTRACT % {"root": ROOT, "mode": "session"}, python=python, timeout=1800)
    tm = run_py(CONTRACT % {"root": ROOT, "mode": "session_typemapped"}, python=python, timeout=1800)
    diff = {k: {"embedded": emb.get(k), "session": ses.get(k)} for k in sorted(set(emb) | set(ses))
            if (emb.get(k) or [None])[0] != (ses.get(k) or [None])[0]}
    count = lambda d, st: sum(1 for v in d.values() if isinstance(v, list) and v[0] == st)
    r["a_contract"] = {"cases": len(emb), "embedded": {st: count(emb, st) for st in ("pass", "fail", "skip")},
                       "session": {st: count(ses, st) for st in ("pass", "fail", "skip")}, "differences": diff,
                       "session_typemapped": {st: count(tm, st) for st in ("pass", "fail", "skip")},
                       "typemapped_differences": {k: {"embedded": emb.get(k), "session": tm.get(k)} for k in sorted(set(emb) | set(tm))
                                                  if (emb.get(k) or [None])[0] != (tm.get(k) or [None])[0]},
                       "errors": {k: v for k, v in (("embedded", emb.get("error")), ("session", ses.get("error"))) if v}}
    r["b_references"] = run_py("""
        import gc, numpy as np, pandas as pd
        s = proto.RSession(relay=False); base = s.import_package("base")
        reg = lambda: s.r._test("registry")["size"]
        out = {}
        two = s.r.eval("local({e <- new.env(); list(e, e)})", convert="preserve").to_python()
        out["repeat_in_one_message"] = {"proxies": len(two), "distinct_ids": two[0]._id != two[1]._id,
                                        "r_identical": base.identical(two[0], two[1])}
        holder = s.r.eval("local({e <- new.env(); list(e)})", convert="preserve")
        a, b = holder[0], holder[0]
        out["repeat_across_messages"] = {"distinct_ids": a._id != b._id, "r_identical": base.identical(a, b)}
        gen = s.r.eval("R6::R6Class('C', public = list(n = 0, inc = function() { self$n <- self$n + 1; invisible(self) }))", convert="preserve")
        obj = gen["new"]()
        aliases = base.list(obj, obj)
        aliases[0]["inc"](); aliases[0]["inc"]()
        out["r6_mutation_via_alias"] = {"n_seen_by_other_alias": aliases[1]["n"].to_python(), "n_seen_by_original": obj["n"].to_python()}
        del aliases; gc.collect(); base.identity(1)
        out["r6_after_release_of_aliases"] = obj["n"].to_python()
        models = s.r.eval("tibble::tibble(id = 1:2, m = list(lm(dist ~ speed, cars), lm(dist ~ 1, cars)))", convert="preserve")
        df = models.to_pandas()
        out["pandas_object_column"] = {"dtype": str(df["m"].dtype), "element": repr(df["m"][0]),
                                       "usable": list(base["class"](df["m"][1]))}
        nat = s.r.eval("list(a = 1L, fit = lm(dist ~ speed, cars), nested = list(f = y ~ x))", convert="preserve").to_python()
        out["native_nested"] = {"keys": list(nat), "fit": repr(nat["fit"]), "formula": repr(nat["nested"]["f"])}
        arr = np.empty(2, dtype=object); arr[0], arr[1] = nat["fit"], df["m"][0]
        out["numpy_object_arg"] = base.length(arr)
        try:
            base.length(pd.DataFrame({"m": [nat["fit"]]}))
            out["pandas_object_arg"] = "accepted"
        except Exception as e:
            out["pandas_object_arg"] = [type(e).__name__, str(e)[:160]]
        del two, holder, a, b, gen, obj, models, df, nat, arr; gc.collect(); base.identity(1)
        before = reg()
        objs = [s.r.eval("new.env()", convert="preserve") for _ in range(200)]
        mid = reg()
        del objs; gc.collect(); base.identity(1)
        out["release_200"] = {"before": before, "while_held": mid, "after_release": reg(),
                              "parent_live_proxies": s.info()["live_proxies"]}
        base0 = reg()
        try:
            s.r._test("bad_result")
        except Exception as e:
            out["failed_child_serialisation"] = [type(e).__name__, str(e)[:160], "registry_delta", reg() - base0]
        base0 = reg()
        try:
            s.r._test("child_only")
        except Exception as e:
            out["failed_parent_deserialisation"] = [type(e).__name__, str(e)[:160]]
        base.identity(1)
        out["failed_parent_deserialisation"] += ["registry_delta", reg() - base0]
        base.eval(s.r.expr("1")); gc.collect(); base.identity(1)   # cache base.eval's function proxy first
        base0 = reg()
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            try:
                base.eval(s.r.expr("{warning('w-as-error'); lm(dist ~ speed, cars)}"))   # package call: warnings relayed
                out["warning_as_error"] = "no error"
            except Warning as w:
                out["warning_as_error"] = [type(w).__name__, str(w)]
        gc.collect(); base.identity(1)
        out["warning_as_error_registry_delta"] = reg() - base0
        out["next_call_after_warning_error"] = base.paste("still", "in", "sync")
        out["idle_retention"] = {"note": "a released proxy stays registered until the next request",
                                 "before": reg()}
        tmp = s.r.eval("new.env()", convert="preserve"); del tmp; gc.collect()
        out["idle_retention"].update({"pending_in_parent": s.info()["pending_releases"],
                                      "child_registry_last_reported": s.info()["child_registry"]})
        out["idle_retention"]["after_next_request"] = reg()
        text = json.dumps(out, default=repr)
        s.stop(); print("RESULT " + text)
    """, python=python)
    errors_code = """
        mode = %r
        import omopbridge as ob
        if mode == "session":
            s = proto.RSession(relay=False); base = s.import_package("base"); R = s.r; imp = s.import_package
        else:
            base = ob.import_package("base"); R = ob.r; imp = ob.import_package
        out = {}
        def grab(name, fn):
            try:
                fn(); out[name] = None
            except BaseException as e:
                d = {"type": type(e).__name__, "message": str(e)[:200]}
                for k in ("r_message", "r_call", "r_classes", "function", "r_cause", "outcome", "name", "remote_type"):
                    if hasattr(e, k):
                        v = getattr(e, k); d[k] = list(v) if isinstance(v, tuple) else v
                out[name] = d
        grab("r_error", lambda: base.stop("plain failure"))
        grab("rlang_parent", lambda: R.eval("rlang::abort('outer', parent = simpleError('inner cause'))"))
        x = R.eval("list(a = 1)", convert="preserve")
        grab("key_error", lambda: x["nope"])
        grab("index_error", lambda: x[5])
        grab("package_not_found", lambda: imp("notAPackageAtAll"))
        grab("verification", lambda: imp("splines", verify="stop('smoke failed')"))
        lazy = R.eval("dplyr::tbl(DBI::dbConnect(duckdb::duckdb()), dplyr::sql('select 1 as x'))", convert="preserve")
        grab("lazy_to_pandas", lambda: lazy.to_pandas())
        grab("argument_error", lambda: base.paste(nonexistent_argument_zzz=1, sep=1, collapse=2, sep2=3))
        if mode == "session":
            grab("unknown_child_exception", lambda: s.r._test("custom_error"))
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            base.warning("first"); R.eval("{warning('a'); warning('b'); 1}")
        out["warnings"] = [(type(i.message).__name__, str(i.message), list(getattr(i.message, "r_classes", ())),
                            os.path.basename(i.filename)) for i in w]
        print("RESULT " + json.dumps(out, default=str))
    """
    r["c_errors"] = {"embedded": run_py(errors_code % "embedded", python=python),
                     "session": run_py(errors_code % "session", python=python)}
    r["d_converters"] = run_py("""
        import omopbridge as ob, gc
        class Foo: pass
        s = proto.RSession(relay=False); base = s.import_package("base")
        out = {}
        undo = ob.register_converter(python_type=Foo, to_r=lambda v: 1)
        try:
            base.identity(Foo()); out["python_type"] = "accepted (silently different)"
        except Exception as e:
            out["python_type"] = [type(e).__name__, str(e)[:200]]
        undo()
        undo = ob.register_converter(r_class="lm", to_python=lambda o: "LM")
        out["r_class_embedded_would_give"] = "LM (the converter runs in-process)"
        for label, code in (("r_class_direct", "lm(dist ~ speed, cars)"),
                            ("r_class_nested", "list(fit = lm(dist ~ speed, cars), x = 1)"),
                            ("r_class_in_to_python", None)):
            try:
                if code is None:
                    v = s.r.eval("list(fit = lm(dist ~ speed, cars))", convert="preserve").to_python()
                else:
                    v = s.r.eval(code)
                out[label] = ["returned", repr(v)[:200]]
            except Exception as e:
                out[label] = [type(e).__name__, str(e)[:220]]
        out["unrelated_call_with_converter_registered"] = base.paste("ok")
        undo()
        out["child_converters_after"] = s.r._test("registry")["r_converters"]
        v = s.r.eval("list(fit = lm(dist ~ speed, cars), x = 1)")
        out["after_unregister"] = {"fit": repr(v["fit"]), "x": v["x"]}
        text = json.dumps(out, default=repr)
        s.stop(); print("RESULT " + text)
    """, python=python)
    # exactness and indicative memory of a 1M-row frame: embedded vs session, separate processes
    frame = ("data.frame(i = ifelse(seq_len(1e6) %% 7L == 0L, NA, seq_len(1e6)), d = seq_len(1e6) / 3, "
             "s = ifelse(seq_len(1e6) %% 11L == 0L, NA, paste0('v', seq_len(1e6) %% 1000L)), "
             "dt = as.Date('1890-01-01') + seq_len(1e6) %% 50000L, f = factor(seq_len(1e6) %% 5L), "
             "b = bit64::as.integer64(seq_len(1e6)) * 4611686018L)")
    pk = os.path.join(tempfile.mkdtemp(prefix="omb-x2-"), "embedded.pkl")
    r["e_large_frame"] = {}
    for mode in ("embedded", "session"):
        r["e_large_frame"][mode] = run_py(f"""
            import resource, pickle, pandas as pd
            unit = 1 if sys.platform == "darwin" else 1024
            mode = {mode!r}
            if mode == "session":
                s = proto.RSession(relay=False); R = s.r
            else:
                import omopbridge as ob; R = ob.r
            x = R.eval({frame!r}, convert="preserve")
            if mode == "session":
                child_before = s.r._test("rusage")
            before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * unit
            t = time.time(); df = x.to_pandas(); secs = time.time() - t
            after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * unit
            size = int(df.memory_usage(deep=True).sum())
            out = {{"seconds": round(secs, 2), "frame_bytes": size, "parent_peak_growth": after - before,
                   "peak_growth_over_frame": round((after - before) / size, 2),
                   "dtypes": {{k: str(v) for k, v in df.dtypes.items()}}}}
            if mode == "session":
                child_after = s.r._test("rusage")
                out["child_peak_growth"] = (child_after - child_before) * unit
                ref = pickle.load(open({pk!r}, "rb"))
                pd.testing.assert_frame_equal(df, ref, check_exact=True)
                out["equal_to_embedded"] = True
                s.stop()
            else:
                pickle.dump(df, open({pk!r}, "wb"))
            print("RESULT " + json.dumps(out))
        """, python=python, timeout=900)
    return r


# ============================================================================ X3
LIFE = """
    def gone(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        import subprocess
        st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return not st or st.startswith("Z")
    def group(pgid):
        import subprocess
        out = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,stat="], capture_output=True, text=True).stdout
        return [int(l.split()[0]) for l in out.splitlines() if len(l.split()) >= 3 and int(l.split()[1]) == pgid
                and not l.split()[2].startswith("Z")]
    def blocked_call(fn, box):
        t0 = time.monotonic()
        try:
            box["value"] = repr(fn())
        except BaseException as e:
            box["error"] = [type(e).__name__, str(e)[:160], getattr(e, "cause", None)]
        box["returned_after_s"] = round(time.monotonic() - t0, 3)
    def stop_during(s, fn, wait=1.5, n_callers=1):
        boxes = [{} for _ in range(n_callers)]
        ths = [threading.Thread(target=blocked_call, args=(fn, b)) for b in boxes]
        for t in ths:
            t.start(); time.sleep(0.05)
        time.sleep(wait)
        pid, pgid = s.info()["pid"], s.info().get("pgid")
        t0 = time.monotonic(); ok = s.stop(); took = time.monotonic() - t0
        for t in ths:
            t.join(30)
        after = time.monotonic() - t0
        return {"stop_s": round(took, 3), "callers_released_within_s": round(after, 3), "cleanup_ok": ok,
                "callers": boxes, "child_gone": gone(pid), "group_left": group(pgid) if pgid else None,
                "next_call": _next(s)}
    def _next(s):
        try:
            s.r.eval("1"); return "worked"
        except Exception as e:
            return [type(e).__name__, str(e)[:120]]
"""

LIFE = textwrap.indent(textwrap.dedent(LIFE), " " * 8)     # match the case code's indentation


def x3(python=PY):
    r = {"python": python}
    r["a_stop_during_r_calls"] = run_py(LIFE + """
        out = {}
        for label, code in (("sys_sleep", "Sys.sleep(30)"), ("r_busy_loop", "{repeat {}}"),
                            ("c_level_loop", "{x <- 0; for (i in 1:1e10) x <- x + 1; x}")):
            s = proto.RSession(relay=False); s.r.eval("1")
            out[label] = stop_during(s, lambda: s.r.eval(code))
        s = proto.RSession(relay=False)
        out["three_queued_callers"] = stop_during(s, lambda: s.r.eval("Sys.sleep(30)"), n_callers=3)
        s = proto.RSession(relay=False)
        t0 = time.monotonic(); out["idle_stop"] = {"ok": s.stop(), "s": round(time.monotonic() - t0, 3),
                                                    "cause": s.info()["cause"], "exit_code": s.info()["exit_code"]}
        out["idle_stop"]["second_stop"] = s.stop()
        print("RESULT " + json.dumps(out))
    """, python=python)
    r["b_call_timeout"] = run_py(LIFE + """
        out = {}
        s = proto.RSession(relay=False, call_timeout=2.0); pid = s.info()["pid"]
        box = {}; blocked_call(lambda: s.r.eval("Sys.sleep(30)"), box)
        out["sleep_30_with_timeout_2"] = {**box, "child_gone": gone(pid), "state": s.info()["state"],
                                         "cleanup_ok": s.info()["cause"], "next_call": _next(s)}
        # the timeout excludes waiting for the request lock: a queued caller's own clock starts at acquisition
        s = proto.RSession(relay=False, call_timeout=3.0)
        first, second = {}, {}
        t1 = threading.Thread(target=blocked_call, args=(lambda: s.r.eval("{Sys.sleep(2); 1}"), first))
        t2 = threading.Thread(target=blocked_call, args=(lambda: s.r.eval("{Sys.sleep(2); 2}"), second))
        t1.start(); time.sleep(0.1); t2.start(); t1.join(); t2.join()
        out["queued_caller_not_charged_for_waiting"] = {"first": first, "second": second}
        s.stop()
        # stalled reader: the child stops reading; a 240 MB request blocks in write()
        import numpy as np
        big = np.arange(30_000_000, dtype="float64")
        s = proto.RSession(relay=False, call_timeout=3.0); pid = s.info()["pid"]; base = s.import_package("base")
        s.r._test("stall_reading")
        box = {}; blocked_call(lambda: base.length(big), box)
        out["stalled_reader_timeout"] = {**box, "child_gone": gone(pid)}
        s = proto.RSession(relay=False); base = s.import_package("base"); s.r._test("stall_reading")
        out["stalled_reader_stop_from_other_thread"] = stop_during(s, lambda: base.length(big), wait=1.0)
        for fault, timeout in (("partial_then_hang", 3.0), ("partial_then_crash", None), ("trickle", 2.0)):
            s = proto.RSession(relay=False, call_timeout=timeout); pid = s.info()["pid"]
            box = {}; blocked_call(lambda: s.r._test(fault), box)
            out[fault] = {**box, "child_gone": gone(pid), "info_cause": s.info()["cause"],
                          "exit_code": s.info()["exit_code"]}
        print("RESULT " + json.dumps(out))
    """, python=python)
    r["c_sigint_parent"] = run_py(LIFE + """
        import signal
        s = proto.RSession(relay=False); pid = s.info()["pid"]
        threading.Timer(1.0, lambda: os.kill(os.getpid(), signal.SIGINT)).start()
        t0 = time.monotonic()
        try:
            s.r.eval("Sys.sleep(30)"); res = "returned"
        except KeyboardInterrupt:
            res = "KeyboardInterrupt"
        out = {"raised": res, "after_s": round(time.monotonic() - t0, 3), "state": s.info()["state"],
               "cause": s.info()["cause"], "child_gone": gone(pid), "next_call": _next(s)}
        print("RESULT " + json.dumps(out))
    """, python=python)
    r["d_sigint_child_informative"] = run_py(LIFE + """
        import signal
        s = proto.RSession(relay=False); pid = s.info()["pid"]
        threading.Timer(1.0, lambda: os.kill(pid, signal.SIGINT)).start()
        box = {}; blocked_call(lambda: s.r.eval("Sys.sleep(10)"), box)
        out = {**box, "state": s.info()["state"], "running": s.is_running(), "next_call": _next(s)}
        s.stop(); print("RESULT " + json.dumps(out))
    """, python=python)
    r["e_heavy_output_concurrent"] = run_py(LIFE + """
        code = "{for (i in 1:100) cat(strrep('x', 1e6), '\\\\n'); message('done'); 1}"   # ~100 MB to stdout
        ss = [proto.RSession(relay=False) for _ in range(2)]
        boxes = [{} for _ in ss]
        ths = [threading.Thread(target=blocked_call, args=(lambda s=s: s.r.eval(code), b)) for s, b in zip(ss, boxes)]
        t0 = time.monotonic()
        for t in ths: t.start()
        lat = []
        while any(t.is_alive() for t in ths):
            a = time.monotonic(); ss[0].info(); ss[0].is_running(); lat.append(time.monotonic() - a)
            time.sleep(0.05)
        wall = time.monotonic() - t0
        a = time.monotonic(); tail = ss[0].logs()[-40:]; logs_s = time.monotonic() - a
        out = {"calls": boxes, "wall_s": round(wall, 2), "info_is_running_max_ms": round(max(lat) * 1000, 2),
               "log_bytes": [os.path.getsize(s._log) for s in ss], "logs_read_s": round(logs_s, 3),
               "log_tail_ends_with_done": "done" in tail}
        quiet = proto.RSession(relay=False); a = time.monotonic(); quiet.r.eval("{for (i in 1:100) invisible(strrep('x', 1e6)); 1}")
        out["same_work_without_output_s"] = round(time.monotonic() - a, 2)
        for s in ss + [quiet]: s.stop()
        print("RESULT " + json.dumps(out))
    """, python=python, timeout=900)
    r["f_relay_heavy_output"] = run_py(LIFE + """
        s = proto.RSession(relay=True)
        real = sys.stdout; sys.stdout = open(os.devnull, "w")
        t0 = time.monotonic(); s.r.eval("{for (i in 1:100) cat(strrep('x', 1e6), '\\\\n'); 1}"); wall = time.monotonic() - t0
        sys.stdout = real
        out = {"relay_wall_s": round(wall, 2)}
        s.stop(); print("RESULT " + json.dumps(out))
    """, python=python, timeout=900)
    r["g_mclapply_descendants"] = run_py(LIFE + """
        s = proto.RSession(relay=False); pgid = s.info()["pgid"]
        box = {}; th = threading.Thread(target=blocked_call, args=(lambda: s.r.eval(
            "parallel::mclapply(1:4, function(i) Sys.sleep(60), mc.cores = 4)"), box)); th.start()
        time.sleep(3); during = group(pgid)
        t0 = time.monotonic(); ok = s.stop(); took = time.monotonic() - t0; th.join(10)
        time.sleep(0.2)
        out = {"group_during": len(during), "stop_s": round(took, 3), "cleanup_ok": ok, "group_after": group(pgid),
               "caller": box}
        print("RESULT " + json.dumps(out))
    """, python=python)
    r["h_concurrency_and_latency"] = run_py(LIFE + """
        from concurrent.futures import ThreadPoolExecutor
        a, b = proto.RSession(relay=False), proto.RSession(relay=False)
        t0 = time.monotonic()
        with ThreadPoolExecutor(2) as ex:
            res = list(ex.map(lambda s: s.r.eval("{Sys.sleep(3); Sys.getpid()}"), (a, b)))
        out = {"two_sessions_3s_each_wall_s": round(time.monotonic() - t0, 2), "distinct_pids": len(set(res)) == 2}
        t0 = time.monotonic()
        with ThreadPoolExecutor(2) as ex:
            list(ex.map(lambda _: a.r.eval("{Sys.sleep(1.5); 1}"), range(2)))
        out["same_session_two_threads_wall_s"] = round(time.monotonic() - t0, 2)   # serialised by the request lock
        box = {}; th = threading.Thread(target=blocked_call, args=(lambda: a.r.eval("Sys.sleep(4)"), box)); th.start()
        time.sleep(0.5)
        lat = {"info": [], "is_running": [], "logs": []}
        for _ in range(50):
            for k, f in (("info", a.info), ("is_running", a.is_running), ("logs", a.logs)):
                t = time.monotonic(); f(); lat[k].append(time.monotonic() - t)
        out["while_busy_max_ms"] = {k: round(max(v) * 1000, 3) for k, v in lat.items()}
        th.join()
        oks = []
        ths = [threading.Thread(target=lambda: oks.append(b.stop())) for _ in range(5)]
        for t in ths: t.start()
        for t in ths: t.join()
        out["five_concurrent_stops"] = oks
        a.stop()
        print("RESULT " + json.dumps(out))
    """, python=python)
    # interpreter exit: normal exit, a forgotten session, an executor still running a call, a daemon thread
    exits = {}
    for label, code in (
        ("normal_exit_without_stop", "s = proto.RSession(relay=False); s.r.eval('1')"),
        ("notebook_pattern_del", "s = proto.RSession(relay=False); pid = s.info()['pid']; del s; import gc; gc.collect()"),
        ("executor_call_running", "from concurrent.futures import ThreadPoolExecutor\n"
                                  "s = proto.RSession(relay=False); ex = ThreadPoolExecutor(1)\n"
                                  "ex.submit(s.r.eval, 'Sys.sleep(15)'); time.sleep(0.5)"),
        ("daemon_thread_call_running", "s = proto.RSession(relay=False)\n"
                                       "threading.Thread(target=s.r.eval, args=('Sys.sleep(15)',), daemon=True).start(); time.sleep(0.5)"),
    ):
        pidfile = tempfile.mktemp(prefix="omb-x3-")
        script = PRELUDE + code.replace("s = proto.RSession(relay=False)",
                                        f"s = proto.RSession(relay=False); open({pidfile!r}, 'w').write(str(s.info()['pid']))", 1)
        t0 = time.time()
        p = subprocess.run([python, "-c", script], capture_output=True, text=True, timeout=120, cwd=ROOT)
        wall = time.time() - t0
        pid = int(open(pidfile).read())
        time.sleep(0.3)
        exits[label] = {"exit_code": p.returncode, "interpreter_exit_s": round(wall, 2), "child_alive_after": alive(pid),
                        "stderr_tail": p.stderr[-300:]}
        if alive(pid):
            os.kill(pid, signal.SIGKILL)
    r["i_interpreter_exit"] = exits
    return r


# ============================================================================ X4
def x4(python=PY, limit=20.0):
    """SIGKILL the parent; how long until the session's whole process group is gone?"""
    r = {"python": python, "platform": sys.platform, "observation_limit_s": limit}
    states = {
        "idle": None,
        "sys_sleep": "Sys.sleep(120)",
        "r_loop": "{x <- 0; for (i in 1:1e10) x <- x + 1; x}",
        "mclapply": "parallel::mclapply(1:4, function(i) Sys.sleep(120), mc.cores = 4)",
    }
    for watchdog in (True, False):
        for label, code in states.items():
            info = tempfile.mkstemp(prefix="omb-x4-")[1]
            script = PRELUDE + textwrap.dedent(f"""
                s = proto.RSession(relay=False, watchdog={watchdog})
                code = {code!r}
                if code:
                    threading.Thread(target=s.r.eval, args=(code,), daemon=True).start()
                time.sleep(2.5)
                open({info!r}, "w").write(json.dumps(s.info()["pid"]))
                time.sleep(600)
            """)
            p = subprocess.Popen([python, "-c", script], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            t0 = time.time()
            while not open(info).read() and time.time() - t0 < 60:
                time.sleep(0.1)
            pid = json.loads(open(info).read())
            pgid = pid                                    # start_new_session: the child leads its group
            before = len(group_alive(pgid))
            p.kill(); p.wait()
            t0 = time.time()
            while group_alive(pgid) and time.time() - t0 < limit:
                time.sleep(0.05)
            left = group_alive(pgid)
            r[f"{'watchdog' if watchdog else 'no_watchdog'}_{label}"] = {
                "group_before": before, "group_gone": not left,
                "gone_after_s": round(time.time() - t0, 2) if not left else None,
                "still_alive_after_limit": len(left)}
            for q in left:                                # clean up what the experiment left
                try:
                    os.kill(q, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    return r


# ============================================================================ X5
def x5(python=PY):
    r = {"python": python}
    db = os.path.join(tempfile.mkdtemp(prefix="omb-x5-"), "synthetic.duckdb")
    r["a_duckdb"] = run_py(f"""
        db = {db!r}
        def err(fn):
            try:
                return ["ok", repr(fn())[:120]]
            except Exception as e:
                return [type(e).__name__, str(e)[:200]]
        a, b = proto.RSession(relay=False), proto.RSession(relay=False)
        out = {{}}
        cons = {{}}
        for name, s, n in (("a", a, 3), ("b", b, 5)):
            DBI = s.import_package("DBI")
            con = s.r.eval("DBI::dbConnect(duckdb::duckdb())", convert="preserve")
            DBI.dbExecute(con, f"create table t as select range as x from range({{n}})")
            cons[name] = (s, DBI, con)
        out["in_memory_independent"] = {{k: v[1].dbGetQuery(v[2], "select count(*) as n from t").to_pandas()["n"][0] for k, v in cons.items()}}
        s, DBI, con = cons["a"]
        DBI.dbExecute(con, f"attach '{{db}}' as f"); DBI.dbExecute(con, "create table f.person as select range as person_id, "
                      "range % 2 as gender from range(1000)"); DBI.dbExecute(con, "detach f")
        ro = "function(p) DBI::dbConnect(duckdb::duckdb(), dbdir = p, read_only = TRUE)"
        rw = "function(p) DBI::dbConnect(duckdb::duckdb(), dbdir = p, read_only = FALSE)"
        ra = a.r.eval(ro, convert="preserve")(db); rb = b.r.eval(ro, convert="preserve")(db)
        out["two_sessions_read_only_same_file"] = [cons["a"][1].dbGetQuery(ra, "select count(*) n from person").to_pandas()["n"][0],
                                                   cons["b"][1].dbGetQuery(rb, "select count(*) n from person").to_pandas()["n"][0]]
        a.r.eval("function(c) DBI::dbDisconnect(c, shutdown = TRUE)", convert="preserve")(ra)
        b.r.eval("function(c) DBI::dbDisconnect(c, shutdown = TRUE)", convert="preserve")(rb)
        wa = a.r.eval(rw, convert="preserve")(db)
        out["second_writer_refused"] = err(lambda: b.r.eval(rw, convert="preserve")(db))
        out["reader_while_writer_refused"] = err(lambda: b.r.eval(ro, convert="preserve")(db))
        dplyr = a.import_package("dplyr")
        lazy = dplyr.count(dplyr.tbl(wa, "person"), a.r.expr("gender"))
        out["lazy_stays_lazy"] = {{"classes": list(lazy.r_class), "to_pandas": err(lambda: lazy.to_pandas()),
                                  "collected": dplyr.collect(lazy).to_pandas().sort_values("gender")["n"].tolist()}}
        a.stop()
        out["writer_process_stopped_lock_released"] = err(lambda: b.r.eval(rw, convert="preserve")(db))
        b.stop()
        print("RESULT " + json.dumps(out, default=repr))
    """, python=python)
    if not os.environ.get("OMOPBRIDGE_POSTGRES_URL"):
        r["b_postgresql"] = "NOT RUN: OMOPBRIDGE_POSTGRES_URL is not set (disposable server only)"
        return r
    r["b_postgresql"] = run_py(f"""
        sys.path.insert(0, os.path.join({ROOT!r}, "tests"))
        from db_backends import postgres_env
        env = postgres_env()
        CONNECT = ("function(h, p, u, pw, d) DBI::dbConnect(RPostgres::Postgres(), host = h, port = as.integer(p), "
                   "user = u, password = pw, dbname = d)")
        def connect(s):
            fn = s.r.eval(CONNECT, convert="preserve")
            return s.import_package("base").do_call(fn, {{"h": env["PGHOST"], "p": env["PGPORT"], "u": env["PGUSER"],
                                                         "pw": env["PGPASSWORD"], "d": env["PGDATABASE"]}})
        mon = proto.RSession(relay=False); MDBI = mon.import_package("DBI"); mcon = connect(mon)
        q = lambda sql: MDBI.dbGetQuery(mcon, sql)
        tag = "omb_x5_" + str(os.getpid())
        MDBI.dbExecute(mcon, f"create table {{tag}} (x int)")
        out = {{"server": q("select version() v").to_pandas()["v"][0].split(",")[0]}}
        def backend_after_kill(check_interval, run_s=20):
            s = proto.RSession(relay=False); DBI = s.import_package("DBI"); con = connect(s)
            if check_interval:
                DBI.dbExecute(con, f"set client_connection_check_interval = '{{check_interval}}'")
            DBI.dbExecute(con, "begin")
            DBI.dbExecute(con, f"insert into {{tag}} values (1), (2), (3)")
            DBI.dbExecute(con, "create temp table omb_tmp_x5 (y int)")
            bpid = int(DBI.dbGetQuery(con, "select pg_backend_pid() p").to_pandas()["p"][0])
            th = threading.Thread(target=lambda: _swallow(lambda: DBI.dbGetQuery(con, f"select pg_sleep({{run_s}})")))
            th.start(); time.sleep(1.5)
            state = q(f"select state, wait_event from pg_stat_activity where pid = {{bpid}}").to_pandas()
            t0 = time.monotonic(); s.stop(); th.join(10)
            gone_after = None
            while time.monotonic() - t0 < run_s + 15:
                if int(q(f"select count(*) n from pg_stat_activity where pid = {{bpid}}").to_pandas()["n"][0]) == 0:
                    gone_after = round(time.monotonic() - t0, 2); break
                time.sleep(0.25)
            res = {{"state_before_kill": [state["state"][0], state["wait_event"][0]],
                   "backend_gone_after_s": gone_after, "query_length_s": run_s,
                   "uncommitted_rows_visible": int(q(f"select count(*) n from {{tag}}").to_pandas()["n"][0]),
                   "temp_tables_left": int(q("select count(*) n from pg_class where relname = 'omb_tmp_x5'").to_pandas()["n"][0])}}
            MDBI.dbExecute(mcon, f"insert into {{tag}} values (9)"); MDBI.dbExecute(mcon, f"delete from {{tag}}")
            res["table_writable_after"] = True
            return res
        def _swallow(fn):
            try:
                fn()
            except Exception:
                pass
        out["default_settings"] = backend_after_kill(None)
        out["client_connection_check_interval_1s"] = backend_after_kill("1s")
        # statement_timeout: the server ends long queries itself
        s = proto.RSession(relay=False); DBI = s.import_package("DBI"); con = connect(s)
        DBI.dbExecute(con, "set statement_timeout = '2s'")
        t0 = time.monotonic()
        try:
            DBI.dbGetQuery(con, "select pg_sleep(20)"); st = "returned"
        except Exception as e:
            st = [type(e).__name__, str(e)[:160]]
        out["statement_timeout_2s"] = {{"result": st, "after_s": round(time.monotonic() - t0, 2),
                                        "session_still_usable": DBI.dbGetQuery(con, "select 1 as x").to_pandas()["x"][0] == 1}}
        s.stop()
        MDBI.dbExecute(mcon, f"drop table {{tag}}"); MDBI.dbDisconnect(mcon); mon.stop()
        print("RESULT " + json.dumps(out, default=repr))
    """, python=python, timeout=600)
    return r


# ============================================================================ X6
def x6(python=PY):
    """Indicative overhead only (one machine, few repetitions; not performance evidence)."""
    r = {"python": python, "cpus": os.cpu_count()}
    r["a_startup_and_memory"] = run_py("""
        import statistics, subprocess
        times, rss = [], []
        for _ in range(5):
            t = time.monotonic(); s = proto.RSession(relay=False); times.append(time.monotonic() - t)
            s.import_package("base").identity(1)
            rss.append(int(subprocess.run(["ps", "-o", "rss=", "-p", str(s.info()["pid"])], capture_output=True,
                                          text=True).stdout) * 1024)
            s.stop()
        print("RESULT " + json.dumps({"startup_s": [round(t, 2) for t in times], "median_s": round(statistics.median(times), 2),
                                      "child_rss_mb_after_first_call": [round(x / 2**20) for x in rss]}))
    """, python=python)
    lat = """
        import statistics
        mode = %r
        if mode == "session":
            s = proto.RSession(relay=False); base = s.import_package("base"); R = s.r
        else:
            import omopbridge as ob; base = ob.import_package("base"); R = ob.r
        base.identity(1)
        def med(fn, n):
            ts = []
            for _ in range(n):
                t = time.perf_counter(); fn(); ts.append(time.perf_counter() - t)
            return round(statistics.median(ts) * 1e3, 3)
        out = {"identity_scalar_ms": med(lambda: base.identity(1), 300),
               "paste_ms": med(lambda: base.paste("a", "b"), 300),
               "preserve_and_release_ms": med(lambda: R.eval("new.env()", convert="preserve"), 300)}
        x = R.eval("1:10", convert="preserve")
        out["handle_argument_ms"] = med(lambda: base.length(x), 300)
        for n in (10_000, 100_000, 1_000_000):
            df = R.eval(f"data.frame(a = seq_len({n}), b = runif({n}), c = sample(letters, {n}, TRUE))", convert="preserve")
            out[f"to_pandas_{n}_ms"] = med(lambda: df.to_pandas(), 5)
            pdf = df.to_pandas()
            out[f"pandas_to_r_{n}_ms"] = med(lambda: base.nrow(pdf), 5)
        print("RESULT " + json.dumps(out))
    """
    r["b_latency_and_transfer"] = {m: run_py(lat % m, python=python, timeout=900) for m in ("embedded", "session")}
    r["c_parallel_cpu"] = run_py("""
        from concurrent.futures import ThreadPoolExecutor
        work = "{x <- 0; for (i in 1:2e7) x <- x + sqrt(i); x}"
        ss = [proto.RSession(relay=False) for _ in range(4)]
        for s in ss: s.r.eval("1")
        t = time.monotonic(); ss[0].r.eval(work); one = time.monotonic() - t
        t = time.monotonic()
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(lambda s: s.r.eval(work), ss))
        four = time.monotonic() - t
        for s in ss: s.stop()
        print("RESULT " + json.dumps({"one_task_s": round(one, 2), "four_tasks_four_sessions_s": round(four, 2),
                                      "speedup_vs_sequential": round(4 * one / four, 2)}))
    """, python=python, timeout=900)
    return r


# ============================================================================ main
if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for name in sys.argv[1:]:
        tag = os.environ.get("OMB_CP1_TAG", "")
        t = time.time()
        res = globals()[name]()
        res["_seconds"] = round(time.time() - t, 1)
        path = os.path.join(OUT, f"{name}{tag}.json")
        with open(path, "w") as f:
            json.dump(res, f, indent=1, default=str)
        print(json.dumps(res, indent=1, default=str).replace(os.path.expanduser("~"), "~")[:12000])
