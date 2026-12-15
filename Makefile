SHELL := /bin/bash
COMPOSE := docker compose

.PHONY: up down clean health seed test import-data logs ps index

up:
	$(COMPOSE) up --build -d

health:
	@curl -fsS http://localhost:8000/health || (echo "Agent API is not ready"; exit 1)
	@curl -fsS http://localhost:8010/health/ready || (echo "Domain API is not ready"; exit 1)

seed:
	$(COMPOSE) exec domain-api python scripts/seed.py

test:
	$(COMPOSE) run --rm --no-deps agent-api python -m pytest -q

import-data:
	@test -n "$(SOURCE)" || (echo "Usage: make import-data SOURCE=../mlops-hw-3-base"; exit 2)
	bash scripts/import_assignment_data.sh "$(SOURCE)"

index:
	$(COMPOSE) exec agent-api env PYTHONPATH=/workspace python scripts/index_knowledge.py

logs:
	$(COMPOSE) logs -f --tail=100

ps:
	$(COMPOSE) ps

down:
	$(COMPOSE) down

clean:
	@echo "WARNING: this removes the nimbus_pgdata volume and all local DB state."
	$(COMPOSE) down -v
