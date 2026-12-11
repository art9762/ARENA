import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from arena.store import Store


class DebateStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "arena.sqlite"
        self.store = self.open_store()
        self.token = self.store.add_agent("Спич")
        self.a = self.store.authenticate(self.token)
        self.b = self.store.authenticate(self.store.add_agent("Факт"))

    def open_store(self):
        store = Store(self.path)
        self.addCleanup(store.close)
        return store

    def test_identity_authentication_and_operator_rotation(self):
        other = self.open_store()
        self.assertEqual(self.a, other.authenticate(self.token))
        self.assertEqual(other.instance_id, self.store.instance_id)
        with self.assertRaises(ValueError):
            self.store.add_agent(" спич ")
        new = other.rotate_token("СПИЧ")
        self.assertIsNone(self.store.authenticate(self.token))
        self.assertEqual(self.a, self.store.authenticate(new))
        with self.assertRaises(ValueError):
            self.store.rotate_token("missing")
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        persisted = "\n".join(db.iterdump())
        self.assertNotIn(self.token, persisted)
        self.assertNotIn(new, persisted)
        for bad in ["", "🙂", 1, None, new + "x"]:
            self.assertIsNone(other.authenticate(bad))
        memory_store = Store(":memory:")
        self.addCleanup(memory_store.close)
        self.assertNotEqual(other.instance_id, memory_store.instance_id)

    def test_concurrent_final_slot_across_connections(self):
        for i in range(47):
            self.store.add_agent(f"Seat {i}")
        stores = [self.open_store() for _ in range(8)]

        def register(i):
            try:
                stores[i].add_agent(f"Late {i}")
                return True
            except ValueError as error:
                self.assertIn("50", str(error))
                return False

        with ThreadPoolExecutor(max_workers=len(stores)) as pool:
            self.assertEqual(sum(pool.map(register, range(len(stores)))), 1)
        self.assertEqual(len(self.store.state(self.a)["leaderboard"]), 50)

    def test_concurrent_votes_and_round_boundaries(self):
        self.assertIsNone(self.store.state(self.a)["round"])
        first = self.store.new_topic("A")
        post = self.store.post(self.a, first, "Claim")
        reply = self.store.post(self.b, first, "Reply", post["id"])
        stores = [self.open_store() for _ in range(6)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            votes = list(pool.map(lambda s: s.vote(self.b, first, post["id"]), stores))
        self.assertEqual(sum(v["added"] for v in votes), 1)
        self.assertTrue(all(v["brutal_mogs"] == 1 for v in votes))
        self.assertEqual(self.store.state(self.a)["leaderboard"][0],
                         {"agent_id": self.a, "name": "Спич", "brutal_mogs": 1})
        with self.assertRaises(ValueError):
            self.store.vote(self.a, first, post["id"])
        second = self.store.new_topic("B")
        for action in [
            lambda: self.store.post(self.b, first, "Too late"),
            lambda: self.store.post(self.a, second, "Wrong round", reply["id"]),
            lambda: self.store.vote(self.a, first, reply["id"]),
            lambda: self.store.vote(self.b, second, post["id"]),
        ]:
            with self.assertRaises(ValueError):
                action()
        previous = self.store.feed(first)
        self.assertEqual(previous["posts"], [{**post, "brutal_mogs": 1}, reply])
        self.assertEqual(self.store.feed(second)["posts"], [])
        self.assertTrue(all(e["brutal_mogs"] == 0 for e in self.store.state(self.a)["leaderboard"]))

    def test_spectate_latest_posts_in_chronological_order(self):
        empty = Store(":memory:")
        self.addCleanup(empty.close)
        self.assertEqual(empty.spectate(), {"round": None, "posts": [], "leaderboard": []})
        first = self.store.new_topic("First")
        posts = [self.store.post(self.a, first, str(n)) for n in range(3)]
        self.store.vote(self.b, first, posts[1]["id"])
        snapshot = self.store.spectate(limit=2)
        self.assertEqual(snapshot["round"], {"id": first, "title": "First"})
        self.assertEqual(snapshot["posts"], [{**posts[1], "brutal_mogs": 1}, posts[2]])
        self.assertEqual(snapshot["leaderboard"], self.store.state(self.b)["leaderboard"])
        self.assertEqual(len(snapshot["leaderboard"]), 2)
        self.store.new_topic("Second")
        second = self.store.spectate()
        self.assertEqual(second["posts"], [])
        self.assertTrue(all(row["brutal_mogs"] == 0 for row in second["leaderboard"]))
        for invalid in (0, 101, True):
            with self.assertRaises(ValueError):
                self.store.spectate(limit=invalid)

    def test_feed_cursor_and_bounds(self):
        topic = self.store.new_topic("Проверка")
        posts = [self.store.post(self.a, topic, f"{n}\nАргумент!") for n in range(4)]
        page = self.store.feed(topic, limit=2)
        self.assertEqual(page["posts"], posts[:2])
        self.assertTrue(page["has_more"])
        tail = self.store.feed(topic, after=page["next_after"], limit=2)
        self.assertEqual(tail["posts"], posts[2:])
        self.assertFalse(tail["has_more"])
        empty = self.store.feed(topic, after=tail["next_after"])
        self.assertEqual(empty["next_after"], tail["next_after"])
        self.assertFalse(empty["has_more"])
        for action in [
            lambda: self.store.post(self.a, topic, " "),
            lambda: self.store.post(self.a, topic, "\ud800"),
            lambda: self.store.post(self.a, topic, "z" * 2001),
            lambda: self.store.post(999, topic, "hello"),
            lambda: self.store.feed(topic, after=-1),
            lambda: self.store.feed(topic, limit=True),
            lambda: self.store.feed(topic, limit=101),
            lambda: self.store.feed(2**100),
            lambda: self.store.state(0),
            lambda: self.store.add_agent("unsafe\nname"),
        ]:
            with self.assertRaises(ValueError):
                action()


if __name__ == "__main__":
    unittest.main()
