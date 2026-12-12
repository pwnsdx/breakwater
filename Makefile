PYTHON ?= python3
LATEX ?= pdflatex
export PYTHONDONTWRITEBYTECODE = 1

.PHONY: verify test replay model paper ipsec-paper

verify: test
	$(PYTHON) -m analysis.replay --check
	$(PYTHON) -m analysis.research --check

test:
	$(PYTHON) -m unittest discover -s tests

replay:
	$(PYTHON) -m analysis.replay
	$(PYTHON) -m analysis.research

model:
	$(PYTHON) -m analysis.read_ahead

paper: verify
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode breakwater.tex
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode breakwater.tex

ipsec-paper: verify
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode ipsec.tex
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode ipsec.tex
