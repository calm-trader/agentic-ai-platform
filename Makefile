.PHONY: help install test lint typecheck demo holes cards docs check

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install:  ## Install the platform and dev tooling into the active environment
	python -m pip install -e ".[dev]"

test:  ## Run the invariant and capability test suites
	python -m pytest -q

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
