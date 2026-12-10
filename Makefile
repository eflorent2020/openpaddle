VENV ?= .venv
BIN := $(VENV)/bin

.PHONY: install install-paddle test lint format coverage run migrate docker-build docker-up docker-down

install:
	$(BIN)/pip install -e ".[dev]"

install-paddle:
	$(BIN)/pip install -e ".[dev,paddle]"

test:
	$(BIN)/pytest --cov=app --cov-report=term-missing:skip-covered

lint:
	$(BIN)/ruff check app tests
	$(BIN)/ruff format --check app tests
	$(BIN)/mypy

format:
	$(BIN)/ruff format app tests
	$(BIN)/ruff check --fix app tests

coverage:
	$(BIN)/pytest --cov=app --cov-report=term-missing

run:
	$(BIN)/uvicorn app.main:create_app --factory --workers 1 --host 0.0.0.0 --port 8000

migrate:
	$(BIN)/alembic upgrade head

docker-build:
	docker compose build api

docker-up:
	docker compose up -d --build api

docker-down:
	docker compose down
