#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
HOST="${HOST:-127.0.0.1}"

# Si PORT no está definido o el puerto está ocupado, buscar el siguiente disponible (8080..8089)
find_free_port() {
  local p="${1:-8080}"
  python3 - "${HOST}" "${p}" <<'PY'
import socket, sys
host, start_port = sys.argv[1], int(sys.argv[2])
if host in ("", "0.0.0.0", "::"):
    host = "127.0.0.1"
for port in range(start_port, start_port + 10):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind((host, port))
        s.close()
        print(port)
        sys.exit(0)
    except OSError:
        continue
sys.exit(1)
PY
}

if [ -z "${PORT:-}" ]; then
  PORT="$(find_free_port 8080 || echo 8080)"
elif ! python3 -c "import socket, sys; s=socket.socket(); s.bind(('${HOST}', int(sys.argv[1]))); s.close()" "${PORT}" 2>/dev/null; then
  echo "Aviso: el puerto ${PORT} está ocupado; buscando puerto alternativo..."
  PORT="$(find_free_port "${PORT}" || echo "${PORT}")"
fi

echo "Iniciando Panel de Uso de Tokens AI en http://${HOST}:${PORT} (también http://localhost:${PORT})"
exec python3 app.py --host "${HOST}" --port "${PORT}"
