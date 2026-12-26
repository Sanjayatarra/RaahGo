#!/usr/bin/env bash
# ==============================================================================
# RaahGo Startup Script (Backend & Frontend in separate tmux sessions)
# ==============================================================================
# Usage:
#   ./start.sh          -> Start backend & frontend in separate tmux sessions
#   ./start.sh backend  -> Start only the backend tmux session (web + workers)
#   ./start.sh frontend -> Start only the frontend tmux session (customer/driver/admin)
#   ./start.sh web      -> Run only Daphne ASGI web server (foreground)
#   ./start.sh matching -> Run only the ride-matching worker (foreground)
#   ./start.sh outbox   -> Run only the transactional outbox worker (foreground)
#   ./start.sh migrate  -> Run only database migrations & collectstatic
#   ./start.sh stop     -> Stop both tmux sessions
# ==============================================================================

set -eo pipefail

# Project Root Directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

BACKEND_SESSION="${BACKEND_SESSION:-raahgo-backend}"
FRONTEND_SESSION="${FRONTEND_SESSION:-raahgo-frontend}"

# 1. Load Environment Variables from .env if present
load_env() {
    if [ -f "$SCRIPT_DIR/.env" ]; then
        echo "[*] Loading environment variables from .env..."
        set -a
        # shellcheck disable=SC1091
        source "$SCRIPT_DIR/.env"
        set +a
    else
        echo "[!] Warning: No .env file found. Using default/system environment variables."
    fi
}

# 2. Detect & Activate Python Virtual Environment
VENV_ACTIVATE=""
if [ -f "$SCRIPT_DIR/venv/bin/activate" ]; then
    VENV_ACTIVATE="$SCRIPT_DIR/venv/bin/activate"
elif [ -f "$SCRIPT_DIR/.venv/bin/activate" ]; then
    VENV_ACTIVATE="$SCRIPT_DIR/.venv/bin/activate"
elif [ -f "$SCRIPT_DIR/venv/Scripts/activate" ]; then
    VENV_ACTIVATE="$SCRIPT_DIR/venv/Scripts/activate"
elif [ -f "$SCRIPT_DIR/.venv/Scripts/activate" ]; then
    VENV_ACTIVATE="$SCRIPT_DIR/.venv/Scripts/activate"
fi

activate_venv() {
    if [ -n "$VENV_ACTIVATE" ]; then
        echo "[*] Activating virtual environment ($VENV_ACTIVATE)..."
        # shellcheck disable=SC1090
        source "$VENV_ACTIVATE"
    elif [ -n "${VIRTUAL_ENV:-}" ]; then
        echo "[*] Using active virtual environment: $VIRTUAL_ENV"
    else
        echo "[!] No virtual environment found. Using system Python."
    fi
}

load_env
activate_venv

PYTHON_BIN="$(command -v python3 || command -v python || true)"
DAPHNE_BIN="$(command -v daphne || true)"
HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"

if [ -z "$PYTHON_BIN" ]; then
    echo "[!] Error: Python not found in PATH."
    exit 1
fi

require_tmux() {
    if ! command -v tmux >/dev/null 2>&1; then
        echo "[!] Error: tmux is not installed. Please install tmux first."
        exit 1
    fi
}

# Helper to build the shell command run inside backend tmux windows
backend_env_prefix() {
    local prefix="cd \"$SCRIPT_DIR\""
    if [ -f "$SCRIPT_DIR/.env" ]; then
        prefix="$prefix && set -a && source \"$SCRIPT_DIR/.env\" && set +a"
    fi
    if [ -n "$VENV_ACTIVATE" ]; then
        prefix="$prefix && source \"$VENV_ACTIVATE\""
    fi
    echo "$prefix"
}

# 3. Database Migration and Static Files Function
run_migrations_and_static() {
    echo "[*] Running database migrations..."
    "$PYTHON_BIN" manage.py migrate --noinput

    echo "[*] Collecting static files..."
    "$PYTHON_BIN" manage.py collectstatic --noinput
}

# 4. Start Backend tmux session
start_backend_tmux() {
    require_tmux

    if [ -z "$DAPHNE_BIN" ]; then
        echo "[!] Error: daphne not found in PATH. Install requirements in your virtual environment."
        exit 1
    fi

    if tmux has-session -t "$BACKEND_SESSION" 2>/dev/null; then
        echo "[!] tmux session '$BACKEND_SESSION' is already running."
        echo "    Attach: tmux attach -t $BACKEND_SESSION"
        echo "    Stop:   tmux kill-session -t $BACKEND_SESSION"
        return 0
    fi

    run_migrations_and_static

    local env_cmd
    env_cmd="$(backend_env_prefix)"

    echo "[*] Starting backend tmux session '$BACKEND_SESSION'..."
    tmux new-session -d -s "$BACKEND_SESSION" -n "web" \
        "$env_cmd && echo '[*] Starting Daphne on ${HOST}:${PORT}...' && daphne -b '$HOST' -p '$PORT' project.asgi:application; echo '[!] Daphne exited.'; exec bash"

    tmux new-window -t "$BACKEND_SESSION" -n "matching" \
        "$env_cmd && echo '[*] Starting Ride Matching Worker...' && '$PYTHON_BIN' manage.py run_matching_worker; echo '[!] Matching worker exited.'; exec bash"

    tmux new-window -t "$BACKEND_SESSION" -n "outbox" \
        "$env_cmd && echo '[*] Starting Outbox Worker...' && '$PYTHON_BIN' manage.py process_outbox; echo '[!] Outbox worker exited.'; exec bash"

    tmux select-window -t "$BACKEND_SESSION:web"
    echo "[✓] Backend session '$BACKEND_SESSION' started (windows: web, matching, outbox)."
}

# 5. Start Frontend tmux session
start_frontend_tmux() {
    require_tmux

    if ! command -v npm >/dev/null 2>&1; then
        echo "[!] Error: npm is not installed or not in PATH."
        exit 1
    fi

    if tmux has-session -t "$FRONTEND_SESSION" 2>/dev/null; then
        echo "[!] tmux session '$FRONTEND_SESSION' is already running."
        echo "    Attach: tmux attach -t $FRONTEND_SESSION"
        echo "    Stop:   tmux kill-session -t $FRONTEND_SESSION"
        return 0
    fi

    local frontends=("customer:customer-frontend" "driver:driver-frontend" "admin:admin-frontend")
    local first=1
    local first_win=""
    local started=0

    for entry in "${frontends[@]}"; do
        local win_name="${entry%%:*}"
        local dir_name="${entry#*:}"
        local dir_path="$SCRIPT_DIR/frontend/$dir_name"

        if [ ! -d "$dir_path" ]; then
            echo "[!] Skipping $dir_name (directory not found: $dir_path)"
            continue
        fi

        local cmd="cd \"$dir_path\" && echo '[*] Starting $dir_name...' && npm run dev; echo '[!] $dir_name exited.'; exec bash"

        if [ "$first" -eq 1 ]; then
            echo "[*] Starting frontend tmux session '$FRONTEND_SESSION'..."
            tmux new-session -d -s "$FRONTEND_SESSION" -n "$win_name" "$cmd"
            first=0
            first_win="$win_name"
        else
            tmux new-window -t "$FRONTEND_SESSION" -n "$win_name" "$cmd"
        fi
        started=1
    done

    if [ "$started" -eq 0 ]; then
        echo "[!] Error: No frontend directories found under $SCRIPT_DIR/frontend."
        exit 1
    fi

    tmux select-window -t "$FRONTEND_SESSION:$first_win"
    echo "[✓] Frontend session '$FRONTEND_SESSION' started (windows: customer, driver, admin)."
}

# 6. Stop tmux sessions
stop_sessions() {
    require_tmux
    for s in "$BACKEND_SESSION" "$FRONTEND_SESSION"; do
        if tmux has-session -t "$s" 2>/dev/null; then
            tmux kill-session -t "$s"
            echo "[✓] Stopped tmux session '$s'."
        else
            echo "[*] Session '$s' is not running."
        fi
    done
}

# 7. Mode Selection
MODE="${1:-all}"

case "$MODE" in
    migrate)
        run_migrations_and_static
        echo "[✓] Migrations & static files collected successfully."
        exit 0
        ;;

    web)
        if [ -z "$DAPHNE_BIN" ]; then
            echo "[!] Error: daphne not found in PATH."
            exit 1
        fi
        run_migrations_and_static
        echo "[*] Starting Daphne ASGI server on ${HOST}:${PORT}..."
        exec "$DAPHNE_BIN" -b "$HOST" -p "$PORT" project.asgi:application
        ;;

    matching)
        echo "[*] Starting RaahGo Ride Matching Worker..."
        exec "$PYTHON_BIN" manage.py run_matching_worker
        ;;

    outbox)
        echo "[*] Starting RaahGo Outbox Worker..."
        exec "$PYTHON_BIN" manage.py process_outbox
        ;;

    backend)
        start_backend_tmux
        ;;

    frontend)
        start_frontend_tmux
        ;;

    stop)
        stop_sessions
        ;;

    all)
        start_backend_tmux
        start_frontend_tmux

        echo "=========================================================="
        echo " RaahGo Full Stack started in separate tmux sessions"
        echo "=========================================================="
        echo " Backend  : tmux attach -t $BACKEND_SESSION"
        echo "            (windows: web, matching, outbox)"
        echo " Frontend : tmux attach -t $FRONTEND_SESSION"
        echo "            (windows: customer, driver, admin)"
        echo " Stop all : $0 stop"
        echo "=========================================================="
        ;;

    *)
        echo "Usage: $0 {all|backend|frontend|web|matching|outbox|migrate|stop}"
        exit 1
        ;;
esac
