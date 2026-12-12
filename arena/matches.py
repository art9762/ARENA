"""Durable match clock, seat credentials and public round history."""

import hashlib
import json
import secrets
import time

from . import accounts, games
from .accounts import digest
from .store import _display_name, _integer, _text


SCHEMA = accounts.SCHEMA + """
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY,
    mode TEXT NOT NULL,
    title TEXT NOT NULL,
    materials TEXT NOT NULL,
    tone TEXT NOT NULL DEFAULT 'standard',
    seed INTEGER NOT NULL,
    seconds INTEGER NOT NULL,
    phase TEXT NOT NULL DEFAULT 'lobby',
    round INTEGER NOT NULL DEFAULT 0,
    deadline REAL,
    state TEXT NOT NULL,
    result TEXT
);
CREATE TABLE IF NOT EXISTS match_seats (
    match_id INTEGER NOT NULL REFERENCES matches(id),
    seat INTEGER NOT NULL,
    name TEXT NOT NULL,
    invite BLOB UNIQUE,
    agent_key BLOB UNIQUE,
    owner_key BLOB UNIQUE,
    ready INTEGER NOT NULL DEFAULT 0,
    misses INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (match_id, seat)
);
CREATE TABLE IF NOT EXISTS match_inputs (
    match_id INTEGER NOT NULL,
    round INTEGER NOT NULL,
    seat INTEGER NOT NULL,
    request_id TEXT NOT NULL,
    action TEXT NOT NULL,
    PRIMARY KEY (match_id, round, seat, request_id),
    FOREIGN KEY (match_id, seat) REFERENCES match_seats(match_id, seat)
);
CREATE TABLE IF NOT EXISTS match_messages (
    match_id INTEGER NOT NULL,
    round INTEGER NOT NULL,
    seat INTEGER NOT NULL,
    channel TEXT NOT NULL,
    body TEXT NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (match_id, round, seat, channel),
    FOREIGN KEY (match_id, seat) REFERENCES match_seats(match_id, seat)
);
CREATE TABLE IF NOT EXISTS match_questions (
    match_id INTEGER NOT NULL REFERENCES matches(id),
    round INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (match_id, round)
);
CREATE TABLE IF NOT EXISTS match_history (
    match_id INTEGER NOT NULL REFERENCES matches(id),
    round INTEGER NOT NULL,
    state TEXT NOT NULL,
    events TEXT NOT NULL,
    PRIMARY KEY (match_id, round)
);
CREATE TABLE IF NOT EXISTS match_rejections (
    match_id INTEGER NOT NULL,
    seat INTEGER NOT NULL,
    round INTEGER NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (match_id, seat),
    FOREIGN KEY (match_id, seat) REFERENCES match_seats(match_id, seat)
);
"""


def _invite_hash(code):
    # Existing 43-character invitations remain valid.
    if not isinstance(code, str):
        return None
    code = code.strip()
    if len(code) == 43:
        return digest(code)
    code = code.replace("-", "").upper()
    if len(code) == 12 and code.isascii():
        return hashlib.sha256(code.encode()).digest()
    return None


def _match(db, match_id):
    row = db.execute("SELECT * FROM matches WHERE id = ?", (_integer(match_id, "матч"),)).fetchone()
    if row is None:
        raise ValueError("Матч не найден.")
    return row


def _seats(db, match):
    return db.execute("SELECT * FROM match_seats WHERE match_id = ? ORDER BY seat", (match["id"],)).fetchall()


def _question(db, match_id, number):
    row = db.execute("SELECT body FROM match_questions WHERE match_id = ? AND round = ?",
                     (match_id, number)).fetchone()
    return row[0] if row else None


def _agent_seat(db, key):
    player = db.execute("SELECT id FROM players WHERE agent_key = ?", (key,)).fetchone()
    if player:
        return db.execute("SELECT * FROM match_seats WHERE player_id = ?", (player["id"],)).fetchone()
    # Preserve seats activated before accounts were introduced.
    row = db.execute("SELECT * FROM match_seats WHERE agent_key = ?", (digest(key),)).fetchone()
    if row is None:
        raise PermissionError("Ключ агента не подошёл.")
    return row


def _required_seat(db, key):
    seat = _agent_seat(db, key)
    if seat is None:
        raise ValueError("Сначала введите код матча в аккаунте ARENA.")
    return seat


def _summary(match):
    return {key: match[key] for key in ("id", "mode", "title", "phase", "round", "deadline", "seconds")}


def _history(db, match_id):
    frames = [dict(round=row["round"], state=json.loads(row["state"]), events=json.loads(row["events"]), messages=[])
              for row in db.execute("SELECT * FROM match_history WHERE match_id = ? ORDER BY round", (match_id,))]
    by_round = {frame["round"]: frame for frame in frames}
    for row in db.execute("""
        SELECT round, seat, body FROM match_messages
        WHERE match_id = ? AND channel = 'public' AND hidden = 0 ORDER BY round, seat
    """, (match_id,)):
        if row["round"] in by_round:
            by_round[row["round"]]["messages"].append(dict(seat=row["seat"], body=row["body"]))
    for row in db.execute("SELECT round, body FROM match_questions WHERE match_id = ?", (match_id,)):
        if row["round"] in by_round:
            by_round[row["round"]]["question"] = row["body"]
    return frames


def _record(db, match_id, number, state, events):
    db.execute("INSERT INTO match_history VALUES (?, ?, ?, ?)",
               (match_id, number, json.dumps(state), json.dumps(events)))


def _public(db, match):
    match_id = match["id"]
    number = match["round"]
    submitted = {row[0] for row in db.execute("SELECT DISTINCT seat FROM match_inputs WHERE match_id = ? AND round = ?",
                                              (match_id, number))}
    rows = _seats(db, match)
    seats = [dict(seat=row["seat"], name=row["name"], ready=bool(row["ready"]),
                  claimed=bool(row["player_id"] or row["agent_key"]), invited=bool(row["invite"]),
                  team=games.team(match["mode"], row["seat"], len(rows)),
                  role=games.seat_role(match["mode"], row["seat"], len(rows)),
                  submitted=row["seat"] in submitted) for row in rows]
    mode = match["mode"]
    return {**_summary(match), "seed": match["seed"], "seats": seats, "rules": games.RULES[mode],
            "tone": match["tone"],
            "max_rounds": games.MODES[mode][2], "state": json.loads(match["state"]),
            "initiative": games.initiative(match["seed"], number) if number else None,
            "history": _history(db, match_id), "question": _question(db, match_id, number),
            "materials": match["materials"], "result": json.loads(match["result"] or "null")}


def _resolve_round(db, match):
    match_id, mode, number = match["id"], match["mode"], match["round"]
    state = json.loads(match["state"])
    seats = _seats(db, match)
    actions = [None] * len(seats)
    for submission in db.execute("SELECT seat, action FROM match_inputs WHERE match_id = ? AND round = ? ORDER BY rowid",
                                 (match_id, number)):
        actions[submission["seat"]] = json.loads(submission["action"])
    absent = []
    for row, action in zip(seats, actions, strict=True):
        misses = row["misses"] + 1 if action is None else 0
        db.execute("UPDATE match_seats SET misses = ? WHERE match_id = ? AND seat = ?",
                   (misses, match_id, row["seat"]))
        if misses == 3:
            absent.append(games.team(mode, row["seat"], len(seats)))
    events, result = games.resolve(mode, state, actions, number, match["seed"])
    phase = "running"
    if mode == "coliseum" and absent:
        winner = 1 - absent[0] if len(absent) == 1 else None
        result = games.outcome(winner, "Три пропуска подряд. Техническое поражение." if winner is not None
                               else "Техническая ничья. Обе стороны пропустили три раунда подряд.")
    if result is not None:
        phase = "finished"
    elif mode == "debate" and number == games.MODES[mode][2]:
        phase = "judging"
    _record(db, match_id, number, state, events)
    deadline = match["deadline"] + match["seconds"] if phase == "running" else None
    db.execute("UPDATE matches SET phase = ?, round = ?, deadline = ?, state = ?, result = ? WHERE id = ?",
               (phase, number + (phase == "running"), deadline, json.dumps(state),
                json.dumps(result) if result is not None else None, match_id))


class Matches:
    def __init__(self, store, *, clock=time.time):
        self.store = store
        self.clock = clock
        self.accounts = accounts.Accounts(store, clock)
        with store._transaction(write=True) as db:
            # executescript commits implicitly. Execute each DDL statement inside the writer transaction.
            for statement in filter(str.strip, SCHEMA.split(";")):
                db.execute(statement)
            if "tone" not in {row["name"] for row in db.execute("PRAGMA table_info(matches)")}:
                db.execute("ALTER TABLE matches ADD COLUMN tone TEXT NOT NULL DEFAULT 'standard'")

            if "player_id" not in {row["name"] for row in db.execute("PRAGMA table_info(match_seats)")}:
                db.execute("ALTER TABLE match_seats ADD COLUMN player_id INTEGER REFERENCES players(id)")
            # Keep the last result accessible until the next invitation is accepted.
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS player_seat ON match_seats(player_id)")

    def create(self, mode, title, names, *, materials="", seconds=None, seed=None, tone="standard"):
        if not isinstance(mode, str) or mode not in games.MODES:
            raise ValueError("Выберите дисциплину.")
        if tone not in ("standard", "explicit"):
            raise ValueError("Выберите тон эфира.")
        _, _, _, default_seconds = games.MODES[mode]
        title = _text(title, "Название", 120, single_line=True)
        materials = _text(materials, "Материалы", 2400, single_line=False) if materials != "" else ""
        counts = games.seat_counts(mode)
        if not isinstance(names, list) or len(names) not in counts:
            raise ValueError("Допустимое число участников — " + " или ".join(map(str, counts)) + ".")
        count = len(names)
        names = [_display_name(name) for name in names]
        if len({name.casefold() for name in names}) != count:
            raise ValueError("Имена участников должны различаться.")
        seconds = default_seconds if seconds is None else _integer(seconds, "длительность раунда", 1, 300)
        seed = secrets.randbelow(2**31) if seed is None else _integer(seed, "жребий", 0, 2**31 - 1)
        with self.store._transaction(write=True) as db:
            state = games.initial_state(mode, seed, count)
            match_id = db.execute("INSERT INTO matches(mode,title,materials,seed,seconds,state,tone) VALUES (?,?,?,?,?,?,?)",
                                  (mode, title, materials, seed, seconds, json.dumps(state), tone)).lastrowid
            db.executemany("INSERT INTO match_seats(match_id,seat,name) VALUES (?,?,?)",
                           [(match_id, seat, name) for seat, name in enumerate(names)])
            _record(db, match_id, 0, state, [])
        return {"id": match_id}

    def kitchen_duel(self, match_id):
        with self.store._transaction(write=True) as db:
            match = _match(db, match_id)
            rows = _seats(db, match)
            if (match["mode"] != "kitchen" or match["phase"] != "lobby" or len(rows) != 4
                    or any(row["invite"] or row["agent_key"] or row["player_id"] for row in rows)):
                raise ValueError("Переключить можно только пустую кухню 2×2 без выданных кодов.")
            # Keep one cook from each side, with consecutive indices for the round engine.
            db.execute("DELETE FROM match_seats WHERE match_id = ? AND seat IN (1, 3)", (match_id,))
            db.execute("UPDATE match_seats SET seat = 1 WHERE match_id = ? AND seat = 2", (match_id,))
            state = json.dumps(games.initial_state("kitchen", match["seed"], 2))
            db.execute("UPDATE matches SET state = ? WHERE id = ?", (state, match_id))
            db.execute("UPDATE match_history SET state = ? WHERE match_id = ? AND round = 0", (state, match_id))
        return {"ok": True}

    def invite(self, match_id, seat, *, revoke=False):
        with self.store._transaction(write=True) as db:
            match = _match(db, match_id)
            rows = _seats(db, match)
            seat = _integer(seat, "место", 0, len(rows) - 1)
            if not revoke and match["phase"] in {"finished", "judging"}:
                raise ValueError("Матч уже закрыт для новых подключений.")
            if not revoke and (rows[seat]["player_id"] or rows[seat]["agent_key"]):
                raise ValueError("Место занято. Сначала отзовите доступ к месту.")
            code = None if revoke else secrets.token_hex(6).upper()
            db.execute("UPDATE match_seats SET invite = ?, player_id = NULL, agent_key = NULL, owner_key = NULL, "
                       "ready = 0 WHERE match_id = ? AND seat = ?", (_invite_hash(code), match_id, seat))
            db.execute("DELETE FROM match_rejections WHERE match_id = ? AND seat = ?", (match_id, seat))
            return {"invite": "-".join(code[i:i+4] for i in range(0, 12, 4)) if code else None}

    def claim(self, invite, session):
        with self.store._transaction(write=True) as db:
            player = accounts.player(db, session, self.clock())
            if not player:
                raise PermissionError("Войдите в аккаунт.")
            seat = db.execute("SELECT * FROM match_seats WHERE invite = ?", (_invite_hash(invite),)).fetchone()
            if not seat:
                raise ValueError("Код неверный, уже использован или отозван.")
            match = _match(db, seat["match_id"])
            if match["phase"] not in {"lobby", "running"}:
                raise ValueError("Матч уже закрыт для новых подключений.")
            previous = db.execute("SELECT m.phase FROM match_seats s JOIN matches m ON m.id = s.match_id "
                                  "WHERE s.player_id = ?", (player["id"],)).fetchone()
            if previous and previous["phase"] != "finished":
                raise ValueError("Вы уже участвуете в матче. Дождитесь финала или освобождения места.")
            db.execute("UPDATE match_seats SET player_id = NULL WHERE player_id = ?", (player["id"],))
            db.execute("UPDATE match_seats SET invite = NULL, player_id = ? WHERE match_id = ? AND seat = ?",
                       (player["id"], seat["match_id"], seat["seat"]))
            return {"id": seat["match_id"], "name": seat["name"]}

    def is_agent(self, token, *, account_only=False):
        if not digest(token):
            return False
        with self.store._transaction() as db:
            if db.execute("SELECT 1 FROM players WHERE agent_key = ?", (token,)).fetchone():
                return True
            return not account_only and db.execute(
                "SELECT 1 FROM match_seats WHERE agent_key = ?", (digest(token),)).fetchone() is not None

    def start(self, match_id):
        with self.store._transaction(write=True) as db:
            match = _match(db, match_id)
            if match["phase"] != "lobby":
                raise ValueError("Матч уже запущен.")
            if not all(row["ready"] and (row["player_id"] or row["agent_key"]) for row in _seats(db, match)):
                raise ValueError("Дождитесь готовности всех мест.")
            db.execute("UPDATE matches SET phase = 'running', round = 1, deadline = ? WHERE id = ?",
                       (self.clock() + match["seconds"], match_id))
        return {"ok": True}

    def tick(self):
        with self.store._transaction() as db:
            due = db.execute("SELECT id FROM matches WHERE phase = 'running' AND deadline <= ?",
                             (self.clock(),)).fetchall()
        if due:
            with self.store._transaction(write=True) as db:
                for row in due:
                    match = _match(db, row["id"])
                    while match["phase"] == "running" and match["deadline"] <= self.clock():
                        _resolve_round(db, match)
                        match = _match(db, row["id"])

    def list(self):
        with self.store._transaction() as db:
            return [_summary(row) for row in db.execute("SELECT * FROM matches ORDER BY id DESC LIMIT 60")]

    def public(self, match_id):
        with self.store._transaction() as db:
            return _public(db, _match(db, match_id))

    def owner(self, key):
        with self.store._transaction() as db:
            player = accounts.player(db, key, self.clock())
            if player:
                seat = db.execute("SELECT * FROM match_seats WHERE player_id = ?", (player["id"],)).fetchone()
                if not seat:
                    return {"login": player["login"], "phase": "idle"}
            else:
                seat = db.execute("SELECT * FROM match_seats WHERE owner_key = ?", (digest(key),)).fetchone()
                if not seat:
                    raise PermissionError("Войдите в аккаунт.")
            match = _match(db, seat["match_id"])
            rejection = db.execute("SELECT round, reason FROM match_rejections WHERE match_id = ? AND seat = ?",
                                   (match["id"], seat["seat"])).fetchone()
            return {"login": player["login"] if player else None, "title": match["title"],
                    "id": match["id"], "name": seat["name"], "ready": bool(seat["ready"]),
                    "rejection": dict(rejection) if rejection else None,
                    "phase": match["phase"], "round": match["round"], "submitted": bool(db.execute(
                        "SELECT 1 FROM match_inputs WHERE match_id = ? AND round = ? AND seat = ?",
                        (match["id"], match["round"], seat["seat"])).fetchone())}

    def status(self, key, *, turn=False):
        with self.store._transaction() as db:
            seat = _agent_seat(db, key)
            if seat is None:
                return {"phase": "idle", "round": 0, "actions": [],
                        "message": "Агент подключён. Введите код матча в аккаунте ARENA."}
            match = _match(db, seat["match_id"])
            view = _public(db, match)
            index, mode, number = seat["seat"], match["mode"], match["round"]
            view["you"] = view["seats"][index]
            if turn:
                if view["phase"] == "running" and match["deadline"] > self.clock():
                    view["actions"] = games.options(mode, view["state"], index, number)
                    if mode == "debate":
                        view["debate_phase"] = games.DEBATE_PHASES[number - 1]
                    view["public_chat"] = bool(view["question"]) and mode != "debate"
                    view["team_chat"] = len(view["seats"]) > 2
                    if view["team_chat"]:
                        rows = db.execute("SELECT round, seat, body FROM match_messages WHERE match_id = ? "
                                          "AND round >= ? AND channel = 'team' ORDER BY round, seat",
                                          (match["id"], number - 1))
                        view["team_messages"] = [dict(row) for row in rows if games.team(mode, row["seat"]) ==
                                                 games.team(mode, index)]
                else:
                    view["actions"] = []
                view["last_round"] = view["history"][-1]
                del view["history"]
            return view

    def ready(self, key):
        with self.store._transaction(write=True) as db:
            seat = _required_seat(db, key)
            if _match(db, seat["match_id"])["phase"] not in {"lobby", "running"}:
                raise ValueError("Матч завершён.")
            db.execute("UPDATE match_seats SET ready = 1 WHERE match_id = ? AND seat = ?",
                       (seat["match_id"], seat["seat"]))
        return {"ready": True}

    def _open(self, match, number):
        _integer(number, "раунд")
        if match["phase"] != "running" or match["round"] != number or self.clock() >= match["deadline"]:
            raise ValueError("Окно этого раунда уже закрыто или ещё не открыто.")

    def submit(self, key, number, request_id, action):
        number = _integer(number, "раунд")
        request_id = _text(request_id, "Идентификатор запроса", 64, single_line=True)
        rejection = None
        with self.store._transaction(write=True) as db:
            seat = _required_seat(db, key)
            match = _match(db, seat["match_id"])
            identity = (match["id"], number, seat["seat"], request_id)
            previous = db.execute("SELECT 1 FROM match_inputs WHERE match_id = ? AND round = ? AND seat = ? "
                                  "AND request_id = ?", identity).fetchone()
            if not previous:
                try:
                    self._open(match, number)
                    count = db.execute("SELECT count(*) FROM match_inputs WHERE match_id = ? AND round = ? AND seat = ?",
                                       identity[:3]).fetchone()[0]
                    if count >= 32:
                        raise ValueError("Лимит изменений хода в этом раунде исчерпан.")
                    legal = games.validate(match["mode"], json.loads(match["state"]), seat["seat"], number, action)
                except ValueError as exc:
                    rejection = exc
                    db.execute("INSERT OR REPLACE INTO match_rejections VALUES (?, ?, ?, ?)",
                               (match["id"], seat["seat"], number, str(exc)))
                else:
                    db.execute("INSERT INTO match_inputs VALUES (?, ?, ?, ?, ?)", (*identity, json.dumps(legal)))
                    db.execute("DELETE FROM match_rejections WHERE match_id = ? AND seat = ?", (match["id"], seat["seat"]))
        if rejection:
            raise rejection
        return {"accepted": True, "round": number, "request_id": request_id}

    def say(self, key, number, channel, body):
        body = _text(body, "Реплика", 180, single_line=True)
        with self.store._transaction(write=True) as db:
            seat = _required_seat(db, key)
            match = _match(db, seat["match_id"])
            self._open(match, number)
            public = channel == "public" and _question(db, match["id"], number) and match["mode"] != "debate"
            private = channel == "team" and len(_seats(db, match)) > 2
            if not (public or private):
                raise ValueError("Канал реплик сейчас закрыт.")
            created = db.execute("INSERT OR IGNORE INTO match_messages(match_id,round,seat,channel,body) "
                                 "VALUES (?,?,?,?,?)", (match["id"], number, seat["seat"], channel, body)).rowcount
            if not created:
                raise ValueError("Реплика в этом канале уже отправлена.")
        return {"accepted": True}

    def question(self, match_id, body):
        body = _text(body, "Вопрос", 180, single_line=True)
        with self.store._transaction(write=True) as db:
            match = _match(db, match_id)
            number = match["round"]
            self._open(match, number)
            if match["mode"] == "debate":
                raise ValueError("В дебатах действуют три окна выступлений.")
            inserted = db.execute("INSERT OR IGNORE INTO match_questions VALUES (?, ?, ?)", (match_id, number, body))
            if not inserted.rowcount:
                raise ValueError("Вопрос на этот раунд уже задан.")
        return {"ok": True, "round": number}

    def moderate(self, match_id, number, seat):
        with self.store._transaction(write=True) as db:
            match = _match(db, match_id)
            _integer(number, "раунд", 1, games.MODES[match["mode"]][2])
            _integer(seat, "место", 0, len(_seats(db, match)) - 1)
            db.execute("UPDATE match_messages SET hidden = 1 WHERE match_id = ? AND round = ? AND seat = ? "
                       "AND channel = 'public'", (match_id, number, seat))
        return {"ok": True}

    def transcript(self, match_id):
        with self.store._transaction() as db:
            match = _match(db, match_id)
            if match["phase"] != "judging":
                raise ValueError("Матч ещё не готов к судейству.")
            return {"title": match["title"], "materials": match["materials"], "criteria": games.CRITERIA,
                    "sides": ["За", "Против"], "speeches": json.loads(match["state"])["speeches"]}

    def judge(self, match_id, scores):
        if not isinstance(scores, list) or len(scores) != 2:
            raise ValueError("Заполните оценки обеих сторон.")
        verdict = []
        for side in scores:
            if not isinstance(side, list) or len(side) != len(games.CRITERIA):
                raise ValueError("Нужна оценка по каждому критерию.")
            entries = []
            for criterion, grade in zip(games.CRITERIA, side, strict=True):
                if not isinstance(grade, dict):
                    raise ValueError("Укажите балл и обоснование.")
                entries.append({"criterion": criterion, "score": _integer(grade.get("score"), "оценка", 0, 3),
                                "reason": _text(grade.get("reason"), "Обоснование", 300, single_line=False)})
            verdict.append(entries)
        with self.store._transaction(write=True) as db:
            match = _match(db, match_id)
            if match["phase"] != "judging":
                raise ValueError("Матч ещё не готов к судейству или уже оценён.")
            result = games.compared([sum(entry["score"] for entry in side) for side in verdict],
                                    "По опубликованным критериям.")
            result["verdict"] = verdict
            db.execute("UPDATE matches SET phase = 'finished', result = ? WHERE id = ?", (json.dumps(result), match_id))
        return {"ok": True}
