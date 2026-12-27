#!/usr/bin/env bash
# ==============================================================================
# RaahGo Startup Script (4 separate tmux sessions)
#   1: backend   (windows: web, matching, outbox)
#   2: admin     (frontend/admin-frontend)
#   3: driver    (frontend/driver-frontend)
#   4: customer  (frontend/customer-frontend)
# ==============================================================================
# Usage:
#   ./start.sh          -> Create & start all 4 tmux sessions
#   ./start.sh backend  -> Start only the backend tmux session
#   ./start.sh admin    -> Start only the admin tmux session
#   ./start.sh driver   -> Start only the driver tmux session
#   ./start.sh customer -> Start only the customer tmux session
#   ./start.sh frontend -> Start admin, driver, and customer tmux sessions
#   ./start.sh web      -> Run only Daphne ASGI web server (foreground)
#   ./start.sh matching -> Run only the ride-matching worker (foreground)
#   ./start.sh outbox   -> Run only the transactional outbox worker (foreground)
#   ./start.sh migrate  -> Run only database migrations, seeds & collectstatic
#   ./start.sh restart  -> Restart all 4 tmux sessions
#   ./start.sh stop     -> Stop all 4 tmux sessions
# ==============================================================================

set -eo pipefail

# Project Root Directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

BACKEND_SESSION="${BACKEND_SESSION:-backend}"
ADMIN_SESSION="${ADMIN_SESSION:-admin}"
DRIVER_SESSION="${DRIVER_SESSION:-driver}"
CUSTOMER_SESSION="${CUSTOMER_SESSION:-customer}"

LOG_DIR="${LOG_DIR:-$SCRIPT_DIR/logs}"
mkdir -p "$LOG_DIR"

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
    local prefix="cd \"$SCRIPT_DIR\" && export PYTHONUNBUFFERED=1"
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
    "$PYTHON_BIN" manage.py migrate --noinput 2>&1 | tee -a "$LOG_DIR/migrate.log"

    echo "[*] Seeding default vehicle types..."
    "$PYTHON_BIN" manage.py seed_vehicle_types 2>&1 | tee -a "$LOG_DIR/migrate.log"

    echo "[*] Seeding default system settings (Admin panel configs)..."
    "$PYTHON_BIN" manage.py seed_system_settings 2>&1 | tee -a "$LOG_DIR/migrate.log"

    echo "[*] Rebuilding H3 geofence Redis indexes..."
    "$PYTHON_BIN" manage.py shell -c "from services.geofence import invalidate_service_areas_cache; invalidate_service_areas_cache()" 2>&1 | tee -a "$LOG_DIR/migrate.log" || true

    echo "[*] Collecting static files..."
    "$PYTHON_BIN" manage.py collectstatic --noinput 2>&1 | tee -a "$LOG_DIR/migrate.log"
}

# 4. Start Backend tmux session (1: backend)
start_backend_tmux() {
    require_tmux

    if tmux has-session -t "$BACKEND_SESSION" 2>/dev/null; then
        echo "[!] tmux session '$BACKEND_SESSION' is already running."
        echo "    Attach: tmux attach -t $BACKEND_SESSION"
        echo "    Stop:   tmux kill-session -t $BACKEND_SESSION"
        return 0
    fi

    run_migrations_and_static

    local env_cmd
    env_cmd="$(backend_env_prefix)"

    local web_cmd
    if [ -n "$DAPHNE_BIN" ]; then
        web_cmd="echo '[*] Starting Daphne ASGI server on ${HOST}:${PORT}...'; '$DAPHNE_BIN' -b '${HOST}' -p '${PORT}' project.asgi:application"
    else
        web_cmd="echo '[*] Starting Django runserver on ${HOST}:${PORT}...'; '$PYTHON_BIN' manage.py runserver '${HOST}:${PORT}'"
    fi

    echo "[1/4] Creating & starting tmux session '$BACKEND_SESSION'..."
    tmux new-session -d -s "$BACKEND_SESSION" -n "web"
    tmux send-keys -t "$BACKEND_SESSION:web" \
        "$env_cmd && while true; do $web_cmd 2>&1 | tee -a '$LOG_DIR/web.log'; echo '[!] Server exited. Restarting in 1s...'; sleep 1; done" C-m

    tmux new-window -t "$BACKEND_SESSION" -n "matching"
    tmux send-keys -t "$BACKEND_SESSION:matching" \
        "$env_cmd && while true; do echo '[*] Starting Ride Matching Worker...'; '$PYTHON_BIN' manage.py run_matching_worker 2>&1 | tee -a '$LOG_DIR/matching.log'; echo '[!] Matching worker exited. Restarting in 1s...'; sleep 1; done" C-m

    tmux new-window -t "$BACKEND_SESSION" -n "outbox"
    tmux send-keys -t "$BACKEND_SESSION:outbox" \
        "$env_cmd && while true; do echo '[*] Starting Outbox Worker...'; '$PYTHON_BIN' manage.py process_outbox 2>&1 | tee -a '$LOG_DIR/outbox.log'; echo '[!] Outbox worker exited. Restarting in 1s...'; sleep 1; done" C-m

    tmux select-window -t "$BACKEND_SESSION:web"
    echo "[✓] Session '$BACKEND_SESSION' started (windows: web, matching, outbox)."
}

# 5. Start a single Frontend tmux session
start_single_frontend_tmux() {
    local step_label="$1"
    local session_name="$2"
    local dir_name="$3"
    local log_name="$4"
    local port="$5"
    local dir_path="$SCRIPT_DIR/frontend/$dir_name"
    local fe_mode="${FRONTEND_MODE:-prod}"

    require_tmux

    if ! command -v npm >/dev/null 2>&1; then
        echo "[!] Error: npm is not installed or not in PATH."
        exit 1
    fi

    if [ ! -d "$dir_path" ]; then
        echo "[!] Error: Frontend directory not found: $dir_path"
        exit 1
    fi

    if tmux has-session -t "$session_name" 2>/dev/null; then
        echo "[!] tmux session '$session_name' is already running."
        echo "    Attach: tmux attach -t $session_name"
        echo "    Stop:   tmux kill-session -t $session_name"
        return 0
    fi

    local fe_cmd
    if [ "$fe_mode" = "dev" ]; then
        fe_cmd="echo '[*] Starting $dir_name (DEV mode) on port ${port}...'; npm run dev -- --host 0.0.0.0 --port ${port}"
    else
        fe_cmd="echo '[*] Building $dir_name for production...'; npm run build && echo '[*] Serving $dir_name production build on port ${port}...'; npm run preview -- --host 0.0.0.0 --port ${port}"
    fi

    echo "[$step_label] Creating & starting tmux session '$session_name' ($dir_name, mode=$fe_mode, port=$port)..."
    tmux new-session -d -s "$session_name" -n "$session_name"
    tmux send-keys -t "$session_name:$session_name" \
        "cd \"$dir_path\" && $fe_cmd 2>&1 | tee -a '$LOG_DIR/${log_name}.log'" C-m

    echo "[✓] Session '$session_name' started."
}

start_admin_tmux() {
    start_single_frontend_tmux "2/4" "$ADMIN_SESSION" "admin-frontend" "admin" "${ADMIN_PORT:-5174}"
}

start_driver_tmux() {
    start_single_frontend_tmux "3/4" "$DRIVER_SESSION" "driver-frontend" "driver" "${DRIVER_PORT:-5175}"
}

start_customer_tmux() {
    start_single_frontend_tmux "4/4" "$CUSTOMER_SESSION" "customer-frontend" "customer" "${CUSTOMER_PORT:-5173}"
}

# 6. Stop all 4 tmux sessions
stop_sessions() {
    require_tmux
    for s in "$BACKEND_SESSION" "$ADMIN_SESSION" "$DRIVER_SESSION" "$CUSTOMER_SESSION"; do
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

    admin)
        start_admin_tmux
        ;;

    driver)
        start_driver_tmux
        ;;

    customer)
        start_customer_tmux
        ;;

    frontend)
        start_admin_tmux
        start_driver_tmux
        start_customer_tmux
        ;;

    stop)
        stop_sessions
        ;;

    restart)
        stop_sessions
        sleep 1
        start_backend_tmux
        start_admin_tmux
        start_driver_tmux
        start_customer_tmux
        echo "[✓] All 4 RaahGo tmux sessions restarted."
        ;;

    all)
        start_backend_tmux
        start_admin_tmux
        start_driver_tmux
        start_customer_tmux

        echo "=========================================================="
        echo " RaahGo Full Stack started in 4 separate tmux sessions"
        echo "=========================================================="
        echo " 1. Backend  : tmux attach -t $BACKEND_SESSION"
        echo "               (windows: web, matching, outbox)"
        echo " 2. Admin    : tmux attach -t $ADMIN_SESSION"
        echo " 3. Driver   : tmux attach -t $DRIVER_SESSION"
        echo " 4. Customer : tmux attach -t $CUSTOMER_SESSION"
        echo " List all    : tmux ls"
        echo " Logs        : $LOG_DIR/*.log"
        echo " Stop all    : $0 stop"
        echo "=========================================================="
        ;;

    *)
        echo "Usage: $0 {all|backend|admin|driver|customer|frontend|web|matching|outbox|migrate|restart|stop}"
        exit 1
        ;;
esac
