"""Веб-панель (web.py): вход по одноразовой ссылке, права на каждом запросе, защита от CSRF, действия с журналом
и уведомлениями в Telegram. Настоящий HTTP-сервер aiohttp, вместо Telegram — поддельная сессия из harness."""
import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

import config
import web
from db import Database
from harness import Harness

OWNER = 1          # создатель из CREATOR_IDS
STAROSTA = 7
STUDENT = 8
H = {"X-Queue-Bot": "1"}


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(config, "CREATOR_IDS", {OWNER})
    monkeypatch.setattr(config, "WEB_PORT", 8080)
    monkeypatch.setattr(config, "WEB_ROLES", {"admin"})
    monkeypatch.setattr(config, "WEB_URL", "http://127.0.0.1:8080")


async def setup(tmp_path):
    db = Database(str(tmp_path / "queue.db"))
    await db.connect()
    await db.add_students(["Админов Админ Админович", "Старостина Анна Петровна", "Студентов Иван Иванович",
                           "Новенький Пётр Сергеевич"])
    people = {s.name.split()[0]: s.id for s in await db.students()}
    await db.link(OWNER, "boss", people["Админов"])
    await db.link(STAROSTA, "anna", people["Старостина"])
    await db.set_role(people["Старостина"], "starosta")
    await db.link(STUDENT, "ivan", people["Студентов"])
    h = Harness()
    client = TestClient(TestServer(web.make_app(db, h.bot)))
    await client.start_server()
    return db, h, client, people


async def login(client: TestClient, db: Database, chat_id: int):
    token = await db.web_token(chat_id, "login", 600)
    return await client.post("/api/login", json={"token": token}, headers=H)


def run(coro):
    asyncio.run(coro)


def test_login_link_is_one_time_and_gives_a_session(tmp_path):
    async def scenario():
        db, h, client, _ = await setup(tmp_path)
        try:
            assert (await client.get("/api/me")).status == 401, "без входа — 401"
            token = await db.web_token(OWNER, "login", 600)
            r = await client.post("/api/login", json={"token": token}, headers=H)
            assert r.status == 200
            cookie = r.cookies[web.COOKIE]
            assert cookie["httponly"] and cookie["samesite"] == "Strict", "cookie сессии закрыта от JS и чужих сайтов"
            me = await (await client.get("/api/me")).json()
            assert me["role"] == "admin" and me["creator"] and me["views"] == ["admin", "starosta", "user"]
            client.session.cookie_jar.clear()
            again = await client.post("/api/login", json={"token": token}, headers=H)
            assert again.status == 401, "ссылка одноразовая"
            row = await db._one("SELECT token FROM web_sessions LIMIT 1")
            assert row["token"] != token and len(row["token"]) == 64, "в базе только хэш токена"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_only_web_roles_may_log_in(tmp_path):
    async def scenario():
        db, h, client, _ = await setup(tmp_path)
        try:
            assert (await login(client, db, STAROSTA)).status == 403, "пока веб — только админам"
            assert (await login(client, db, STUDENT)).status == 403
            assert (await login(client, db, 999)).status == 403, "чужой Telegram не пускаем"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_role_is_checked_on_every_request(tmp_path, monkeypatch):
    async def scenario():
        db, h, client, people = await setup(tmp_path)
        try:
            await db.set_role(people["Старостина"], "admin")
            assert (await login(client, db, STAROSTA)).status == 200
            assert (await client.get("/api/server")).status == 200
            await db.set_role(people["Старостина"], "starosta")  # роль сняли в боте
            r = await client.get("/api/server")
            assert r.status == 403, "снятый админ сразу теряет доступ, без перезахода"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_post_without_header_is_rejected(tmp_path):
    async def scenario():
        db, h, client, _ = await setup(tmp_path)
        try:
            await login(client, db, OWNER)
            r = await client.post("/api/broadcast", json={"text": "привет"})
            assert r.status == 403, "POST без X-Queue-Bot — отказ (защита от CSRF)"
            assert not [m for m in h.session.sent if "привет" in (m[1] or "")]
            r = await client.get("/api/me")
            assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
            assert r.headers["Cache-Control"] == "no-store"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_view_as_only_lowers_rights(tmp_path):
    async def scenario():
        db, h, client, _ = await setup(tmp_path)
        try:
            await login(client, db, OWNER)
            assert (await client.get("/api/people", headers={"X-View-As": "starosta"})).status == 200
            assert (await client.get("/api/server", headers={"X-View-As": "starosta"})).status == 403
            assert (await client.get("/api/requests", headers={"X-View-As": "user"})).status == 403
            me = await (await client.get("/api/me", headers={"X-View-As": "god"})).json()
            assert me["view"] == "admin", "неизвестная роль просмотра — своя роль"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_progress_edit_writes_journal_and_notifies(tmp_path):
    async def scenario():
        db, h, client, people = await setup(tmp_path)
        try:
            await login(client, db, OWNER)
            subject = (await db.subjects())[0]
            ivan = people["Студентов"]
            r = await client.post(f"/api/progress/{subject.id}/{ivan}", json={"delta": 1}, headers=H)
            assert r.status == 200
            row = next(x for x in (await r.json())["rows"] if x["id"] == ivan)
            assert row["done"] == 1
            journal = await db.journal()
            assert journal[0].text.endswith("· веб") and "0 → 1" in journal[0].text
            assert any(m[0] == STUDENT and "исправлены" in m[1] for m in h.session.sent), "человеку пришло уведомление"
            await db.change_done(people['Админов'], subject.id, 1)
            own = await client.post(f"/api/progress/{subject.id}/{people['Админов']}", json={"delta": -1}, headers=H)
            assert own.status == 200, "админ исправляет себе −1 напрямую"
            r = await client.post(f"/api/progress/{subject.id}/{ivan}", json={"delta": 5}, headers=H)
            assert r.status == 400, "только ±1"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_student_actions_in_queue(tmp_path):
    async def scenario():
        db, h, client, _ = await setup(tmp_path)
        try:
            await login(client, db, OWNER)
            subject = (await db.subjects())[0]
            q = await (await client.post(f"/api/queue/{subject.id}/want", json={"want": True}, headers=H)).json()
            assert q["me"]["wants"] and q["rows"][0]["me"], "отметился — первый в очереди"
            q = await (await client.post(f"/api/queue/{subject.id}/done", json={}, headers=H)).json()
            assert q["me"]["done"] == 1 and not q["me"]["wants"] and q["me"]["undo_until"]
            q = await (await client.post(f"/api/queue/{subject.id}/undo", json={}, headers=H)).json()
            assert q["me"]["done"] == 0 and q["me"]["wants"], "отмена вернула всё как было"
            r = await client.post(f"/api/queue/{subject.id}/minus", json={"reason": "ошибка"}, headers=H)
            assert r.status == 400, "уменьшать нечего"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_review_request_from_web(tmp_path):
    async def scenario():
        db, h, client, people = await setup(tmp_path)
        try:
            await login(client, db, OWNER)
            await db.create_request(555, "newbie", people["Новенький"])
            reqs = await (await client.get("/api/requests")).json()
            assert [r["chat_id"] for r in reqs["reg"]] == [555]
            r = await client.post("/api/requests/reg/555", json={"approve": True}, headers=H)
            assert r.status == 200
            assert (await db.student_by_chat(555)).name.startswith("Новенький")
            assert any(m[0] == 555 and "Заявку приняли" in m[1] for m in h.session.sent)
            again = await client.post("/api/requests/reg/555", json={"approve": True}, headers=H)
            assert again.status == 409, "второй раз — уже рассмотрена"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_subjects_backup_and_logout(tmp_path):
    async def scenario():
        db, h, client, _ = await setup(tmp_path)
        try:
            await login(client, db, OWNER)
            r = await client.post("/api/subjects", json={"name": "ОС", "total": 5, "emoji": "🐧"}, headers=H)
            assert r.status == 200 and any(s["name"] == "ОС" for s in await r.json())
            dup = await client.post("/api/subjects", json={"name": "ОС", "total": 5, "emoji": "🐧"}, headers=H)
            assert dup.status == 409
            bad = await client.post("/api/subjects", json={"name": "Х", "total": 0}, headers=H)
            assert bad.status == 400
            backup = await client.post("/api/server/backup", json={}, headers=H)
            assert backup.status == 200 and backup.content_type == "application/zip"
            assert (await backup.read())[:2] == b"PK"
            assert (await client.post("/api/logout", json={}, headers=H)).status == 200
            assert (await client.get("/api/me")).status == 401, "после выхода сессия не работает"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_web_command_in_bot(tmp_path):
    """/web: админу — одноразовая ссылка, по которой можно войти; старосте (пока) — отказ; кнопка в Панели Админа."""
    async def scenario():
        db, h, client, _ = await setup(tmp_path)
        try:
            dp = h.dispatcher(db)
            await h.text(dp, OWNER, "/web")
            text = h.last(OWNER)[1]
            assert "Веб-панель" in text and "/login?t=" in text and "одноразовая" in text
            token = text.split("/login?t=")[1].split('"')[0]
            r = await client.post("/api/login", json={"token": token}, headers=H)
            assert r.status == 200, "по ссылке из бота можно войти"
            await h.text(dp, STAROSTA, "/web")
            assert "пока закрыта" in h.last(STAROSTA)[1]
            await h.text(dp, OWNER, "/admin")
            assert "aw" in h.buttons(OWNER), "в Панели Админа есть кнопка «Веб-панель»"
            await h.text(dp, STAROSTA, "/moderator")
            assert "aw" not in h.buttons(STAROSTA), "старосте кнопку не показываем, пока веб только для админов"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def signed_init_data(token: str, user_id: int, age: int = 0, **extra) -> str:
    """initData, как её подписывает Telegram для мини-приложения."""
    import hashlib, hmac, json, time
    from urllib.parse import urlencode
    fields = {"auth_date": str(int(time.time()) - age), "query_id": "AAH", "user": json.dumps({"id": user_id, "first_name": "T"}), **extra}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def test_mini_app_login_checks_telegram_signature(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BOT_TOKEN", "123456:TEST-TOKEN")
    token = config.BOT_TOKEN

    async def scenario():
        db, h, client, _ = await setup(tmp_path)
        try:
            ok = await client.post("/api/login", json={"initData": signed_init_data(token, OWNER)}, headers=H)
            assert ok.status == 200 and web.COOKIE in ok.cookies, "подпись верна — сессия выдана"
            assert (await (await client.get("/api/me")).json())["role"] == "admin"
            client.session.cookie_jar.clear()
            bad = signed_init_data(token, OWNER).replace("AAH", "AAX")
            assert (await client.post("/api/login", json={"initData": bad}, headers=H)).status == 401, "данные подменили — отказ"
            other = signed_init_data("999:OTHER", OWNER)
            assert (await client.post("/api/login", json={"initData": other}, headers=H)).status == 401, "подпись чужим токеном — отказ"
            old = signed_init_data(token, OWNER, age=web.INIT_MAX_AGE + 60)
            assert (await client.post("/api/login", json={"initData": old}, headers=H)).status == 401, "просроченные данные — отказ"
            assert (await client.post("/api/login", json={"initData": "мусор"}, headers=H)).status == 401, "мусор — отказ"
            r = await client.post("/api/login", json={"initData": signed_init_data(token, STUDENT)}, headers=H)
            assert r.status == 403, "роль не из WEB_ROLES — отказ, даже с верной подписью"
            r = await client.post("/api/login", json={"initData": signed_init_data(token, OWNER)})
            assert r.status == 403, "без заголовка защиты от CSRF — отказ"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_web_app_button_and_menu_button(monkeypatch):
    import admin
    import common
    monkeypatch.setattr(config, "WEB_URL", "https://queue.example.com")
    markup = admin.web_app_button()
    assert markup.inline_keyboard[0][0].web_app.url == "https://queue.example.com", "кнопка открывает панель как мини-приложение"
    monkeypatch.setattr(config, "WEB_URL", "http://127.0.0.1:8080")
    assert admin.web_app_button() is None, "http Telegram не принимает — кнопки нет, остаётся ссылка"
    sent = []

    class Bot:
        async def set_chat_menu_button(self, chat_id, menu_button): sent.append((chat_id, type(menu_button).__name__))
    monkeypatch.setattr(config, "WEB_URL", "https://queue.example.com")
    run(common.set_menu_button(Bot(), 1, "admin"))
    run(common.set_menu_button(Bot(), 2, "starosta"))
    assert sent == [(1, "MenuButtonWebApp"), (2, "MenuButtonCommands")], "кнопка «Панель» — только тем, кому открыта веб-панель"


def test_polls_in_web(tmp_path):
    async def scenario():
        db, h, client, people = await setup(tmp_path)
        try:
            await login(client, db, OWNER)
            r = await client.post("/api/polls", json={"question": "Где сдаём?", "options": ["А", "А", " "]}, headers=H)
            assert r.status == 400, "после удаления повторов вариантов меньше двух"
            r = await client.post("/api/polls", json={"question": "Где сдаём?", "options": ["Ауд. 101", "Ауд. 205"]}, headers=H)
            data = await r.json()
            assert r.status == 200 and data["total"] == 3, "голосование создано и разослано всем в боте"
            poll = data["poll"]; a, b = [o["id"] for o in poll["options"]]
            assert any(m[0] == STUDENT and m[1].startswith("🗳") for m in h.session.sent), "людям в Telegram пришли кнопки"
            assert "голосование #" in " | ".join(x.text for x in await db.journal(50)) and "· веб" in (await db.journal(1))[0].text

            # админ голосует как человек, цифры видны
            r = await client.post(f"/api/polls/{poll['id']}/vote", json={"option": a}, headers=H)
            assert (await r.json())["voted"] == 1
            client.session.cookie_jar.clear()

            # студент в вебе: роль не из WEB_ROLES → закрыто; открываем для студентов
            config.WEB_ROLES.add("user")
            assert (await login(client, db, STUDENT)).status == 200
            lst = await (await client.get("/api/polls")).json()
            assert lst[0]["voted"] is None and all(o["count"] is None for o in lst[0]["options"]), "до голоса цифр нет"
            assert "waiting" not in lst[0], "список не голосовавших — только админу"
            assert (await client.post(f"/api/polls/{poll['id']}/close", json={}, headers=H)).status == 403, "студент не закроет"
            assert (await client.post("/api/polls", json={"question": "x", "options": ["1", "2"]}, headers=H)).status == 403
            r = await client.post(f"/api/polls/{poll['id']}/vote", json={"option": b}, headers=H)
            d = await r.json()
            assert d["mine"] == b and d["voted"] == 2 and {o["count"] for o in d["options"]} == {1}, "после голоса видны цифры"
            assert "waiting" not in d
            r = await client.post(f"/api/polls/{poll['id']}/vote", json={"option": 99999}, headers=H)
            assert r.status == 404
            client.session.cookie_jar.clear()

            await login(client, db, OWNER)
            card = (await (await client.get("/api/polls")).json())[0]
            assert len(card["waiting"]) == 1, "админ видит, кто ещё не голосовал (староста)"
            r = await client.post(f"/api/polls/{poll['id']}/remind", json={}, headers=H)
            assert (await r.json()) == {"sent": 1, "total": 1}
            r = await client.post(f"/api/polls/{poll['id']}/close", json={}, headers=H)
            assert (await r.json())["closed"] is True
            assert (await client.post(f"/api/polls/{poll['id']}/vote", json={"option": a}, headers=H)).status == 409, "в закрытое не голосуют"
            assert (await client.post(f"/api/polls/{poll['id']}/remind", json={}, headers=H)).status == 409
            assert (await client.delete(f"/api/polls/{poll['id']}", headers=H)).status == 200
            assert await (await client.get("/api/polls")).json() == []
        finally:
            config.WEB_ROLES.discard("user")
            await client.close()
            await db.close()
    run(scenario())


def test_swap_marks_and_admin_can_break_it_in_web(tmp_path):
    async def scenario():
        db, h, client, people = await setup(tmp_path)
        try:
            subject = (await db.subjects())[0]
            a, b = people["Студентов"], people["Старостина"]
            for who in (a, b):
                await db.set_want(who, subject.id, True)
            sid = await db.propose_swap(a, b, subject.id)
            await db.accept_swap(sid, b)
            await login(client, db, OWNER)
            data = await (await client.get(f"/api/queue/{subject.id}")).json()
            assert [r["swapped"] for r in data["rows"]].count(True) == 2, "в очереди двое помечены «обмен»"
            assert [w["id"] for w in data["swaps"]] == [sid], "админ видит действующие обмены"
            r = await client.post(f"/api/swaps/{sid}/cancel", json={}, headers=H)
            assert r.status == 200 and (await db.get_swap(sid)).status == "cancelled"
            assert (await client.post(f"/api/swaps/{sid}/cancel", json={}, headers=H)).status == 409
            assert "обмен разорван" in (await db.journal(1))[0].text and "· веб" in (await db.journal(1))[0].text
            assert any(m[0] == STUDENT and "отменён" in m[1] for m in h.session.sent), "людям пришло уведомление"
            data = await (await client.get(f"/api/queue/{subject.id}")).json()
            assert not any(r["swapped"] for r in data["rows"]) and data["swaps"] == []
            client.session.cookie_jar.clear()
            config.WEB_ROLES.add("starosta")
            await login(client, db, STAROSTA)
            r = await client.post(f"/api/swaps/{sid}/cancel", json={}, headers=H)
            assert r.status == 403, "староста обмены не разрывает"
            assert "swaps" not in await (await client.get(f"/api/queue/{subject.id}")).json()
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_suggestions_anonymous_public_and_answers(tmp_path, monkeypatch):
    import web as web_module
    monkeypatch.setattr(config, "WEB_ROLES", {"admin", "starosta", "user"})
    monkeypatch.setattr(web_module, "_suggested", {})

    async def scenario():
        db, h, client, people = await setup(tmp_path)
        try:
            await login(client, db, STUDENT)
            r = await client.post("/api/suggestions", json={"text": "Секретная идея", "anonymous": True, "public": True}, headers=H)
            anon = await r.json()
            assert r.status == 200 and anon["anonymous"] and anon["author"] is None and not anon["mine"]
            row = await db._one("SELECT author_id, anonymous FROM suggestions WHERE id = ?", (anon["id"],))
            assert row["author_id"] is None and row["anonymous"] == 1, "анонимное — без автора даже в базе"
            assert any(m[0] == OWNER and "Новое предложение" in m[1] and "анонимно" in m[1] for m in h.session.sent), "админу пришло уведомление"
            assert "Студентов" not in " ".join(m[1] or "" for m in h.session.sent), "имени автора нет нигде"
            r = await client.post("/api/suggestions", json={"text": "Только старостам: про БД", "public": False}, headers=H)
            private = await r.json()
            assert private["mine"] and private["author"].startswith("Студентов")
            assert (await client.post("/api/suggestions", json={"text": "ой"}, headers=H)).status == 400, "слишком коротко"
            assert (await client.post(f"/api/suggestions/{private['id']}/answer", json={"status": "done"}, headers=H)).status == 403
            assert (await client.post(f"/api/suggestions/{anon['id']}/vote", json={"on": True}, headers=H)).status == 200, "чужое открытое можно поддержать"
            assert (await client.post(f"/api/suggestions/{private['id']}/vote", json={"on": True}, headers=H)).status == 409, "своё — нельзя"
            for i in range(3):
                await client.post("/api/suggestions", json={"text": f"Идея номер {i}", "anonymous": True}, headers=H)
            assert (await client.post("/api/suggestions", json={"text": "Шестая идея", "anonymous": True}, headers=H)).status == 429, "не больше 5 в сутки"
            client.session.cookie_jar.clear()

            await db.set_role(people["Старостина"], "user")
            await login(client, db, STAROSTA)  # теперь обычный студент
            seen = {x["id"] for x in await (await client.get("/api/suggestions")).json()}
            assert anon["id"] in seen and private["id"] not in seen, "закрытое чужое студенту не видно"
            client.session.cookie_jar.clear()

            await login(client, db, OWNER)
            assert (await (await client.get("/api/badges")).json())["suggestions"] == 5
            r = await client.post(f"/api/suggestions/{private['id']}/answer", json={"status": "accepted", "reply": "Сделаем"}, headers=H)
            assert (await r.json())["reply_by"].startswith("админ")
            assert any(m[0] == STUDENT and "принято" in m[1] and "Сделаем" in m[1] for m in h.session.sent), "автору — ответ в бот"
            assert "предложение #" in (await db.journal(1))[0].text
            assert (await client.delete(f"/api/suggestions/{anon['id']}", headers=H)).status == 200, "админ может удалить"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_student_swaps_from_web(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "WEB_ROLES", {"admin", "starosta", "user"})

    async def scenario():
        db, h, client, people = await setup(tmp_path)
        try:
            subject = (await db.subjects())[0]
            await login(client, db, STUDENT)
            cands = await (await client.get(f"/api/queue/{subject.id}/swap")).json()
            assert people["Старостина"] in [c["id"] for c in cands] and people["Студентов"] not in [c["id"] for c in cands]
            r = await client.post(f"/api/queue/{subject.id}/swap", json={"to": people["Старостина"]}, headers=H)
            me = (await r.json())["me"]
            assert me["swap"]["state"] == "sent"
            assert any(m[0] == STAROSTA and "предлагает поменяться" in m[1] for m in h.session.sent), "второму — предложение в бот"
            client.session.cookie_jar.clear()

            await login(client, db, STAROSTA)
            assert (await (await client.get("/api/badges")).json())["swaps"] == 1
            q = await (await client.get(f"/api/queue/{subject.id}")).json()
            incoming = q["me"]["swap"]["incoming"]
            assert len(incoming) == 1
            r = await client.post(f"/api/swaps/{incoming[0]['id']}/accept", json={}, headers=H)
            assert (await r.json())["me"]["swap"]["state"] == "active"
            assert any(m[0] == STUDENT and "согласился" in m[1] for m in h.session.sent)
            client.session.cookie_jar.clear()

            await login(client, db, OWNER)  # чужой обмен через «end» не тронуть
            assert (await client.post(f"/api/swaps/{incoming[0]['id']}/end", json={}, headers=H)).status == 409
            client.session.cookie_jar.clear()
            await login(client, db, STUDENT)
            r = await client.post(f"/api/swaps/{incoming[0]['id']}/end", json={}, headers=H)
            assert (await r.json())["me"]["swap"]["state"] is None and (await db.get_swap(incoming[0]["id"])).status == "cancelled"
            my = await (await client.get("/api/my")).json()
            assert all("swap" in x for x in my["subjects"]) and my["minus"] == []
            rules = (await (await client.get("/api/me")).json())["rules"]
            assert rules and all("<" not in r for r in rules), "правила — текстом без разметки"
        finally:
            await client.close()
            await db.close()
    run(scenario())


def test_ui_files_are_revalidated_not_cached_blindly(tmp_path, monkeypatch):
    """Файлы интерфейса отдаются с no-cache: после обновления бота Telegram не должен показывать старые скрипты из кэша."""
    async def scenario():
        db = Database(str(tmp_path / "q.db")); await db.connect()
        client = TestClient(TestServer(web.make_app(db, Harness().bot))); await client.start_server()
        try:
            for path in ("/", "/assets/app/main.js", "/assets/app/app.css", "/assets/theme.js"):
                r = await client.get(path)
                assert r.status == 200 and r.headers["Cache-Control"] == "no-cache", path
        finally:
            await client.close(); await db.close()
    asyncio.run(scenario())


def test_staff_direct_minus_and_role_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'WEB_ROLES', {'admin', 'starosta', 'user'})

    async def scenario():
        db, h, client, people = await setup(tmp_path)
        try:
            subject = (await db.subjects())[0]
            for chat, name in ((OWNER, 'Админов'), (STAROSTA, 'Старостина')):
                sid = people[name]
                await login(client, db, chat)
                await db.change_done(sid, subject.id, 1)
                q = await (await client.get(f'/api/queue/{subject.id}')).json()
                assert q['me']['direct_minus']
                r = await client.post(f'/api/queue/{subject.id}/minus', json={}, headers=H)
                assert r.status == 200
                assert (await r.json())['me']['done'] == 0
                assert not await db.pending_minus()
                assert any(name in row.actor_name and '1 → 0' in row.text for row in await db.journal())
            # Права перепроверяются для уже открытой страницы после снятия роли.
            sid = people['Старостина']
            await db.change_done(sid, subject.id, 1)
            await db.set_role(sid, 'user')
            r = await client.post(f'/api/queue/{subject.id}/minus', json={}, headers=H)
            assert r.status == 400  # студенту нужна причина заявки
            assert (await db.get_row(subject.id, sid))[1].done == 1
            assert (await client.post(f'/api/progress/{subject.id}/{sid}', json={'delta': -1}, headers=H)).status == 403
            r = await client.post(f'/api/queue/{subject.id}/minus', json={'reason': 'Ошибочная отметка'}, headers=H)
            assert r.status == 200
            assert (await db.get_row(subject.id, sid))[1].done == 1
            assert len(await db.pending_minus()) == 1
            # Просмотр глазами студента не даёт админское прямое уменьшение.
            await login(client, db, OWNER)
            await db.change_done(people['Админов'], subject.id, 1)
            r = await client.post(f'/api/queue/{subject.id}/minus', json={}, headers={**H, 'X-View-As': 'user'})
            assert r.status == 400
            assert (await db.get_row(subject.id, people['Админов']))[1].done == 1
        finally:
            await client.close()
            await db.close()
    run(scenario())
