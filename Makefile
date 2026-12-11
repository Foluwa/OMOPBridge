# Everyday commands. `make help` lists them.

# The documentation tools live in .venv-docs (made by `make docs-setup`); Quarto is found on PATH or,
# failing that, inside RStudio. Both can be overridden: make docs QUARTO=/path/to/quarto
DOCS_PYTHON ?= $(if $(wildcard .venv-docs/bin/python),.venv-docs/bin/python,python3)
QUARTO ?= $(or $(shell command -v quarto 2>/dev/null),$(wildcard /Applications/RStudio.app/Contents/Resources/app/quarto/bin/quarto),quarto)

help:            ## list these commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:[^#]*## /\t/' | expand -t 18

docs-setup:      ## once: install the website tools into .venv-docs (Quarto is installed separately)
	python3 -m venv .venv-docs
	.venv-docs/bin/python -m pip install -r website/requirements.txt

docs: quarto-check ## build the website into website/_site
	$(DOCS_PYTHON) website/prepare.py
	"$(QUARTO)" render website

docs-preview: quarto-check ## build it and open it in a browser
	$(DOCS_PYTHON) website/prepare.py
	"$(QUARTO)" preview website

docs-clean:      ## remove everything the two commands above generate
	rm -rf website/_site website/.quarto website/articles website/reference website/__pycache__ \
	       website/_version.yml website/objects.json website/contributing.md \
	       website/user-guide.md

quarto-check:
	@command -v "$(QUARTO)" >/dev/null 2>&1 || { echo "Quarto not found: install it from https://quarto.org, or pass QUARTO=/path/to/quarto"; exit 1; }

.PHONY: help docs-setup docs docs-preview docs-clean quarto-check

# Scientific validation: native R and OMOPBridge in separate processes, compared (docs/validation/reproducing.md).
# Needs R with the packages in validation/validation.lock.json. Uses the Python of the active environment.
#   make validate                                      every benchmark
#   make validate BENCHMARKS="cohort_constructor"      one or more by name (see validation/benchmarks/)
validate:        ## run benchmarks into validation-results/
	python -m validation.runner $(BENCHMARKS)

validate-report: quarto-check ## the readable report of the latest results (no analysis is run)
	"$(QUARTO)" render examples/validation-report.qmd --output-dir ../validation-results/report

validate-clean:  ## delete raw outputs that can be regenerated; reports, failures and timings stay
	python -m validation.runner --prune

.PHONY: validate validate-report validate-clean
