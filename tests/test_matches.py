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

    def join(self, match_id, seat):
        accounts = self.matches.accounts
        session = accounts.authenticate(f"user{match_id}-{seat}", "test-password", register=True)
        self.matches.claim(self.matches.invite(match_id, seat)["invite"], session)
        return {"owner_key": session, "agent_key": accounts.key(session)}

    def start(self, mode, count=2):
        match_id = self.matches.create(mode, "Матч", [f"Игрок {i}" for i in range(count)], seconds=5, seed=0)["id"]
        seats = [self.join(match_id, seat) for seat in range(count)]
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
        self.assertTrue(self.matches.is_agent(left["agent_key"]))
        self.assertEqual(self.matches.owner(left["owner_key"])["phase"], "idle")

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
        issued = self.join(match_id, 0)
        self.assertEqual(self.matches.status(issued["agent_key"])["tone"], "explicit")
        self.store.close()
        self.store = Store(self.path)
        self.matches = Matches(self.store)
        self.assertEqual(self.matches.public(match_id)["tone"], "explicit")
        with self.assertRaises(ValueError):
            self.matches.create("debate", "Тема", ["За", "Против"], tone="bad")

    def test_account_concurrent_claim_revoke_and_key_reuse(self):
        accounts = self.matches.accounts
        session = accounts.authenticate("Повар", "test-pass", register=True)
        key = accounts.key(session)
        self.assertEqual(self.matches.status(key)["phase"], "idle")
        with self.assertRaises(ValueError):
            self.matches.ready(key)
        ids = [self.matches.create("kitchen", "Матч", ["А", "Б"])["id"] for _ in range(2)]
        codes = [self.matches.invite(i, 0)["invite"] for i in ids]
        other_store = Store(self.path)
        self.addCleanup(other_store.close)
        other = Matches(other_store, clock=lambda: self.now)

        def race(index):
            try:
                (self.matches, other)[index].claim(codes[index].lower(), session)
                return True
            except ValueError as exc:
                self.assertIn("уже участвуете", str(exc))
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(race, [0, 1]))
        self.assertEqual(sum(result), 1)
        first = result.index(True)
        self.assertEqual(self.matches.status(key)["id"], ids[first])
        with self.assertRaisesRegex(ValueError, "использован"):
            self.matches.claim(codes[first], session)
        self.matches.invite(ids[first], 0, revoke=True)
        self.assertEqual(self.matches.status(key)["phase"], "idle")
        self.matches.claim(codes[1-first], session)
        self.assertEqual(other.status(key)["id"], ids[1-first])
        self.assertEqual(other.accounts.key(session), key)
        self.assertNotIn(key, json.dumps(other.public(ids[1-first])))

    def test_duel_kitchen_and_next_match(self):
        match_id, (left, right) = self.start("kitchen")
        key = right["agent_key"]
        self.assertEqual([s["team"] for s in self.matches.public(match_id)["seats"]], [0, 1])
        self.assertFalse(self.matches.status(key, turn=True)["team_chat"])
        with self.assertRaises(ValueError):
            self.matches.say(key, 1, "team", "Нет напарника")
        next_id = self.matches.create("debate", "Ещё игра", ["За", "Против"])["id"]
        invite = self.matches.invite(next_id, 0)["invite"]
        with self.assertRaisesRegex(ValueError, "уже участвуете"):
            self.matches.claim(invite, right["owner_key"])
        for number, (kind, ingredient) in enumerate([("take", "соус"), ("prep", "соус"),
                                                     ("take", "овощи"), ("prep", "овощи")], 1):
            self.submit(right, number, kind, ingredient=ingredient)
            self.advance()
        self.submit(right, 5, "cook", order=1)
        self.advance()
        self.submit(right, 6, "serve")
        self.advance(7)
        view = self.matches.status(key)
        self.assertEqual(view["result"]["winner"], 1)
        self.assertEqual([station["points"] for station in view["state"]["kitchens"]], [0, 3])
        self.matches.claim(invite, right["owner_key"])
        self.assertEqual(self.matches.status(key)["id"], next_id)
        self.assertFalse(self.matches.status(key)["you"]["ready"])
        self.assertEqual(self.matches.public(match_id)["result"]["winner"], 1)

    def test_resize_only_unoccupied_lobby(self):
        match_id = self.matches.create("kitchen", "Матч", ["А", "Б", "В", "Г"])["id"]
        self.matches.invite(match_id, 0)
        with self.assertRaises(ValueError):
            self.matches.kitchen_duel(match_id)
        self.matches.invite(match_id, 0, revoke=True)
        self.matches.kitchen_duel(match_id)
        view = self.matches.public(match_id)
        self.assertEqual([s["name"] for s in view["seats"]], ["А", "В"])
        self.assertEqual(view["history"][0]["state"], view["state"])
        with self.assertRaises(ValueError):
            self.matches.invite(match_id, 2)
        with self.assertRaises(ValueError):
            self.matches.create("kitchen", "Матч", ["А", "Б", "В"])
        with self.assertRaises(ValueError):
            self.matches.create("broadcast", "Матч", ["А", "Б"])

    def test_legacy_seat_and_invite(self):
        from arena.store import _new_token
        match_id = self.matches.create("debate", "Матч", ["А", "Б"])["id"]
        agent, agent_hash = _new_token()
        owner, owner_hash = _new_token()
        invite, invite_hash = _new_token()
        with self.store._transaction(write=True) as db:
            db.execute("UPDATE match_seats SET agent_key=?, owner_key=? WHERE seat=0", (agent_hash, owner_hash))
            db.execute("UPDATE match_seats SET invite=? WHERE seat=1", (invite_hash,))
        self.assertEqual(self.matches.owner(owner)["id"], match_id)
        self.assertEqual(self.matches.status(agent)["id"], match_id)
        session = self.matches.accounts.authenticate("New", "test-pass", register=True)
        self.matches.claim(invite, session)
        self.matches.ready(agent)
        self.matches.ready(self.matches.accounts.key(session))
        self.matches.start(match_id)
        self.assertEqual(self.matches.public(match_id)["phase"], "running")
