"""Run the local Codex session browser and open its desktop entry point."""

from contextlib import closing
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from catalog import THREAD_ID
from index import PAGE_SIZE, QUERY_TERMS, SessionIndex, chat_page, find_messages, save_details, session_page


ROOT = Path(__file__).resolve().parent
LAUNCHER = ROOT.parents[1] / "bin" / "codex-thread-finder"
AUTH_HEADER = "X-Session-Browser-Token"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
KEY = re.compile(r"[0-9a-f]{32}")


def browser_dir(home):
    folder = home / "thread-finder"
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise OSError("The thread-finder data directory must be owned by you with mode 0700.")
    return folder


def terminal_environment(home):
    env = {**os.environ, "CODEX_HOME": str(home)}
    # A launch from a Codex tool session can carry its non-interactive settings.
    if any(env.get(key) for key in ("CODEX_CI", "CODEX_THREAD_ID", "CODEX_SESSION_ID")):
        env.pop("NO_COLOR", None)
    for key in (
        "CODEX_APPLY_PATCH_PRESERVE_LINE_ENDINGS", "CODEX_CI", "CODEX_MANAGED_BY_NPM",
        "CODEX_MANAGED_PACKAGE_ROOT", "CODEX_SESSION_ID", "CODEX_THREAD_ID",
        "CODEX_TOOL_CALL_ID", "CODEX_VERSION", "KONSOLE_DBUS_ACTIVATION_COOKIE",
        "KONSOLE_DBUS_SERVICE", "KONSOLE_DBUS_SESSION", "KONSOLE_DBUS_WINDOW",
    ):
        env.pop(key, None)
    return env


def notes_page(db, query, page):
    rows = db.execute("""
        SELECT n.*, s.id IS NOT NULL AS session_available, COALESCE(s.custom_title, '') AS custom_title
        FROM notes n LEFT JOIN browser_sessions s ON s.id=n.session_id
        ORDER BY n.saved_at DESC, n.session_id, n.key
    """)
    terms = [(phrase or word).casefold() for phrase, word in QUERY_TERMS.findall(query)]
    notes = []
    skipped = 0
    for row in rows:
        if terms:
            text = " ".join((row["title"], row["custom_title"], row["cwd"], row["body"])).casefold()
            if not all(term in text for term in terms):
                continue
        if skipped < page * PAGE_SIZE:
            skipped += 1
            continue
        notes.append(dict(row))
        if len(notes) > PAGE_SIZE:
            break
    return {"items": notes[:PAGE_SIZE], "more": len(notes) > PAGE_SIZE}


class BrowserHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_bytes(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                         "object-src 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, status=200):
        self.send_bytes(json.dumps(data).encode(), "application/json; charset=utf-8", status)

    def verify_request(self, authenticated=False, mutation=False):
        if self.headers.get("Host") != self.server.host:
            self.send_json({"error": "Invalid browser address."}, 403)
            return False
        if authenticated:
            supplied = self.headers.get(AUTH_HEADER, "")
            if not secrets.compare_digest(supplied.encode("utf-8"), self.server.token.encode("ascii")):
                self.send_json({"error": "Open the browser again with codex-thread-finder --browser."}, 401)
                return False
        if mutation and self.headers.get("Origin") != f"http://{self.server.host}":
            self.send_json({"error": "Invalid browser origin."}, 403)
            return False
        return True

    def do_GET(self):
        try:
            self.get()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, sqlite3.Error):
            logging.exception("Session browser read failed")
            self.send_json({"error": "Could not read the session index."}, 500)

    def get(self):
        url = urlsplit(self.path)
        if not self.verify_request(authenticated=url.path.startswith("/api/")):
            return
        if url.path in STATIC:
            name, content_type = STATIC[url.path]
            self.send_bytes((ROOT / name).read_bytes(), content_type)
            return
        if url.path == "/api/health":
            self.send_json({"service": "codex-session-browser"})
            return
        if url.path == "/api/status":
            self.send_json(self.server.index.status)
            return
        if url.path not in ("/api/sessions", "/api/chat", "/api/find", "/api/notes"):
            self.send_json({"error": "Page not found."}, 404)
            return

        try:
            params = {key: values[0] for key, values in parse_qs(url.query, max_num_fields=12).items()}
            query = params.get("q", "")[:400]
            page = max(0, min(10_000, int(params.get("page", "0"))))
            before = int(params["before"]) if "before" in params else None
            after = int(params["after"]) if "after" in params else None
            around = int(params["around"]) if "around" in params else None
            if any(value is not None and not 0 <= value < 2**63 for value in (before, after, around)):
                raise ValueError
        except ValueError:
            self.send_json({"error": "Invalid search or page."}, 400)
            return

        with closing(self.server.index.connect()) as db:
            if url.path == "/api/sessions":
                items, more = session_page(db, query, params.get("view") == "favorites", page)
                self.send_json({"items": items, "more": more, "status": self.server.index.status})
            elif url.path == "/api/notes":
                self.send_json(notes_page(db, query, page))
            else:
                thread_id = params.get("id", "")
                key = params.get("key", "")
                if not THREAD_ID.fullmatch(thread_id) or (key and not KEY.fullmatch(key)):
                    self.send_json({"error": "Invalid session or message."}, 400)
                    return
                if url.path == "/api/find":
                    # Other sessions also change the global revision. Only repeat
                    # the search when this session's indexing checkpoint moved.
                    row = db.execute("""
                        SELECT position, modified FROM checkpoints WHERE session_id=?
                    """, (thread_id,)).fetchone()
                    version = f"{row['position']}:{row['modified']}" if row else "missing"
                    if params.get("version") == version:
                        self.send_json({"unchanged": True})
                        return
                    matches = find_messages(db, thread_id, query) if query else []
                    self.send_json({"matches": matches, "version": version})
                    return
                chat = chat_page(db, thread_id, before, after, key, around, query)
                if chat is None:
                    self.send_json({"error": "This session is no longer in the local catalog."}, 404)
                else:
                    cwd = chat["session"]["cwd"]
                    if Path(cwd).is_absolute():
                        command = ["codex"]
                        if self.server.index.home != Path.home() / ".codex":
                            command[:0] = ["env", f"CODEX_HOME={self.server.index.home}"]
                        steps = [f"cd -- {shlex.quote(cwd)}"]
                        if chat["session"]["archived"]:
                            steps.append(shlex.join([*command, "unarchive", thread_id]))
                        steps.append(shlex.join([*command, "resume", thread_id]))
                        chat["command"] = " && ".join(steps)
                    self.send_json(chat)

    def do_POST(self):
        try:
            self.post()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, sqlite3.Error):
            logging.exception("Session browser update failed")
            self.send_json({"error": "Could not update the session browser."}, 500)

    def post(self):
        if not self.verify_request(authenticated=True, mutation=True):
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            limit = 32768 if self.path == "/api/details" else 4096
            if not 0 < size <= limit or self.headers.get_content_type() != "application/json":
                raise ValueError
            data = json.loads(self.rfile.read(size))
            thread_id = data["id"]
            if not isinstance(thread_id, str) or not THREAD_ID.fullmatch(thread_id):
                raise ValueError
            if self.path in ("/api/favorite", "/api/note") and type(data.get("saved")) is not bool:
                raise ValueError
            if self.path == "/api/note":
                if not isinstance(data.get("key"), str) or not KEY.fullmatch(data["key"]):
                    raise ValueError
            if self.path == "/api/details":
                title, note = data["custom_title"], data["session_note"]
                if not isinstance(title, str) or not isinstance(note, str):
                    raise ValueError
                if len(title) > 240 or len(note) > 4000 or "\x00" in title + note:
                    raise ValueError
                (title + note).encode("utf-8")
        except (ValueError, KeyError, TypeError):
            self.send_json({"error": "Invalid request."}, 400)
            return
        with closing(self.server.index.connect()) as db, db:
            if self.path == "/api/favorite":
                if data["saved"]:
                    result = db.execute("""
                        INSERT OR IGNORE INTO favorites
                        SELECT id, ? FROM sessions WHERE id=?
                    """, (time.time_ns(), thread_id))
                    if not result.rowcount and not db.execute(
                        "SELECT 1 FROM favorites WHERE session_id=?", (thread_id,)
                    ).fetchone():
                        self.send_json({"error": "Session not found."}, 404)
                        return
                else:
                    db.execute("DELETE FROM favorites WHERE session_id=?", (thread_id,))
            elif self.path == "/api/details":
                if not save_details(db, thread_id, title.strip(), note.strip()):
                    self.send_json({"error": "Star this session before editing its title and note."}, 409)
                    return
            elif self.path == "/api/note":
                if data["saved"]:
                    result = db.execute("""
                        INSERT OR IGNORE INTO notes
                        SELECT d.session_id, d.key, d.role, d.stamp, d.body, s.title, s.cwd, ?
                        FROM documents d JOIN sessions s ON s.id=d.session_id
                        WHERE d.session_id=? AND d.key=? LIMIT 1
                    """, (time.time_ns(), thread_id, data["key"]))
                    if not result.rowcount and not db.execute(
                        "SELECT 1 FROM notes WHERE session_id=? AND key=?", (thread_id, data["key"])
                    ).fetchone():
                        self.send_json({"error": "This message is no longer indexed."}, 404)
                        return
                else:
                    db.execute("DELETE FROM notes WHERE session_id=? AND key=?", (thread_id, data["key"]))
            elif self.path == "/api/resume":
                session = db.execute("SELECT cwd, available, archived FROM sessions WHERE id=?", (thread_id,)).fetchone()
                error = self.resume(thread_id, session, data.get("unarchive") is True)
                if error:
                    self.send_json({"error": error}, 409)
                    return
            else:
                self.send_json({"error": "Page not found."}, 404)
                return
        self.send_json({"ok": True})

    def resume(self, thread_id, session, unarchive):
        if not session or not session["available"]:
            return "The local session log is missing."
        if session["archived"] and not unarchive:
            return "This session is archived. Reopen it and choose Unarchive and resume."
        cwd = Path(session["cwd"])
        if not cwd.is_absolute() or not cwd.is_dir():
            return "The session’s saved working folder is unavailable."
        terminal = shutil.which("konsole")
        if not terminal or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return "A desktop terminal is unavailable. Use Copy command to resume from a terminal."
        shell = shutil.which(os.environ.get("SHELL") or "bash")
        if not shell:
            return "Your interactive shell is unavailable. Use Copy command to resume from a terminal."
        resume = [str(LAUNCHER), "--resume", thread_id]
        if unarchive:
            resume.append("--unarchive")
        # Use the default Konsole profile, and load the user's normal shell startup.
        script = f"{shlex.join(resume)}; exec {shlex.quote(shell)} -i"
        command = [terminal, "--workdir", str(cwd), "-e", shell, "-i", "-c", script]
        env = terminal_environment(self.server.index.home)
        process = subprocess.Popen(
            command, cwd=cwd, stdin=subprocess.DEVNULL, start_new_session=True, env=env,
        )
        try:
            if process.wait(timeout=0.25):
                return "Konsole could not open. Use Copy command to resume from a terminal."
        except subprocess.TimeoutExpired:
            threading.Thread(target=process.wait, daemon=True).start()
        return None


def open_browser(home, query, no_open):
    os.umask(0o077)
    folder = browser_dir(home)
    with (folder / "server.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise OSError("The browser is already running. Check your first terminal or browser tab.") from error

        with ThreadingHTTPServer(("127.0.0.1", 0), BrowserHandler) as server:
            server.host = f"127.0.0.1:{server.server_port}"
            server.token = secrets.token_urlsafe(32)
            server.index = SessionIndex(home, folder / "index.sqlite")
            with closing(server.index.connect()) as db:
                files, changed = server.index.refresh_catalog(db)
            server.index.publish_status(total=len(files), changed=changed)
            threading.Thread(target=server.index.run, daemon=True).start()
            fragment = urlencode({"access": server.token, "q": query})
            url = f"http://{server.host}/#{fragment}"
            print("Local browser running. Provided as is, without warranty. You accept all risk.")
            print("Press Ctrl+C here to stop it.", flush=True)
            opener = None if no_open else shutil.which("xdg-open")
            if opener:
                subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, start_new_session=True)
            else:
                print(f"Private URL: {url}", flush=True)
            server.serve_forever()
