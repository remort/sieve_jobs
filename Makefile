PYTHON ?= .venv/bin/python
CONFIG ?= config.yaml

.PHONY: run once

run:
	$(PYTHON) -m sieve_jobs --config $(CONFIG) poll

once:
	$(PYTHON) -m sieve_jobs --config $(CONFIG) once
