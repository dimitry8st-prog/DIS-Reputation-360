#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 2 ]]; then
  echo "Usage: $0 <dump.sql> <target_database>" >&2
  exit 1
fi

DUMP_FILE="$1"
TARGET_DB="$2"
PROJECT_NAME="${COMPOSE_PROJECT_NAME:-dis-rep-pilot}"

if [[ ! -f "${DUMP_FILE}" ]]; then
  echo "Dump not found: ${DUMP_FILE}" >&2
  exit 1
fi

DB_USER="$(docker compose -p "${PROJECT_NAME}" exec -T db printenv POSTGRES_USER | tr -d '\r')"
DB_NAME="$(docker compose -p "${PROJECT_NAME}" exec -T db printenv POSTGRES_DB | tr -d '\r')"

if [[ "${TARGET_DB}" == "${DB_NAME}" ]]; then
  echo "Refusing to restore over the live database ${DB_NAME}. Choose a separate target." >&2
  exit 1
fi

docker compose -p "${PROJECT_NAME}" exec -T db \
  psql -U "${DB_USER}" -d postgres -v ON_ERROR_STOP=1 \
  -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${TARGET_DB}' AND pid <> pg_backend_pid();" \
  -c "DROP DATABASE IF EXISTS \"${TARGET_DB}\";" \
  -c "CREATE DATABASE \"${TARGET_DB}\" OWNER \"${DB_USER}\";"

docker compose -p "${PROJECT_NAME}" exec -T db \
  psql -U "${DB_USER}" -d "${TARGET_DB}" -v ON_ERROR_STOP=1 < "${DUMP_FILE}"

echo "Restored ${DUMP_FILE} into ${TARGET_DB}"
