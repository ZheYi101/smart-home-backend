#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
exec uv run --locked uvicorn app.main:create_app --factory --host 127.0.0.1 --port "${SMART_HOME_API_PORT:-8000}"
