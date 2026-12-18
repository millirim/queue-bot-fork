"""Проверка полигона в отдельном процессе, чтобы не менять конфиг и роутеры других тестов."""
import asyncio
import sys
from pathlib import Path

import aiohttp


def test_lab(tmp_path):
    async def scenario():
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-c",
            "from tools.lab.server import *; assert IDLE_SECONDS == 86400; "
            "asyncio.run(serve(Path(sys.argv[1]), idle=2))", str(tmp_path),
            cwd=Path(__file__).resolve().parents[1],
        )
        try:
            socket = tmp_path / "lab.sock"
            async with asyncio.timeout(30):
                while not socket.exists():
                    assert proc.returncode is None
                    await asyncio.sleep(0.05)
            async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(socket))) as client:
                async def remaining():
                    async with client.get("http://localhost/status") as response:
                        return (await response.json())["idle_seconds_left"]

                async def send(action, who, value):
                    async with client.post("http://localhost/" + action, data=dict(who=who, value=value)) as r:
                        r.raise_for_status()
                        return (await r.json())["messages"]

                messages = await send("text", "3", "/start")
                assert messages[-1]["chat"] == 3
                await asyncio.sleep(0.5)
                assert await remaining() < 1.7
                assert await send("press", "3", "s:1")
                assert await remaining() > 1.7
                async with client.post("http://localhost/text", data=dict(who="99", value="x")) as r:
                    assert r.status == 400
                # Даже непрерывный опрос статуса не удерживает процесс.
                async with asyncio.timeout(5):
                    while proc.returncode is None:
                        await asyncio.sleep(0.2)
                        try:
                            await remaining()
                        except aiohttp.ClientConnectionError:
                            break
                    assert await proc.wait() == 0
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    asyncio.run(scenario())
