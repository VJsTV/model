PYTHON ?= python3
UV ?= uv
UV_CACHE_DIR ?= .uv-cache
VENV_PYTHON ?= .venv/bin/python
export PYTHONPATH=src
.PHONY: setup check check-schemas demo doctor
setup:
	UV_CACHE_DIR="$(UV_CACHE_DIR)" $(UV) sync --locked --python 3.12 --no-python-downloads

check:
	$(PYTHON) -m compileall -q src tests
	$(PYTHON) -m unittest discover -s tests -v

check-schemas:
	$(VENV_PYTHON) tests/schema_suite.py

demo:
	$(PYTHON) -m vjstv.cli demo

doctor:
	$(PYTHON) -m vjstv.cli doctor
