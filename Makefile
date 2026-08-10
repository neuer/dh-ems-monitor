SHELL := /bin/sh
PYTHON ?= python3.12
COMPOSE := docker compose --env-file .env -f deploy/docker-compose.dev.yml
VENV ?= $(CURDIR)/.venv
UV_CACHE_DIR ?= $(CURDIR)/tmp/uv-cache
NPM_CONFIG_CACHE ?= $(CURDIR)/tmp/npm-cache

.PHONY: dev backend-sync backend-test mock-selftest frontend-install frontend-lint frontend-test frontend-build e2e perf-smoke perf-soak prod-verify security-scan supply-chain-scan restore-drill test ci release-ci

.env: .env.example
	cp .env.example .env

dev: .env
	$(COMPOSE) up --build

backend-sync:
	UV_CACHE_DIR=$(UV_CACHE_DIR) uv venv \
		--python $(PYTHON) \
		--allow-existing \
		$(VENV)
	UV_CACHE_DIR=$(UV_CACHE_DIR) uv pip sync \
		--python $(VENV)/bin/python \
		backend/requirements.lock

backend-test: backend-sync
	PYTHONPATH=mock-ems:backend $(VENV)/bin/python -m pytest backend/tests \
		mock-ems/tests \
		-q \
		-W error

mock-selftest: backend-sync
	PYTHONPATH=mock-ems $(VENV)/bin/python -m mock_ems.selftest

frontend-install:
	npm_config_cache=$(NPM_CONFIG_CACHE) npm ci --prefix frontend \
		--no-audit \
		--fund=false

frontend-lint: frontend-install
	npm run lint --prefix frontend

frontend-test: frontend-install
	npm test --prefix frontend

frontend-build: frontend-install
	npm run build --prefix frontend

e2e: backend-sync frontend-install
	tests/e2e/run.sh

perf-smoke: backend-sync
	tests/perf/smoke.sh

perf-soak: backend-sync
	tests/perf/soak.sh

prod-verify: backend-sync frontend-install
	tests/prod/verify.sh

security-scan:
	tests/prod/security-scan.sh

# Issue #70: secrets, dependencies, IaC and SBOM. Separate from the image CVE
# scan because these fail for different reasons and are fixed by different people.
supply-chain-scan: backend-sync frontend-install
	PYTHON=$(VENV)/bin/python tests/prod/supply-chain-scan.sh

restore-drill:
	tests/prod/restore-drill.sh

test: backend-test
	$(PYTHON) -m unittest discover -s tests/spec -p 'test_*.py' -v

ci: backend-test frontend-lint frontend-test frontend-build e2e perf-smoke
	$(VENV)/bin/ruff check backend mock-ems/mock_ems mock-ems/tests scripts \
		tests/spec tests/e2e tests/perf
	$(PYTHON) scripts/verify_spec.py
	$(PYTHON) scripts/check_module_size.py

release-ci: ci prod-verify security-scan supply-chain-scan
