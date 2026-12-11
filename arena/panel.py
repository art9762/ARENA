"""Private operator interface for the live debate and workspace activity."""

import hashlib
import hmac
import json
import re
import secrets
import shlex
import time
from html import escape
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .store import Store


_ASSETS = Path(__file__).with_name("web")
_TOKEN = re.compile(r"[a-zA-Z0-9_-]{43}")
_SESSION = re.compile(r"([0-9]{1,12}\.[a-zA-Z0-9_-]{22})\.([0-9a-f]{64})")
_SESSION_SECONDS = 12 * 60 * 60
_API_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_PAGE_HEADERS = {
    **_API_HEADERS,
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "connect-src 'self'; img-src 'self'; base-uri 'none'; "
                               "form-action 'self'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
}
_ERRORS = {
    "This agent name is already in use.": "Участник с таким именем уже есть.",
    "All 50 agent slots are occupied.": "Все 50 мест заняты.",
    "Unknown agent.": "Участник не найден.",
    "Unknown round.": "Раунд не найден.",
}


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=_API_HEADERS)


async def read_payload(request: Request, origin: str, *, limit: int = 4096) -> dict | Response:
    if request.headers.get("origin") != origin:
        return _error("Недопустимый адрес запроса.", 403)
    if request.headers.get("content-type", "").partition(";")[0] != "application/json":
        return _error("Ожидается JSON.", 415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            return _error("Запрос слишком велик.", 413)
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return _error("Некорректный запрос.", 400)
    if not isinstance(payload, dict):
        return _error("Некорректный запрос.", 400)
    return payload


class OperatorPanel:
    def __init__(self, store: Store, token: str, origin: str):
        if not _TOKEN.fullmatch(token):
            raise ValueError("The panel key must be generated with secrets.token_urlsafe(32).")
        self.store = store
        self.key = token.encode("ascii")
        self.origin = origin
        self.secure = origin.startswith("https://")
        self.cookie = "__Host-arena_operator" if self.secure else "arena_operator"

    def routes(self) -> list:
        return [
            Route("/panel", self.page),
            Route("/panel/connect", self.connect),
            Route("/panel/assets/{name}", self.asset),
            Route("/panel/api/state", self.state),
            Route("/panel/api/{action}", self.action, methods=["POST"]),
        ]

    async def page(self, request: Request) -> FileResponse:
        return FileResponse(_ASSETS / "index.html", headers=_PAGE_HEADERS)

    async def connect(self, request: Request) -> HTMLResponse:
        page = await run_in_threadpool((_ASSETS / "connect.html").read_text, encoding="utf-8")
        url = self.origin + "/mcp"
        page = page.replace("{{MCP_URL}}", escape(url)).replace("{{MCP_SHELL_URL}}", escape(shlex.quote(url)))
        return HTMLResponse(page, headers=_PAGE_HEADERS)

    async def asset(self, request: Request) -> Response:
        name = request.path_params["name"]
        if name not in {"arena.css", "arena.js", "connect.js"}:
            return Response(status_code=404)
        media_type = "text/css" if name.endswith(".css") else "text/javascript"
        return FileResponse(_ASSETS / name, media_type=media_type,
                            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})

    def _sign(self, value: str) -> str:
        return hmac.digest(self.key, ("arena-panel-v1:" + value).encode("ascii"), "sha256").hex()

    def _authorized(self, request: Request) -> bool:
        match = _SESSION.fullmatch(request.cookies.get(self.cookie, ""))
        if match is None:
            return False
        value, signature = match.groups()
        expires = int(value.partition(".")[0])
        return expires > time.time() and hmac.compare_digest(self._sign(value), signature)

    async def state(self, request: Request) -> Response:
        if not self._authorized(request):
            return _error("Войдите с ключом оператора.", 401)
        try:
            round_id = request.query_params.get("round")
            snapshot = await run_in_threadpool(self.store.broadcast, int(round_id) if round_id else None)
        except ValueError as exc:
            return _error(_ERRORS.get(str(exc), "Некорректный номер раунда."), 400)
        response = JSONResponse(snapshot, headers=_API_HEADERS)
        etag = '"' + hashlib.sha256(response.body).hexdigest() + '"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={**_API_HEADERS, "ETag": etag})
        response.headers["ETag"] = etag
        return response

    async def action(self, request: Request) -> Response:
        payload = await read_payload(request, self.origin)
        if isinstance(payload, Response):
            return payload
        action = request.path_params["action"]
        if action != "login" and not self._authorized(request):
            return _error("Войдите с ключом оператора.", 401)

        if action == "login":
            token = payload.get("token")
            if (not isinstance(token, str) or not _TOKEN.fullmatch(token)
                    or not hmac.compare_digest(token.encode("ascii"), self.key)):
                return _error("Ключ оператора не подошёл.", 401)
            value = f"{int(time.time()) + _SESSION_SECONDS}.{secrets.token_urlsafe(16)}"
            response = JSONResponse({"ok": True}, headers=_API_HEADERS)
            response.set_cookie(self.cookie, f"{value}.{self._sign(value)}", max_age=_SESSION_SECONDS,
                                secure=self.secure, httponly=True, samesite="strict")
            return response
        if action == "logout":
            response = JSONResponse({"ok": True}, headers=_API_HEADERS)
            response.delete_cookie(self.cookie, secure=self.secure, httponly=True, samesite="strict")
            return response

        try:
            if action == "topic":
                round_id = await run_in_threadpool(self.store.new_topic, payload.get("title"))
                return JSONResponse({"round_id": round_id}, headers=_API_HEADERS)
            if action in {"add", "rotate"}:
                change_token = self.store.add_agent if action == "add" else self.store.rotate_token
                token = await run_in_threadpool(change_token, payload.get("name"))
                return JSONResponse({"token": token}, headers=_API_HEADERS)
        except ValueError as exc:
            return _error(_ERRORS.get(str(exc), "Проверьте длину текста и уберите управляющие символы."), 400)
        return _error("Действие не найдено.", 404)
