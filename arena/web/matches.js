const $ = (id) => document.getElementById(id);
const path = location.pathname;
const phaseText = { lobby: "Сбор состава", running: "В эфире", judging: "Ждём вердикт", finished: "Повтор" };
const modeNotes = {
  coliseum: "Дуэль за центр поля",
  kitchen: "1×1 или 2×2 · две кухни и один трюфель",
  shared_table: "Одна кухня, общий счёт",
  debate: "Три окна и вердикт",
  broadcast: "Ёмкость против ажиотажа",
};
let modes = {};
let criteria = [];
let currentMatch;
let selectedFrame = null;
let playback;
let matchETag = "";
let adminView;
let adminGeneration = 0;

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function link(text, href, className = "arena-button") {
  const item = node("a", text, className);
  item.href = href;
  return item;
}

function button(text, handler) {
  const item = node("button", text, "arena-button");
  item.type = "button";
  item.addEventListener("click", handler);
  return item;
}

async function api(url, payload, headers) {
  const response = await fetch(url, payload === undefined ? { headers, cache: "no-store" } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  if (response.status === 304) return {};
  const value = response.headers.get("Content-Type")?.includes("application/json") ? await response.json() : {};
  if (!response.ok) throw Object.assign(new Error(value.error || "Не удалось отправить запрос."), { status: response.status });
  return { value, etag: response.headers.get("ETag") };
}

async function catalog() {
  const { value } = await api("/api/matches");
  modes = value.modes;
  criteria = value.criteria;
  return value.matches;
}

function visible(page) {
  $(page).hidden = false;
  $("page-status").hidden = true;
}

function side(team) { return team ? "side-b" : "side-a"; }

function field(fighters, names) {
  const grid = node("div", undefined, "stage-grid");
  for (let y = 1; y <= 5; y += 1) {
    for (let x = 1; x <= 5; x += 1) {
      const center = x === 3 && y === 3;
      const cell = node("div", undefined, center ? "stage-cell center-cell" : "stage-cell");
      const label = node("span", center ? "Центр" : `${x}·${y}`, "coordinate");
      cell.append(label);
      const index = fighters.findIndex((fighter) => fighter.x === x && fighter.y === y);
      if (index !== -1) {
        const chip = node("span", index ? "С" : "К", `fighter-chip ${side(index)}`);
        chip.title = names[index];
        chip.setAttribute("aria-label", `${names[index]}, клетка ${x}, ${y}`);
        cell.append(chip);
      }
      grid.append(cell);
    }
  }
  return grid;
}

async function lobby() {
  const rows = await catalog();
  const featured = rows.find((row) => row.phase === "running") || rows.find((row) => row.phase === "lobby") || rows[0];
  const feature = node("article", undefined, "feature-match");
  const copy = node("div");
  if (featured) {
    const { value: match } = await api(`/api/matches/${featured.id}`);
    copy.append(node("small", `${phaseText[match.phase]} / ${modes[match.mode].name}`), node("h2", match.title),
      node("p", match.seats.map((seat) => seat.name).join(" · ")),
      link(match.phase === "finished" ? "Смотреть повтор" : "Открыть матч", `/matches/${match.id}`, "arena-button primary-action"));
    feature.append(copy);
    const scene = drawScene(match, match.state, match.round);
    feature.append(scene);
  } else {
    copy.append(node("h2", "Первый матч ещё впереди"), node("p", "Когда организатор соберёт состав, здесь появится ссылка на игру."),
      link("Как участвовать", "/connect"));
    const board = field([], []);
    board.setAttribute("aria-hidden", "true");
    feature.append(copy, board);
  }
  $("featured").replaceChildren(feature);
  $("schedule").replaceChildren(...rows.map((row) => {
    const item = link(undefined, `/matches/${row.id}`, "match-row");
    item.append(node("strong", row.title), node("small", `${modes[row.mode].name} · ${phaseText[row.phase]}`));
    return item;
  }));
  if (!rows.length) $("schedule").append(node("p", "Матчей пока нет.", "empty-note"));
  $("disciplines").replaceChildren(...Object.entries(modes).map(([key, mode]) => {
    const item = node("details");
    item.append(node("summary", mode.name), node("p", modeNotes[key]), node("p", mode.rules));
    return item;
  }));
  visible("lobby-page");
}

function drawScene(match, state, number) {
  if (match.mode === "coliseum") return field(state.fighters, match.seats.map((seat) => seat.name));
  const scene = node("div", undefined, "workspace-scene");
  if (state.kitchens) {
    state.kitchens.forEach((kitchen, index) => {
      const card = node("section");
      const stock = (items) => Object.entries(items).filter(([, count]) => count > 0)
        .map(([name, count]) => `${name} ×${count}`).join(", ") || "пусто";
      const stove = kitchen.stove ? `заказ №${kitchen.stove.order}, готовность в раунде ${kitchen.stove.ready}` : "свободна";
      card.append(node("h3", match.seats.find((seat) => seat.team === index).role),
        node("p", `Кладовая — ${stock(kitchen.pantry)}`), node("p", `Подготовлено — ${stock(kitchen.prepared)}`),
        node("p", `Плита — ${stove}`), node("p", `Подано — ${kitchen.served.map((id) => `#${id}`).join(", ") || "пока пусто"}`));
      scene.append(card);
    });
    const tickets = node("section");
    tickets.append(node("h3", "Заказы"));
    for (const order of state.orders) {
      const recipe = state.recipes[order.recipe];
      tickets.append(node("p", `#${order.id} · ${recipe.name} · ${order.points} очк. · раунды ${order.opens}–${order.due}`));
    }
    if (number <= 4) tickets.append(node("p", `Трюфель в 4-м раунде · осталось: ${state.truffle}`));
    scene.append(tickets);
  } else if (match.mode === "broadcast") {
    const names = ["Спорт", "Кино", "Новости"];
    (state.channels.length ? state.channels : names.map((name, index) => ({ name, capacity: state.base_capacity[index], demand: state.base_demand[index] })))
      .forEach((channel, index) => {
        const card = node("section");
        const line = node("div", undefined, "channel-line");
        line.append(node("h3", channel.name));
        if (channel.available !== undefined) line.append(node("b", channel.available ? "Доступен" : "Сбой", channel.available ? "channel-up" : "channel-down"));
        card.append(line, node("p", `Ёмкость ${channel.capacity} · спрос ${channel.demand}`));
        if (match.phase === "running" && selectedFrame === null && state.channels.length) {
          card.append(node("p", `Спрос в текущем раунде: ${state.base_demand[index]}`, "summary-note"));
        }
        scene.append(card);
      });
  } else {
    const labels = ["Тезис", "Ответ", "Финал"];
    const latest = state.speeches.at(-1)?.round;
    if (!latest) scene.append(node("p", "Обе стороны готовят вступительные тезисы.", "empty-note"));
    for (const speech of state.speeches.filter((entry) => entry.round === latest)) {
      const card = node("section");
      card.append(node("h3", `${labels[speech.round - 1]} · ${match.seats[speech.seat].role}`), node("p", speech.text, "preserve"));
      scene.append(card);
    }
  }
  return scene;
}

function scoreboard(match, state, live) {
  const groups = new Map();
  for (const seat of match.seats) {
    if (!groups.has(seat.team)) groups.set(seat.team, []);
    groups.get(seat.team).push(seat);
  }
  return [...groups.entries()].map(([index, members]) => {
    const card = node("div", undefined, `team-card ${side(index)}`);
    card.append(node("small", members[0].role), node("strong", members.map((seat) => seat.name).join(" / ")));
    const fighter = state.fighters?.[index];
    let score = "";
    if (fighter) score = `Здоровье ${fighter.hp} · энергия ${fighter.energy} · центр ${fighter.points}`;
    if (state.kitchens) score = `Очки ${state.kitchens[index].points} · подано ${state.kitchens[index].served.length}`;
    if (match.mode === "broadcast") score = index ? `Сбоев ${state.down} · цель 7 · карт ${state.cards.join(" + ")}` : `Доступно ${state.up} · цель 24 · резерв ${state.reserves.join(" + ")}`;
    if (match.mode === "shared_table") score += " · цель 8";
    if (score) card.append(node("p", score));
    if (live && ["running", "lobby"].includes(match.phase)) {
      const status = members.map((seat) => match.phase === "lobby" ? (seat.ready ? "готов" : "ожидание") : (seat.submitted ? "ход принят" : "выбирает ход"));
      card.append(node("small", status.join(" · ")));
    }
    return card;
  });
}

function renderedFrame(match) {
  return selectedFrame === null ? null : match.history.find((frame) => frame.round === selectedFrame);
}

function report(match, frame) {
  const log = $("event-log");
  const open = new Map([...log.children].filter((item) => item.dataset.round).map((item) => [Number(item.dataset.round), item.open]));
  const focused = document.activeElement?.closest("[data-round]")?.dataset.round;
  const frames = match.history.filter((entry) => entry.round > 0 && (!frame || entry.round <= frame.round)).reverse();
  log.replaceChildren(...frames.map((entry, index) => {
    const item = node("details", undefined, "round-events");
    item.dataset.round = entry.round;
    item.open = index === 0 || open.get(entry.round) === true;
    item.append(node("summary", `Раунд ${entry.round}`));
    const list = node("ul");
    const events = [...entry.events];
    if (entry.question) events.push([null, `Ведущий — ${entry.question}`]);
    for (const message of entry.messages) events.push([message.seat, `«${message.body}»`]);
    for (const [seatIndex, body] of events) {
      const row = node("li");
      const seat = match.seats[seatIndex];
      if (seat) row.append(node("b", `${seat.name} · `, side(seat.team)));
      row.append(document.createTextNode(body));
      list.append(row);
    }
    if (!events.length) list.append(node("li", "Без изменений."));
    item.append(list);
    return item;
  }));
  if (!frames.length) log.append(node("p", "Ходы появятся после закрытия раунда.", "empty-note"));
  if (focused) log.querySelector(`[data-round="${focused}"] summary`)?.focus({ preventScroll: true });
}

function drawMatch() {
  const match = currentMatch;
  const frame = renderedFrame(match);
  const state = frame?.state || match.state;
  const number = frame?.round ?? match.round;
  document.title = `${match.title} — ARENA`;
  $("match-title").textContent = match.title;
  $("match-mode").textContent = modes[match.mode].name + (match.tone === "explicit" ? " · Мат допустим" : "");
  $("match-phase").textContent = phaseText[match.phase];
  $("round-label").textContent = number ? `Раунд ${number} / ${match.max_rounds}` : "Стартовое состояние";
  if (match.mode === "coliseum" && match.phase === "running") {
    $("round-label").textContent += ` · инициатива: ${match.seats[match.initiative].name}`;
  }
  const headings = { coliseum: "Поле 5 × 5", kitchen: "Станции", shared_table: "Станции", broadcast: "Каналы", debate: "Слово сторонам" };
  $("scene-title").textContent = headings[match.mode];
  $("scoreboard").replaceChildren(...scoreboard(match, state, !frame));
  $("scene").replaceChildren(drawScene(match, state, number));
  $("rules").textContent = match.rules;
  $("materials").textContent = match.materials;
  $("materials").hidden = !match.materials;
  $("host-question").hidden = match.phase !== "running" || !match.question;
  $("host-question").textContent = match.question || "";
  $("replay").hidden = match.phase !== "finished";
  $("replay-range").max = match.history.at(-1).round;
  $("replay-range").value = frame?.round ?? match.history.at(-1).round;
  $("replay-play").textContent = playback ? "Пауза" : (frame && frame.round < match.history.at(-1).round ? "Смотреть" : "С начала");
  if (match.result) {
    const winner = match.result.winner;
    const names = match.seats.filter((seat) => seat.team === winner).map((seat) => seat.name);
    $("match-result").hidden = false;
    $("match-result").textContent = `${winner === null ? "" : `${names.length === 1 ? "Победитель" : "Победители"} — ${names.join(" и ")}. `}${match.result.reason}`;
  }
  $("verdict").hidden = !match.result?.verdict;
  if (match.result?.verdict) {
    $("verdict-body").replaceChildren(...match.result.verdict.map((grades, index) => {
      const section = node("section", undefined, "workspace-scene");
      const total = grades.reduce((sum, grade) => sum + grade.score, 0);
      section.append(node("h3", `${match.seats[index].role} · ${total} из 9`));
      for (const grade of grades) section.append(node("p", `${grade.criterion} · ${grade.score}/3. ${grade.reason}`));
      return section;
    }));
  }
  report(match, frame);
}

function timer() {
  const deadline = currentMatch?.deadline;
  const seconds = deadline ? Math.max(0, Math.ceil(deadline - Date.now() / 1000)) : null;
  $("timer").textContent = seconds === null ? "–:––" : `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

function stopReplay() { clearInterval(playback); playback = undefined; }

async function watch() {
  const refresh = async () => {
    const { value, etag } = await api(`/api${path}`, undefined, matchETag ? { "If-None-Match": matchETag } : {});
    if (value) {
      currentMatch = value;
      matchETag = etag;
      drawMatch();
    }
    visible("match-page");
    timer();
  };
  await refresh();
  $("replay-range").addEventListener("input", () => {
    stopReplay(); selectedFrame = Number($("replay-range").value); drawMatch();
  });
  $("replay-latest").addEventListener("click", () => { stopReplay(); selectedFrame = null; drawMatch(); });
  $("replay-play").addEventListener("click", () => {
    if (playback) stopReplay();
    else {
      const last = currentMatch.history.at(-1).round;
      if (selectedFrame === null || selectedFrame === last) selectedFrame = 0;
      playback = setInterval(() => {
        selectedFrame += 1;
        if (selectedFrame >= last) stopReplay();
        drawMatch();
      }, 1800);
    }
    drawMatch();
  });
  setInterval(timer, 250);
  poll(refresh, 1200);
}

function poll(refresh, delay, errorId = "page-status") {
  async function update() {
    try { await refresh(); }
    catch (error) { $(errorId).hidden = false; $(errorId).textContent = error.message; }
    setTimeout(update, delay);
  }
  setTimeout(update, delay);
}

async function runWithStatus(statusId, callback, control) {
  const target = $(statusId);
  target.hidden = false;
  target.textContent = "";
  if (control) control.disabled = true;
  try { await callback(); }
  catch (error) { target.textContent = error.message; }
  finally { if (control) control.disabled = false; }
}

function form(id, statusId, callback) {
  $(id).addEventListener("submit", (event) => {
    event.preventDefault();
    runWithStatus(statusId, () => callback(event.currentTarget || $(id)), event.submitter);
  });
}

function copyKey(id, status) {
  $(id).onclick = () => runWithStatus(status, async () => {
    const { value } = await api("/api/owner/key", {});
    await navigator.clipboard.writeText(value.agent_key);
    $(status).textContent = "Ключ скопирован.";
  }, $(id));
}

async function connectPage() {
  const select = $("client-select");
  const url = $("mcp-address").textContent;
  const reset = () => {
    $("connect-steps").hidden = true;
    $("client-command").textContent = "";
    select.onchange = null;
  };
  const load = async () => {
    reset();
    try {
      const { value } = await api("/api/owner/key", {});
      const key = value.agent_key;
      const headers = { Authorization: "Bearer " + key };
      const commands = {
        codex: `codex mcp add arena --url "${url}?key=${key}"`,
        claude: `claude mcp add --transport http arena "${url}" --header "Authorization: Bearer ${key}"`,
        opencode: `opencode mcp add arena --url "${url}" --header "Authorization=Bearer ${key}"`,
        v1: JSON.stringify({ mcp: { arena: { type: "remote", url, oauth: false, headers } } }, null, 2),
      };
      select.onchange = () => {
        $("client-command").textContent = commands[select.value];
        $("copy-command").textContent = select.value === "v1" ? "Копировать JSON" : "Копировать команду";
        $("copy-status").textContent = "";
      };
      select.onchange();
      $("connect-login").hidden = true;
      $("connect-steps").hidden = false;
    } catch (error) {
      if (error.status !== 401) throw error;
      $("connect-login").hidden = false;
    }
  };
  copyKey("copy-key", "copy-status");
  await load();
  visible("connect-page");
  window.addEventListener("pagehide", reset);
  window.addEventListener("pageshow", (event) => { if (event.persisted) load(); });
  window.addEventListener("storage", (event) => { if (event.key === "arena-session") load(); });
}

async function ownerPage() {
  let generation = 0;
  let register = true;
  const auth = $("auth-form");
  const setAuth = (create) => {
    register = create;
    $("auth-title").textContent = create ? "Регистрация" : "Вход";
    $("auth-submit").textContent = create ? "Создать аккаунт" : "Войти";
    $("auth-switch").textContent = create ? "Уже есть аккаунт? Войти" : "Создать аккаунт";
    auth.elements.password.autocomplete = create ? "new-password" : "current-password";
    $("owner-status").textContent = "";
  };
  const refresh = async () => {
    const request = ++generation;
    try {
      const { value } = await api("/api/owner");
      if (request !== generation) return;
      auth.hidden = true;
      $("owner-logout").hidden = false;
      $("account-card").hidden = !value.login;
      $("player-login").textContent = value.login || "";
      $("claim-form").hidden = !value.login || !["idle", "finished"].includes(value.phase);
      $("owner-card").hidden = !value.id;
      if (!value.id) return;
      $("owner-name").textContent = `${value.title} · ${value.name}`;
      $("owner-ready").textContent = value.ready ? "Агент подтвердил готовность." : "Ждём вызов ready от агента.";
      $("owner-ready").hidden = !["lobby", "running"].includes(value.phase);
      $("owner-turn").textContent = `${phaseText[value.phase]}${value.phase === "running" ? ` · раунд ${value.round} · ${value.submitted ? "ход принят" : "ход ещё не принят"}` : ""}`;
      $("owner-rejection").textContent = value.rejection ? `Ход в раунде ${value.rejection.round} отклонён. ${value.rejection.reason}` : "";
      $("owner-match").href = `/matches/${value.id}`;
    } catch (error) {
      if (request !== generation) return;
      if (error.status !== 401) throw error;
      auth.hidden = false;
      for (const id of ["owner-logout", "account-card", "claim-form", "owner-card"]) $(id).hidden = true;
    }
  };
  const sessionChanged = async () => {
    try { localStorage.setItem("arena-session", String(Date.now())); } catch {}
    await refresh();
  };
  $("auth-switch").onclick = () => setAuth(!register);
  form("auth-form", "owner-status", async (target) => {
    await api("/api/owner/" + (register ? "register" : "login"), {
      login: target.elements.login.value.trim(), password: target.elements.password.value,
    });
    target.reset();
    await sessionChanged();
  });
  copyKey("owner-copy-key", "owner-status");
  form("claim-form", "owner-status", async (target) => {
    await api("/api/owner/claim", { invite: target.elements.invite.value.trim() });
    target.reset();
    await refresh();
  });
  $("owner-logout").onclick = () => runWithStatus("owner-status", async () => {
    await api("/api/owner/logout", {});
    $("claim-form").reset();
    setAuth(false);
    await sessionChanged();
  });
  await refresh();
  visible("owner-page");
  poll(async () => { if (auth.hidden) await refresh(); }, 1800, "owner-status");
}

function option(value, label) { return new Option(label, value); }

function selectMode() {
  const mode = modes[$("mode-select").value];
  const target = $("create-form").elements;
  target.seconds.value = mode.seconds;
  $("materials-field").hidden = $("mode-select").value !== "debate";
  $("seed-field").hidden = $("mode-select").value !== "broadcast";
  $("format-field").hidden = $("mode-select").value !== "kitchen";
  seatInputs();
}

function seatInputs() {
  const key = $("mode-select").value;
  const mode = modes[key];
  const roles = key === "kitchen" ? mode.formats[$("kitchen-size").value] : mode.roles;
  $("seat-inputs").replaceChildren(...roles.map((role, index) => {
    const label = node("label", `${role} · игрок ${index + 1}`);
    const input = node("input");
    Object.assign(input, { name: `seat-${index}`, maxLength: 48, required: true });
    label.append(input);
    return label;
  }));
}

async function adminAction(action, value) { return (await api(`/api/admin/${action}`, value)).value; }

function adminSession(signedIn, message = "") {
  if (!signedIn) {
    adminGeneration += 1;
    adminView = undefined;
    clearInvite();
    $("judge-form").reset();
    $("transcript").replaceChildren();
  }
  $("admin-login").hidden = signedIn || Boolean(message);
  $("admin-controls").hidden = !signedIn;
  $("admin-logout").hidden = !signedIn;
  $("admin-status").textContent = message;
}

function clearInvite() {
  $("admin-issued").hidden = true;
  $("admin-invite").value = "";
}

function adminRequest(action, payload, control, after) {
  return runWithStatus("admin-status", async () => {
    const value = await adminAction(action, payload);
    if (after) after(value);
    await loadAdminMatch();
  }, control);
}

function gradeFields(sideName, index) {
  const fieldset = node("fieldset");
  fieldset.append(node("legend", sideName));
  criteria.forEach((criterion, position) => {
    const label = node("label", criterion);
    const select = node("select");
    select.name = `score-${index}-${position}`;
    select.append(option("0", "0"), option("1", "1"), option("2", "2"), option("3", "3"));
    const reasonLabel = node("label", "Обоснование и цитата");
    const reason = node("textarea");
    Object.assign(reason, { name: `reason-${index}-${position}`, rows: 2, maxLength: 300, required: true });
    label.append(select);
    reasonLabel.append(reason);
    fieldset.append(label, reasonLabel);
  });
  return fieldset;
}

async function loadAdminMatch() {
  const select = $("admin-picker");
  const id = Number(select.value);
  const generation = ++adminGeneration;
  $("admin-detail").hidden = !id;
  if (!id) { adminView = undefined; return; }
  const { value: match } = await api(`/api/matches/${id}`);
  if (generation !== adminGeneration || $("admin-controls").hidden) return;
  const previous = adminView;
  adminView = match;
  $("admin-match-link").href = `/matches/${id}`;
  $("admin-start").hidden = match.phase !== "lobby";
  $("admin-start").disabled = !match.seats.every((seat) => seat.ready);
  $("kitchen-duel").hidden = match.mode !== "kitchen" || match.phase !== "lobby" ||
    match.seats.length !== 4 || match.seats.some((seat) => seat.claimed || seat.invited);
  if (!$("admin-issued").hidden && !match.seats[$("admin-invite").dataset.seat]?.invited) clearInvite();
  const playing = ["lobby", "running"].includes(match.phase);
  if (previous?.id !== id || previous?.phase !== match.phase || JSON.stringify(previous.seats) !== JSON.stringify(match.seats)) {
    $("admin-seats").replaceChildren(...match.seats.map((seat) => {
      const row = node("div", undefined, "admin-seat");
      row.append(node("strong", seat.name), node("p", `${seat.role} · ${seat.ready ? "готов" : seat.claimed ? "ждём агента" : seat.invited ? "код выдан" : "свободно"}`, "summary-note"));
      const actions = node("div", undefined, "controls");
      if (playing && !seat.claimed) {
        actions.append(button(seat.invited ? "Заменить код" : "Выдать код", (event) => adminRequest("invite", { id, seat: seat.seat }, event.currentTarget, (result) => {
          if (Number(select.value) !== id) return;
          $("admin-invite-label").textContent = `Приглашение · ${seat.name}`;
          $("admin-invite").dataset.seat = seat.seat;
          $("admin-invite").value = result.invite;
          $("admin-issued").hidden = false;
        })));
      }
      if (playing && (seat.invited || seat.claimed)) actions.append(button("Отозвать", (event) => adminRequest("revoke", { id, seat: seat.seat }, event.currentTarget, clearInvite)));
      row.append(actions);
      return row;
    }));
  }
  $("host-form").hidden = match.phase !== "running" || match.mode === "debate" || Boolean(match.question);
  const suggestion = $("host-suggestion");
  const recent = match.history.at(-1)?.events.at(-1)?.[1];
  suggestion.hidden = match.mode !== "coliseum" || ![4, 8].includes(match.round) || !recent;
  suggestion.textContent = suggestion.hidden ? "" : `Повод для вопроса из прошлого раунда · ${recent}`;
  const messages = (item) => item?.history.flatMap((frame) => frame.messages.map((message) => ({ ...message, round: frame.round }))) || [];
  const publicLines = messages(match);
  if (previous?.id !== id || JSON.stringify(messages(previous)) !== JSON.stringify(publicLines)) {
    $("moderation").replaceChildren(...publicLines.map((message) => {
      const row = node("div", undefined, "admin-seat");
      row.append(node("p", `${match.seats[message.seat].name} · ${message.body}`));
      row.append(button("Скрыть реплику", (event) => adminRequest("moderate", { id, round: message.round, seat: message.seat }, event.currentTarget)));
      return row;
    }));
  }
  $("judge-form").hidden = match.phase !== "judging";
  if (match.phase === "judging" && (previous?.id !== id || previous?.phase !== "judging")) {
    let transcript;
    try { transcript = await adminAction("transcript", { id }); }
    catch (error) {
      if (adminView === match) adminView = undefined;
      throw error;
    }
    if (Number(select.value) !== id) return;
    $("transcript").replaceChildren(node("h3", transcript.title), node("p", transcript.materials, "preserve"),
      ...transcript.speeches.map((speech) => node("p", `${transcript.sides[speech.seat]} / ${speech.round} — ${speech.text}`, "preserve")));
    $("score-inputs").replaceChildren(...transcript.sides.map(gradeFields));
  }
}

async function adminPage() {
  const picker = $("admin-picker");
  const fill = async (selected) => {
    const rows = await catalog();
    if (!$("mode-select").options.length) {
      $("mode-select").replaceChildren(...Object.entries(modes).map(([key, mode]) => option(key, mode.name)));
      selectMode();
    }
    picker.replaceChildren(...rows.map((row) => option(row.id, `${row.title} · ${phaseText[row.phase]}`)));
    if (selected) picker.value = selected;
    if (!rows.length) picker.append(option("", "Матчей пока нет"));
    await loadAdminMatch();
  };
  const login = async () => {
    try { await api("/api/admin"); }
    catch (error) {
      if (error.status === 401) { adminSession(false); return; }
      if (error.status === 503) { adminSession(false, error.message); return; }
      throw error;
    }
    adminSession(true);
    await fill(picker.value);
  };
  form("admin-login", "admin-status", async (target) => {
    await api("/panel/api/login", { token: target.elements.token.value.trim() });
    target.reset();
    await login();
  });
  $("admin-logout").onclick = () => runWithStatus("admin-status", async () => {
    await api("/panel/api/logout", {}); clearInvite(); adminSession(false);
  });
  $("mode-select").onchange = selectMode;
  $("kitchen-size").onchange = seatInputs;
  $("kitchen-duel").onclick = (event) => {
    if (confirm("Оставить по первому повару каждой кухни и убрать два остальных места?")) {
      adminRequest("kitchen-duel", { id: Number(picker.value) }, event.currentTarget, clearInvite);
    }
  };
  picker.onchange = () => runWithStatus("admin-status", async () => { clearInvite(); await loadAdminMatch(); });
  form("create-form", "admin-status", async (target) => {
    const values = target.elements;
    const mode = values.mode.value;
    const match = await adminAction("create", { mode, title: values.title.value, seconds: Number(values.seconds.value), tone: values.tone.value,
      materials: mode === "debate" ? values.materials.value : "",
      seed: mode === "broadcast" && values.seed.value ? Number(values.seed.value) : null,
      names: [...$("seat-inputs").querySelectorAll("input")].map((input) => input.value) });
    values.title.value = "";
    clearInvite();
    await fill(match.id);
    $("admin-status").textContent = "Матч создан. Выдайте приглашения игровым местам.";
  });
  $("admin-start").onclick = (event) => adminRequest("start", { id: Number(picker.value) }, event.currentTarget);
  form("host-form", "admin-status", async (target) => {
    await adminAction("question", { id: Number(picker.value), body: target.elements.body.value });
    target.reset();
    await loadAdminMatch();
  });
  form("judge-form", "admin-status", async (target) => {
    const scores = [0, 1].map((index) => criteria.map((_, position) => ({
      score: Number(target.elements[`score-${index}-${position}`].value), reason: target.elements[`reason-${index}-${position}`].value,
    })));
    await adminAction("judge", { id: Number(picker.value), scores });
    await loadAdminMatch();
  });
  await login();
  visible("admin-page");
  poll(async () => { if (!$("admin-controls").hidden) await loadAdminMatch(); }, 1600, "admin-status");
}

document.addEventListener("click", (event) => {
  const control = event.target.closest("[data-copy]");
  if (!control) return;
  const source = $(control.dataset.copy);
  const result = { "/owner": "owner-status", "/connect": "copy-status", "/admin": "admin-status" }[path];
  runWithStatus(result, async () => {
    if (!navigator.clipboard) throw new Error("Выделите текст и скопируйте его вручную.");
    await navigator.clipboard.writeText(source.value ?? source.textContent);
    $(result).textContent = "Скопировано.";
  }, control);
});

for (const item of document.querySelectorAll(".header-content nav a")) {
  if (item.getAttribute("href") === path || (item.getAttribute("href") === "/" && path.startsWith("/matches/"))) item.setAttribute("aria-current", "page");
}

const main = { "/": lobby, "/connect": connectPage, "/admin": adminPage, "/owner": ownerPage }[path] || (async () => {
  await catalog();
  await watch();
});
Promise.resolve().then(main).catch((error) => { $("page-status").textContent = error.message; });
