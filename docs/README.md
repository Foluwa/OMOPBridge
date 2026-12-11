# OMOPBridge documentation

OMOPBridge lets Python use R packages, running the original R functions in the researcher's own R
installation. Its first scientific application is observational health research on the OMOP Common Data
Model: the OHDSI and DARWIN EU R packages, used from Python without rewriting them. The research question
behind it is whether a Python interface can give researchers the original R ecosystem with **unchanged
scientific results**, acceptable overhead and reproducible environments.

**Current implementation** (December 2026): loading any installed R package, conversion, environments
and lockfiles, metadata, database-native execution, output files, Shiny applications and independent R
sessions are implemented, tested on macOS and Linux, and compared with native R for eleven OMOP analytical
packages. Active work is development testing: installation, Colab, edge cases. See the
[roadmap](roadmap.md).

## Read in this order

| | Document | For |
|---|---|---|
| 1 | [AGENTS.md](AGENTS.md) | anyone changing the code, person or coding agent: principles, constraints, approvals |
| 2 | this page | where everything is |
| 3 | [architecture.md](architecture.md) | how OMOPBridge works today, module by module |
| 4 | [roadmap.md](roadmap.md) | what is done, current, pending and deferred |
| 5 | [decisions/](decisions/) and [validation/](validation/README.md) | the reasons behind the design, and the scientific evidence |

Researchers using OMOPBridge need only the [root README](../README.md), the [user guide](user-guide.md), the
[notebooks](../examples/README.md) and the API reference on the website (`make docs`).

## Contents

| Where | What |
|---|---|
| [user-guide.md](user-guide.md) | practical guidance for researchers |
| [documentation-standard.md](documentation-standard.md) | how to write docstrings, examples and pages |
| [validation/](validation/README.md) | scientific validation: method, reproduction, conversion contract, CI, reports |
| [decisions/](decisions/) | architecture decision records, ADR 0001-0015 (the authority for design decisions) |
| [archive/](archive/README.md) | historical plans and proposals; not instructions |

## Sources of truth

| Information | Source |
|---|---|
| Public API behaviour | docstrings and code |
| Current architecture | [architecture.md](architecture.md) |
| Design decisions | [decisions/](decisions/) |
| Current and future work | [roadmap.md](roadmap.md) |
| Rules for changes | [AGENTS.md](AGENTS.md) |
| Guidance for researchers | [user-guide.md](user-guide.md) and the notebooks |
| Validation status | `validation/` code, [status.json](../validation/status.json) and [validation/](validation/README.md) |
| Reproduction | [validation/reproducing.md](validation/reproducing.md) |

When a document and the code disagree, the code is checked and the document corrected.
