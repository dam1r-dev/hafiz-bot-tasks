#!/usr/bin/env bash
# Запуск Хафиза из systemd: git pull, зависимости при смене requirements.txt, бот.
# После выхода бота (/update, сбой) systemd запускает этот скрипт снова.
cd "$(dirname "$0")/../.." || exit 1
git pull --ff-only || echo "[run] git pull не удался, запускаю текущую версию"
hash=$(sha256sum requirements.txt | cut -d' ' -f1)
if [ "$hash" != "$(cat .venv/requirements.sha256 2>/dev/null)" ]; then
    echo "[run] ставлю зависимости"
    .venv/bin/pip install -q -r requirements.txt && echo "$hash" > .venv/requirements.sha256
fi
export HAFIZ_VERSION="$(git log -1 --format='%h %s')"
echo "[run] запуск: $HAFIZ_VERSION"
exec .venv/bin/python bot.py
