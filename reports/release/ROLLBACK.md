# NimbusDesk rollback procedure

## Current release

Release candidate: hw3-rc-0.2.0

## Rollback target

Baseline version: hw3-baseline-0.1.0

### Preserved Agent API image

Image:
nimbusdesk-hw3-agent-api:hw3-baseline-0.1.0

Image ID:
sha256:38db1d2e7de0de3d0393f642c73b8df89756dced83915e3da4b2bc18852e7b03

### Preserved Domain API image

Image:
nimbusdesk-hw3-domain-api:hw3-baseline-0.1.0

Image ID:
sha256:bdbbeaadde373e5cbc7c50c8084964885f907fd2d81f41e21b9d2783f19052c4

## Configuration

AGENT_CONFIG=baseline
LLM_PROVIDER=openai_compatible
LLM_MODEL=qwen2.5:3b-instruct

## Rollback procedure

The following procedure restores application images only.
It does not delete or recreate PostgreSQL or Docker volumes.

1. Restore the baseline image tags:

docker image tag \
  nimbusdesk-hw3-agent-api:hw3-baseline-0.1.0 \
  nimbusdesk-hw3-agent-api:latest

docker image tag \
  nimbusdesk-hw3-domain-api:hw3-baseline-0.1.0 \
  nimbusdesk-hw3-domain-api:latest

2. Recreate Domain API without rebuilding:

docker compose up -d --no-build --no-deps --force-recreate domain-api

3. Recreate Agent API without rebuilding:

docker compose up -d --no-build --no-deps --force-recreate agent-api

4. Verify application health:

docker compose ps
make health
docker compose exec -T agent-api pytest -q

## Database considerations

The release migration adds a nullable conversation_id column and an index.
It is an additive migration.

A normal application image rollback does not require restoring the database backup.
Keep the migrated database and its volumes intact.

Database backup:
reports/release/db-backups/nimbus-main-20261214T223044Z.dump

SHA256:
a761e3c18d8d5e8b3460719b3b0a9b3bdfde8c58a52c4a310af85c568cacc9af

## Safety

Do not run:
- docker compose down -v
- make clean
- docker volume rm
- database restore as part of a routine application rollback

The rollback procedure is documented but has not been tested live.
