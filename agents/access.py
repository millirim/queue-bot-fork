"""OAuth 2.1: публичный клиент, разрешённые адреса ChatGPT, PKCE S256, ротация токенов."""
import base64
import hashlib
import re
import secrets
import time
from urllib.parse import urlencode

from aiohttp import web

import config
from common import is_creator

from .tools import RIGHTS, Invalid, Session
from .tools import digest as state_digest

CALLBACKS = {
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://platform.openai.com/apps-manage/oauth",
}
SCOPE = "queue"
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 86400


def issuer():
    return config.WEB_URL.rstrip("/")


def resource():
    return issuer() + "/mcp"


def respond(payload, status=200, **headers):
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store", **headers})


def require(ok, message="invalid_request"):
    if not ok:
        raise ValueError(message)


def encoded(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def digest(value):
    return encoded(hashlib.sha256(value.encode()).digest())


def callback_allowed(uri):
    return isinstance(uri, str) and (uri in CALLBACKS or bool(re.fullmatch(
        r"https://chatgpt[.]com/connector/oauth/a-[A-Za-z0-9_-]{1,180}", uri)))


def client_id(uris):
    # Сохраняем прежние ID. Для смешанных наборов кодируем точный список адресов.
    addresses = sorted(set(uris))
    value = "\n".join(addresses)
    if len(addresses) > 1 and not set(addresses) <= CALLBACKS:
        return "queue-list-" + encoded(value.encode())
    return "queue-" + digest(value)


def valid_client(client, uri):
    if not callback_allowed(uri) or not isinstance(client, str):
        return False
    if client == client_id([uri]) or (uri in CALLBACKS and client == client_id(CALLBACKS)):
        return True
    if not client.startswith("queue-list-") or len(client) > 1400:
        return False
    try:
        raw = client.removeprefix("queue-list-")
        addresses = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode().split("\n")
    except ValueError:
        return False
    return (2 <= len(addresses) <= 4 and all(map(callback_allowed, addresses))
            and uri in addresses and client == client_id(addresses))


async def discovery(request):
    if "protected-resource" in request.path:
        return respond(dict(resource=resource(), authorization_servers=[issuer()], scopes_supported=[SCOPE],
                            bearer_methods_supported=["header"]))
    return respond(dict(issuer=issuer(), authorization_endpoint=issuer()+"/oauth/authorize",
                        token_endpoint=issuer()+"/oauth/token", registration_endpoint=issuer()+"/oauth/register",
                        token_endpoint_auth_methods_supported=["none"], response_types_supported=["code"],
                        grant_types_supported=["authorization_code", "refresh_token"], scopes_supported=[SCOPE],
                        code_challenge_methods_supported=["S256"]))


async def register(request):
    try:
        data = await request.json()
        require(isinstance(data, dict))
        uris = data.get("redirect_uris")
        require(isinstance(uris, list) and 1 <= len(uris) <= 4 and all(map(callback_allowed, uris)))
        return respond(dict(client_id=client_id(set(uris)), redirect_uris=uris, token_endpoint_auth_method="none",
                            grant_types=["authorization_code", "refresh_token"], response_types=["code"], scope=SCOPE), 201)
    except (ValueError, TypeError):
        return respond({"error": "invalid_redirect_uri"}, 400)


def authorization(data):
    require(isinstance(data, dict) and all(isinstance(v, str) for v in data.values()))
    require(valid_client(data.get("client_id"), data.get("redirect_uri")))
    require(data.get("response_type") == "code" and data.get("code_challenge_method") == "S256")
    require(re.fullmatch(r"[a-zA-Z0-9_-]{43}", data.get("code_challenge", "")))
    require(data.get("resource", resource()) == resource() and data.get("scope", SCOPE) == SCOPE)
    require(0 < len(data.get("state", "")) <= 2048)
    return {key: data[key] for key in ("client_id", "redirect_uri", "state", "code_challenge",
                                      "code_challenge_method", "response_type")}


async def authorize(request):
    try:
        data = authorization(dict(request.query))
    except ValueError:
        return respond({"error": "invalid_request"}, 400)
    # Согласие запрашивается отдельно у авторизованного создателя в его панели.
    raise web.HTTPFound(location=issuer()+"/#/agents/"+encoded(urlencode(data).encode()),
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def active(state, a):
    secure = issuer().startswith(("https://", "http://127.0.0.1:", "http://localhost:"))
    return secure and state["enabled"] and not a["paused"] and not a["revoked"] and is_creator(a["owner"])


def lookup(state, kind, value):
    require(value, "invalid_grant")
    key = digest(value)
    for a in state["agents"].values():
        grant = a.get("grant", {})
        if active(state, a) and secrets.compare_digest(grant.get(kind, ""), key):
            require(grant[kind+"_until"] > time.time() and grant["resource"] == resource(), "invalid_grant")
            return a
    raise ValueError("invalid_grant")


async def token(request):
    from web import db_of
    db = db_of(request)
    try:
        data = await request.post()
        require(request.content_type == "application/x-www-form-urlencoded")
        require(data.get("resource", resource()) == resource() and data.get("scope", SCOPE) == SCOPE)
        async with db.agent_lock:
            state = await db.agent_config()
            if data.get("grant_type") == "authorization_code":
                a = lookup(state, "code", data.get("code"))
                grant = a["grant"]
                verifier = data.get("code_verifier", "")
                require(re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier), "invalid_grant")
                require(secrets.compare_digest(digest(verifier), grant["challenge"]), "invalid_grant")
                require(data.get("redirect_uri") == grant["redirect"], "invalid_grant")
            elif data.get("grant_type") == "refresh_token":
                a = lookup(state, "refresh", data.get("refresh_token"))
                grant = a["grant"]
            else:
                raise ValueError("unsupported_grant_type")
            require(data.get("client_id") == grant["client"], "invalid_client")
            access, refresh = secrets.token_urlsafe(36), secrets.token_urlsafe(48)
            now = int(time.time())
            a["grant"] = dict(access=digest(access), access_until=now+ACCESS_TTL, refresh=digest(refresh),
                              refresh_until=now+REFRESH_TTL, client=grant["client"], resource=resource())
            await db.save_agents(state)
        return respond(dict(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                            refresh_token=refresh, scope=SCOPE))
    except ValueError as exc:
        return respond({"error": str(exc) if str(exc) in ("invalid_client", "invalid_grant", "unsupported_grant_type")
                        else "invalid_request"}, 400)


def label(data, field):
    text = data.get(field, "")
    require(isinstance(text, str) and len(text) <= 60)
    return " ".join(text.split())


async def manage(request):
    from web import Fail, body, bot_of, db_of, journal, need
    v = await need(request, "admin")
    if not is_creator(v.chat_id):
        raise Fail("Только для создателя", 403)
    db = db_of(request)
    data = await body(request) if request.method == "POST" else {}
    async with db.agent_lock:
        state = await db.agent_config()
        agents = state["agents"]
        if request.method == "GET":
            rows = []
            revision = state_digest(await db.custom_state())
            for a in agents.values():
                if a["owner"] != v.chat_id:
                    continue
                grant = a.get("grant", {})
                public = {key: val for key, val in a.items() if key not in ("grant", "owner")}
                events = await db.agent_history(a["id"], revision)
                rows.append(dict(public, connected=grant.get("refresh_until", 0) > time.time(), history=events))
            return respond(dict(enabled=state["enabled"], agents=rows, rights=RIGHTS, url=resource()))
        op = data.get("op")
        redirect = None
        try:
            if op == "master":
                require(type(data.get("enabled")) is bool)
                state["enabled"] = data["enabled"]
                log = "Доступ к MCP " + ("включён" if state["enabled"] else "выключен")
            else:
                if op == "create":
                    a = dict(id=secrets.token_hex(10), owner=v.chat_id, paused=False, revoked=False,
                             calls=0, last=None)
                    agents[a["id"]] = a
                else:
                    a = agents.get(data.get("id"))
                    require(a and a["owner"] == v.chat_id and not a["revoked"])
                if op in ("create", "edit"):
                    rights = data.get("rights", [])
                    require(isinstance(rights, list) and set(rights) <= RIGHTS.keys() and label(data, "name"))
                    instructions = data.get("instructions", "")
                    require(isinstance(instructions, str) and len(instructions) <= 1500)
                    require(not set(rights).intersection({"members","queues","order","tags","swap","progress"})
                            or "roster" in rights, "roster")
                    a.update(name=label(data, "name"), signature=label(data, "signature"),
                             instructions=instructions, rights=sorted(set(rights)))
                elif op == "undo":
                    require(type(data.get("action_id")) is int)
                    session = Session(db, bot_of(request), a)
                    session.actor = "Создатель · Agents · " + a["name"]
                    try:
                        await session.call("undo_action", dict(action_id=data["action_id"],
                                                               request_id=secrets.token_hex(16)))
                    except Invalid as exc:
                        raise Fail(str(exc), 409) from exc
                    return respond(dict(ok=True))
                elif op == "pause":
                    require(type(data.get("paused")) is bool)
                    a["paused"] = data["paused"]
                elif op == "revoke":
                    a.pop("grant", None)
                    a["revoked"] = True
                elif op == "connect":
                    require(active(state, a))
                    auth = authorization(data.get("auth"))
                    code = secrets.token_urlsafe(36)
                    a["grant"] = dict(code=digest(code), code_until=time.time()+180, client=auth["client_id"],
                                      redirect=auth["redirect_uri"], challenge=auth["code_challenge"], resource=resource())
                    redirect = auth["redirect_uri"] + "?" + urlencode(dict(code=code, state=auth["state"]))
                else:
                    raise ValueError()
                log = f"Agents · {a['name']} · {op}"
        except (ValueError, TypeError) as exc:
            if str(exc) == "roster":
                raise Fail("Для работы с участниками включите основной список") from None
            raise Fail("Проверьте параметры, права и состояние подключения") from None
        await db.save_agents(state)
        await journal(db, v, log)
        return respond(dict(ok=True, redirect=redirect))
