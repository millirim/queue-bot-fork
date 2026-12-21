"""MCP Streamable HTTP, stateless: один JSON-ответ на POST, без обязательного SSE."""
import json
import time

from aiohttp import web

from . import access
from .tools import URI, Invalid, Session, catalog

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


def error(rid, code, message, status=200):
    return access.respond(dict(jsonrpc="2.0", id=rid, error=dict(code=code, message=message)), status)


async def mcp(request):
    from web import bot_of, db_of
    if request.headers.get("Origin") not in (None, access.issuer(), "https://chatgpt.com"):
        return access.respond({"error": "origin"}, 403)
    if request.method != "POST":
        raise web.HTTPMethodNotAllowed(request.method, ["POST"])
    db = db_of(request)
    # Не держим блокировку управления доступом, пока клиент отправляет тело или бот шлёт уведомления.
    await request.read()
    async with db.mcp_lock:
        state = await db.agent_config()
        scheme, _, bearer = request.headers.get("Authorization", "").partition(" ")
        try:
            a = access.lookup(state, "access", bearer if scheme.lower() == "bearer" else "")
        except ValueError:
            meta = access.issuer() + "/.well-known/oauth-protected-resource/mcp"
            return access.respond({"error": "invalid_token"}, 401, **{"WWW-Authenticate":
                                  f'Bearer resource_metadata="{meta}", scope="{access.SCOPE}"'})
        if request.headers.get("MCP-Protocol-Version", VERSIONS[0]) not in VERSIONS:
            return error(None, -32600, "Unsupported protocol version", 400)
        if request.content_type != "application/json":
            return error(None, -32600, "Expected application/json", 415)
        try:
            msg = await request.json()
        except (ValueError, RecursionError):
            return error(None, -32700, "Parse error", 400)
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return error(None, -32600, "Invalid Request", 400)
        if "id" not in msg:
            return web.Response(status=202)
        rid, method, params = msg["id"], msg["method"], msg.get("params", {})
        if type(rid) not in (str, int) or not isinstance(params, dict):
            return error(None, -32600, "Invalid Request", 400)
        session = Session(db, bot_of(request), a)
        if method == "initialize":
            version = params.get("protocolVersion")
            result = dict(protocolVersion=version if version in VERSIONS else VERSIONS[0],
                          capabilities=dict(tools={}, resources={}), instructions=session.guide,
                          serverInfo=dict(name="queue-bot", version="1.0"))
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = dict(tools=catalog(a))
        elif method == "resources/list":
            result = dict(resources=[dict(uri=URI, name="README-DOT.md", mimeType="text/markdown")])
        elif method == "resources/templates/list":
            result = dict(resourceTemplates=[])
        elif method == "resources/read":
            if params.get("uri") != URI:
                return error(rid, -32002, "Unknown resource")
            context = await session.call("get_context", {})
            context.pop("instructions")
            text = session.guide + "\n\n## Сейчас\n\n" + json.dumps(context, ensure_ascii=False)
            result = dict(contents=[dict(uri=URI, mimeType="text/markdown", text=text)])
        elif method == "tools/call":
            try:
                output = await session.call(params.get("name"), params.get("arguments", {}))
                result = dict(content=[dict(type="text", text=json.dumps(output, ensure_ascii=False))],
                              structuredContent=output if isinstance(output, dict) else {"items": output},
                              isError=bool(isinstance(output, dict) and output.get("error")))
            except Invalid as exc:
                result = dict(content=[dict(type="text", text=str(exc))], isError=True)
        else:
            return error(rid, -32601, "Method not found")
        if method in ("tools/call", "resources/read"):
            async with db.agent_lock:
                current = await db.agent_config()
                profile = current["agents"][a["id"]]
                profile["calls"] += 1
                profile["last"] = int(time.time())
                await db.save_agents(current)
        return access.respond(dict(jsonrpc="2.0", id=rid, result=result))


def setup(router):
    router.add_get("/api/agents", access.manage)
    router.add_post("/api/agents", access.manage)
    router.add_get("/.well-known/oauth-authorization-server", access.discovery)
    router.add_get("/.well-known/oauth-protected-resource", access.discovery)
    router.add_get("/.well-known/oauth-protected-resource/mcp", access.discovery)
    router.add_post("/oauth/register", access.register)
    router.add_get("/oauth/authorize", access.authorize)
    router.add_post("/oauth/token", access.token)
    router.add_route("*", "/mcp", mcp)
