PYTHON ?= python3
export PYTHONPATH=src
.PHONY: check demo
check:
	$(PYTHON) -m compileall -q src tests
	$(PYTHON) -m unittest discover -s tests -v

demo:
	$(PYTHON) -m vjstv.cli demo
