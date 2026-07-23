SHELL := /bin/sh
PYTHON ?= python3.12
COMPOSE := docker compose --env-file .env -f deploy/docker-compose.dev.yml

.PHONY: dev test ci

.env: .env.example
	cp .env.example .env

dev: .env
	$(COMPOSE) up --build

test:
	$(PYTHON) -m unittest discover -s tests/spec -p 'test_*.py' -v

ci:
	ruff check backend scripts tests/spec
	$(PYTHON) scripts/verify_spec.py
