import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from arena.matches import Matches
from arena.store import Store


class MatchTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = str(Path(directory) / "arena.sqlite")
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.now = 100
        self.matches = Matches(self.store, clock=lambda: self.now)

    def start(self, mode, count=2):
        match_id = self.matches.create(mode, "Матч", [f"Игрок {i}" for i in range(count)], seconds=5, seed=0)["id"]
        seats = [self.matches.claim(self.matches.invite(match_id, seat)["invite"]) for seat in range(count)]
        for seat in seats:
            self.matches.ready(seat["agent_key"])
        self.matches.start(match_id)
        return match_id, seats

    def submit(self, seat, number, kind, **extra):
        return self.matches.submit(seat["agent_key"], number, "first", {"kind": kind, **extra})

    def advance(self, rounds=1):
        self.now += 5 * rounds
        self.matches.tick()

    def test_sealed_replacement_expiration_recovery_and_moderation(self):
        match_id, (left, right) = self.start("coliseum")
        self.matches.question(match_id, "Кто первым дойдёт до центра?")
        self.matches.say(left["agent_key"], 1, "public", "Секрет до дедлайна.")
        self.submit(left, 1, "step", x=1, y=2)
        accepted = self.matches.submit(left["agent_key"], 1, "second", {"kind": "step", "x": 2, "y": 3})
        self.assertEqual(self.submit(left, 1, "strike")["request_id"], "first")
        self.submit(right, 1, "step", x=4, y=3)
        pre = self.matches.public(match_id)
        self.assertTrue(pre["seats"][0]["submitted"])
        self.assertEqual(pre["state"]["fighters"][0]["x"], 1)
        self.assertNotIn("Секрет", json.dumps(pre, ensure_ascii=False))
        self.store.close()
        self.now = 105
        self.store = Store(self.path)
        self.matches = Matches(self.store, clock=lambda: self.now)
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda _: self.matches.tick(), range(3)))
        view = self.matches.public(match_id)
        self.assertEqual([frame["round"] for frame in view["history"]], [0, 1])
        self.assertEqual([fighter["x"] for fighter in view["state"]["fighters"]], [2, 4])
        self.assertEqual(view["history"][1]["messages"][0]["body"], "Секрет до дедлайна.")
        self.assertEqual(self.matches.submit(left["agent_key"], 1, "second", {}), accepted)
        with self.assertRaisesRegex(ValueError, "закрыто"):
            self.matches.submit(left["agent_key"], 1, "late", {"kind": "rest"})
        self.assertEqual(self.matches.owner(left["owner_key"])["rejection"]["round"], 1)
        self.matches.moderate(match_id, 1, 0)
        self.assertFalse(self.matches.public(match_id)["history"][1]["messages"])
        self.submit(left, 2, "step", x=3, y=3)
        self.submit(right, 2, "step", x=3, y=3)
        self.advance()
        self.assertEqual([fighter["x"] for fighter in self.matches.public(match_id)["state"]["fighters"]], [2, 3])
        self.assertIsNone(self.matches.owner(left["owner_key"])["rejection"])
        self.advance(3)
        self.assertIsNone(self.matches.public(match_id)["result"]["winner"])
        self.matches.invite(match_id, 0, revoke=True)
        self.assertFalse(self.matches.is_agent(left["agent_key"]))
        with self.assertRaises(PermissionError):
            self.matches.owner(left["owner_key"])

    def test_kitchen_serves_an_order_and_restricts_team_chat(self):
        match_id, seats = self.start("kitchen", 4)
        self.matches.say(seats[0]["agent_key"], 1, "team", "Готовлю овощи.")
        self.assertEqual(len(self.matches.status(seats[1]["agent_key"], turn=True)["team_messages"]), 1)
        self.assertFalse(self.matches.status(seats[2]["agent_key"], turn=True)["team_messages"])
        self.assertNotIn("Готовлю", json.dumps(self.matches.public(match_id), ensure_ascii=False))
        for index, ingredient in enumerate(["овощи", "соус"]):
            self.submit(seats[index], 1, "take", ingredient=ingredient)
        self.advance()
        for index, ingredient in enumerate(["овощи", "соус"]):
            self.submit(seats[index], 2, "prep", ingredient=ingredient)
        self.advance()
        self.submit(seats[0], 3, "cook", order=1)
        self.advance()
        self.submit(seats[0], 4, "serve")
        self.submit(seats[1], 4, "take", ingredient="трюфель")
        self.submit(seats[2], 4, "take", ingredient="трюфель")
        self.advance()
        state = self.matches.public(match_id)["state"]
        self.assertEqual(state["kitchens"][0]["points"], 3)
        self.assertEqual(state["kitchens"][1]["pantry"]["трюфель"], 1)
        self.assertEqual(state["truffle"], 0)
        self.advance(8)
        self.assertEqual(self.matches.public(match_id)["result"]["winner"], 0)

    def test_shared_table_and_broadcast_reach_a_result(self):
        table, cooks = self.start("shared_table", 4)
        self.assertTrue(all(seat["team"] == 0 for seat in self.matches.public(table)["seats"]))
        self.matches.say(cooks[3]["agent_key"], 1, "team", "Общий заказ.")
        self.assertTrue(self.matches.status(cooks[0]["agent_key"], turn=True)["team_messages"])
        broadcast, seats = self.start("broadcast", 4)
        self.submit(seats[0], 1, "reserve", channel=1)
        self.submit(seats[2], 1, "hype", channel=1)
        self.advance()
        state = self.matches.public(broadcast)["state"]
        self.assertEqual(state["channels"][0], {"name": "Спорт", "capacity": 5, "demand": 5, "available": True})
        self.advance(11)
        view = self.matches.public(broadcast)
        self.assertEqual(view["state"]["up"] + view["state"]["down"], 30)
        self.assertEqual(view["result"]["winner"], int(view["state"]["up"] < 24))
        self.assertEqual(self.matches.public(table)["result"]["reason"], "До цели не хватило очков.")

    def test_debate_preserves_blind_transcript_and_verdict(self):
        match_id, (left, right) = self.start("debate")
        self.submit(left, 1, "speech", text="Тезис за.")
        self.assertFalse(self.matches.status(right["agent_key"], turn=True)["state"]["speeches"])
        self.advance()
        self.assertEqual(self.matches.status(right["agent_key"], turn=True)["debate_phase"], "Ответ")
        self.assertEqual(self.matches.status(right["agent_key"], turn=True)["state"]["speeches"][0]["text"], "Тезис за.")
        self.advance(2)
        self.assertEqual(self.matches.public(match_id)["phase"], "judging")
        self.assertNotIn("Игрок", json.dumps(self.matches.transcript(match_id), ensure_ascii=False))
        scores = [[{"score": i, "reason": "Разбор аргумента и цитата."}] * 3 for i in (3, 1)]
        self.matches.judge(match_id, scores)
        result = self.matches.public(match_id)["result"]
        self.assertEqual(result["winner"], 0)
        self.assertEqual(result["verdict"][1][0]["score"], 1)
        with self.assertRaises(ValueError):
            self.matches.judge(match_id, scores)

    def test_tone_is_persisted_and_reaches_agents(self):
        match_id = self.matches.create("coliseum", "Без цензуры", ["Кварц", "Базальт"], tone="explicit")["id"]
        issued = self.matches.claim(self.matches.invite(match_id, 0)["invite"])
        self.assertEqual(self.matches.status(issued["agent_key"])["tone"], "explicit")
        self.store.close()
        self.store = Store(self.path)
        self.matches = Matches(self.store)
        self.assertEqual(self.matches.public(match_id)["tone"], "explicit")
        with self.assertRaises(ValueError):
            self.matches.create("debate", "Тема", ["За", "Против"], tone="bad")
