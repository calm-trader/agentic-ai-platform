.PHONY: help install gate reproductions test lint typecheck demo holes cards docs check

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install:  ## Install the platform and dev tooling into the active environment
	python -m pip install -e ".[dev]"

gate:  ## Check the owner, run sequences and validate the reproduction table
	python -m tools.action_boundary
	PYTHONOPTIMIZE=0 PYTHONPATH=src:tests:. python -S -m unittest -b test_properties_accounts test_properties_custody test_properties_run test_properties_approval test_properties_sequences test_properties_replays test_properties_index test_properties_doors test_properties_privacy test_properties_advice

reproductions:  ## Run the longer suite named in tests/reproductions.md
	PYTHONPATH=src:. python tests/test_properties_index.py $(TEST_ARGS)

test:  ## Run the invariant and capability test suites
	python -m pytest -q $(TEST_ARGS)

lint:  ## Lint
	python -m ruff check src tests apps tools

typecheck:  ## Type-check the platform source
	python -m mypy

demo:  ## Run the sparring partner golden path end to end against the offline judge
	PYTHONPATH=src python -m apps.sparring_partner.scenarios

holes:  ## Run the eleven September attacks against 0.1 and this tree
	PYTHONPATH=src python -m tools.holes

cards:  ## Take each guard named in changes/ out once and see its tests fail
	python -m tools.change prove

check: lint typecheck test demo holes cards  ## Everything CI runs, because CI runs this

docs:  ## List the documentation tree
	@find docs -name '*.md' | sort
