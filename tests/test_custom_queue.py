import asyncio
from datetime import timedelta

import pytest
from aiohttp.test_utils import TestClient, TestServer

import config
import custom
import web
from db import Database
from harness import Harness


async def group(path):
    db = Database(str(path))
    await db.connect()
    await db.add_students(["А А А", "Б Б Б", "В В В", "Г Г Г"])
    for s in await db.students():
        await db.link(100 + s.id, "", s.id)
        await db.set_subgroup(s.id, 1 if s.id < 3 else 2)
    await db.set_role(1, "admin")
    await db.set_role(2, "starosta")
    return db


def test_menu_and_web(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WEB_PORT", 8080)
    monkeypatch.setattr(config, "WEB_ROLES", {"user", "admin"})

    async def run():
        db = await group(tmp_path / "q.db")
        h = Harness()
        dp = h.dispatcher(db)
        client = TestClient(TestServer(web.make_app(db, h.bot)))
        await client.start_server()
        try:
            await h.text(dp, 101, "/cqueue")
            assert "cq:home~new" in h.buttons(101)
            await h.press(dp, 101, "cq:home~new")
            await h.text(dp, 101, "Защита <2026>")
            assert "cq:add.q1~g1" in h.buttons(101)
            await h.press(dp, 101, "cq:add.q1~g1")
            assert len((await db.custom_state())["queues"]["q1"]["entries"]) == 2
            await h.press(dp, 101, "cq:add.q1~3")
            assert "cq:add.q1~3" not in h.buttons(101)
            token = await db.web_token(103, "login", 600)
            headers = {"X-Queue-Bot": "1"}
            assert (await client.post("/api/login", json={"token": token}, headers=headers)).status == 200

            async def post(code, status=200):
                r = await client.post("/api/custom", json={"code": code}, headers=headers)
                assert r.status == status, await r.text()
                return await r.json()

            await post("q.q1", 403)
            await post("q.q1~show", 403)
            await h.press(dp, 101, "cq:q.q1~show")
            assert "&lt;2026&gt;" in h.last(101)[1]
            await post("person.q1.3~score", 403)
            await post("exchange.s1.3.2~force", 403)
            assert (await post("q.q1"))["title"] == "Защита <2026>"
            await custom.screen(db, h.bot, 101, "pair.q1.me.3~go")
            accept = next(b["code"] for b in (await post("q.q1"))["buttons"] if "~yes" in b["code"])
            await h.press(dp, 101, "cq:q.q1~swapoff")
            await post("q.q1~swapon", 403)
            before = await db.custom_state()
            assert before["queues"]["q1"]["student_swaps"] is False
            assert "pair.q1.me" not in str(await post("q.q1"))
            for code in (accept, "pair.q1.me.2~go"):
                await post(code, 403)
                await h.press(dp, 103, "cq:" + code)
                assert await db.custom_state() == before
            await h.press(dp, 101, "cq:q.q1~swapon")
            assert "pair.q1.me" in str(await post("q.q1"))
            assert "⭐ 1." in str(await post("q.q1~done"))
            await post("q.q1~done", 403)
            await h.press(dp, 103, "cq:q.q1")
            assert "⭐ 1." in h.last(103)[1]
            with pytest.raises(custom.Invalid):
                await custom.screen(db, h.bot, 104, "q.q1")
        finally:
            await client.close()
            await db.close()
    asyncio.run(run())


def test_order_swaps_and_undo(tmp_path, monkeypatch):
    async def run():
        path = tmp_path / "q.db"
        db = await group(path)
        h = Harness()

        async def act(code, who=1, value=None):
            return await custom.screen(db, h.bot, 100 + who, code, value)

        try:
            await act("home~new", value="Курсовая")
            await act("add.q1~g0")
            await act("q.q1~show")
            await act("person.q1.4~score", value="5")
            await act("person.q1.3~pin", value="1")
            preview = await act("preview.q1")
            assert "📌" in preview["lines"][1] and "Г" in preview["lines"][2]
            assert "score" not in str(await act("q.q1", 4))
            await act("pair.q1.3.4~go")
            assert all("А А А" in h.last(p)[1] for p in [103, 104])
            assert "Г" in (await act("q.q1", 3))["lines"][1]
            await act("q.q1~done", 4)
            undo = next(b["code"] for b in (await act("q.q1", 4))["buttons"] if "~undo" in b["code"])
            await act(undo, 4)
            assert "🔁" in (await act("q.q1", 3))["lines"][1]
            await act("q.q1~done", 3)
            await act("q.q1~done", 4)
            lines = (await act("q.q1", 4))["lines"]
            assert lines[-2].startswith("⭐ 1. В") and lines[-1].startswith("⭐ 2. Г")
            later = custom.local_now() + timedelta(seconds=61)
            monkeypatch.setattr(custom, "local_now", lambda: later)
            assert "~undo" not in str(await act("q.q1", 3))
            admin = await act("person.q1.3")
            await act(next(b["code"] for b in admin["buttons"] if "~undo" in b["code"]))
            await db.close()
            db = Database(str(path))
            await db.connect()
            assert (await act("q.q1", 4))["lines"][-1].startswith("⭐ 1. Г")
            await act("pair.q1.me.2~go", 1)
            incoming = await act("q.q1", 2)
            await act(next(b["code"] for b in incoming["buttons"] if "~yes" in b["code"]), 2)
            assert "🔁" in str((await act("q.q1", 2))["lines"])
        finally:
            await db.close()
    asyncio.run(run())


def test_scopes_permissions_and_subjects(tmp_path):
    async def run():
        db = await group(tmp_path / "q.db")
        h = Harness()

        async def act(code, who=1, value=None):
            return await custom.screen(db, h.bot, 100 + who, code, value)

        try:
            with pytest.raises(custom.Invalid):
                await act("home~new", 2, "Курсовая")
            await db.set_feature("custom_queue", "starosta", True)
            await act("home~new", 2, "Курсовая")
            await act("add.q1~g0")
            await act("q.q1~show")
            initial = await db.queue(1)
            for i, icon in enumerate(["🏠", "🚗"], 2):
                await act("tags~new", value=icon+" Домой")
                await act(f"tag.{i}~points", value="3")
                await act(f"attach.{i}~onq1")
                await act(f"assign.q1.{i}.all~set4")
            await act("person.q1.3~score", value="5")
            assert "🏠🚗" in (await act("q.q1", 3))["lines"][1]
            assert await db.queue(1) == initial
            await act("attach.2~ons1")
            assert (await db.queue(1))[0].effect == (3, "🏠")
            await act("tag.2~until", value="2000-01-01")
            assert await db.queue(1) == initial
            await act("tag.3~vote")
            for who in (1, 2, 3):
                await act("assign.q1.3~vote2", who)
            assert "🚗" in next(line for line in (await act("q.q1", 4))["lines"] if "Б" in line)
            with pytest.raises(custom.Invalid):
                await act("exchange.s1.3.4~force", 2)
            await act("exchange.s1.3.4~force")
            assert all("А А А" in h.last(p)[1] for p in [103, 104])
            assert len(await db.active_swaps(1)) == 1
            await db.mark_done(3, 1)
            assert not await db.active_swaps(1)
            await db.undo_done(3, 1)
            assert len(await db.active_swaps(1)) == 1
        finally:
            await db.close()
    asyncio.run(run())


def test_shuffle_requires_fresh_confirmation(tmp_path, monkeypatch):
    async def run():
        path = tmp_path / "shuffle.db"
        db = await group(path)
        h = Harness()

        async def act(code, who=101):
            return await custom.screen(db, h.bot, who, code)

        try:
            await custom.screen(db, h.bot, 101, "home~new", "Защита")
            await act("add.q1~g0")
            await act("q.q1~show")
            await custom.screen(db, h.bot, 101, "person.q1.1~pin", "1")
            await act("q.q1~done", 104)
            before = await db.custom_state()
            warning = await act("shuffle.q1")
            assert "⚠️" in str(warning["lines"])
            cancel, confirm = [b["code"] for b in warning["buttons"][:2]]
            await act(cancel)
            assert before == await db.custom_state()
            with pytest.raises(custom.Invalid):
                await act(confirm, 103)
            monkeypatch.setattr(custom.random.SystemRandom, "shuffle", lambda self, items: items.reverse())
            result = await act(confirm)
            assert "📌" in result["lines"][1] and "В" in result["lines"][2]
            assert "⭐ 1. Г" in result["lines"][-1]
            with pytest.raises(custom.Invalid):
                await act(confirm)
            await db.close()
            db = Database(str(path))
            await db.connect()
            assert (await act("q.q1"))["lines"] == result["lines"]
            await custom.screen(db, h.bot, 101, "person.q1.3~score", "5")
            assert not any("confirm" in b["code"] for b in (await act("shuffle.q1"))["buttons"])
        finally:
            await db.close()

    asyncio.run(run())


def test_pin_moves_only_for_completions_ahead(tmp_path):
    async def run():
        db = await group(tmp_path / "slots.db")
        h = Harness()

        async def act(code, value=None):
            return await custom.screen(db, h.bot, 101, code, value)

        try:
            await act("home~new", "Защита")
            await act("q.q1~show")
            await act("add.q1~g0")
            await act("person.q1.3~pin", "3")
            await act("person.q1.4~done")
            assert "📌" in (await act("q.q1"))["lines"][3]
            await act("person.q1.1~done")
            assert "📌" in (await act("q.q1"))["lines"][2]
            await act("person.q1.2~move", "1")
            entries = (await db.custom_state())["queues"]["q1"]["entries"]
            assert entries["2"]["place"] == 2
            await act("person.q1.1~undo" + str(entries["1"]["done"]))
            assert "📌" in (await act("q.q1"))["lines"][3]
        finally:
            await db.close()
    asyncio.run(run())


def test_legacy_pin_after_four_completions_with_swap():
    from ranking import custom_order
    entries = {str(i): dict(score=0) for i in range(1, 15)}
    entries["10"].update(place=10, pin=True)
    for i, person in enumerate(["1", "2", "3", "14"], 1):
        entries[person]["done"] = i
    q = dict(entries=entries, swaps={"1": dict(a="4", b="14", status="used")})
    order, done = custom_order(q, entries, {p: (0, "") for p in entries})
    assert order.index("10") == 5
    assert done == ["1", "2", "3", "14"]
