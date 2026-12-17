.PHONY: install lint test package fmt validate seed e2e

install:   ## create a virtualenv and install dev dependencies
	python -m venv .venv
	.venv/bin/pip install -r requirements-dev.txt

lint:
	ruff check .

test:      ## unit tests (AWS mocked, no credentials needed)
	pytest

package:   ## build build/orderflow.zip (Linux/arm64 wheels, deterministic)
	python scripts/package.py

fmt:       ## format Terraform
	terraform fmt -recursive infra

validate: package   ## offline Terraform validation
	terraform -chdir=infra/bootstrap init -backend=false -input=false && terraform -chdir=infra/bootstrap validate
	terraform -chdir=infra/stacks/app init -backend=false -input=false && terraform -chdir=infra/stacks/app validate

seed:      ## TABLE=orderflow-dev REGION=... make seed
	python scripts/seed_inventory.py --table $(TABLE) --region $(REGION) --if-missing
