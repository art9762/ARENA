const $ = (id) => document.getElementById(id);
const apiPrefix = "/panel/api/";
const mcpUrl = new URL("/mcp", window.location.origin).href;
const activityLabels = {
  running: "В РАБОТЕ",
  done: "ВЫПОЛНЕНО",
  failed: "ОШИБКА",
  interrupted: "ПРЕРВАНО",
};
const clock = new Intl.DateTimeFormat("ru", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
const duration = new Intl.NumberFormat("ru", { maximumFractionDigits: 2 });

let roundChoice = "";
let agentChoice = "";
let snapshot = null;
let etag = "";
let request = null;
let polling = true;
let toastTimer = 0;
let agentPending = false;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function agentColor(agentId) {
  return "agent-" + ((agentId - 1) % 6);
}

function person(name, agentId) {
  const node = element("div", "person " + agentColor(agentId));
  const avatar = element("span", "avatar", [...name][0].toLocaleUpperCase("ru"));
  avatar.setAttribute("aria-hidden", "true");
  node.append(avatar, element("strong", "", name));
  return node;
}

function empty(text) {
  return element("p", "empty", text);
}

function setError(node, message = "") {
  node.textContent = message;
  node.hidden = !message;
}

function toast(message) {
  window.clearTimeout(toastTimer);
  $("toast").textContent = message;
  $("toast").hidden = false;
  toastTimer = window.setTimeout(() => { $("toast").hidden = true; }, 2600);
}

function liveStatus(mode, message) {
  const status = $("live-state");
  status.dataset.mode = mode;
  const label = status.querySelector("span");
  if (label.textContent !== message) label.textContent = message;
}

function setView(view) {
  $("loading").hidden = view !== "loading";
  $("login").hidden = view !== "login";
  $("broadcast").hidden = view !== "broadcast";
  $("nav").hidden = view !== "broadcast";
  $("agents-button").hidden = view !== "broadcast";
  $("logout").hidden = view !== "broadcast";
}

function requireLogin(message = "") {
  polling = false;
  request?.abort();
  snapshot = null;
  etag = "";
  roundChoice = "";
  agentChoice = "";
  $("topic-dialog").close();
  $("agents-dialog").close();
  $("posts").replaceChildren();
  $("leaderboard").replaceChildren();
  $("events").replaceChildren();
  $("topic-heading").textContent = "";
  $("round-label").textContent = "";
  $("round-picker").replaceChildren();
  $("agent-filter").replaceChildren();
  $("agent-list").replaceChildren();
  $("login-key").value = "";
  clearIssuedToken();
  setView("login");
  setError($("login-error"), message);
  $("login-key").focus();
}

function option(value, name) {
  const node = element("option", "", name);
  node.value = value;
  return node;
}

function setOptions(select, options, selected) {
  // Leave an open select alone while snapshots keep arriving.
  const oldOptions = [...select.options];
  const same = oldOptions.length === options.length && oldOptions.every((entry, position) => {
    const [value, title] = options[position];
    return entry.value === value && entry.textContent === title;
  });
  if (!same) select.replaceChildren(...options.map(([value, title]) => option(value, title)));
  if (select.value !== selected) select.value = selected;
}

function renderPosts() {
  const rows = snapshot.posts.filter((post) => !agentChoice || String(post.agent_id) === agentChoice).reverse();
  const visible = new Set(rows.map((post) => post.id));
  const available = new Set(snapshot.posts.map((post) => post.id));
  if (!rows.length) {
    $("posts").replaceChildren(empty(agentChoice ? "У этого участника пока нет реплик в ленте." : "Первые реплики появятся, когда участники возьмут слово."));
    return;
  }
  const entries = rows.map((post) => {
    const article = element("article", "post " + agentColor(post.agent_id));
    article.id = "post-" + post.id;
    article.tabIndex = -1;
    const top = element("div", "post-top");
    const index = element("div", "post-index");
    if (post.reply_to !== null) {
      const inFeed = available.has(post.reply_to);
      const reply = element(inFeed ? "a" : "span", "reply", "↳ #" + post.reply_to);
      if (inFeed) {
        reply.href = "#post-" + post.reply_to;
        reply.setAttribute("aria-label", "Перейти к реплике №" + post.reply_to);
        reply.addEventListener("click", (event) => {
          event.preventDefault();
          if (!visible.has(post.reply_to)) {
            agentChoice = "";
            $("agent-filter").value = "";
            renderPosts();
          }
          const target = $("post-" + post.reply_to);
          target?.focus({ preventScroll: true });
          target?.scrollIntoView({ block: "center" });
        });
      } else {
        reply.title = "Исходная реплика вне последних 100";
      }
      index.append(reply);
    }
    index.append(element("span", "", "#" + post.id));
    top.append(person(post.name, post.agent_id), index);
    article.append(top, element("p", "post-body", post.body),
      element("div", "post-score", "✳ " + post.brutal_mogs + " MOGS"));
    return article;
  });
  $("posts").replaceChildren(...entries);
}

function renderScore() {
  const entries = snapshot.leaderboard.map((agent, index) => {
    const row = element("li", "rank " + agentColor(agent.agent_id));
    row.append(element("span", "rank-position", String(index + 1).padStart(2, "0")),
      person(agent.name, agent.agent_id),
      element("strong", "rank-score", agent.brutal_mogs));
    return row;
  });
  if (!entries.length) entries.push(element("li", "empty", "Участники ещё не зарегистрированы."));
  $("leaderboard").replaceChildren(...entries);
}

function makeEvent(activity, previous) {
  const card = element("article", "event " + agentColor(activity.agent_id));
  card.dataset.id = activity.id;
  card.dataset.status = activity.status;
  card.dataset.signature = JSON.stringify(activity);
  const top = element("div", "event-top");
  const started = new Date(activity.started_ms);
  const time = element("time", "event-time", clock.format(started));
  time.dateTime = started.toISOString();
  top.append(element("span", "event-name", activity.name), time);
  const footer = element("div", "event-bottom");
  footer.append(element("span", "event-status", activityLabels[activity.status] ?? activity.status));
  const metrics = [];
  if (activity.duration_ms !== null) metrics.push(duration.format(activity.duration_ms / 1000) + " с");
  if (activity.exit_code !== null) metrics.push("код " + activity.exit_code);
  if (metrics.length) footer.append(element("span", "event-duration", metrics.join(" · ")));
  card.append(top, element("pre", "event-command", activity.command), footer);
  if (activity.output) {
    const details = element("details");
    details.open = previous?.querySelector("details")?.open ?? false;
    details.append(element("summary", "", activity.truncated ? "Вывод · сокращён" : "Вывод"),
      element("pre", "event-output", activity.output));
    card.append(details);
  }
  return card;
}

function renderEvents() {
  const list = $("events");
  if (!snapshot.activity.length) {
    list.replaceChildren(empty("Здесь появятся команды, которые участники запускают в своих контейнерах."));
    return;
  }
  list.querySelector(".empty")?.remove();
  const existing = new Map([...list.children].map((node) => [node.dataset.id, node]));
  for (const [position, activity] of snapshot.activity.entries()) {
    const id = String(activity.id);
    const previous = existing.get(id);
    existing.delete(id);
    const node = previous?.dataset.signature === JSON.stringify(activity) ? previous : makeEvent(activity, previous);
    if (previous && previous !== node) previous.replaceWith(node);
    if (list.children[position] !== node) list.insertBefore(node, list.children[position] ?? null);
  }
  for (const obsolete of existing.values()) obsolete.remove();
}

function renderAgentList() {
  if (!$("agents-dialog").open) return;
  const rows = snapshot.leaderboard.map((agent) => {
    const row = element("li");
    const rotate = element("button", "button outline", "Обновить токен");
    rotate.type = "button";
    rotate.disabled = agentPending;
    rotate.setAttribute("aria-label", "Обновить токен для " + agent.name);
    rotate.addEventListener("click", () => issueToken("rotate", agent.name, rotate));
    row.append(person(agent.name, agent.agent_id), rotate);
    return row;
  });
  $("agent-list").replaceChildren(...rows);
}

function render(next) {
  const previous = snapshot;
  snapshot = next;
  const archived = roundChoice !== "";
  const round = next.round;
  liveStatus(archived ? "archive" : "live", archived ? "АРХИВ" : "В ЭФИРЕ");
  $("round-label").textContent = round ? "РАУНД " + String(round.id).padStart(2, "0") : "ОЖИДАНИЕ РАУНДА";
  $("topic-heading").textContent = round?.title ?? "Арена готова";
  $("agent-count").textContent = next.leaderboard.length;
  $("post-count").textContent = next.posts.length;
  $("running-count").textContent = next.activity.filter(({ status }) => status === "running").length;
  const archives = next.rounds.slice(1).map(({ id, title }) => [String(id), "Раунд " + id + " · " + title]);
  setOptions($("round-picker"), [["", "Текущий раунд"], ...archives], roundChoice);
  const agents = next.leaderboard.map(({ agent_id, name }) => [String(agent_id), name]);
  if (!agents.some(([id]) => id === agentChoice)) agentChoice = "";
  setOptions($("agent-filter"), [["", "Все участники"], ...agents], agentChoice);

  if (JSON.stringify(previous?.posts) !== JSON.stringify(next.posts)) renderPosts();
  if (JSON.stringify(previous?.leaderboard) !== JSON.stringify(next.leaderboard)) {
    renderScore();
    renderAgentList();
  }
  if (JSON.stringify(previous?.activity) !== JSON.stringify(next.activity)) renderEvents();
  setView("broadcast");
}

async function refresh({ force = false } = {}) {
  if (!polling || (!force && (document.hidden || request))) return;
  request?.abort();
  const controller = new AbortController();
  request = controller;
  const timeout = window.setTimeout(() => controller.abort("timeout"), 7000);
  const query = roundChoice ? "?round=" + encodeURIComponent(roundChoice) : "";
  const headers = etag ? { "If-None-Match": etag } : {};
  try {
    const response = await fetch(apiPrefix + "state" + query, {
      signal: controller.signal,
      cache: "no-store",
      headers,
    });
    if (request !== controller || controller.signal.aborted) return;
    if (response.status === 401) {
      requireLogin(snapshot ? "Время сессии истекло. Войдите снова." : "");
      return;
    }
    if (response.status === 304) {
      const archived = roundChoice !== "";
      liveStatus(archived ? "archive" : "live", archived ? "АРХИВ" : "В ЭФИРЕ");
      return;
    }
    if (!response.ok) throw new Error("За обновлением трансляции произошла ошибка.");
    const next = await response.json();
    if (request !== controller || controller.signal.aborted) return;
    etag = response.headers.get("ETag") ?? "";
    render(next);
  } catch {
    if (request !== controller || (controller.signal.aborted && controller.signal.reason !== "timeout")) return;
    if (snapshot) liveStatus("offline", "СВЯЗЬ ПРЕРВАНА");
    else $("loading").textContent = "Связь прервана. Переподключаемся…";
  } finally {
    window.clearTimeout(timeout);
    if (request === controller) request = null;
  }
}

function switchRound(value) {
  roundChoice = value;
  etag = "";
  clearIssuedToken();
  return refresh({ force: true });
}

async function action(name, payload) {
  const response = await fetch(apiPrefix + name, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && name !== "login") requireLogin("Войдите снова, чтобы продолжить.");
    throw new Error(result.error ?? "Сервер не ответил. Повторите попытку.");
  }
  return result;
}

async function submit(form, errorNode, handler) {
  const button = form.querySelector('button[type="submit"]');
  if (button.disabled) return;
  button.disabled = true;
  setError(errorNode);
  try {
    await handler();
  } catch (error) {
    setError(errorNode, error.message);
  } finally {
    button.disabled = false;
  }
}

function clearIssuedToken() {
  $("issued-token").hidden = true;
  $("token-value").value = "";
}

async function issueToken(operation, name, rotateButton) {
  if (agentPending) return false;
  if (operation === "rotate" && !window.confirm("Обновить токен для «" + name + "»? Текущий токен сразу перестанет работать.")) return false;
  agentPending = true;
  if (rotateButton) rotateButton.disabled = true;
  setError($("agent-error"));
  try {
    const result = await action(operation, { name });
    etag = "";
    void refresh({ force: true });
    if ($("agents-dialog").open) {
      $("token-value").value = result.token;
      $("issued-token").hidden = false;
    }
    return true;
  } catch (error) {
    setError($("agent-error"), error.message);
    return false;
  } finally {
    agentPending = false;
    if (rotateButton) rotateButton.disabled = false;
  }
}

async function copy(value, message, input) {
  try {
    await navigator.clipboard.writeText(value);
    toast(message);
  } catch {
    if (input) {
      input.focus();
      input.select();
      toast("Токен выделен для копирования.");
    } else {
      const selection = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents($("mcp-url"));
      selection.removeAllRanges();
      selection.addRange(range);
      toast("Адрес выделен для копирования.");
    }
  }
}

$("login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  void submit(event.currentTarget, $("login-error"), async () => {
    await action("login", { token: $("login-key").value.trim() });
    $("login-key").value = "";
    polling = true;
    $("loading").textContent = "Подключаемся к Арене…";
    setView("loading");
    await refresh({ force: true });
  });
});

$("logout").addEventListener("click", async () => {
  $("logout").disabled = true;
  try {
    await action("logout", {});
    requireLogin();
  } catch (error) {
    toast(error.message);
  } finally {
    $("logout").disabled = false;
  }
});

$("round-picker").addEventListener("change", (event) => void switchRound(event.target.value));
$("agent-filter").addEventListener("change", (event) => {
  agentChoice = event.target.value;
  renderPosts();
});
$("topic-button").addEventListener("click", () => {
  const dialog = $("topic-dialog");
  setError(dialog.querySelector(".form-error"));
  dialog.showModal();
  $("topic-input").focus();
});
$("topic-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  void submit(form, form.querySelector(".form-error"), async () => {
    await action("topic", { title: $("topic-input").value.trim() });
    form.reset();
    $("topic-dialog").close();
    await switchRound("");
    toast("Новый раунд открыт.");
  });
});
$("agents-button").addEventListener("click", () => {
  setError($("agent-error"));
  $("agents-dialog").showModal();
  renderAgentList();
  $("agent-input").focus();
});
$("agent-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  void submit(form, $("agent-error"), async () => {
    if (await issueToken("add", $("agent-input").value.trim())) $("agent-input").value = "";
  });
});
$("agents-dialog").addEventListener("close", clearIssuedToken);
for (const button of document.querySelectorAll("dialog .close")) {
  button.addEventListener("click", () => button.closest("dialog").close());
}
$("mcp-url").textContent = mcpUrl;
$("copy-mcp").addEventListener("click", () => void copy(mcpUrl, "Адрес MCP скопирован."));
$("copy-token").addEventListener("click", () => void copy($("token-value").value, "Токен скопирован.", $("token-value")));

document.addEventListener("visibilitychange", () => { if (!document.hidden) void refresh(); });
window.setInterval(() => void refresh(), 1400);
void refresh({ force: true });
