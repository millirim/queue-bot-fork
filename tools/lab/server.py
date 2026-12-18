"""Локальный симулятор Telegram. Один процесс, одна временная база, никаких запросов к Bot API."""
import asyncio
import json
import os
import signal
import sys
from pathlib import Path

from aiohttp import web

IDLE_SECONDS = 24 * 60 * 60


async def serve(folder: Path, idle=IDLE_SECONDS):
    sys.path[:0] = [str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parents[2] / "tests")]
    os.environ.update(BOT_TOKEN="123:TEST", CREATOR_IDS="1", ADMIN_IDS="", WEB_PORT="0",
                      GAMES_PORT="0", DB_PATH=str(folder / "lab.db"), PYTHON_DOTENV_DISABLED="1")
    import config
    from db import Database
    from harness import Harness

    db = Database(config.DB_PATH)
    h = Harness()
    dp = h.dispatcher(db)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    lock = asyncio.Lock()

    def renew():
        nonlocal timer
        if timer:
            timer.cancel()
        timer = loop.call_later(idle, stop.set)

    async def action(request):
        form = await request.post()
        who = form.get("who", "")
        value = form.get("value", "")
        if who not in {"1", "2", "3", "4"} or not value or len(value) > 4096:
            raise web.HTTPBadRequest()
        async with lock:
            renew()
            h.session.sent.clear()
            h.session.alerts.clear()
            method = h.text if request.path == "/text" else h.press
            await method(dp, int(who), value)
            messages = [
                dict(chat=chat, text=text, buttons=[
                    [b.text, b.callback_data] for row in getattr(markup, "inline_keyboard", []) for b in row
                ])
                for chat, text, markup in h.session.sent
            ]
            return web.Response(text=json.dumps(dict(messages=messages, alerts=h.session.alerts),
                                                 ensure_ascii=False) + "\n", content_type="application/json")

    async def status(request):
        return web.json_response({"idle_seconds_left": round(timer.when() - loop.time(), 2)})

    app = web.Application(client_max_size=65536)
    app.router.add_get("/status", status)
    app.router.add_post("/text", action)
    app.router.add_post("/press", action)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=5)
    timer = None
    try:
        await db.connect()
        await db.add_students([f"Студент {i}" for i in range(1, 5)])
        for student in await db.students():
            chat = int(student.name.split()[-1])
            await db.link(chat, f"u{chat}", student.id)
            if chat == 2:
                await db.set_role(student.id, "starosta")
        await runner.setup()
        renew()
        await web.UnixSite(runner, str(folder / "lab.sock")).start()
        await stop.wait()
    finally:
        if timer:
            timer.cancel()
        await runner.cleanup()
        await db.close()


if __name__ == "__main__":
    asyncio.run(serve(Path(os.environ["RUNTIME_DIRECTORY"])))
