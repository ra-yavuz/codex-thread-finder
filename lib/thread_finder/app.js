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
let chatSearch;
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

// Overlapping searches share a spinner. Only the latest one can clear it.
const indicators = new WeakMap();
function showProgress(target) {
  if (!target) return () => {};
  const timer = setTimeout(() => target.setAttribute("aria-busy", "true"), 160);
  clearTimeout(indicators.get(target));
  indicators.set(target, timer);
  return () => {
    clearTimeout(timer);
    if (indicators.get(target) !== timer) return;
    indicators.delete(target);
    target.removeAttribute("aria-busy");
  };
}

async function api(route, { params = {}, data, signal, busy } = {}) {
  const url = new URL("/api/" + route, location.origin);
  url.search = new URLSearchParams(params);
  const headers = { "X-Session-Browser-Token": token || "" };
  if (data) headers["Content-Type"] = "application/json";
  const done = showProgress(busy);
  try {
    const response = await fetch(url, {
      method: data ? "POST" : "GET", headers, signal,
      body: data ? JSON.stringify(data) : undefined,
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "The local browser request failed.");
    return payload;
  } finally {
    done();
  }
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
  label.setAttribute("aria-busy", String(!info.ready && !info.error));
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
    open.append(node("span", "result-title", item.custom_title || item.title));
    if (item.cwd) {
      const folder = node("span", "result-cwd", item.cwd);
      folder.title = item.cwd;
      open.append(folder);
    }
    const metadata = isNote
      ? [item.role === "user" ? "You" : "Codex", date(item.stamp, fmtDate)]
      : [date(item.updated, fmtDate), item.source, item.archived ? "Archived" : "", item.available ? "" : "Log missing"];
    open.append(node("span", "result-meta", metadata.filter(Boolean).join(" · ")));
    if (item.session_note) open.append(node("span", "excerpt session-note", item.session_note));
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
      signal: request.signal, busy: query.parentElement,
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

function closeChat() {
  chatSearch?.cancel();
  chatSearch = null;
  chat = null;
  pendingChat += 1;
}

function noSelection() {
  closeChat();
  selected = null;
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
    await api("favorite", { data: { id: item.id, saved: save }, busy: control });
    item.favorite = save;
    if (chat?.session.id === item.id) {
      chat.session.favorite = save;
      $("edit-details").hidden = !save;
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

const editor = $("details-dialog");
const titleInput = $("custom-title");
const noteInput = $("session-note");

function editFavorite() {
  const session = chat.session;
  titleInput.value = session.custom_title;
  titleInput.placeholder = session.title;
  noteInput.value = session.session_note;
  $("details-error").textContent = "";
  editor.showModal();
  titleInput.select();
}

$("cancel-details").addEventListener("click", () => editor.close());
$("details-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const session = chat.session;
  const custom_title = titleInput.value.trim();
  const session_note = noteInput.value.trim();
  const save = event.currentTarget.querySelector("[type=submit]");
  save.disabled = true;
  try {
    await api("details", { data: { id: session.id, custom_title, session_note }, busy: save });
    editor.close();
    if (chat?.session === session) {
      session.custom_title = custom_title;
      session.session_note = session_note;
      detail.querySelector("h2").textContent = custom_title || session.title;
      $("session-summary").textContent = session_note;
    }
    await loadList();
  } catch (error) {
    $("details-error").textContent = error.message;
  } finally {
    save.disabled = false;
  }
});

async function toggleNote(id, message, control) {
  const save = !message.saved;
  control.disabled = true;
  try {
    await api("note", { data: { id, key: message.key, saved: save }, busy: control });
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
  const body = node("p");
  if (message.parts) {
    // Alternating plain text and literal matches. Never parse chat content as HTML.
    for (const [i, text] of message.parts.entries()) {
      if (text) body.append(i % 2 ? node("mark", "", text) : text);
    }
  } else {
    body.textContent = message.body;
  }
  card.append(header, body);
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
    await api("resume", { data: { id: session.id, unarchive: Boolean(session.archived) }, busy: control });
    toast("Resume sent to Konsole.");
  } catch (error) {
    toast(error.message);
  } finally {
    control.disabled = false;
  }
}

class ChatSearch {
  constructor(id) {
    this.id = id;
    this.bar = $("chat-search-template").content.firstElementChild.cloneNode(true);
    this.input = this.bar.querySelector("input");
    this.count = this.bar.querySelector(".match-count");
    const [previous, next] = this.bar.querySelectorAll("button");
    previous.onclick = () => this.step(-1);
    next.onclick = () => this.step(1);
    this.marks = new Map();
    this.total = 0;
    this.input.addEventListener("input", () => this.reset());
    this.input.addEventListener("keydown", (event) => {
      if (event.isComposing) return;
      if (event.key === "Escape") {
        event.preventDefault();
        this.input.value = "";
        this.reset();
      } else if (event.key === "Enter") {
        event.preventDefault();
        if (this.timer) this.find();
        else this.step(event.shiftKey ? -1 : 1);
      }
    });
  }

  cancel() {
    clearTimeout(this.timer);
    this.timer = null;
    this.request?.abort();
  }

  reset() {
    this.cancel();
    this.total = 0;
    this.marks.clear();
    this.active = null;
    this.version = "";
    for (const body of detail.querySelectorAll(".message p")) {
      if (body.childElementCount) body.textContent = body.textContent;
    }
    this.term = this.input.value.trim();
    this.count.textContent = this.term ? "Searching…" : "";
    for (const control of this.bar.querySelectorAll("button")) control.disabled = true;
    if (this.term) this.timer = setTimeout(() => this.find(), 180);
  }

  async find(refresh = false) {
    this.cancel();
    const request = new AbortController();
    this.request = request;
    try {
      const params = { id: this.id, q: this.term, version: this.version };
      const data = await api("find", { params, signal: request.signal, busy: this.input.parentElement });
      if (request.signal.aborted || data.unchanged) return;
      this.version = data.version;
      const keep = refresh && this.total > 0;
      this.total = 0;
      this.groups = data.matches.map(([position, count]) => {
        const start = this.total;
        this.total += count;
        return { position, start, end: this.total };
      });
      for (const control of this.bar.querySelectorAll("button")) control.disabled = !this.total;
      if (!this.total) {
        this.count.textContent = "No matches";
        if (keep) this.loadPage();
      } else if (keep && this.current < this.total) {
        this.updateCount();
      } else {
        this.current = 0;
        this.loadPage({ around: this.groups[0].position });
      }
    } catch (error) {
      if (!request.signal.aborted && !refresh) this.count.textContent = "Search failed";
    } finally {
      if (this.request === request) this.request = null;
    }
  }

  updateCount() {
    this.count.textContent = (this.current + 1) + " of " + this.total;
  }

  step(direction) {
    if (!this.total) return;
    this.current = (this.current + direction + this.total) % this.total;
    const group = this.groups.find(group => group.end > this.current);
    if (this.marks.has(group.position)) {
      this.cancel();
      this.highlight(true);
    } else {
      this.loadPage({ around: group.position });
    }
  }

  highlight(scroll) {
    if (!this.total) return;
    this.updateCount();
    this.active?.classList.remove("current");
    const group = this.groups.find(group => group.end > this.current);
    this.active = this.marks.get(group.position)?.[this.current - group.start];
    if (this.active) {
      this.active.classList.add("current");
      if (scroll) this.active.scrollIntoView({ block: "center" });
    }
  }

  async loadPage(navigation) {
    if (this.timer || (!this.version && this.term && this.request)) return;
    this.cancel();
    const request = new AbortController();
    this.request = request;
    try {
      const data = await api("chat", {
        params: { id: this.id, q: this.term || "", ...navigation }, signal: request.signal,
        busy: this.input.parentElement,
      });
      if (request.signal.aborted) return;
      chat = { ...data, session: chat.session };
      renderTranscript("", navigation);
      this.highlight(navigation?.around !== undefined);
    } catch (error) {
      if (!request.signal.aborted) {
        if (navigation?.around !== undefined) this.count.textContent = "Load failed";
        toast(error.message);
      }
    } finally {
      if (this.request === request) this.request = null;
    }
  }
}

function renderChat(anchor) {
  const session = chat.session;
  const { header, actions } = detailHeader(session.custom_title || session.title, session.cwd);
  const summary = node("p", "session-note", session.session_note);
  summary.id = "session-summary";
  header.querySelector(".detail-heading").append(summary);
  const favorite = star(session.favorite, session.favorite ? "Remove favorite" : "Favorite session",
    (event) => toggleFavorite(session, event.currentTarget));
  favorite.id = "chat-favorite";
  const edit = button("Edit title & note", editFavorite);
  edit.id = "edit-details";
  edit.hidden = !session.favorite;
  actions.append(favorite, edit);
  if (chat.command) actions.append(button("Copy command", () => copyCommand(chat.command)));
  if (session.available && session.cwd) {
    actions.append(button(session.archived ? "Unarchive and resume" : "Resume in terminal",
      (event) => resume(session, event.currentTarget), "button primary"));
  }
  chatSearch = new ChatSearch(session.id);
  detail.replaceChildren(header, chatSearch.bar, node("div", "transcript"));
  renderTranscript(anchor);
}

function renderTranscript(anchor = "", navigation = null) {
  const session = chat.session;
  const transcript = detail.querySelector(".transcript");
  const content = node("div", "transcript-inner");
  transcript.replaceChildren(content);
  transcript.scrollTop = 0;
  chatSearch.marks.clear();
  let highlighted;
  if (anchor && !chat.anchor_found) content.append(empty("The original message is no longer in the chat index."));
  if (chat.older && chat.messages.length) {
    const toolbar = node("div", "transcript-nav");
    toolbar.append(button("Older messages", () =>
      chatSearch.loadPage({ before: chat.messages[0].position }), "button subtle"));
    content.append(toolbar);
  }
  for (const message of chat.messages) {
    const match = chat.anchor_found && message.key === anchor;
    const card = messageCard(message, session.id, match);
    content.append(card);
    if (message.parts) chatSearch.marks.set(message.position, card.querySelectorAll("mark"));
    if (match) highlighted = card;
  }
  if (!chat.messages.length) {
    const text = !session.available ? "The local session log is missing."
      : status?.ready ? "No chat messages have been indexed for this session."
      : "This session’s messages are still indexing.";
    content.append(empty(text), button("Refresh", () => chatSearch.loadPage()));
  } else if (chat.newer) {
    const toolbar = node("div", "transcript-nav");
    toolbar.append(
      button("Newer messages", () =>
        chatSearch.loadPage({ after: chat.messages.at(-1).position }), "button subtle"),
      button("Latest", () => chatSearch.loadPage(), "button subtle"),
    );
    content.append(toolbar);
  }
  if (highlighted) {
    transcript.scrollTop = highlighted.offsetTop - transcript.offsetTop - 12;
  } else if (!navigation && chat.messages.length) {
    transcript.scrollTop = transcript.scrollHeight;
  }
}

async function openChat(id, key = "") {
  closeChat();
  const request = pendingChat;
  selected = { id, key };
  document.body.classList.add("show-detail");
  renderResults();
  const loading = empty("Loading conversation…");
  loading.setAttribute("role", "status");
  detail.replaceChildren(loading);
  try {
    const open = await api("chat", { params: { id, key }, busy: loading });
    if (request !== pendingChat) return;
    chat = open;
    renderChat(key);
  } catch (error) {
    if (request !== pendingChat) return;
    detail.replaceChildren(empty(error.message), button("Back to list", () => noSelection()));
  }
}

function showNote(item) {
  closeChat();
  selected = item;
  document.body.classList.add("show-detail");
  renderResults();
  const { header, actions } = detailHeader(item.custom_title || item.title, item.cwd);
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
      await api("note", { data: { id: item.session_id, key: item.key, saved: false }, busy: control });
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
  if (document.querySelector("dialog[open]")) return;
  if (event.key.toLowerCase() === "f" && (event.ctrlKey || event.metaKey)
      && chatSearch && document.body.classList.contains("show-detail")) {
    event.preventDefault();
    chatSearch.input.focus();
    chatSearch.input.select();
    return;
  }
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
      if (chatSearch && !chatSearch.timer && !chatSearch.request) {
        if (chatSearch.term) chatSearch.find(true);
        else if (!chat.messages.length) chatSearch.loadPage();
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
