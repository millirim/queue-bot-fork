"""Копия базы в /var/lib/queue-bot/backups (хранятся 14 дней). Запускается службой queue-bot-backup."""
import os
import sqlite3
import sys
import time
import tempfile
from contextlib import closing
from datetime import datetime

DATA = os.environ.get("QUEUE_BOT_DATA", "/var/lib/queue-bot")
DB = os.path.join(DATA, "queue.db")
BACKUPS = os.path.join(DATA, "backups")
KEEP_DAYS = 14

if not os.path.exists(DB):
    print("Базы ещё нет — пропускаю")
    sys.exit(0)
os.makedirs(BACKUPS, exist_ok=True)
target = os.path.join(BACKUPS, f"queue-{datetime.now():%Y-%m-%d_%H%M%S}.db")
# Встроенный бэкап SQLite: корректная копия, даже пока бот работает с базой.
# Публикуем только полностью записанную и проверенную копию.
with tempfile.NamedTemporaryFile(dir=BACKUPS, suffix=".tmp", delete=False) as tmp:
    path = tmp.name
try:
    with closing(sqlite3.connect(DB)) as src, closing(sqlite3.connect(path)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("Копия базы не прошла проверку целостности")
    os.replace(path, target)
finally:
    if os.path.exists(path):
        os.unlink(path)
for name in os.listdir(BACKUPS):
    path = os.path.join(BACKUPS, name)
    if name.startswith("queue-") and time.time() - os.path.getmtime(path) > KEEP_DAYS * 86400:
        os.remove(path)
print(f"Бэкап: {target}")
