"""Rules for the match disciplines. Actions only affect game state."""

from itertools import product

from .store import _integer, _text


MODES = {
    "coliseum": ("Колизей", 2, 10, 40),
    "kitchen": ("Кухня", 4, 12, 45),
    "shared_table": ("Общий стол", 4, 12, 45),
    "debate": ("Дебаты", 2, 3, 60),
    "broadcast": ("Эфир", 4, 10, 40),
}
DEBATE_PHASES = ("Тезис", "Ответ", "Финал")
CRITERIA = ("Аргументация", "Ответ по существу", "Опора на материалы")
CHANNELS = ("Спорт", "Кино", "Новости")
RECIPES = {
    "pasta": ("Паста", ("лапша", "соус"), 2),
    "soup": ("Суп", ("овощи", "соус"), 1),
    "truffle": ("Паста с трюфелем", ("лапша", "соус", "трюфель"), 2),
}

RULES = {
    "coliseum": "Шаг на свободную соседнюю клетку. Удар за 2 энергии наносит 2 урона соседу после шагов. "
                "Блок за 1 энергию погашает урон. Передышка возвращает 2 энергии до 4. "
                "Очки за центр в раундах 4, 7, 10 при шаге, ударе или передышке. "
                "Нокаут завершает матч, иначе сравниваются очки контроля и здоровье.",
    "kitchen": "Формат 1×1 или 2×2. За раунд каждый повар делает одно действие. Возьмите и подготовьте компоненты, "
               "сварите блюдо и подайте его до срока. Побеждают очки, затем число заказов. "
               "В 4-м раунде у кухонь одна общая порция трюфеля.",
    "shared_table": "Четыре повара работают в одной кухне. Возьмите и подготовьте компоненты, "
                     "сварите блюдо и подайте его до срока. Цель всей бригады — 8 очков.",
    "debate": "Три окна: тезис, ответ на тезис соперника, финал. На каждое до 900 символов. "
              "Тексты раскрываются одновременно. Судья оценивает обезличенную стенограмму: "
              "аргументация, ответ по существу и опора на материалы, от 0 до 3 баллов за каждый критерий.",
    "broadcast": "Симуляция стриминга. Редакция перебрасывает 1 базовую ёмкость между каналами или разово "
                 "добавляет 2 резерва. Шторм повышает спрос на 2 карточкой на раунд. "
                 "Каналы 1–3: Спорт, Кино, Новости. Базовый спрос на ход дан в base_demand. "
                 "Канал доступен, когда ёмкость покрывает спрос. Редакции нужны 24 из 30 доступных состояний.",
}


def seat_counts(mode):
    return (2, 4) if mode == "kitchen" else (MODES[mode][1],)


def team(mode, seat, count=None):
    if mode == "shared_table":
        return 0
    return seat if (count or MODES[mode][1]) == 2 else seat // 2


def seat_role(mode, seat, count=None):
    labels = {
        "coliseum": ("Красный", "Синий"),
        "kitchen": ("Красная кухня", "Синяя кухня"),
        "shared_table": ("Общий стол",),
        "debate": ("За", "Против"),
        "broadcast": ("Редакция", "Шторм"),
    }
    return labels[mode][team(mode, seat, count)]


def initial_state(mode, seed, count=None):
    if mode == "coliseum":
        return {"fighters": [dict(x=x, y=3, hp=6, energy=3, points=0) for x in (1, 5)]}
    if mode in {"kitchen", "shared_table"}:
        orders = [
            dict(id=1, recipe="soup", opens=1, due=7, points=3),
            dict(id=2, recipe="pasta", opens=1, due=9, points=4),
            dict(id=3, recipe="truffle", opens=4, due=12, points=6),
            dict(id=4, recipe="soup", opens=6, due=12, points=3),
        ]
        return {"cooks": count or MODES[mode][1], "orders": orders, "truffle": 1, "recipes": {
            key: dict(name=name, ingredients=ingredients, duration=duration)
            for key, (name, ingredients, duration) in RECIPES.items()
        }, "kitchens": [
            dict(pantry={}, prepared={}, stove=None, served=[], points=0)
            for _ in range(1 if mode == "shared_table" else 2)
        ]}
    if mode == "debate":
        return {"speeches": []}
    return {"base_capacity": [3, 3, 3], "reserves": [3, 3], "cards": [3, 3],
            "base_demand": demand(seed, 1), "channels": [], "up": 0, "down": 0}


def demand(seed, round_number):
    return [2 + (seed // 7 ** i + round_number * (i + 1) + round_number // 3) % 3
            for i in range(len(CHANNELS))]


def initiative(seed, round_number):
    return (seed + round_number - 1) % 2


def adjacent(first, second):
    return abs(first["x"] - second["x"]) + abs(first["y"] - second["y"]) == 1


def options(mode, state, seat, round_number):
    if mode == "coliseum":
        fighters = state["fighters"]
        fighter = fighters[seat]
        moves = [{"kind": "step", "x": x, "y": y} for x, y in product(range(1, 6), repeat=2)
                 if adjacent(fighter, {"x": x, "y": y})
                 and (x, y) != (fighters[1 - seat]["x"], fighters[1 - seat]["y"])]
        moves.append({"kind": "rest"})
        if fighter["energy"] >= 1:
            moves.append({"kind": "block"})
        if fighter["energy"] >= 2:
            moves.append({"kind": "strike"})
        return moves
    if mode in {"kitchen", "shared_table"}:
        kitchen = state["kitchens"][team(mode, seat, state.get("cooks"))]
        moves = [{"kind": "take", "ingredient": name} for name in ("лапша", "соус", "овощи")]
        if round_number == 4 and state["truffle"]:
            moves.append({"kind": "take", "ingredient": "трюфель"})
        moves += [{"kind": "prep", "ingredient": name} for name, count in kitchen["pantry"].items() if count]
        stove = kitchen["stove"]
        active = [order for order in state["orders"] if order["opens"] <= round_number <= order["due"]
                  and order["id"] not in kitchen["served"]]
        if stove is None:
            moves += [{"kind": "cook", "order": order["id"]} for order in active
                      if all(kitchen["prepared"].get(name, 0) for name in RECIPES[order["recipe"]][1])]
        elif round_number >= stove["ready"] and any(order["id"] == stove["order"] for order in active):
            moves.append({"kind": "serve"})
        return [*moves, {"kind": "wait"}]
    if mode == "debate":
        return [{"kind": "speech", "text": "До 900 символов"}]
    if seat < 2:
        moves = [{"kind": "redirect", "source": source, "target": target}
                 for source, target in product(range(1, 4), repeat=2)
                 if source != target and state["base_capacity"][source - 1] > 0]
        if state["reserves"][seat]:
            moves += [{"kind": "reserve", "channel": channel} for channel in range(1, 4)]
    else:
        moves = [{"kind": "hype", "channel": channel} for channel in range(1, 4)] if state["cards"][seat - 2] else []
    return [*moves, {"kind": "wait"}]


def validate(mode, state, seat, round_number, action):
    if not isinstance(action, dict):
        raise ValueError("Ход должен быть объектом.")
    if mode == "debate" and action.get("kind") == "speech" and set(action) == {"kind", "text"}:
        return {"kind": "speech", "text": _text(action["text"], "Реплика", 900, single_line=False)}
    if mode != "debate":
        for key in ("x", "y", "source", "target", "channel", "order"):
            if key in action:
                _integer(action[key], key, 1, 5)
        if action in options(mode, state, seat, round_number):
            return action
    raise ValueError("Этот ход сейчас недоступен. Проверьте список действий.")


def outcome(winner, reason):
    return {"winner": winner, "reason": reason}


def compared(scores, reason):
    if scores[0] == scores[1]:
        return outcome(None, "Ничья. " + reason)
    return outcome(int(scores[1] > scores[0]), reason)


def coliseum(state, actions, number, seed, events):
    fighters = state["fighters"]
    for seat in (initiative(seed, number), 1 - initiative(seed, number)):
        action = actions[seat]
        if action is None or action["kind"] != "step":
            continue
        x, y = action["x"], action["y"]
        if (x, y) == (fighters[1 - seat]["x"], fighters[1 - seat]["y"]):
            events.append([seat, f"Не занял ({x}, {y}): соперник пришёл первым."])
        else:
            fighters[seat].update(x=x, y=y)
            events.append([seat, f"Шаг в ({x}, {y})."])
    neighbors = adjacent(*fighters)
    for seat, action in enumerate(actions):
        if action is None:
            continue
        fighter, rival = fighters[seat], fighters[1 - seat]
        match action["kind"]:
            case "strike":
                fighter["energy"] -= 2
                if not neighbors:
                    events.append([seat, "Промах. Соперник вне досягаемости."])
                elif (actions[1 - seat] or {}).get("kind") == "block":
                    events.append([seat, "Соперник заблокировал удар."])
                else:
                    rival["hp"] = max(0, rival["hp"] - 2)
                    events.append([seat, "Удар попал. Соперник потерял 2 здоровья."])
            case "block":
                fighter["energy"] -= 1
                events.append([seat, "Поставил блок."])
            case "rest":
                restored = min(2, 4 - fighter["energy"])
                fighter["energy"] += restored
                events.append([seat, f"Передышка. Восстановлено энергии: {restored}."])
    knocked_out = [seat for seat, fighter in enumerate(fighters) if not fighter["hp"]]
    if knocked_out:
        return outcome(1 - knocked_out[0] if len(knocked_out) == 1 else None,
                       "Нокаут." if len(knocked_out) == 1 else "Одновременный нокаут.")
    if number in (4, 7, 10):
        for seat, fighter in enumerate(fighters):
            kind = (actions[seat] or {}).get("kind")
            if (fighter["x"], fighter["y"]) == (3, 3) and kind in {"step", "strike", "rest"}:
                fighter["points"] += 1
                events.append([seat, "Взял очко за центр."])
    if number == 10:
        scores = [(fighter["points"], fighter["hp"]) for fighter in fighters]
        return compared(scores, "По контролю центра." if scores[0][0] != scores[1][0] else "По здоровью.")
    return None


def kitchen(mode, state, actions, number, seed, events):
    first = initiative(seed, number)
    order_by_id = {order["id"]: order for order in state["orders"]}
    order_of_play = [first, 1 - first]
    if len(actions) == 4:
        order_of_play = [side * 2 + cook for side in (first, 1 - first) for cook in (first, 1 - first)]
    for seat in order_of_play:
        action = actions[seat]
        if action is None or action["kind"] == "wait":
            continue
        if action not in options(mode, state, seat, number):
            events.append([seat, "Действие не прошло: ресурс или станцию уже заняли."])
            continue
        station = state["kitchens"][team(mode, seat, state.get("cooks"))]
        ingredient = action.get("ingredient")
        match action["kind"]:
            case "take":
                if ingredient == "трюфель":
                    state["truffle"] -= 1
                station["pantry"][ingredient] = station["pantry"].get(ingredient, 0) + 1
                events.append([seat, f"Взял в кладовую: {ingredient}."])
            case "prep":
                station["pantry"][ingredient] -= 1
                station["prepared"][ingredient] = station["prepared"].get(ingredient, 0) + 1
                events.append([seat, f"Подготовил: {ingredient}."])
            case "cook":
                order = order_by_id[action["order"]]
                name, ingredients, duration = RECIPES[order["recipe"]]
                for ingredient in ingredients:
                    station["prepared"][ingredient] -= 1
                station["stove"] = {"order": order["id"], "ready": number + duration}
                events.append([seat, f"Поставил на плиту «{name}». Готовность в раунде {number + duration}."])
            case "serve":
                order = order_by_id[station["stove"]["order"]]
                station["served"].append(order["id"])
                station["points"] += order["points"]
                station["stove"] = None
                events.append([seat, f"Подал «{RECIPES[order['recipe']][0]}». +{order['points']} очк."])
    for station in state["kitchens"]:
        if station["stove"] and order_by_id[station["stove"]["order"]]["due"] <= number:
            station["stove"] = None
    if number == MODES[mode][2]:
        scores = [(station["points"], len(station["served"])) for station in state["kitchens"]]
        if mode == "shared_table":
            success = scores[0][0] >= 8
            return outcome(0 if success else None, "Общий стол накрыт." if success else "До цели не хватило очков.")
        return compared(scores, "По поданным в срок заказам.")
    return None


def broadcast(state, actions, number, seed, events):
    capacity = state["base_capacity"]
    extra_capacity = [0, 0, 0]
    requested = demand(seed, number)
    for seat in (initiative(seed, number), 1 - initiative(seed, number), 2, 3):
        action = actions[seat]
        if action is None or action["kind"] == "wait":
            continue
        if action["kind"] == "redirect":
            source, target = action["source"] - 1, action["target"] - 1
            if capacity[source]:
                capacity[source] -= 1
                capacity[target] += 1
                events.append([seat, f"Перенёс единицу ёмкости с канала «{CHANNELS[source]}» на «{CHANNELS[target]}»."])
            else:
                events.append([seat, "Ёмкость с этого канала уже перебросили."])
        elif action["kind"] == "reserve":
            channel = action["channel"] - 1
            state["reserves"][seat] -= 1
            extra_capacity[channel] += 2
            events.append([seat, f"Подключил резерв на «{CHANNELS[channel]}». +2 ёмкости на раунд."])
        else:
            channel = action["channel"] - 1
            state["cards"][seat - 2] -= 1
            requested[channel] += 2
            events.append([seat, f"«Финал сезона» на канале «{CHANNELS[channel]}». +2 спроса на раунд."])
    state["channels"] = []
    for index, name in enumerate(CHANNELS):
        supply = capacity[index] + extra_capacity[index]
        available = supply >= requested[index]
        state["up" if available else "down"] += 1
        state["channels"].append(dict(name=name, capacity=supply, demand=requested[index], available=available))
        if not available:
            events.append([None, f"Сбой на канале «{name}»: ёмкость {supply}, спрос {requested[index]}."])
    if number == 10:
        return outcome(int(state["up"] < 24), f"Доступность: {state['up']} из 30.")
    state["base_demand"] = demand(seed, number + 1)
    return None


def resolve(mode, state, actions, number, seed):
    events = [[seat, "Пропустил дедлайн."] for seat, action in enumerate(actions) if action is None]
    if mode == "coliseum":
        result = coliseum(state, actions, number, seed, events)
    elif mode in {"kitchen", "shared_table"}:
        result = kitchen(mode, state, actions, number, seed, events)
    elif mode == "broadcast":
        result = broadcast(state, actions, number, seed, events)
    else:
        result = None
        for seat, action in enumerate(actions):
            if action is not None:
                text = action["text"]
                state["speeches"].append({"seat": seat, "round": number, "text": text})
                events.append([seat, text])
    return events, result
