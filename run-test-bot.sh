#!/usr/bin/env bash
# Локальный запуск Telegram-бота для проверки раздела «Когда выходить».
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"

state_dir="$PWD/data/test-bot"
python="$state_dir/venv/bin/python"
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo 'Для запуска нужен Python 3.11 или новее с модулем venv.' >&2
    exit 1
fi

token=${TEST_BOT_TOKEN:-}
if [[ -z $token ]]; then
    read -rsp 'Токен отдельного тестового бота от @BotFather: ' token
    echo
fi
if [[ ! $token =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]]; then
    echo 'Проверь формат токена тестового бота.' >&2
    exit 1
fi
unset TEST_BOT_TOKEN BOT_TOKEN
mkdir -p -- "$state_dir"
if [[ ! -x $python ]]; then
    python3 -m venv "$state_dir/venv"
fi
"$python" -m pip install --disable-pip-version-check -r requirements.txt

export PYTHON_DOTENV_DISABLED=1 BOT_TOKEN="$token"
export DB_PATH="$state_dir/queue.db" CREATOR_IDS="" ADMIN_IDS=""
export WEB_PORT=0 WEB_ROLES="" GAMES_PORT=0 BACKUP_TARGETS="" BACKUP_KEY=""
export COMMUTE_TRIPS_FILE="$state_dir/trips.csv"
"$python" - <<'PY'
import asyncio
import config
from db import Database


async def prepare():
    db = Database(config.DB_PATH)
    await db.connect()
    try:
        for subgroup in (1, 2):
            name = f"Тестовый студент · подгруппа {subgroup}"
            added, _ = await db.add_students([name])
            if added:
                await db.set_subgroups(added, subgroup)
    finally:
        await db.close()


asyncio.run(prepare())
PY

echo 'В Telegram: /start → выбери тестового студента → /my → 🚍 Когда выходить.'
echo 'Остановка — Ctrl+C. Данные проверки сохраняются в data/test-bot/.'
exec "$python" main.py
