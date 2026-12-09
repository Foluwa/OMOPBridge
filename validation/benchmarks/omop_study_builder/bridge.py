"""OMOPBridge side of the omop_study_builder benchmark: the calls in reference.R,
made through OMOPBridge's Python proxies in an independent process. The file
manifest is computed in Python (hashlib) from the files R wrote."""
import hashlib
import os
import tempfile

from validation.bridge import Recorder

from omopbridge import import_package, r

rec = Recorder.from_argv()
p = rec.params
osb, base, utils = (import_package(n) for n in ("OmopStudyBuilder", "base", "utils"))
d = os.path.join(os.path.realpath(tempfile.mkdtemp(prefix="omb_osb_")), "study")  # resolved, as R prints
ret = base.suppressMessages(r.expr(
    "OmopStudyBuilder::initStudy(%s, studyTitle = %s, studyLeads = %s, studyDescription = %s)" % tuple(
        base.deparse(v) for v in (d, p["title"], p["leads"], p["description"]))))
rec.record("init_return", ret)
files = sorted(os.path.relpath(os.path.join(root, f), d) for root, _, fs in os.walk(d) for f in fs)
rec.record("init_manifest", base.data_frame(
    path=files, size=[float(os.path.getsize(os.path.join(d, f))) for f in files],
    md5=[hashlib.md5(open(os.path.join(d, f), "rb").read()).hexdigest() for f in files]))
r.eval("options(cli.width = 1000)")   # no wrapping: the two sides' temporary paths differ in length
review = utils.capture_output(r.expr("OmopStudyBuilder::reviewStudy(%s)" % base.deparse(os.path.join(d, p["review_dir"]))),
                              type="message")
rec.record("review_messages", base.gsub.invoke([d, "<study>", review], {"fixed": True}, convert="preserve"))
rec.write()
