"""Полный цикл подключения к тестовой панели без Telegram и внешней сети."""
import asyncio
import json
from urllib.parse import parse_qs, urlparse

import pytest
from aiohttp.test_utils import TestClient, TestServer
from harness import Harness
from test_custom_queue import group

import config
import web
from agents import access
from agents.tools import RIGHTS, URI, Invalid, Session

HEAD = {"X-Queue-Bot": "1"}
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"


MODERN = "https://chatgpt.com/connector/oauth/a-Test_123-456"


@pytest.mark.parametrize("redirect", [REDIRECT, MODERN])
def test_oauth_mcp(tmp_path, monkeypatch, redirect):
    REDIRECT = redirect
    monkeypatch.setattr(config, "CREATOR_IDS", {101})
    monkeypatch.setattr(config, "WEB_PORT", 8080)
    monkeypatch.setattr(config, "WEB_ROLES", {"user", "admin"})
    monkeypatch.setattr(config, "WEB_URL", "http://127.0.0.1:8080")

    async def run():
        db = await group(tmp_path / "test.db")
        h = Harness()
        c = TestClient(TestServer(web.make_app(db, h.bot)))
        await c.start_server()

        async def login(chat):
            token = await db.web_token(chat, "login", 600)
            assert (await c.post("/api/login", json=dict(token=token), headers=HEAD)).status == 200

        async def manage(op, **kw):
            r = await c.post("/api/agents", json=dict(op=op, **kw), headers=HEAD)
            assert r.status == 200, await r.text()
            return await r.json()

        async def rpc(method, params=None, status=200):
            r = await c.post("/mcp", headers={"Authorization": "Bearer " + bearer},
                             json=dict(jsonrpc="2.0", id=1, method=method, params=params or {}))
            assert r.status == status, await r.text()
            return (await r.json()).get("result")

        async def tool(operation, **args):
            return await rpc("tools/call", dict(name=operation, arguments=args))

        try:
            await login(103)
            assert (await c.get("/api/agents")).status == 403
            await login(101)
            bearer = ""
            await rpc("initialize", status=401)
            assert not (await (await c.get("/api/agents")).json())["enabled"]
            await manage("create", name="Dots", rights=["roster", "members", "queues"], instructions="Кратко")
            agent, = (await (await c.get("/api/agents")).json())["agents"]
            aid = agent["id"]
            await manage("master", enabled=True)
            for bad in [MODERN + "/extra", MODERN + "?next=x", MODERN.replace(".com", ".com.example")]:
                assert (await c.post("/oauth/register", json=dict(redirect_uris=[bad]))).status == 400
            mixed = await (await c.post("/oauth/register", json=dict(redirect_uris=[MODERN, REDIRECT]))).json()
            assert access.valid_client(mixed["client_id"], MODERN)
            assert not access.valid_client(mixed["client_id"], MODERN + "x")
            reg = await (await c.post("/oauth/register", json=dict(redirect_uris=[REDIRECT]))).json()
            client = reg["client_id"]
            verifier = "a"*50
            auth = dict(redirect_uri=REDIRECT, response_type="code", code_challenge_method="S256",
                        code_challenge=access.digest(verifier), client_id=client, state="abc", resource=access.resource())
            other = dict(auth, redirect_uri=MODERN + "x")
            assert (await c.get("/oauth/authorize", params=other, allow_redirects=False)).status == 400
            r = await c.get("/oauth/authorize", params=auth, allow_redirects=False)
            assert r.status == 302 and "/#/agents/" in r.headers["Location"]
            redirect = (await manage("connect", id=aid, auth=auth))["redirect"]
            params = parse_qs(urlparse(redirect).query)
            assert params["state"] == ["abc"]
            form = dict(grant_type="authorization_code", client_id=client, code=params["code"][0],
                        code_verifier=verifier, redirect_uri=REDIRECT)
            assert (await c.post("/oauth/token", data=dict(form, code_verifier="x"*50))).status == 400
            tokens = await (await c.post("/oauth/token", data=form)).json()
            assert (await c.post("/oauth/token", data=form)).status == 400
            bearer = tokens["access_token"]
            assert bearer not in json.dumps(await db.agent_config())
            assert "grant" not in await (await c.get("/api/agents")).text()
            assert "Кратко" in (await rpc("initialize"))["instructions"]
            assert "А А А" in (await rpc("resources/read", dict(uri=URI)))["contents"][0]["text"]
            names = [x["name"] for x in (await rpc("tools/list"))["tools"]]
            assert "broadcast" not in names and "add_members" in names
            assert (await tool("get_my_queue_status", queue="s1", chat_id=102))["isError"]
            assert (await tool("get_my_queue_status", queue="s1"))["structuredContent"]["id"] == 1
            assert (await tool("get_context"))["structuredContent"]["students"][0]["name"] == "А А А"
            assert (await tool("apply_changes", request_id="no-right", changes=[
                dict(op="shuffle_queue", queue="q1")], revision="a"))["isError"]
            assert (await tool("broadcast", text="test", request_id="no-right"))["isError"]
            created = await tool("create_queue", name="Демо очередь", request_id="sample-0001")
            ident = created["structuredContent"]["action_id"]
            events = (await (await c.get("/api/agents")).json())["agents"][0]["history"]
            assert events[0]["id"] == ident and events[0]["reversible"]
            await manage("undo", id=aid, action_id=ident)
            assert not (await db.custom_state())["queues"]
            await manage("pause", id=aid, paused=True)
            await rpc("ping", status=401)
            await manage("pause", id=aid, paused=False)
            refresh = dict(client_id=client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
            rotated = await (await c.post("/oauth/token", data=refresh)).json()
            assert (await c.post("/oauth/token", data=refresh)).status == 400
            await rpc("ping", status=401)
            bearer = rotated["access_token"]
            await rpc("ping")
            await manage("master", enabled=False)
            await rpc("ping", status=401)
            await manage("master", enabled=True)
            await manage("edit", name="Dot", id=aid, rights=[])
            assert not (await tool("get_context"))["structuredContent"]["students"]
            assert (await tool("add_members", queue="q1", members=[1], request_id="disabled"))["isError"]
            await manage("revoke", id=aid)
            await rpc("ping", status=401)
            assert (await c.post("/oauth/token", data=dict(refresh, refresh_token=rotated["refresh_token"]))).status == 400
        finally:
            await c.close()
            await db.close()
    asyncio.run(run())


def test_bulk(tmp_path):
    async def run():
        db = await group(tmp_path / "batch.db")
        h = Harness()
        a = dict(id="my", owner=101, name="Dots", signature="Подпись", rights=list(RIGHTS))

        async def call(tool, **kw):
            return await Session(db, h.bot, a).call(tool, kw)
        try:
            changes = [dict(op="create_queue", name="Ликвидация задолженностей ЭП"),
                       dict(op="add_members", queue="Ликвидация задолженностей ЭП", members=["а", "Б Б", 3, 3]),
                       dict(op="set_priorities", queue="q1", members=[3], points=5),
                       dict(op="set_positions", queue="q1", members=[2], positions=[1]),
                       dict(op="create_parameter", name="Домой", icon="🏠", points=1, queues=["q1"]),
                       dict(op="assign_parameter", queue="q1", parameter="Домой", members=[3])]
            preview = await call("preview_changes", changes=changes)
            assert not (await db.custom_state())["queues"]
            assert preview["preview"]["q1"][0]["id"] == 2
            opts = dict(request_id="bulk-12345", changes=changes, revision=preview["revision"])
            result = await call("apply_changes", **opts)
            assert result["results"][1]["added"] == ["1", "2", "3"]
            assert (await call("apply_changes", **opts))["repeated"]
            with pytest.raises(Invalid):
                await call("apply_changes", **dict(opts, request_id="new-12345"))
            assert (await call("get_queue", queue="q1"))["rows"][1]["marks"] == "🏠"
            await call("undo_action", request_id="undo-1234", action_id=result["action_id"])
            assert not (await db.custom_state())["queues"]
            with pytest.raises(Invalid):
                await call("preview_changes", changes=[changes[0], dict(changes[1], members=[1,"Нет такого"])])
            assert not (await db.custom_state())["queues"]
            created = await call("create_queue", name="Курс", request_id="test-1111")
            key = created["results"][0]["queue"]
            assert (await call("get_context"))["queue_settings"][key] == dict(hidden=True, student_swaps=True)
            assert (await call("get_queue", queue=key))["student_swaps"]
            await call("add_members", members=[1, 2, 3], queue=key, request_id="test-2222")
            with pytest.raises(Invalid):
                await call("undo_action", request_id="undo-2222", action_id=created["action_id"])
            swap = await call("force_swap", first=2, second=3, queue=key, request_id="test-3333")
            assert swap["notified"] == 2 and "Подпись" in h.last(102)[1]
            await call("update_progress", student=2, queue=key, delta=1, request_id="test-4444")
            assert (await call("get_queue", queue=key))["rows"][-1]["completion_number"] == 1
            await call("update_progress", student=1, queue="s1", delta=1, request_id="test-5555")
            assert (await call("get_my_queue_status", queue="s1"))["done"] == 1
            assert (await call("force_swap", queue="s1", first=2, second=3, request_id="test-6666"))["notified"] == 2
            await call("add_subject", name="Тест", total=4, request_id="test-7777")
            assert (await call("create_poll", question="Когда?", options=["А","Б"], request_id="test-8888"))["sent"] == 4
            assert "Автор — админ Подпись" in h.last(102)[1]
            assert (await call("broadcast", text="Тест", request_id="test-9999"))["sent"] == 4
            assert "— Подпись" in h.last(102)[1]
            sid = await db.add_suggestion(2, "Идея", True)
            await call("answer_suggestion", suggestion_id=sid, status="done", reply="Готово", request_id="idea-0001")
            assert (await call("list_suggestions"))[0]["reply_by"] == "Подпись"
            assert "Подпись" in h.last(102)[1] and "Готово" in h.last(102)[1]
            a["rights"].remove("ideas")
            with pytest.raises(Invalid):
                await call("list_suggestions")
        finally:
            await db.close()
    asyncio.run(run())


def test_ambiguous_names_and_independent_grants(tmp_path):
    async def run():
        db = await group(tmp_path / "ambiguous.db")
        h = Harness()
        a = dict(id="one", owner=101, name="A", signature="", rights=["roster", "members", "queues"])

        async def call(tool, **args):
            return await Session(db, h.bot, a).call(tool, args)
        try:
            await db.add_students(["Берёзов Иван Иванович", "Березов Ян Петрович"])
            hits = await call("resolve_students", members=["Березов", "Берёзов Иван"])
            assert [len(row["matches"]) for row in hits] == [2, 1]
            await call("create_queue", name="Защита ЭП", request_id="create-0001")
            with pytest.raises(Invalid):
                await call("add_members", queue="Защита ЭП", members=[1, "Березов"], request_id="members-0001")
            assert not (await call("get_queue", queue="Защита ЭП"))["rows"]
            before = await db.custom_state()
            with pytest.raises(Invalid):
                await call("preview_changes", changes=[dict(op="add_members", queue="q1", members=[1]),
                                                       dict(op="set_priorities", queue="q1", members=[1], points=8)])
            assert before == await db.custom_state()
            result = await call("add_members", queue="q1", members=[1,2], request_id="batch-0002")
            with pytest.raises(Invalid):
                await call("remove_members", queue="q1", members=[1], request_id="batch-0002")
            with pytest.raises(Invalid):
                await Session(db, h.bot, dict(a, id="two")).call("undo_action", dict(
                    action_id=result["action_id"], request_id="undo-0001"))
            assert len((await call("get_queue", queue="q1"))["rows"]) == 2
        finally:
            await db.close()
    asyncio.run(run())
