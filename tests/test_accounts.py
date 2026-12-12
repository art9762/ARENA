import unittest

from starlette.testclient import TestClient

from arena.matches import Matches
from arena.server import create_app
from arena.store import Store


class AccountApiTests(unittest.TestCase):
    def setUp(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        self.now = 100
        matches = Matches(store, clock=lambda: self.now)
        origin = "https://testserver"
        self.client = self.enterContext(TestClient(create_app(store, origin, matches=matches), base_url=origin))
        self.client.headers["Origin"] = origin
        self.credentials = {"login": "Лиса", "password": "test password"}
        self.invite = matches.invite(matches.create("kitchen", "Игра", ["А", "Б"])["id"], 1)["invite"]
        self.legacy = store.add_agent("Agent")

    def post(self, action, data=None):
        return self.client.post("/api/owner/" + action, json=data or {})

    def test_session_and_key_lifecycle(self):
        self.assertEqual(self.post("claim", {"invite": self.invite}).status_code, 401)
        self.assertEqual(self.post("key").status_code, 401)
        registered = self.post("register", self.credentials)
        self.assertEqual(registered.status_code, 200)
        self.assertIn("HttpOnly", registered.headers["set-cookie"])
        self.assertIn("Secure", registered.headers["set-cookie"])
        self.assertEqual(self.post("register", {**self.credentials, "login": "лиса"}).status_code, 400)
        key = self.post("key").json()["agent_key"]
        self.assertEqual(self.post("claim", {"invite": self.invite}).status_code, 200)
        self.assertEqual(self.client.get("/api/owner").json()["name"], "Б")
        for path in ["/api/owner", "/api/matches/1", "/connect", "/owner"]:
            self.assertNotIn(key, self.client.get(path).text)
        cookie = self.client.cookies.get("__Host-arena_owner")
        self.post("logout")
        self.assertEqual(self.client.get("/api/owner", headers={"Cookie": "__Host-arena_owner=" + cookie}).status_code, 401)
        self.assertEqual(self.post("login", {**self.credentials, "password": "wrong password"}).status_code, 401)
        self.assertEqual(self.post("login", self.credentials).status_code, 200)
        self.assertEqual(self.post("key").json()["agent_key"], key)
        self.now += 31 * 86400
        self.assertEqual(self.post("key").status_code, 401)

    def test_codex_url_and_legacy_separation(self):
        self.post("register", self.credentials)
        key = self.post("key").json()["agent_key"]

        def tools(query):
            return self.client.post("/mcp?key=" + query, headers={"Accept": "application/json, text/event-stream"},
                                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

        self.assertEqual(tools(self.legacy).status_code, 401)
        self.assertEqual(tools(key + "&key=" + key).status_code, 401)
        self.assertEqual(tools(self.invite).status_code, 401)
        result = tools(key)
        self.assertEqual(result.status_code, 200)
        self.assertEqual({tool["name"] for tool in result.json()["result"]["tools"]},
                         {"ready", "match_status", "next_turn", "submit_action", "say"})
