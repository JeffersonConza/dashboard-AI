#!/usr/bin/env bash
# Controlador del servidor del panel dentro de WSL.
#   start   arranca en segundo plano (para usar desde una terminal WSL)
#   run     arranca en primer plano; lo usa el lanzador de Windows, que deja un
#           wsl.exe oculto vivo mientras dura el servidor (así WSL no apaga la
#           distro por inactividad y mata el proceso)
#   stop    detiene el servidor iniciado por start/run
#   status  informa el estado
# Códigos de salida: 0 ok · 1 fallo · 2 uso incorrecto · 3 puerto ocupado por
# otro programa · 4 el panel corre pero no lo inició este script
set -euo pipefail

cd "$(dirname "$0")/.."
PROJECT_DIR="$(pwd -P)"

export PATH="${HOME}/.local/bin:${HOME}/.gemini/antigravity-cli/bin:${PATH}"

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8080}"
PID_FILE=".cache/server-${PORT}.pid"  # uno por puerto: varios paneles no se confunden
LOG_FILE=".cache/server.log"

if ! [[ "${PORT}" =~ ^[0-9]{1,5}$ ]] || [ "${PORT}" -lt 1 ] || [ "${PORT}" -gt 65535 ]; then
  echo "PORT no válido: ${PORT}" >&2
  exit 2
fi

read_pid() {
  [ -f "${PID_FILE}" ] || return 0
  tr -dc '0-9' < "${PID_FILE}" 2>/dev/null || true
}

is_running() {
  local pid
  pid="$(read_pid)"
  [ -n "${pid}" ] && kill -0 "${pid}" 2>/dev/null || return 1
  # Un PID reutilizado por otro proceso no debe confundirse con el panel
  if [ -r "/proc/${pid}/cmdline" ]; then
    tr '\0' ' ' < "/proc/${pid}/cmdline" 2>/dev/null | grep -q 'app\.py' || return 1
    [ "$(readlink "/proc/${pid}/cwd" 2>/dev/null || true)" = "${PROJECT_DIR}" ] || return 1
  fi
  return 0
}

# 0: responde este panel · 1: puerto libre · 2: ocupado por otro servicio
probe_port() {
  python3 - "${HOST}" "${PORT}" <<'PY'
import json, socket, sys, urllib.request

host, port = sys.argv[1], int(sys.argv[2])
if host in ("", "0.0.0.0", "::"):
    host = "127.0.0.1"
try:
    socket.create_connection((host, port), timeout=0.5).close()
except OSError:
    sys.exit(1)
url_host = f"[{host}]" if ":" in host else host
# Sin proxy: un http_proxy del entorno no debe interceptar la consulta local
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(f"http://{url_host}:{port}/api/status", timeout=2) as resp:
        data = json.load(resp)
    sys.exit(0 if isinstance(data, dict) and "snapshots" in data else 2)
except Exception:
    sys.exit(2)
PY
}

# Comprueba el puerto antes de arrancar. Devuelve 0 si hay que arrancar,
# 10 si el panel ya responde y 3 si otro programa ocupa el puerto.
check_port_before_start() {
  local rc=0
  probe_port || rc=$?
  case "${rc}" in
    0) echo "already running (port ${PORT})"; return 10 ;;
    2) echo "port ${PORT} is in use by another program" >&2; return 3 ;;
  esac
  return 0
}

start_server() {
  if is_running; then
    echo "already running ($(read_pid))"
    return 0
  fi
  local rc=0
  check_port_before_start || rc=$?
  [ "${rc}" -eq 10 ] && return 0
  [ "${rc}" -ne 0 ] && return "${rc}"

  mkdir -p .cache
  rm -f "${PID_FILE}"
  # Nueva sesión sin terminal; el propio hijo escribe su PID antes de exec,
  # así el PID es el de python aunque setsid tenga que bifurcarse.
  setsid bash -c 'echo "$$" > "$1"; shift; exec python3 app.py "$@"' \
    _ "${PID_FILE}" --host "${HOST}" --port "${PORT}" \
    >> "${LOG_FILE}" 2>&1 < /dev/null &

  local i pid
  for ((i = 0; i < 100; i++)); do  # hasta ~20 s: el primer arranque en /mnt/c es lento
    rc=0
    probe_port || rc=$?
    if [ "${rc}" -eq 0 ]; then
      echo "started ($(read_pid))"
      return 0
    fi
    pid="$(read_pid)"
    if [ "${i}" -ge 5 ] && { [ -z "${pid}" ] || ! kill -0 "${pid}" 2>/dev/null; }; then
      rm -f "${PID_FILE}"
      echo "failed to start; check ${LOG_FILE}" >&2
      return 1
    fi
    sleep 0.2
  done
  echo "server did not answer in time; check ${LOG_FILE}" >&2
  return 1
}

run_server() {
  if is_running; then
    echo "already running ($(read_pid))"
    return 0
  fi
  local rc=0
  check_port_before_start || rc=$?
  [ "${rc}" -eq 10 ] && return 0
  [ "${rc}" -ne 0 ] && return "${rc}"

  mkdir -p .cache
  echo "$$" > "${PID_FILE}"  # exec conserva el PID: queda el de python
  exec python3 app.py --host "${HOST}" --port "${PORT}" >> "${LOG_FILE}" 2>&1 < /dev/null
}

stop_server() {
  if ! is_running; then
    rm -f "${PID_FILE}"
    local rc=0
    probe_port || rc=$?
    if [ "${rc}" -eq 0 ]; then
      echo "panel is running but was not started by this script (start.sh?)" >&2
      return 4
    fi
    echo "not running"
    return 0
  fi

  local pid i
  pid="$(read_pid)"
  kill -TERM "${pid}" 2>/dev/null || true
  # Margen amplio: una captura en curso termina y mata su CLI en su finally;
  # con SIGKILL inmediato ese CLI quedaría huérfano en su propia sesión.
  for ((i = 0; i < 100; i++)); do
    if ! kill -0 "${pid}" 2>/dev/null; then
      rm -f "${PID_FILE}"
      echo "stopped"
      return 0
    fi
    sleep 0.1
  done

  kill -KILL "${pid}" 2>/dev/null || true
  rm -f "${PID_FILE}"
  echo "stopped (forced)"
}

status_server() {
  if is_running; then
    echo "running $(read_pid)"
    return 0
  fi
  local rc=0
  probe_port || rc=$?
  case "${rc}" in
    0) echo "running external"; return 0 ;;
    2) echo "port ${PORT} in use by another program"; return 3 ;;
  esac
  echo "stopped"
  return 1
}

case "${1:-status}" in
  start) start_server ;;
  run) run_server ;;
  stop) stop_server ;;
  status) status_server ;;
  *)
    echo "Uso: $0 {start|run|stop|status}" >&2
    exit 2
    ;;
esac
