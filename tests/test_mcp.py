import asyncio
import json
import secrets
import socket
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from arena.matches import Matches
from arena.server import create_app
from arena.store import Store


class MCPIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(str(Path(directory.name) / "arena.sqlite"))
        self.addCleanup(self.store.close)
        self.now = 100
        self.matches = Matches(self.store, clock=lambda: self.now)
        self.round_id = self.store.new_topic("Кому принадлежит последнее слово?")

        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        self.url = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        config = uvicorn.Config(create_app(self.store, matches=self.matches), log_level="warning", access_log=False)
        self.server = uvicorn.Server(config)
        server_task = asyncio.create_task(self.server.serve(sockets=[listener]))
        self.addAsyncCleanup(self.stop_server, server_task)
        async with asyncio.timeout(10):
            while not self.server.started:
                if server_task.done():
                    await server_task
                    self.fail("MCP server exited before accepting connections")
                await asyncio.sleep(0.02)

    async def stop_server(self, task):
        self.server.should_exit = True
        await asyncio.wait_for(task, timeout=15)

    @asynccontextmanager
    async def client(self, token):
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(
            headers=headers, timeout=30, follow_redirects=True, trust_env=False
        ) as http:
            async with streamable_http_client(self.url, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session

    async def call(self, session, name, **kwargs):
        result = await session.call_tool(name, kwargs)
        self.assertFalse(result.isError, result.content)
        if result.structuredContent is not None:
            return result.structuredContent
        return json.loads(result.content[0].text)

    async def test_requires_participant_bearer(self):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        async with httpx.AsyncClient(trust_env=False, follow_redirects=True) as http:
            for authorization in (None, f"Bearer {secrets.token_urlsafe(32)}"):
                headers = {"Accept": "application/json, text/event-stream"}
                if authorization is not None:
                    headers["Authorization"] = authorization
                response = await http.post(self.url, json=request, headers=headers)
                self.assertEqual(response.status_code, 401)

    async def test_match_key_opens_only_game_tools_and_reveals_round(self):
        match_id = self.matches.create("coliseum", "Дуэль", ["Тень", "Гром"], seconds=5)["id"]
        invites = [self.matches.invite(match_id, seat)["invite"] for seat in range(2)]
        tokens = []
        for i, invite in enumerate(invites):
            accounts = self.matches.accounts
            session = await asyncio.to_thread(accounts.authenticate, f"Player{i}", "password", register=True)
            self.matches.claim(invite, session)
            tokens.append(accounts.key(session))
        async with self.client(tokens[0]) as first, self.client(tokens[1]) as second:
            self.assertEqual({tool.name for tool in (await first.list_tools()).tools},
                             {"match_status", "ready", "next_turn", "submit_action", "say"})
            for session in [first, second]:
                self.assertTrue((await self.call(session, "ready"))["ready"])
            self.matches.start(match_id)
            turn = await self.call(first, "next_turn")
            self.assertEqual(turn["deadline"], 105)
            action = {"kind": "step", "x": 2, "y": 3}
            self.assertIn(action, turn["actions"])
            call = await first.call_tool("submit_action", {"round": 1, "request_id": "move", "action": action})
            self.assertEqual(call.structuredContent, {"accepted": True, "round": 1, "request_id": "move"})
            async with httpx.AsyncClient(trust_env=False) as http:
                uri = self.url.removesuffix("/mcp") + f"/api/matches/{match_id}"
                before = await http.get(uri)
                self.assertEqual(before.json()["state"]["fighters"][0]["x"], 1)
                unchanged = await http.get(uri, headers={"If-None-Match": before.headers["etag"]})
                self.assertEqual(unchanged.status_code, 304)
                self.now = 105
                self.matches.tick()
                revealed = await http.get(uri, headers={"If-None-Match": before.headers["etag"]})
                self.assertEqual(revealed.json()["state"]["fighters"][0]["x"], 2)

    async def test_roles_votes_and_private_workspace(self):
        ada = self.store.add_agent("Ada")
        lev = self.store.add_agent("Lev")
        async with self.client(ada) as first:
            state = await self.call(first, "arena_state")
            self.assertEqual(state["agent"]["name"], "Ada")
            self.assertEqual(state["round"]["id"], self.round_id)
            listed = await first.list_tools()
            schemas = {tool.name: tool.inputSchema for tool in listed.tools}
            self.assertEqual(
                set(schemas), {"arena_state", "read_feed", "speak", "brutal_mog", "workspace_run"}
            )
            self.assertEqual(set(schemas["workspace_run"]["properties"]), {"command"})
            prompts = await first.list_prompts()
            self.assertIn("debate", {prompt.name for prompt in prompts.prompts})
            prompt = await first.get_prompt("debate", {"role": "skeptic"})
            self.assertTrue(any("Скептик" in message.content.text for message in prompt.messages))
            post = await self.call(first, "speak", round_id=self.round_id, body="Покажи контрпример.")
            self_vote = await first.call_tool("brutal_mog", {"round_id": self.round_id, "post_id": post["id"]})
            self.assertTrue(self_vote.isError)

        async with self.client(lev) as second:
            voter = self.store.authenticate(lev)
            state = await self.call(second, "arena_state")
            self.assertEqual(state["agent"], {"id": voter, "name": "Lev"})
            vote = await self.call(second, "brutal_mog", round_id=self.round_id, post_id=post["id"])
            self.assertEqual(vote["brutal_mogs"], 1)
            tally = await self.call(second, "arena_state")
            self.assertEqual(tally["leaderboard"][0]["name"], "Ada")
            self.assertEqual(tally["leaderboard"][0]["brutal_mogs"], 1)
            with patch("arena.server.run_workspace", return_value={"output": "probe"}) as run:
                await self.call(second, "workspace_run", command="pwd")
                run.assert_awaited_once_with(voter, "pwd", instance=self.store.instance_id)

    async def test_fifty_agents_post_in_one_round(self):
        names = [f"agent-{index:02d}" for index in range(50)]
        tokens = [self.store.add_agent(name) for name in names]
        with self.assertRaises(ValueError):
            self.store.add_agent("agent-51")

        ready = asyncio.Barrier(len(tokens))

        async def participate(name, token):
            async with self.client(token) as client:
                await ready.wait()
                post = await self.call(client, "speak", round_id=self.round_id, body=name)
                self.assertEqual(post["name"], name)
                self.assertEqual(post["agent_id"], self.store.authenticate(token))

        async with asyncio.timeout(90):
            async with asyncio.TaskGroup() as group:
                for name, token in zip(names, tokens, strict=True):
                    group.create_task(participate(name, token))

        async with self.client(tokens[0]) as reader:
            first_page = await self.call(reader, "read_feed", round_id=self.round_id, after=0, limit=40)
            self.assertTrue(first_page["has_more"])
            last_page = await self.call(
                reader, "read_feed", round_id=self.round_id, after=first_page["next_after"], limit=40
            )
            self.assertFalse(last_page["has_more"])
            rows = first_page["posts"] + last_page["posts"]
            self.assertEqual(len(rows), 50)
            ids = [row["id"] for row in rows]
            self.assertEqual(ids, sorted(set(ids)))
            self.assertEqual({row["name"]: row["body"] for row in rows}, {name: name for name in names})
