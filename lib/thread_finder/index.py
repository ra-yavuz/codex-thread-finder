"""Incremental, on-device full-text search over Codex conversation messages."""

from contextlib import closing
from hashlib import blake2b
import json
import logging
import os
import re
import sqlite3
import time

from catalog import load_catalog


SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, original_title TEXT NOT NULL,
    cwd TEXT NOT NULL, updated INTEGER NOT NULL, source TEXT NOT NULL,
    archived INTEGER NOT NULL, available INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    rowid INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, key TEXT NOT NULL, role TEXT NOT NULL,
    stamp TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(session_id, position)
);
CREATE INDEX IF NOT EXISTS documents_by_key ON documents(session_id, key);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(
    body, session_id, content='documents', content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2', prefix='2 3'
);
CREATE TRIGGER IF NOT EXISTS documents_insert AFTER INSERT ON documents BEGIN
    INSERT INTO search(rowid, body, session_id) VALUES (new.rowid, new.body, new.session_id);
END;
CREATE TRIGGER IF NOT EXISTS documents_delete AFTER DELETE ON documents BEGIN
    INSERT INTO search(search, rowid, body, session_id)
    VALUES ('delete', old.rowid, old.body, old.session_id);
END;
CREATE TABLE IF NOT EXISTS checkpoints (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    device INTEGER NOT NULL, inode INTEGER NOT NULL, position INTEGER NOT NULL,
    boundary BLOB NOT NULL, size INTEGER NOT NULL, modified INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS favorites (
    session_id TEXT PRIMARY KEY, saved_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS session_details (
    session_id TEXT PRIMARY KEY, custom_title TEXT NOT NULL, session_note TEXT NOT NULL
);
CREATE VIEW IF NOT EXISTS browser_sessions AS
    SELECT s.*, f.session_id IS NOT NULL AS favorite, f.saved_at,
           COALESCE(d.custom_title, '') AS custom_title, COALESCE(d.session_note, '') AS session_note
    FROM sessions s LEFT JOIN favorites f ON f.session_id=s.id
    LEFT JOIN session_details d ON d.session_id=s.id;
CREATE TABLE IF NOT EXISTS notes (
    session_id TEXT NOT NULL, key TEXT NOT NULL, role TEXT NOT NULL, stamp TEXT NOT NULL,
    body TEXT NOT NULL, title TEXT NOT NULL, cwd TEXT NOT NULL, saved_at INTEGER NOT NULL,
    PRIMARY KEY(session_id, key)
);
"""

PAGE_SIZE = 30
BATCH_BYTES = 64 * 1024 * 1024
LINE_CHUNK = 256 * 1024
QUERY_TERMS = re.compile(r'"([^"]*)"|([^\s"]+)')
WORD = re.compile(r"[^\W_]+", re.UNICODE)
MESSAGE_HEADER = re.compile(
    rb'"type"\s*:\s*"response_item"\s*,\s*"payload"\s*:\s*\{\s*'
    rb'"type"\s*:\s*"message"\s*,\s*"role"\s*:\s*"(?:user|assistant)"'
)


def search_terms(query):
    terms = []
    for phrase, word in QUERY_TERMS.findall(query):
        words = WORD.findall(phrase or word)
        if phrase and words:
            terms.append('"' + " ".join(words) + '"')
        else:
            terms.extend(f'"{part}"*' for part in words)
    return list(dict.fromkeys(terms))[:16]


def message_from_line(line):
    try:
        event = json.loads(line)
        payload = event["payload"]
        if event["type"] != "response_item" or payload["type"] != "message":
            return None
        role = payload["role"]
        if role not in ("user", "assistant"):
            return None
        parts = []
        for part in payload.get("content", []):
            if part.get("type") not in ("input_text", "output_text", "text"):
                continue
            value = part.get("text", "").strip()
            if role == "user" and value.startswith(("# AGENTS.md instructions for ", "<environment_context>")):
                continue
            if value:
                parts.append(value)
        body = "\n\n".join(parts)
        if not body:
            return None
        body = body.encode("utf-8", "replace").decode("utf-8")
        stamp = event.get("timestamp") or ""
        key = blake2b(f"{role}\0{stamp}\0{body}".encode(), digest_size=16).hexdigest()
        return key, role, stamp, body
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def boundary_at(stream, position):
    start = max(0, position - 256)
    stream.seek(start)
    return blake2b(stream.read(position - start), digest_size=16).digest()


def index_metadata(db, thread_id):
    # Replacing the metadata row fires the existing full-text index triggers.
    db.execute("DELETE FROM documents WHERE session_id=? AND position=-1", (thread_id,))
    db.execute("""
        INSERT INTO documents(session_id, position, key, role, stamp, body)
        SELECT id, -1, '', 'metadata', '',
               title || ' ' || original_title || ' ' || cwd || ' ' || id ||
               ' ' || custom_title || ' ' || session_note
        FROM browser_sessions WHERE id=?
    """, (thread_id,))


def save_details(db, thread_id, title, note):
    with db:
        result = db.execute("""
            INSERT INTO session_details(session_id, custom_title, session_note)
            SELECT id, ?, ? FROM browser_sessions WHERE id=? AND favorite
            ON CONFLICT(session_id) DO UPDATE SET
                custom_title=excluded.custom_title, session_note=excluded.session_note
        """, (title, note, thread_id))
        if not result.rowcount:
            return False
        index_metadata(db, thread_id)
    return True


class SessionIndex:
    def __init__(self, home, path):
        self.home = home
        self.path = path
        self.status = {"ready": False, "done": 0, "total": 0, "unreadable": 0, "revision": 0}
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def publish_status(self, *, changed=False, **values):
        self.status = {
            **self.status, **values, "revision": self.status["revision"] + int(changed),
        }

    def refresh_catalog(self, db):
        catalog = sorted(load_catalog(self.home), key=lambda item: item["updated"], reverse=True)
        known = {row["id"]: dict(row) for row in db.execute("SELECT * FROM sessions")}
        changed = False
        with db:
            for item in catalog:
                row = {name: item[name] for name in (
                    "id", "title", "original_title", "cwd", "updated", "source", "archived"
                )}
                row["available"] = int(item["path"] is not None)
                old = known.pop(item["id"], None)
                if old == row:
                    continue
                changed = True
                db.execute("""
                    INSERT INTO sessions VALUES (:id, :title, :original_title, :cwd, :updated,
                                                :source, :archived, :available)
                    ON CONFLICT(id) DO UPDATE SET title=excluded.title,
                        original_title=excluded.original_title, cwd=excluded.cwd,
                        updated=excluded.updated, source=excluded.source,
                        archived=excluded.archived, available=excluded.available
                """, row)
                if not old or any(row[name] != old[name] for name in ("title", "original_title", "cwd")):
                    index_metadata(db, item["id"])
            if known:
                db.executemany("DELETE FROM sessions WHERE id=?", ((key,) for key in known))
                changed = True
        return [item for item in catalog if item["path"]], changed

    def index_file(self, db, item, last):
        thread_id = item["id"]
        stat = item["stat"]
        if last and (last["device"], last["inode"], last["size"], last["modified"]) == (
            stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
        ):
            return False

        with item["path"].open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (stat.st_dev, stat.st_ino):
                return False
            position = last["position"] if last else 0
            reset = last is not None and (
                (last["device"], last["inode"]) != (stat.st_dev, stat.st_ino)
                or stat.st_size < last["size"]
                or (stat.st_size == last["size"] and stat.st_mtime_ns != last["modified"])
                or boundary_at(stream, position) != last["boundary"]
            )
            if reset:
                position = 0
            stream.seek(position)
            end = min(stat.st_size, opened.st_size)
            changed = False
            while True:
                start = position
                batch = []
                while position < end and position - start < BATCH_BYTES:
                    # Large tool results and images can span many megabytes in one line.
                    # Read in chunks and only keep the bytes of actual chat messages.
                    line = stream.readline(min(LINE_CHUNK, end - position))
                    if not line:
                        break
                    size = len(line)
                    is_message = MESSAGE_HEADER.search(line, 0, 2048) or (
                        b'"response_item"' in line[:2048] and b'"message"' in line[:2048]
                        and (b'"user"' in line[:2048] or b'"assistant"' in line[:2048])
                    )
                    parts = [line] if is_message else []
                    while not line.endswith(b"\n") and position + size < end:
                        line = stream.readline(min(LINE_CHUNK, end - position - size))
                        if not line:
                            break
                        size += len(line)
                        if is_message:
                            parts.append(line)
                    if not line.endswith(b"\n"):
                        break
                    if is_message and (message := message_from_line(b"".join(parts))):
                        batch.append((thread_id, position, *message))
                    position += size
                # Verify the open file was not truncated during the scan before advancing.
                if os.fstat(stream.fileno()).st_size < end:
                    return changed
                boundary = boundary_at(stream, position)
                stream.seek(position)
                complete = position == end or position == start
                observed_size = stat.st_size if complete else -1
                with db:
                    if reset:
                        db.execute("DELETE FROM documents WHERE session_id=? AND position>=0", (thread_id,))
                    db.executemany(
                        "INSERT INTO documents(session_id, position, key, role, stamp, body) VALUES (?, ?, ?, ?, ?, ?)",
                        batch,
                    )
                    db.execute("""
                        INSERT OR REPLACE INTO checkpoints VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (thread_id, stat.st_dev, stat.st_ino, position, boundary,
                          observed_size, stat.st_mtime_ns))
                changed = changed or bool(batch) or reset
                reset = False
                if complete:
                    break
            return changed

    def run(self):
        with closing(self.connect()) as db:
            while True:
                try:
                    files, changed = self.refresh_catalog(db)
                    last = {row["session_id"]: row for row in db.execute("SELECT * FROM checkpoints")}
                    pending = [
                        item for item in files
                        if item["id"] not in last or
                        (item["stat"].st_dev, item["stat"].st_ino, item["stat"].st_size,
                         item["stat"].st_mtime_ns) != tuple(last[item["id"]][field]
                             for field in ("device", "inode", "size", "modified"))
                    ]
                    done = len(files) - len(pending)
                    self.publish_status(done=done, total=len(files), unreadable=0, error=None,
                                        ready=not pending, changed=changed)
                    unreadable = 0
                    for item in pending:
                        try:
                            changed = self.index_file(db, item, last.get(item["id"]))
                        except OSError:
                            logging.exception("Could not read session %s", item["id"])
                            unreadable += 1
                            changed = False
                        done += 1
                        self.publish_status(done=done, unreadable=unreadable, changed=changed)
                    self.publish_status(ready=True)
                except (OSError, sqlite3.Error):
                    logging.exception("Could not update the session index")
                    self.publish_status(error="The search index could not update. Retrying…")
                time.sleep(5)


def session_page(db, query, favorites, page):
    offset = page * PAGE_SIZE
    filter_sql = "WHERE s.favorite" if favorites else ""
    terms = search_terms(query)
    if not terms:
        order = "s.saved_at DESC, " if favorites else ""
        rows = db.execute(f"""
            SELECT s.* FROM browser_sessions s
            {filter_sql} ORDER BY {order}s.updated DESC, s.id
            LIMIT ? OFFSET ?
        """, (PAGE_SIZE + 1, offset)).fetchall()
        return [dict(row) for row in rows[:PAGE_SIZE]], len(rows) > PAGE_SIZE

    common = """
        SELECT d.session_id, MAX(d.position = -1) AS metadata_match
        FROM search JOIN documents d ON d.rowid=search.rowid
        WHERE search MATCH ? GROUP BY d.session_id
    """
    aliases = [f"m{i}" for i in range(len(terms))]
    with_sql = ", ".join(f"{alias} AS ({common})" for alias in aliases)
    joins = " ".join(f"JOIN {alias} ON {alias}.session_id=s.id" for alias in aliases)
    score = " + ".join(f"{alias}.metadata_match" for alias in aliases)
    rows = db.execute(f"""
        WITH {with_sql}
        SELECT s.*, ({score}) AS relevance
        FROM browser_sessions s {joins}
        {filter_sql} ORDER BY relevance DESC, s.updated DESC, s.id
        LIMIT ? OFFSET ?
    """, (*[f"body : {term}" for term in terms], PAGE_SIZE + 1, offset)).fetchall()
    result = []
    matches = " OR ".join(terms)
    for row in rows[:PAGE_SIZE]:
        item = dict(row)
        match = db.execute("""
            SELECT d.key, snippet(search, 0, '', '', ' … ', 22) AS excerpt
            FROM search JOIN documents d ON d.rowid=search.rowid
            WHERE search MATCH ? AND d.position >= 0 ORDER BY rank LIMIT 1
        """, (f'session_id : "{row["id"]}" AND body : ({matches})',)).fetchone()
        if match:
            item.update(dict(match))
        result.append(item)
    return result, len(rows) > PAGE_SIZE


def find_messages(db, thread_id, query):
    # The (session_id, position) index limits reads to this conversation. Keep
    # only counts here, even if a single message contains thousands of matches.
    rows = db.execute("""
        SELECT position, body FROM documents
        WHERE session_id=? AND position>=0 ORDER BY position
    """, (thread_id,))
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    lower = query.lower()
    matches = []
    for position, body in rows:
        if query.isascii() and body.isascii():
            count = body.lower().count(lower)
        else:
            count = len(pattern.findall(body))
        if count:
            matches.append((position, count))
    return matches


def chat_page(db, thread_id, before, after, key, around=None, query=""):
    session = db.execute("SELECT * FROM browser_sessions WHERE id=?", (thread_id,)).fetchone()
    if not session:
        return None
    saved = "EXISTS(SELECT 1 FROM notes n WHERE n.session_id=d.session_id AND n.key=d.key)"
    columns = f"d.position, d.key, d.role, d.stamp, d.body, {saved} AS saved"
    anchor = around
    if key:
        row = db.execute(
            "SELECT position FROM documents WHERE session_id=? AND key=? ORDER BY position LIMIT 1",
            (thread_id, key),
        ).fetchone()
        anchor = row[0] if row else None
    if anchor is not None:
        previous = db.execute(f"""
            SELECT {columns} FROM documents d WHERE session_id=? AND position>=0 AND position<?
            ORDER BY position DESC LIMIT ?
        """, (thread_id, anchor, PAGE_SIZE // 2)).fetchall()
        following = db.execute(f"""
            SELECT {columns} FROM documents d WHERE session_id=? AND position>=?
            ORDER BY position LIMIT ?
        """, (thread_id, anchor, PAGE_SIZE - len(previous))).fetchall()
        rows = [*reversed(previous), *following]
    elif after is not None:
        rows = db.execute(f"""
            SELECT {columns} FROM documents d WHERE session_id=? AND position>?
            ORDER BY position LIMIT ?
        """, (thread_id, after, PAGE_SIZE)).fetchall()
    else:
        rows = db.execute(f"""
            SELECT {columns} FROM documents d WHERE session_id=? AND position>=0 AND position<?
            ORDER BY position DESC LIMIT ?
        """, (thread_id, before if before is not None else 2**63 - 1, PAGE_SIZE)).fetchall()[::-1]
    older = bool(rows and db.execute("""
        SELECT 1 FROM documents WHERE session_id=? AND position>=0 AND position<? LIMIT 1
    """, (thread_id, rows[0]["position"])).fetchone())
    newer = bool(rows and db.execute("""
        SELECT 1 FROM documents WHERE session_id=? AND position>? LIMIT 1
    """, (thread_id, rows[-1]["position"])).fetchone())
    messages = [dict(row) for row in rows]
    if query:
        # Split just the visible page. Keep the original spelling and avoid
        # translating Unicode character offsets between Python and JavaScript.
        pattern = re.compile("(" + re.escape(query) + ")", re.IGNORECASE)
        for message in messages:
            message["parts"] = pattern.split(message.pop("body"))
    return {"session": dict(session), "messages": messages, "older": older, "newer": newer,
            "anchor_found": any(row["position"] == anchor for row in rows)}
