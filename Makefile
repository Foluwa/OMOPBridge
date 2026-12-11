# The documentation website. First time: pip install -r website/requirements.txt, and install Quarto.

docs:            ## build the website into website/_site
	python website/prepare.py
	quarto render website

docs-preview:    ## build it and open it in a browser
	python website/prepare.py
	quarto preview website

.PHONY: docs docs-preview
