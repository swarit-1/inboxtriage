.PHONY: help install test run preview build deploy clean

help:
	@echo "InboxTriage — common tasks"
	@echo "  make install   install dev dependencies"
	@echo "  make test      run unit tests (no AWS needed)"
	@echo "  make run       run the pipeline locally with fake mail"
	@echo "  make preview   run locally and write docs/sample_brief.html"
	@echo "  make build     sam build the Lambda artifact"
	@echo "  make deploy    sam deploy (uses infra/samconfig.toml)"

install:
	python3 -m pip install -r requirements-dev.txt

test:
	python3 -m pytest -q

run:
	python3 scripts/local_run.py

preview:
	python3 scripts/local_run.py --html docs/sample_brief.html

build:
	cd infra && sam build

deploy:
	cd infra && sam build && sam deploy

clean:
	rm -rf .pytest_cache infra/.aws-sam **/__pycache__ docs/sample_brief.html
