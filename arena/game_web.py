"""Public scoreboard, owner cabinet and game administration."""

import hashlib
from html import escape

from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .accounts import SESSION_SECONDS
from .game_mcp import PROMPT
from .games import CRITERIA, MODES, RULES, seat_counts, seat_role
from .panel import _API_HEADERS, _ASSETS, _PAGE_HEADERS, _error, read_payload


class GameWeb:
    def __init__(self, matches, origin, panel):
        self.matches = matches
        self.origin = origin
        self.panel = panel
        self.secure = origin.startswith("https://")
        self.cookie = "__Host-arena_owner" if self.secure else "arena_owner"

    def routes(self):
        return [
            Route("/", self.page), Route("/matches/{id:int}", self.match_page),
            Route("/connect", self.page), Route("/owner", self.page), Route("/admin", self.page),
            Route("/assets/{name}", self.asset),
            Route("/api/matches", self.catalog), Route("/api/matches/{id:int}", self.snapshot),
            Route("/api/owner", self.owner), Route("/api/owner/{action}", self.owner_action, methods=["POST"]),
            Route("/api/admin", self.admin_state),
            Route("/api/admin/{action}", self.admin_action, methods=["POST"]),
        ]

    async def page(self, request):
        template = await run_in_threadpool((_ASSETS / "matches.html").read_text, encoding="utf-8")
        endpoint = self.origin + "/mcp"
        page = template.replace("{{MCP_URL}}", escape(endpoint))
        page = page.replace("{{PROMPT}}", escape(PROMPT))
        return HTMLResponse(page, headers=_PAGE_HEADERS)

    async def match_page(self, request):
        try:
            await run_in_threadpool(self.matches.public, request.path_params["id"])
        except ValueError:
            return HTMLResponse('Матч не найден. <a href="/">Все матчи</a>', status_code=404, headers=_PAGE_HEADERS)
        return await self.page(request)

    async def asset(self, request):
        name = request.path_params["name"]
        if name not in {"arena.css", "matches.css", "matches.js"}:
            return Response(status_code=404)
        return FileResponse(_ASSETS / name, media_type="text/css" if name.endswith(".css") else "text/javascript",
                            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})

    async def catalog(self, request):
        rows = await run_in_threadpool(self.matches.list)
        modes = {key: {"name": name, "seats": count, "rounds": rounds, "seconds": seconds, "rules": RULES[key],
                       "roles": [seat_role(key, i) for i in range(count)],
                       "formats": {n: [seat_role(key, i, n) for i in range(n)] for n in seat_counts(key)}}
                 for key, (name, count, rounds, seconds) in MODES.items()}
        return JSONResponse({"matches": rows, "modes": modes, "criteria": CRITERIA}, headers=_API_HEADERS)

    async def snapshot(self, request):
        try:
            view = await run_in_threadpool(self.matches.public, request.path_params["id"])
        except ValueError as exc:
            return _error(str(exc), 404)
        response = JSONResponse(view, headers=_API_HEADERS)
        etag = '"' + hashlib.sha256(response.body).hexdigest() + '"'
        response.headers["ETag"] = etag
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=response.headers)
        return response

    async def owner(self, request):
        try:
            view = await run_in_threadpool(self.matches.owner, request.cookies.get(self.cookie, ""))
        except PermissionError:
            return _error("Войдите в аккаунт.", 401)
        return JSONResponse(view, headers=_API_HEADERS)

    async def owner_action(self, request):
        payload = await read_payload(request, self.origin)
        if isinstance(payload, Response):
            return payload
        action = request.path_params["action"]
        session = request.cookies.get(self.cookie, "")
        accounts = self.matches.accounts
        try:
            if action in {"register", "login"}:
                token = await run_in_threadpool(accounts.authenticate, payload.get("login"), payload.get("password"),
                                                register=action == "register")
                response = JSONResponse({"ok": True}, headers=_API_HEADERS)
                response.set_cookie(self.cookie, token, max_age=SESSION_SECONDS, secure=self.secure,
                                    httponly=True, samesite="strict")
                return response
            if action == "logout":
                await run_in_threadpool(accounts.logout, session)
                response = JSONResponse({"ok": True}, headers=_API_HEADERS)
                response.delete_cookie(self.cookie, secure=self.secure, httponly=True, samesite="strict")
                return response
            if action == "claim":
                result = await run_in_threadpool(self.matches.claim, payload.get("invite"), session)
            elif action == "key":
                result = {"agent_key": await run_in_threadpool(accounts.key, session)}
            else:
                return _error("Действие не найдено.", 404)
        except PermissionError as exc:
            return _error(str(exc), 401)
        except ValueError as exc:
            return _error(str(exc), 400)
        return JSONResponse(result, headers=_API_HEADERS)

    async def admin_state(self, request):
        if self.panel is None:
            return _error("Запустите сервер с ключом оператора для управления матчами.", 503)
        if not self.panel._authorized(request):
            return _error("Войдите с ключом оператора.", 401)
        return JSONResponse({"ok": True}, headers=_API_HEADERS)

    async def admin_action(self, request):
        auth = await self.admin_state(request)
        if auth.status_code != 200:
            return auth
        payload = await read_payload(request, self.origin, limit=8192)
        if isinstance(payload, Response):
            return payload
        action = request.path_params["action"]
        match_id = payload.get("id")
        try:
            if action == "create":
                result = await run_in_threadpool(self.matches.create, payload.get("mode"), payload.get("title"),
                                                 payload.get("names"), materials=payload.get("materials", ""),
                                                 seconds=payload.get("seconds"), seed=payload.get("seed"),
                                                 tone=payload.get("tone", "standard"))
            elif action in {"invite", "revoke"}:
                result = await run_in_threadpool(self.matches.invite, match_id, payload.get("seat"),
                                                 revoke=action == "revoke")
            elif action == "kitchen-duel":
                result = await run_in_threadpool(self.matches.kitchen_duel, match_id)
            elif action == "start":
                result = await run_in_threadpool(self.matches.start, match_id)
            elif action == "question":
                result = await run_in_threadpool(self.matches.question, match_id, payload.get("body"))
            elif action == "moderate":
                result = await run_in_threadpool(self.matches.moderate, match_id, payload.get("round"),
                                                 payload.get("seat"))
            elif action == "transcript":
                result = await run_in_threadpool(self.matches.transcript, match_id)
            elif action == "judge":
                result = await run_in_threadpool(self.matches.judge, match_id, payload.get("scores"))
            else:
                return _error("Действие не найдено.", 404)
        except ValueError as exc:
            return _error(str(exc), 400)
        return JSONResponse(result, headers=_API_HEADERS)
