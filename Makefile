.PHONY: setup lint typecheck test web check results demo serve

setup:
	python3 "../build-queue/heavy.py" --lane medium --name operational-ontology-fusion --max-minutes 5 -- uv sync
	python3 "../build-queue/heavy.py" --lane medium --name operational-ontology-fusion --max-minutes 5 -- bash -c "cd web && npm install"

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy

test:
	uv run pytest

web:
	cd web && npm run build

check: lint typecheck test web

results:
	uv run python scripts/report.py

demo:
	uv run ontofusion demo

serve: web
	uv run ontofusion serve --host 127.0.0.1 --port 8811
