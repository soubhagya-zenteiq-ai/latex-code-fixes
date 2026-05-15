all: format lint test
.PHONY:

format:
	@set -x
	@set -e

	uv run ruff check --select I --fix app
	uv run ruff format

pdoc:
	uv run pdoc -o ./docs/ app --docformat google
	find ./docs/ -type f -name "index.md" -execdir mv {} README.md \;

lint:
	@set -x
	@set -e
	uv run ruff check --select I --fix .
	uv run ruff format .
	uv run ruff check . --fix
	uv run mypy app/

prestart:
	alembic upgrade head
	python3 -m scripts.seed_data

test:
	@set -x
	@set -e

	uv run python3 -m app.tests.tests_pre_start

	uv run coverage run --source=app -m pytest
	uv run coverage report --show-missing
	uv run coverage html --title "$${@-coverage}" -d ./htmlcov/

run_server:
	uvicorn app.main:app --reload --port 7035 --host 0.0.0.0


# DO DOCKER COMPOSE UP, RUN KAFKA AND TOPICS CREATE AND THEN DO make run_server   202.83.16.127:7030/api/v1/docs   

