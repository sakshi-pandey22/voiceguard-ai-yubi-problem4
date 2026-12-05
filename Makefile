# VoiceGuard AI - one-command routines.
#   make run        build env + audit/evaluate sample data + reports + dashboard (< 3 min)
#   make test       full automated test suite (unit, integration, adversarial, edge, invariants, stress)
#   make benchmark  workload benchmarks 1k / 10k / 100k calls (several minutes)
#   make clean      remove generated artefacts, caches and the virtualenv
SHELL := /bin/bash
PY_SYS ?= $(shell command -v python3.12 || command -v python3)
VENV   := .venv
PY     := $(VENV)/bin/python
export PYTHONPATH := $(CURDIR)
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: run test benchmark benchmark-quick clean install data serve docker-build docker-run docker-test

$(VENV)/.installed: requirements.txt
	$(PY_SYS) -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet --no-cache-dir -r requirements.txt
	touch $@

install: $(VENV)/.installed

run: install
	$(PY) -m src.main run

test: install
	mkdir -p results
	$(PY) -m pytest -ra --junitxml=results/junit.xml 2>&1 | tee results/test_output.txt; exit $${PIPESTATUS[0]}

benchmark: install
	$(PY) -m benchmarks.run_benchmarks

benchmark-quick: install
	$(PY) -m benchmarks.run_benchmarks --quick

data: install
	$(PY) -m src.main generate-data

serve: install
	VOICEGUARD_API_KEY=$${VOICEGUARD_API_KEY:-change-me-local-only} $(PY) -m src.main serve --host 127.0.0.1 --port 8000

docker-build:
	docker build -t voiceguard-ai:latest .

docker-run: docker-build
	docker run --rm voiceguard-ai:latest

docker-test: docker-build
	docker run --rm voiceguard-ai:latest python -m pytest -q

clean:
	rm -rf $(VENV) .pytest_cache .hypothesis results/run results/api results/adhoc results/dashboard.html \
	       results/evaluation.json results/junit.xml results/benchmark_results_quick.*
	find . -name "__pycache__" -type d -prune -exec rm -rf {} +
	find . -name "*.db" -o -name "*.db-wal" -o -name "*.db-shm" | xargs rm -f
