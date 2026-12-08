"""Phase 6 feasibility: visualisations, artefacts and reports through OMOPBridge vs native R.

Each experiment runs twice in disposable subprocesses, once through OMOPBridge and once in
native R (Rscript). Each run writes into its own fresh output directory. The parent then
compares the files: kind (magic bytes), size, image dimensions, and content after
normalising known non-deterministic parts (timestamps, random element ids).

Pandoc and Quarto are taken read-only from an existing RStudio installation, if present,
and passed per process (RSTUDIO_PANDOC, QUARTO_PATH). Nothing is installed.

Usage: python validation/feasibility/phase6.py [EXPERIMENT ...]   (default: all)
"""
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import textwrap
import zipfile
from pathlib import Path

RSTUDIO = Path("/Applications/RStudio.app/Contents/Resources/app")
TOOLS_ENV = {}
if (RSTUDIO / "quarto/bin/quarto").exists():
    TOOLS_ENV = {"RSTUDIO_PANDOC": str(next((RSTUDIO / "quarto/bin/tools").rglob("pandoc")).parent),
                 "QUARTO_PATH": str(RSTUDIO / "quarto/bin/quarto")}

PY_HEAD = textwrap.dedent('''
    import json, os, sys
    from omopbridge import Environment, import_package, r
    Environment("feasibility", isolated=False).activate()
    OUT = sys.argv[1]
    base, utils = import_package("base"), import_package("utils")
    def P(name): return os.path.join(OUT, name)
    def out(d): print("RESULT " + json.dumps(d, default=str))
    def py(x): return x.to_python() if hasattr(x, "to_python") else x
''')
R_HEAD = ('.libPaths(c(LIB, .libPaths())); OUT <- commandArgs(TRUE)[1]; P <- function(n) file.path(OUT, n); '
          'out <- function(x) cat("RESULT", jsonlite::toJSON(x, auto_unbox = TRUE, digits = NA, null = "null"), "\\n")')

MTCARS_PLOT_PY = '''
ggplot2, datasets = import_package("ggplot2"), import_package("datasets")
plot = ggplot2.ggplot(datasets.dataset("mtcars"), ggplot2.aes(x=r.expr("wt"), y=r.expr("mpg"), colour=r.expr("factor(cyl)")))
for layer in (ggplot2.geom_point(size=2), ggplot2.labs(x="Weight", y="MPG", colour="Cylinders"), ggplot2.theme_minimal()):
    plot = base["+"](plot, layer)
'''
MTCARS_PLOT_R = ('library(ggplot2); plot <- ggplot(mtcars, aes(wt, mpg, colour = factor(cyl))) + geom_point(size = 2) + '
                 'labs(x = "Weight", y = "MPG", colour = "Cylinders") + theme_minimal()')
MOCK_PY = '''
vor = import_package("visOmopResults")
result = vor.mockSummarisedResult()
estimates = base.c(**{"N (%)": "<count> (<percentage>%)", "Mean (SD)": "<mean> (<sd>)"})
'''
MOCK_R = ('library(visOmopResults); result <- mockSummarisedResult(); '
          'estimates <- c("N (%)" = "<count> (<percentage>%)", "Mean (SD)" = "<mean> (<sd>)")')

EXPERIMENTS = {
    # 1. ggplot2 export: PNG (ragg), SVG (svglite), PDF (cairo_pdf / pdf), plus visOmopResults plot
    "ggplot_export": (MTCARS_PLOT_PY + MOCK_PY + '''
for ext in ("png", "svg", "pdf"):
    ggplot2.ggsave(filename=P("mtcars." + ext), plot=plot, width=6, height=4, dpi=100)
bars = vor.barPlot(vor.filterStrata(result, r.expr('sex != "overall"')), x="sex", y="count", facet="cohort_name", colour="sex")
ggplot2.ggsave(filename=P("bar.png"), plot=bars, width=6, height=3, dpi=100)
out({"devices_open": py(base.length(r.eval("grDevices::dev.list()")))})''',
        MTCARS_PLOT_R + '; ' + MOCK_R + '''
for (ext in c("png", "svg", "pdf")) ggsave(P(paste0("mtcars.", ext)), plot, width = 6, height = 4, dpi = 100)
bars <- barPlot(filterStrata(result, sex != "overall"), x = "sex", y = "count", facet = "cohort_name", colour = "sex")
ggsave(P("bar.png"), bars, width = 6, height = 3, dpi = 100); out(list(devices_open = length(dev.list())))'''),

    # 2. Base graphics through an explicit, scoped device; device state after an error
    "base_graphics": ('''
gd, graphics = import_package("grDevices"), import_package("graphics")
gd.png(filename=P("base.png"), width=480, height=320)
try:
    graphics.plot(base.seq(1, 10), main="base graphics")
finally:
    gd["dev.off"]()
error = None
try:
    gd.png(filename=P("broken.png"))
    graphics.plot(r.eval("function() stop('boom')")())
except Exception as e:
    error = type(e).__name__
open_after_error = py(base.length(r.eval("grDevices::dev.list()")))
while py(base.length(r.eval("grDevices::dev.list()"))):
    gd["dev.off"]()
out({"error": error, "devices_open_after_error": open_after_error})''',
        '''png(P("base.png"), width = 480, height = 320); plot(1:10, main = "base graphics"); dev.off()
err <- tryCatch({png(P("broken.png")); plot((function() stop("boom"))()); NULL}, error = function(e) "RError")
n <- length(dev.list()); graphics.off(); out(list(error = err, devices_open_after_error = n))'''),

    # 3. Printing a plot with no device open: where does output go in an embedded session?
    "implicit_device": (MTCARS_PLOT_PY + '''
os.chdir(OUT)
base.print(plot)
dev = py(base.names(r.eval("grDevices::dev.cur()")))
import_package("grDevices")["graphics.off"]()
out({"device": dev, "interactive": py(base.interactive())})''',
        MTCARS_PLOT_R + '''; setwd(OUT); print(plot); d <- names(dev.cur()); graphics.off(); out(list(device = d, interactive = interactive()))'''),

    # 4. HTML widgets: plotly, reactable (visOmopResults), DT; self-contained and with asset directory
    "htmlwidgets": (MTCARS_PLOT_PY + MOCK_PY + '''
plotly, hw, DT = import_package("plotly"), import_package("htmlwidgets"), import_package("DT")
w = plotly.ggplotly(plot)
hw.saveWidget(w, file=P("plotly_selfcontained.html"), selfcontained=True)
hw.saveWidget(w, file=P("plotly_assets.html"), selfcontained=False, libdir="lib")
rt = vor.visOmopTable(result, estimateName=estimates, header=["cohort_name"], type="reactable")
hw.saveWidget(rt, file=P("reactable.html"), selfcontained=True)
hw.saveWidget(DT.datatable(datasets.dataset("mtcars")), file=P("dt.html"), selfcontained=True)
out({"classes": list(w.classes), "reactable": list(rt.classes), "tempdir_files": len(os.listdir(py(base.tempdir())))})''',
        MTCARS_PLOT_R + '; ' + MOCK_R + '''
w <- plotly::ggplotly(plot)
htmlwidgets::saveWidget(w, P("plotly_selfcontained.html"), selfcontained = TRUE)
htmlwidgets::saveWidget(w, P("plotly_assets.html"), selfcontained = FALSE, libdir = "lib")
rt <- visOmopTable(result, estimateName = estimates, header = "cohort_name", type = "reactable")
htmlwidgets::saveWidget(rt, P("reactable.html"), selfcontained = TRUE)
htmlwidgets::saveWidget(DT::datatable(mtcars), P("dt.html"), selfcontained = TRUE)
out(list(classes = class(w), reactable = class(rt), tempdir_files = length(list.files(tempdir()))))'''),

    # 5. Tables: gt (HTML, RTF, DOCX, PNG via Chrome), flextable (HTML, DOCX, PNG), raw HTML strings
    "tables": (MOCK_PY + '''
gt, ft = import_package("gt"), import_package("flextable")
g = vor.visOmopTable(result, estimateName=estimates, header=["cohort_name"], type="gt")
for ext in ("html", "rtf", "docx"):
    gt.gtsave(g, filename=P("table_gt." + ext))
png_error = None
try:
    gt.gtsave(g, filename=P("table_gt.png"))
except Exception as e:
    png_error = str(e)[:200]
f = vor.visOmopTable(result, estimateName=estimates, header=["cohort_name"], type="flextable")
ft.save_as_html(f, path=P("table_ft.html"))
ft.save_as_docx(f, path=P("table_ft.docx"))
ft.save_as_image(f, path=P("table_ft.png"))
raw = gt.as_raw_html(g).to_python()
out({"gt_png_error": png_error, "raw_html_chars": len(raw), "ft_html_value_class": list(ft.htmltools_value(f).classes)})''',
        MOCK_R + '''
g <- visOmopTable(result, estimateName = estimates, header = "cohort_name", type = "gt")
for (ext in c("html", "rtf", "docx")) gt::gtsave(g, P(paste0("table_gt.", ext)))
pe <- tryCatch({gt::gtsave(g, P("table_gt.png")); NULL}, error = function(e) substr(conditionMessage(e), 1, 200))
f <- visOmopTable(result, estimateName = estimates, header = "cohort_name", type = "flextable")
flextable::save_as_html(f, path = P("table_ft.html")); flextable::save_as_docx(f, path = P("table_ft.docx"))
flextable::save_as_image(f, path = P("table_ft.png"))
out(list(gt_png_error = pe, raw_html_chars = nchar(gt::as_raw_html(g)), ft_html_value_class = class(flextable::htmltools_value(f))))'''),

    # 6. Reports: R Markdown and Quarto (knitr engine) driven from Python through the R packages
    "reports": ('''
rmd = P("report.Rmd")
open(rmd, "w").write("---\\ntitle: Report\\noutput: html_document\\n---\\n\\n```{r}\\nsummary(mtcars$mpg)\\nplot(mtcars$wt, mtcars$mpg)\\n```\\n")
import_package("rmarkdown").render(rmd, output_dir=OUT, quiet=True)
qmd = P("report.qmd")
open(qmd, "w").write("---\\ntitle: Report\\nformat:\\n  html:\\n    embed-resources: true\\n---\\n\\n```{r}\\nsummary(mtcars$mpg)\\nplot(mtcars$wt, mtcars$mpg)\\n```\\n")
import_package("quarto").quarto_render(qmd, quiet=True)
out({"ok": True})''',
        '''writeLines(c("---", "title: Report", "output: html_document", "---", "", "```{r}", "summary(mtcars$mpg)", "plot(mtcars$wt, mtcars$mpg)", "```"), P("report.Rmd"))
rmarkdown::render(P("report.Rmd"), output_dir = OUT, quiet = TRUE)
writeLines(c("---", "title: Report", "format:", "  html:", "    embed-resources: true", "---", "", "```{r}", "summary(mtcars$mpg)", "plot(mtcars$wt, mtcars$mpg)", "```"), P("report.qmd"))
quarto::quarto_render(P("report.qmd"), quiet = TRUE); out(list(ok = TRUE))'''),

    # 7. Output paths and ownership: relative paths follow the Python cwd; non-ASCII/space paths;
    #    overwrite behaviour; R temporary files left behind by rendering
    "paths": (MTCARS_PLOT_PY + '''
ggplot2.ggsave(filename=P("first.png"), plot=plot, width=3, height=2, dpi=50)
os.makedirs(P("sub dir é"))
os.chdir(P("sub dir é"))
ggplot2.ggsave(filename="relative.png", plot=plot, width=3, height=2, dpi=50)
r_wd = py(base.getwd())
before = os.path.getmtime(P("first.png"))
ggplot2.ggsave(filename=P("first.png"), plot=plot, width=3, height=2, dpi=50)
outside = None
try:
    ggplot2.ggsave(filename=P("../escape_check/none.png"), plot=plot, width=3, height=2, dpi=50)
except Exception as e:
    outside = type(e).__name__
out({"r_wd_equals_python_cwd": os.path.realpath(r_wd) == os.path.realpath(os.getcwd()),
     "overwritten_silently": os.path.getmtime(P("first.png")) >= before, "missing_parent_dir": outside})''',
        MTCARS_PLOT_R + '''; ggsave(P("first.png"), plot, width = 3, height = 2, dpi = 50)
dir.create(P("sub dir é")); setwd(P("sub dir é")); ggsave("relative.png", plot, width = 3, height = 2, dpi = 50)
b <- file.mtime(P("first.png")); ggsave(P("first.png"), plot, width = 3, height = 2, dpi = 50)
o <- tryCatch({ggsave(P("../escape_check/none.png"), plot, width = 3, height = 2, dpi = 50); NULL}, error = function(e) "RError")
out(list(r_wd_equals_python_cwd = TRUE, overwritten_silently = file.mtime(P("first.png")) >= b, missing_parent_dir = o))'''),
}


def _kind(data):
    for magic, k in ((b"\x89PNG", "png"), (b"%PDF", "pdf"), (b"PK\x03\x04", "zip"), (b"{\\rtf", "rtf")):
        if data.startswith(magic):
            return k
    head = data[:400].lower()
    return "svg" if b"<svg" in head else "html" if (b"<!doctype html" in head or b"<html" in head) else "other"


_VOLATILE = [rb"htmlwidget-[0-9a-f]+", rb'id="[a-z]{10}"', rb"#[a-z]{10}\b", rb"\b[a-z]{10} \.gt_", rb"\d{4}-\d\d-\d\dT[\d:.Z+-]+",
             rb"/CreationDate \(D:[^)]*\)", rb"/ModDate \(D:[^)]*\)", rb"/ID \[[^\]]*\]", rb"file[0-9a-f]{6,}", rb"Rtmp[A-Za-z0-9]+",
             rb'"(elementId|id)":\s*"[^"]*"', rb"data-tabular-id=\"[^\"]*\"", rb"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"]


def _normalised(data, kind, root):
    if kind == "zip":                                  # docx: compare the document body only
        with zipfile.ZipFile(root) as z:
            names = [n for n in z.namelist() if n.endswith("document.xml")]
            data = z.read(names[0]) if names else b""
    data = data.replace(str(Path(root).parent).encode(), b"<OUT>")
    for pat in _VOLATILE:
        data = re.sub(pat, b"<X>", data)
    return hashlib.sha256(data).hexdigest()


def manifest(outdir):
    files = {}
    for p in sorted(Path(outdir).rglob("*")):
        if p.is_file():
            data = p.read_bytes()
            k = _kind(data)
            entry = {"kind": k, "bytes": len(data), "norm": _normalised(data, k, p)}
            if k == "png":
                entry["size_px"] = list(struct.unpack(">II", data[16:24]))
            files[str(p.relative_to(outdir))] = entry
    return files


def run(name):
    py_body, r_body = EXPERIMENTS[name]
    from omopbridge import Environment
    lib = str(Environment("feasibility", isolated=False).library)
    env = {**os.environ, **TOOLS_ENV, "RPY2_CFFI_MODE": os.environ.get("RPY2_CFFI_MODE", "ABI")}
    res = {}
    for side in ("omopbridge", "native_r"):
        with tempfile.TemporaryDirectory() as tmp:
            outdir = Path(tmp) / "out"
            outdir.mkdir()
            cmd = ([sys.executable, "-c", PY_HEAD + py_body, str(outdir)] if side == "omopbridge" else
                   ["Rscript", "-e", f'LIB <- "{lib}"; {R_HEAD}; suppressPackageStartupMessages({{library(ggplot2); {r_body}}})', str(outdir)])
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=900, cwd=tmp, env=env)
            lines = [l for l in p.stdout.splitlines() if l.startswith("RESULT ")]
            res[side] = {"result": json.loads(lines[-1][7:]) if (p.returncode == 0 and lines) else
                         {"error": f"exit {p.returncode}: {(p.stderr or p.stdout)[-1200:]}"},
                         "files": manifest(outdir),
                         "stray_files": sorted(str(q.relative_to(tmp)) for q in Path(tmp).rglob("*")
                                               if q.is_file() and outdir not in q.parents)}
    a, b = res["omopbridge"]["files"], res["native_r"]["files"]
    res["comparison"] = {f: ("identical" if a[f]["norm"] == b[f]["norm"] else
                             "same kind/dimensions" if (a[f]["kind"] == b[f]["kind"] and a[f].get("size_px") == b[f].get("size_px")) else
                             "differs") if f in b else "only via OMOPBridge" for f in a}
    res["comparison"].update({f: "only in native R" for f in b if f not in a})
    return res


if __name__ == "__main__":
    for name in (sys.argv[1:] or EXPERIMENTS):
        print(name, json.dumps(run(name), default=str), flush=True)
