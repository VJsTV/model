PYTHON ?= python3
UV ?= uv
export PYTHONPATH=src
.PHONY: setup check check-schemas demo doctor
setup:
	$(UV) sync --locked --python 3.12 --no-python-downloads

check:
	$(PYTHON) -m compileall -q src tests
	$(PYTHON) -m unittest discover -s tests -v

check-schemas:
	$(UV) run --no-sync python tests/schema_suite.py

demo:
	$(PYTHON) -m vjstv.cli demo

doctor:
	$(PYTHON) -m vjstv.cli doctor
