#!/usr/bin/env bash
set -euo pipefail

PROJECT_NAME="${COMPOSE_PROJECT_NAME:-dis-rep-pilot}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/reviews_${STAMP}.sql"

mkdir -p "${BACKUP_DIR}"

DB_NAME="$(docker compose -p "${PROJECT_NAME}" exec -T db printenv POSTGRES_DB | tr -d '\r')"
DB_USER="$(docker compose -p "${PROJECT_NAME}" exec -T db printenv POSTGRES_USER | tr -d '\r')"

docker compose -p "${PROJECT_NAME}" exec -T db \
  pg_dump -U "${DB_USER}" -d "${DB_NAME}" --no-owner --no-acl \
  > "${OUT_FILE}"

echo "Backup written to ${OUT_FILE}"
