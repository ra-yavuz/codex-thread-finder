"use strict";

const $ = (id) => document.getElementById(id);
const hash = new URLSearchParams(location.hash.slice(1));
const token = hash.get("access") || sessionStorage.getItem("codex-browser-access");
if (hash.has("access")) {
  sessionStorage.setItem("codex-browser-access", token);
  history.replaceState(null, "", location.pathname);
}
const query = $("query");
query.value = hash.get("q") || "";
const results = $("results");
const detail = $("detail");
const fmtDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const fmtTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

let view = "all";
let page = 0;
let selected = null;
let visibleItems = [];
let chat = null;
let pendingChat = 0;
let listRequest;
let queryTimer;
let toastTimer;
let status;

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function button(text, onClick, className = "button") {
  const control = node("button", className, text);
  control.type = "button";
  control.addEventListener("click", onClick);
  return control;
}

function star(saved, label, onClick) {
  const control = button(saved ? "★" : "☆", onClick, "icon-button");
  control.title = label;
  control.setAttribute("aria-label", label);
  control.setAttribute("aria-pressed", String(Boolean(saved)));
  return control;
}

async function api(route, { params = {}, data, signal } = {}) {
  const url = new URL("/api/" + route, location.origin);
  url.search = new URLSearchParams(params);
  const headers = { "X-Session-Browser-Token": token || "" };
  if (data) headers["Content-Type"] = "application/json";
  const response = await fetch(url, {
    method: data ? "POST" : "GET", headers, signal,
    body: data ? JSON.stringify(data) : undefined,
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "The local browser request failed.");
  return payload;
}

function toast(text) {
  const element = $("toast");
  element.textContent = text;
  element.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { element.hidden = true; }, 4800);
}

function empty(title, description) {
  const box = node("div", "empty");
  if (description) box.append(node("h2", "", title), node("p", "", description));
  else box.append(node("p", "", title));
  return box;
}

function date(value, format) {
  if (!value) return "";
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? "" : format.format(parsed);
}

function showStatus(info) {
  status = info;
  const label = $("index-status");
  label.textContent = info.error || (info.ready
    ? (info.unreadable ? `${info.unreadable} logs unreadable` : `${info.total.toLocaleString()} logs indexed`)
    : `Indexing ${info.done.toLocaleString()} / ${info.total.toLocaleString()}`);
  label.title = "Search updates as local session logs are indexed.";
}

function renderResults() {
  if (!visibleItems.length) {
    const text = query.value.trim()
      ? "No matches on this page."
      : { all: "No local sessions found.", favorites: "Star a session to find it here.", notes: "Save a message to find it here." }[view];
    results.replaceChildren(empty(text));
    return;
  }
  const fragment = document.createDocumentFragment();
  for (const item of visibleItems) {
    const isNote = view === "notes";
    const active = selected && (isNote
      ? selected.session_id === item.session_id && selected.key === item.key
      : selected.id === item.id);
    const row = node("div", active ? "result selected" : "result");
    const open = button("", () => isNote ? showNote(item) : openChat(item.id, item.key), "result-main");
    if (active) open.setAttribute("aria-current", "true");
    open.append(node("span", "result-title", item.title));
    if (item.cwd) {
      const folder = node("span", "result-cwd", item.cwd);
      folder.title = item.cwd;
      open.append(folder);
    }
    const metadata = isNote
      ? [item.role === "user" ? "You" : "Codex", date(item.stamp, fmtDate)]
      : [date(item.updated, fmtDate), item.source, item.archived ? "Archived" : "", item.available ? "" : "Log missing"];
    open.append(node("span", "result-meta", metadata.filter(Boolean).join(" · ")));
    const excerpt = isNote ? item.body.trim().slice(0, 360) : item.excerpt;
    if (excerpt) open.append(node("span", "excerpt", excerpt));
    row.append(open);
    if (!isNote) {
      const label = item.favorite ? "Remove favorite" : "Favorite session";
      row.append(star(item.favorite, label, (event) => toggleFavorite(item, event.currentTarget)));
    }
    fragment.append(row);
  }
  results.replaceChildren(fragment);
}

async function loadList(resetScroll = false) {
  listRequest?.abort();
  const request = new AbortController();
  listRequest = request;
  const openView = view;
  try {
    const route = openView === "notes" ? "notes" : "sessions";
    const response = await api(route, {
      params: { view: openView, q: query.value, page },
      signal: request.signal,
    });
    if (request.signal.aborted) return;
    visibleItems = response.items;
    if (response.status) showStatus(response.status);
    if (!visibleItems.length && page) {
      page -= 1;
      return loadList(resetScroll);
    }
    renderResults();
    if (resetScroll) results.scrollTop = 0;
    $("pager").hidden = !response.more && !page;
    $("previous").disabled = page === 0;
    $("next").disabled = !response.more;
    $("page-number").textContent = `Page ${page + 1}`;
  } catch (error) {
    if (error.name !== "AbortError") results.replaceChildren(empty(error.message));
  }
}

function noSelection() {
  selected = null;
  chat = null;
  pendingChat += 1;
  document.body.classList.remove("show-detail");
  detail.replaceChildren(view === "notes"
    ? empty("Saved messages", "Open a note to read the full message or jump to its place in the conversation.")
    : empty("Open a session", "Choose a session to read the conversation or resume it in Codex."));
}

function setView(newView) {
  view = newView;
  page = 0;
  visibleItems = [];
  results.replaceChildren(empty("Loading…"));
  $("pager").hidden = true;
  query.placeholder = view === "notes" ? "Search saved messages" : "Search titles, folders, and chat";
  query.setAttribute("aria-label", query.placeholder);
  for (const control of document.querySelectorAll("[data-view]")) {
    if (control.dataset.view === view) control.setAttribute("aria-current", "page");
    else control.removeAttribute("aria-current");
  }
  noSelection();
  loadList(true);
}

function detailHeader(title, subtitle) {
  const header = node("header", "detail-header");
  const heading = node("div", "detail-heading");
  const back = button("Back to list", () => document.body.classList.remove("show-detail"), "button subtle back");
  heading.append(back, node("h2", "", title));
  if (subtitle) heading.append(node("span", "folder", subtitle));
  const actions = node("div", "detail-actions");
  header.append(heading, actions);
  return { header, actions };
}

async function toggleFavorite(item, control) {
  const save = !item.favorite;
  control.disabled = true;
  try {
    await api("favorite", { data: { id: item.id, saved: save } });
    item.favorite = save;
    if (chat?.session.id === item.id) {
      chat.session.favorite = save;
      const starInChat = $("chat-favorite");
      if (starInChat) {
        starInChat.textContent = save ? "★" : "☆";
        starInChat.title = save ? "Remove favorite" : "Favorite session";
        starInChat.setAttribute("aria-label", starInChat.title);
        starInChat.setAttribute("aria-pressed", String(save));
      }
    }
    await loadList();
  } catch (error) {
    toast(error.message);
  } finally {
    control.disabled = false;
  }
}

async function toggleNote(id, message, control) {
  const save = !message.saved;
  control.disabled = true;
  try {
    await api("note", { data: { id, key: message.key, saved: save } });
    message.saved = save;
    control.textContent = save ? "★" : "☆";
    control.title = save ? "Remove from Notes" : "Save to Notes";
    control.setAttribute("aria-label", control.title);
    control.setAttribute("aria-pressed", String(save));
    toast(save ? "Message saved to Notes." : "Message removed from Notes.");
  } catch (error) {
    toast(error.message);
  } finally {
    control.disabled = false;
  }
}

function messageCard(message, threadId, highlights = false) {
  const card = node("article", `message ${message.role}${highlights ? " highlight" : ""}`);
  const header = node("header");
  header.append(node("h3", "", message.role === "user" ? "You" : "Codex"));
  if (message.stamp) {
    const time = node("time", "", date(message.stamp, fmtTime));
    time.dateTime = message.stamp;
    header.append(time);
  }
  if (threadId) {
    const label = message.saved ? "Remove from Notes" : "Save to Notes";
    header.append(star(message.saved, label, (event) => toggleNote(threadId, message, event.currentTarget)));
  }
  card.append(header, node("p", "", message.body));
  return card;
}

async function copyCommand(command) {
  try {
    await navigator.clipboard.writeText(command);
    toast("Resume command copied.");
  } catch {
    const dialog = $("copy-dialog");
    $("copy-text").value = command;
    dialog.showModal();
    $("copy-text").select();
  }
}

async function resume(session, control) {
  control.disabled = true;
  try {
    await api("resume", { data: { id: session.id, unarchive: Boolean(session.archived) } });
    toast("Resume sent to Konsole.");
  } catch (error) {
    toast(error.message);
  } finally {
    control.disabled = false;
  }
}

function renderChat(anchor, navigation) {
  const session = chat.session;
  const { header, actions } = detailHeader(session.title, session.cwd);
  const favorite = star(session.favorite, session.favorite ? "Remove favorite" : "Favorite session",
    (event) => toggleFavorite(session, event.currentTarget));
  favorite.id = "chat-favorite";
  actions.append(favorite);
  if (chat.command) actions.append(button("Copy command", () => copyCommand(chat.command)));
  if (session.available && session.cwd) {
    actions.append(button(session.archived ? "Unarchive and resume" : "Resume in terminal",
      (event) => resume(session, event.currentTarget), "button primary"));
  }
  const transcript = node("div", "transcript");
  const content = node("div", "transcript-inner");
  transcript.append(content);
  let highlighted;
  if (anchor && !chat.anchor_found) content.append(empty("The original message is no longer in the chat index."));
  if (chat.older && chat.messages.length) {
    const toolbar = node("div", "transcript-nav");
    toolbar.append(button("Older messages", () =>
      openChat(session.id, "", { before: chat.messages[0].position }), "button subtle"));
    content.append(toolbar);
  }
  for (const message of chat.messages) {
    const match = chat.anchor_found && message.key === anchor;
    const card = messageCard(message, session.id, match);
    content.append(card);
    if (match) highlighted = card;
  }
  if (!chat.messages.length) {
    const text = !session.available ? "The local session log is missing."
      : status?.ready ? "No chat messages have been indexed for this session."
      : "This session’s messages are still indexing.";
    content.append(empty(text), button("Refresh", () => openChat(session.id, anchor)));
  } else if (chat.newer) {
    const toolbar = node("div", "transcript-nav");
    toolbar.append(
      button("Newer messages", () =>
        openChat(session.id, "", { after: chat.messages.at(-1).position }), "button subtle"),
      button("Latest", () => openChat(session.id), "button subtle"),
    );
    content.append(toolbar);
  }
  detail.replaceChildren(header, transcript);
  if (highlighted) {
    transcript.scrollTop = highlighted.offsetTop - transcript.offsetTop - 12;
  } else if (!navigation && chat.messages.length) {
    transcript.scrollTop = transcript.scrollHeight;
  }
}

async function openChat(id, key = "", navigation = null, quiet = false) {
  const request = ++pendingChat;
  chat = null;
  selected = { id, key };
  document.body.classList.add("show-detail");
  renderResults();
  if (!quiet) detail.replaceChildren(empty("Loading conversation…"));
  try {
    const open = await api("chat", { params: { id, ...(key ? { key } : {}), ...navigation } });
    if (request !== pendingChat) return;
    chat = open;
    renderChat(key, navigation);
  } catch (error) {
    if (request !== pendingChat) return;
    detail.replaceChildren(empty(error.message), button("Back to list", () => noSelection()));
  }
}

function showNote(item) {
  chat = null;
  pendingChat += 1;
  selected = item;
  document.body.classList.add("show-detail");
  renderResults();
  const { header, actions } = detailHeader(item.title, item.cwd);
  if (item.session_available) {
    actions.append(button("Open in conversation", () => {
      setView("all");
      openChat(item.session_id, item.key);
    }, "button primary"));
  }
  actions.append(button("Remove from Notes", async (event) => {
    const control = event.currentTarget;
    control.disabled = true;
    try {
      await api("note", { data: { id: item.session_id, key: item.key, saved: false } });
      if (selected === item) noSelection();
      await loadList();
      toast("Message removed from Notes.");
    } catch (error) {
      toast(error.message);
    } finally {
      control.disabled = false;
    }
  }));
  const transcript = node("div", "transcript");
  const content = node("div", "transcript-inner");
  transcript.append(content);
  content.append(messageCard(item));
  detail.replaceChildren(header, transcript);
}

for (const control of document.querySelectorAll("[data-view]")) {
  control.addEventListener("click", () => setView(control.dataset.view));
}
query.addEventListener("input", () => {
  if (matchMedia("(max-width: 680px)").matches) document.body.classList.remove("show-detail");
  clearTimeout(queryTimer);
  page = 0;
  queryTimer = setTimeout(() => loadList(true), 170);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "/" && !event.metaKey && !event.ctrlKey
      && !event.target.matches("input, textarea, [contenteditable]")) {
    event.preventDefault();
    query.focus();
    query.select();
  }
});
$("previous").addEventListener("click", () => { page -= 1; loadList(true); });
$("next").addEventListener("click", () => { page += 1; loadList(true); });

async function pollStatus() {
  if (document.hidden) return;
  try {
    const next = await api("status");
    const revisionChanged = status?.revision !== next.revision;
    showStatus(next);
    if (revisionChanged) {
      if (view !== "notes") await loadList();
      if (chat && !chat.messages.length && selected?.id) {
        openChat(selected.id, selected.key, null, true);
      }
    }
  } catch {
    $("index-status").textContent = "Local server disconnected";
  }
}

noSelection();
loadList();
if (token) {
  setInterval(pollStatus, 4000);
  document.addEventListener("visibilitychange", pollStatus);
}
