import asyncio
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import EditMessageText
from aiogram.types import CallbackQuery

from common import show

ROOT = Path(__file__).resolve().parents[1]


def test_import_bot():
    subprocess.run([sys.executable, "-B", "-c", "import main; import custom; assert callable(main.main)"],
                   cwd=ROOT, check=True, timeout=45)


def test_retry_edit():
    cb = Mock(spec=CallbackQuery)
    cb.answer = AsyncMock()
    cb.message = Mock()
    failure = TelegramNetworkError(method=EditMessageText(text="test"), message="reset")
    cb.message.edit_text = AsyncMock(side_effect=[failure, True])
    asyncio.run(show(cb, "test"))
    assert cb.message.edit_text.await_count == 2
    cb.answer.assert_awaited_once()


def test_backup_publication(tmp_path):
    db = sqlite3.connect(tmp_path / "queue.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE sample (value INTEGER)")
    db.execute("INSERT INTO sample VALUES (12)")
    db.commit()
    cmd = [sys.executable, "deploy/backup.py"]
    env = dict(os.environ, QUEUE_BOT_DATA=str(tmp_path))
    subprocess.run(cmd, env=env, cwd=ROOT, check=True)
    db.close()
    backup, = (tmp_path / "backups").glob("queue-*.db")
    with sqlite3.connect(backup) as copy:
        assert copy.execute("SELECT value FROM sample").fetchone() == (12,)
    original = backup.read_bytes()
    (tmp_path / "queue.db").write_bytes(b"broken database")
    assert subprocess.run(cmd, env=env, cwd=ROOT, capture_output=True).returncode
    assert original == backup.read_bytes()
    assert not list(backup.parent.glob("*.tmp"))
