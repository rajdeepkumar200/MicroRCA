.PHONY: help test demo serve lint docker-build docker-run clean

PYTHON ?= python3

help:
	@echo "make test          run the full unittest suite"
	@echo "make demo          diagnose the 3 synthetic incidents"
	@echo "make serve         run the HTTP API on 127.0.0.1:8000"
	@echo "make lint          ruff check (needs requirements-dev.txt)"
	@echo "make docker-build  build the container image"
	@echo "make docker-run    run the container on 127.0.0.1:8000"
	@echo "make clean         remove caches and build artefacts"

test:
	$(PYTHON) -m unittest discover -s tests -v

demo:
	$(PYTHON) -m microrca demo

serve:
	$(PYTHON) -m microrca serve

lint:
	$(PYTHON) -m ruff check microrca tests demo.py

docker-build:
	docker build -t microrca:0.3.0 .

docker-run:
	docker run --rm -p 127.0.0.1:8000:8000 microrca:0.3.0

clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info microrca.egg-info .coverage htmlcov
