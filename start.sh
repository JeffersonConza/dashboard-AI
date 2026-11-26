#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8080}"

echo "Iniciando Panel de Uso de Tokens AI en http://${HOST}:${PORT} (también http://localhost:${PORT})"
exec python3 app.py --host "${HOST}" --port "${PORT}"
