#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="monitor-bot.service"
SERVICE_TEMPLATE="${APP_DIR}/${SERVICE_NAME}"
USER_SERVICE_DIR="${HOME}/.config/systemd/user"
SERVICE_FILE="${USER_SERVICE_DIR}/${SERVICE_NAME}"

echo "[1/4] Installing Python dependencies..."
pip3 install --break-system-packages -r "${APP_DIR}/requirements.txt"

echo "[2/4] Installing monitor-bot.py to /usr/bin/monitor-bot.py..."
sudo install -m 0755 "${APP_DIR}/monitor-bot.py" /usr/bin/monitor-bot.py

echo "[3/4] Reinstalling user systemd service (${SERVICE_FILE})..."
# Remove old system-level unit if installed previously
if [ -f "/etc/systemd/system/${SERVICE_NAME}" ]; then
    sudo systemctl stop "${SERVICE_NAME}" 2>/dev/null || true
    sudo systemctl disable "${SERVICE_NAME}" 2>/dev/null || true
    sudo rm -f "/etc/systemd/system/${SERVICE_NAME}"
    sudo systemctl daemon-reload
fi

mkdir -p "${USER_SERVICE_DIR}"
systemctl --user stop "${SERVICE_NAME}" 2>/dev/null || true
systemctl --user disable "${SERVICE_NAME}" 2>/dev/null || true
install -m 0644 "${SERVICE_TEMPLATE}" "${SERVICE_FILE}"

echo "[4/4] Enabling ${SERVICE_NAME}..."
systemctl --user daemon-reload
systemctl --user reset-failed "${SERVICE_NAME}" 2>/dev/null || true
systemctl --user enable "${SERVICE_NAME}"

CONFIG_PATH="${HOME}/config.json"
if [ ! -f "${CONFIG_PATH}" ] || grep -q '"telegram_bot_token"[[:space:]]*:[[:space:]]*""' "${CONFIG_PATH}"; then
    echo ""
    echo "[WARN] ${CONFIG_PATH} is missing or has an empty telegram_bot_token."
    echo "       Run once to generate default config.json:"
    echo "         sh -c 'cd \"${HOME}\" && /usr/bin/python3 /usr/bin/monitor-bot.py'"
    echo "       Then set telegram_bot_token and chat_id, and run:"
    echo "         systemctl --user restart ${SERVICE_NAME}"
else
    systemctl --user restart "${SERVICE_NAME}"
    systemctl --user status "${SERVICE_NAME}" --no-pager -n 10
fi
