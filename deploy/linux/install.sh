#!/usr/bin/env bash
# Установка Хафиза на сервер Ubuntu (Oracle Cloud и любой VPS).
# Запуск обычным пользователем с sudo:  bash install.sh
# Повторный запуск безопасен: готовые шаги пропускаются.
set -euo pipefail

REPO="git@github.com:dam1r-dev/hafiz-bot-tasks.git"
KEYS_PAGE="https://github.com/dam1r-dev/hafiz-bot-tasks/settings/keys/new"
BASE="$HOME/hafiz"
APP="$BASE/app"
KEY="$BASE/ssh/deploy_key"
SERVICE=hafiz

step() { printf '\n\033[36m== %s\033[0m\n' "$1"; }

step "Пакеты"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git python3 python3-venv >/dev/null
python3 -c 'import sys; assert sys.version_info >= (3, 11), "нужен Python 3.11+, возьми Ubuntu 24.04"'

step "Ключ доступа к репозиторию (только чтение)"
mkdir -p "$BASE/ssh" "$BASE/data"
chmod 700 "$BASE/ssh"
[ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N '' -C "hafiz-$(hostname)" -f "$KEY"
SSH_CMD="ssh -i $KEY -o IdentitiesOnly=yes -o UserKnownHostsFile=$BASE/ssh/known_hosts -o StrictHostKeyChecking=accept-new"

if [ ! -d "$APP/.git" ]; then
    echo
    echo "Скопируй эту строку целиком:"
    echo
    cat "$KEY.pub"
    echo
    echo "Открой $KEYS_PAGE"
    echo "Title: hafiz-oracle. Key: вставь строку. Галочку \"Allow write access\" НЕ ставь. Add key."
    read -rp "Когда добавишь ключ, нажми Enter " _
    step "Скачиваю бота"
    until GIT_SSH_COMMAND="$SSH_CMD" git clone -q "$REPO" "$APP"; do
        read -rp "Не получилось. Проверь ключ на GitHub и нажми Enter, чтобы повторить " _
    done
fi
git -C "$APP" config core.sshCommand "$SSH_CMD"

step "Настройки (.env)"
ENV_FILE="$APP/.env"
if ! grep -qE '^BOT_TOKEN=.+' "$ENV_FILE" 2>/dev/null || ! grep -qE '^OWNER_CHAT_ID=.+' "$ENV_FILE"; then
    token=""; owner=""
    while [ -z "$token" ]; do read -rsp "BOT_TOKEN (от @BotFather, при вставке ничего не видно — так и надо): " token; echo; done
    while ! [[ "$owner" =~ ^-?[0-9]+$ ]]; do read -rp "OWNER_CHAT_ID (число от @userinfobot): " owner; done
    umask 077
    printf 'BOT_TOKEN=%s\nOWNER_CHAT_ID=%s\nDB_PATH=%s\n' "$token" "$owner" "$BASE/data/tasks.db" > "$ENV_FILE"
    unset token
fi
chmod 600 "$ENV_FILE"
echo ".env готов."

step "Зависимости"
[ -x "$APP/.venv/bin/python" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --upgrade pip
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"
sha256sum "$APP/requirements.txt" | cut -d' ' -f1 > "$APP/.venv/requirements.sha256"

step "Автозапуск (systemd)"
sudo tee /etc/systemd/system/$SERVICE.service >/dev/null <<EOF
[Unit]
Description=Hafiz Telegram bot
Wants=network-online.target
After=network-online.target

[Service]
User=$USER
WorkingDirectory=$APP
ExecStart=/bin/bash $APP/deploy/linux/run.sh
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now $SERVICE >/dev/null 2>&1
sudo systemctl restart $SERVICE

step "Проверка"
sleep 15
sudo journalctl -u $SERVICE -n 8 --no-pager -o cat
echo
echo "Готово. Напиши боту /start, потом /restore и пришли файл копии."
echo "Лог: sudo journalctl -u $SERVICE -f"
