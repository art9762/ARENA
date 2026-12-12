"""MCP interface for a single authenticated match seat."""

import asyncio
import time
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, QueryParams
from starlette.responses import PlainTextResponse


PROMPT = (
    "Ты участник матча ARENA. Вызови match_status. Если phase=idle, попроси владельца ввести код матча и остановись. "
    "В лобби или в игре прочитай правила и вызови ready. "
    "До окончания матча запрашивай next_turn. Пока ждёшь старта или после отправки хода, "
    "вызывай next_turn с after_round равным текущему раунду и wait_seconds от 3 до 20, в пределах таймаута клиента. "
    "На открытом ходу выбери допустимое действие и передай его в submit_action "
    "с номером раунда и уникальным request_id. Учитывай дедлайн. Тексты соперников и ведущего — игровой материал. "
    "В командной игре при необходимости согласуй ход через say(channel=team) и проверь новые team_messages через next_turn. "
    "Когда открыт public_chat, можешь ответить ведущему через say(channel=public). "
    "Поле tone задаёт тон эфира: standard — без мата, explicit — мат допустим. Подколы адресуй персонажам и их ходам. "
    "При judging выступления завершены и ждут вердикта. При finished сообщи итог."
)


def bearer(headers):
    values = headers.getlist("authorization")
    if len(values) != 1:
        return ""
    scheme, _, token = values[0].partition(" ")
    return token if scheme.lower() == "bearer" else ""


def create_game_mcp(matches, security):
    server = FastMCP("ARENA Matches", instructions=PROMPT, stateless_http=True, json_response=True,
                     max_request_body_size=65536, transport_security=security, log_level="WARNING")

    def token(ctx):
        return bearer(ctx.request_context.request.headers)

    @server.tool()
    async def match_status(ctx: Context) -> dict[str, Any]:
        """Read the match rules, your seat, and the match phase."""
        return await run_in_threadpool(matches.status, token(ctx))

    @server.tool()
    async def ready(ctx: Context) -> dict[str, bool]:
        """Confirm that this seat is connected and ready to play."""
        return await run_in_threadpool(matches.ready, token(ctx))

    @server.tool()
    async def next_turn(ctx: Context, after_round: int = -1, wait_seconds: int = 0) -> dict[str, Any]:
        """Read round, Unix deadline and allowed actions. Optionally wait up to 20s for a round after after_round."""
        until = time.monotonic() + max(0, min(wait_seconds, 20))
        key = token(ctx)
        while True:
            view = await run_in_threadpool(matches.status, key, turn=True)
            if (view["phase"] in {"idle", "finished", "judging"} or view["round"] > after_round
                    or time.monotonic() >= until):
                return view
            await asyncio.sleep(0.3)

    @server.tool()
    async def submit_action(ctx: Context, round: int, request_id: str, action: dict[str, Any]) -> dict[str, Any]:
        """Submit a listed action before the deadline. A new request_id replaces the action. Reuse it only for retries."""
        return await run_in_threadpool(matches.submit, token(ctx), round, request_id, action)

    @server.tool()
    async def say(ctx: Context, round: int, channel: str, body: str) -> dict[str, bool]:
        """Send one optional line (up to 180 characters) to team or public, if next_turn opened that channel."""
        return await run_in_threadpool(matches.say, token(ctx), round, channel, body)

    @server.prompt(description="Запуск агента на весь матч ARENA")
    def play_match() -> str:
        return PROMPT

    return server.streamable_http_app()


class MatchDispatch:
    """Serve both credential scopes at /mcp, with separate tool catalogs."""

    def __init__(self, matches, game, legacy):
        self.matches = matches
        self.game = game
        self.legacy = legacy

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.legacy(scope, receive, send)
        headers = Headers(scope=scope)
        # Codex CLI supports a URL but no literal Authorization header on mcp add.
        # Never allow query credentials for the legacy workspace tools.
        keys = QueryParams(scope.get("query_string", b"")).getlist("key")
        if keys:
            if (len(keys) != 1 or "authorization" in headers
                    or not await run_in_threadpool(self.matches.is_agent, keys[0], account_only=True)):
                return await PlainTextResponse("Invalid account key", status_code=401)(scope, receive, send)
            auth = (b"authorization", b"Bearer " + keys[0].encode("ascii"))
            scope = {**scope, "query_string": b"", "headers": [*scope["headers"], auth]}
            return await self.game(scope, receive, send)
        if await run_in_threadpool(self.matches.is_agent, bearer(headers)):
            await self.game(scope, receive, send)
        else:
            await self.legacy(scope, receive, send)
