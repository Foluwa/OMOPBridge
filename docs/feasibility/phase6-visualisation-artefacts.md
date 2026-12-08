# Phase 6 feasibility: visualisations, artefacts and reporting

Date: 2026-12-08. Code: commit `9da4c4b`. **No production code was changed.** macOS arm64,
R 4.5.2, rpy2 3.6.9 (ABI mode).

- **Reproduce:** `python validation/feasibility/phase6.py [experiment ...]`. Each experiment
  runs in **disposable subprocesses**, once through OMOPBridge and once in native R
  (`Rscript`). Each run writes into its own fresh output directory, and the files are
  compared after normalising timestamps and random element IDs.
- **Evidence:** local, outside the repository, with `SHA256SUMS`, in
  `../OMOPBridge-evidence/phase6-and-package-health-20261208/`.
- **Pandoc and Quarto:** taken read-only from the existing RStudio installation (pandoc 3.10,
  Quarto 1.10.19) and passed per process (`RSTUDIO_PANDOC`, `QUARTO_PATH`). Nothing was installed.

## What already works (notebook 06 and the experiments)
Notebook 06 already builds ggplot2 plots from Python, formats visOmopResults tables (gt,
flextable, reactable, tibble), draws visOmopResults plots, creates plotly widgets and
exports PNG/PDF/HTML/CSV. The experiments extend that to every output type below. All of
them use the **original R functions**; no wrappers.

| Output | R function | Through OMOPBridge vs native R |
|---|---|---|
| ggplot2 PNG, SVG, PDF; visOmopResults `barPlot` PNG | `ggsave` (ragg/svglite/pdf) | **identical** (normalised bytes) |
| plotly, reactable (visOmopResults), DT widgets, self-contained and with asset directory | `htmlwidgets::saveWidget` | assets and reactable/DT HTML **identical**. Plotly HTML is the same size; the only differences are random element IDs |
| gt tables: HTML, RTF, DOCX, PNG (headless Chrome via webshot2) | `gt::gtsave`, `as_raw_html` | **identical** |
| flextable tables: HTML, DOCX, PNG | `save_as_html/docx/image` | **identical** |
| R Markdown and Quarto reports (knitr engine, self-contained HTML) | `rmarkdown::render`, `quarto::quarto_render` | **identical** |
| Base graphics PNG | `png()` / `plot()` / `dev.off()` | same dimensions; the bytes differ, cause not yet identified (`bitmapType` is `quartz` in both) |
| Relative output paths, paths with spaces and non-ASCII characters | — | identical; relative paths follow the Python working directory, because both share one process |
| Stray files and temporary-file growth | — | none outside the output directory; same R `tempdir()` growth on both sides |

## Generic gaps found
| # | Finding | Evidence | Kind |
|---|---|---|---|
| P6-1 | **The embedded R is interactive (`interactive() == TRUE`); native `Rscript` is not.** R code that asks the user a question then blocks on the console. `ggsave` to a missing directory asks "Would you like to create a new directory?". `rlang::check_installed` offers to install packages. With no input, the process **hangs** (stack sample: `utils::menu` → Python `readline`), or loops when stdin is closed. Native R raises an error instead | `menu_hang_stack_sample.txt`, `rpy2_interactive_flag.out` | **OMOPBridge configuration gap.** rpy2's default (`_DEFAULT_R_INTERACTIVE = True`); OMOPBridge does not set it. rpy2's public `initr(interactive=False)` turns both prompts into ordinary R errors (verified with plain rpy2) |
| P6-2 | `print(plot)` with no device open uses the **screen device** (Quartz on macOS) in the embedded session, interactive or not. Native `Rscript` writes `Rplots.pdf`. Neither is a useful artefact | `implicit_device` experiment | Use explicit devices (`ggsave`, `png()`/`svglite()`/`pdf()`); document it. No code |
| P6-3 | After an R error, a graphics device opened before it **stays open** (both sides: native R behaves the same). Repeated failures leak devices in a long-lived session | `base_graphics` experiment | R semantics. Document `try/finally: dev.off()`. A small generic scoped-device helper is a candidate only if needed |
| P6-4 | `saveWidget(selfcontained=TRUE)` still leaves a `<name>_files/` directory next to the HTML (both sides) | `htmlwidgets` experiment | Upstream behaviour. Matters for artefact manifests and cleanup |
| P6-5 | No Jupyter rich display for R objects (`_repr_png_`/`_repr_html_`). Notebook 06 displays files with `IPython.display` | notebook 06 | Works today without code. A generic display hook is optional and deferred |
| P6-6 | `ggsave` **overwrites silently**; output directories and cleanup are the caller's responsibility | `paths` experiment | Belongs to the artefact contract (§10): explicit per-execution output directories |

## Recommendations (no code yet; each a separate, approved change)
1. **P6-1, high priority, generic.** Add a runtime option to start R non-interactive, using
   rpy2's documented `initr(interactive=...)` inside `_rpy2_backend.py`.
   - Proposed default: non-interactive for scripts, servers and subprocess workers,
     because a blocked prompt is a silent hang there.
   - Notebooks keep today's interactive behaviour, unless decided otherwise.
   - This also affects package-installation prompts (see `docs/audits/package-health-audit.md`).
2. **Artefacts.** Implement the plan's §10 artefact descriptor minimally, as a
   function that indexes an **explicit output directory** after an R call. It records:
   - relative path, kind (magic bytes, not extension), size and SHA-256;
   - the producing package and version.

   It must not scan anything else or write host paths into the descriptor. This covers
   every output above, including widget asset directories (P6-4). There is no per-package
   code: the R functions already write the files.
3. **Notebook display.** Keep displaying files (`Image`, `HTML`, `IFrame`). Revisit
   `_repr_*` only if users need it.
4. **Quarto.** It works through the R `quarto` package and needs a Quarto CLI, here RStudio's.
   - Report a missing CLI or pandoc clearly; `doctor` is the natural place.
   - Not yet tested: Python-engine Quarto documents that call OMOPBridge.

## OMOPComposer requirements (not implemented)
A web application needs:
- **files with a manifest:** self-contained HTML where possible, otherwise an asset directory;
- **no host paths** in what it receives;
- **HTML treated as active content**, served sandboxed from a separate origin;
- **never a blocking prompt** (P6-1);
- **no screen devices** (P6-2).

Every output type above already produces such files. What is missing is the descriptor and
the non-interactive runtime, not rendering.

Java, reticulate, FeatureExtraction and PatientLevelPrediction remain pending Linux
validation (workstation 8a).

## Completion (2026-12-08)
| Item | Outcome |
|---|---|
| P6-1 interactive embedded R | **fixed**: non-interactive by default, `configure(interactive=True)` opt-in (commit `4248974`) |
| P6-2 implicit screen device | documented: write files explicitly (`ggsave`, `png()`/`dev.off()`) |
| P6-3 devices left open after errors | documented (R semantics): close in `finally:` |
| P6-4 `_files/` folder next to self-contained widgets | documented (upstream); listed in manifests |
| P6-5 Jupyter rich display | unchanged: files displayed with `IPython.display` (notebook 06) |
| P6-6 silent overwrites, output folders | **implemented**: `OutputDirectory` (below) |
| Base-graphics PNG difference | **resolved**: 174 pixels differed, all in the y-axis label; see below |

**Base-graphics labels.** R derives default axis labels from the argument *expression*
(`deparse(substitute(x))`). OMOPBridge binds arguments to symbols before calling R, so
`plot(x)` gets `.arg1`, or the argument name, where native R shows `1:10`. With explicit
`xlab=`/`ylab=`, the OMOPBridge and native-R PNGs are **byte-identical** (same SHA-256). The
device, colour profile and metadata were never the cause. No code change: this is how calls
from another language bind arguments, and it is documented.

**`OutputDirectory`** (`omopbridge/artifacts.py`). It manages an explicitly designated folder
for files written by R functions:
- it creates the folder only with `create=True`;
- `path(name)` stays inside the folder. It refuses `..`, absolute names and symlinked
  components, and refuses existing names unless `overwrite=True`;
- `manifest()` lists new and changed files only: relative path, kind (from content), media
  type, size, SHA-256 and HTML assets. It also lists skipped symlinks, and never includes
  absolute paths.

It never deletes, moves or overwrites. Tests: `tests/test_artifacts.py` covers preparation,
path traversal, symlinks, pre-existing files, and R outputs (PNG/SVG/PDF, a plotly widget
with its `lib/` assets). Notebook 06 demonstrates it.

**Under the non-interactive default** all ten notebooks, including 06, ran without changes
apart from R's own output routing (cli messages on stderr). The Phase 6 probe results above
were produced before the default changed. Their R calls write files explicitly, so they
are unaffected.
