.PHONY: install test lint docs demo count calendar fetch reproduce release-check

install:
	uv sync --extra dev --extra docs
	uv run pre-commit install

test:
	uv run pytest -q --cov

lint:
	uv run pre-commit run --all-files

demo:
	mkdir -p docs/demo
	uv run impsolver portfolio examples/portfolio-example.yaml --html docs/demo/index.html

count:
	mkdir -p docs/count
	uv run impsolver whip page compositions/us-120.yaml --out docs/count/index.html --force \
		--source "Members-elect of the 120th Congress. House: Clerk of the House, unofficial list, December 17, 2026. Senate: members-elect as of December 10, 2026, to be checked against senate.gov once sworn in. Changes since then are not included."

calendar:
	mkdir -p docs/calendar
	uv run impsolver calendar-page --out docs/calendar/index.html --force

docs: demo count calendar
	uv run python docs/examples/run_examples.py --check
	uv run mkdocs build --strict

fetch:
	scripts/fetch-voteview.sh 116 117 118 119

reproduce: fetch
	uv run python scripts/reproduce.py

release-check:
	uv build
	uv run pytest -q
