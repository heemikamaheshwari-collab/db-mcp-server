#!/usr/bin/env bash
# Start or stop the three app processes (API, MCP server, web UI) in the background.
#   scripts/services.sh start   # logs in .run/<name>.log
#   scripts/services.sh stop
#   scripts/services.sh status
# A service whose port is already in use is left alone (it is probably running in a terminal).
set -u
cd "$(dirname "$0")/.."
mkdir -p .run

NAMES=(api mcp ui)
port_of()    { case $1 in api) echo 8000;; mcp) echo 8001;; ui) echo 5173;; esac; }
command_of() { case $1 in api) echo ".venv/bin/python -m backend.api";; mcp) echo ".venv/bin/python -m backend.mcp_server";;
                          ui) echo "npm --prefix frontend run dev";; esac; }
listening()  { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

start() {
  for name in "${NAMES[@]}"; do
    port=$(port_of "$name")
    if listening "$port"; then echo "  · $name already running on :$port"; continue; fi
    nohup $(command_of "$name") >".run/$name.log" 2>&1 &
    echo $! >".run/$name.pid"
    for _ in $(seq 1 40); do listening "$port" && break; sleep 0.25; done
    if listening "$port"; then echo "  ✓ $name started on :$port (log: .run/$name.log)"
    else echo "  ✗ $name did not start; see .run/$name.log"; fi
  done
}

stop() {
  for name in "${NAMES[@]}"; do
    pidfile=".run/$name.pid"
    if [[ -f $pidfile ]] && kill "$(cat "$pidfile")" 2>/dev/null; then echo "  ✓ stopped $name"
    else echo "  · $name was not started by 'make start' (stop it in its own terminal)"; fi
    rm -f "$pidfile"
  done
}

status() {
  for name in "${NAMES[@]}"; do
    port=$(port_of "$name")
    if listening "$port"; then echo "  ✓ $name on :$port"; else echo "  ✗ $name not running"; fi
  done
}

case "${1:-}" in
  start) start ;; stop) stop ;; status) status ;;
  *) echo "usage: $0 start|stop|status"; exit 2 ;;
esac
