"""Read local Codex session metadata without changing Codex's stores."""

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3


THREAD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def read_titles(path):
    titles = {}
    try:
        with path.open(encoding="utf-8", errors="replace") as index:
            for line in index:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    thread_id = entry.get("id")
                    title = entry.get("thread_name")
                    if isinstance(thread_id, str) and isinstance(title, str) and title.strip():
                        titles[thread_id] = title
    except FileNotFoundError:
        pass
    return titles


def read_state(home):
    databases = [
        path for path in home.glob("state_*.sqlite")
        if path.stem[6:].isdigit()
    ]
    if not databases:
        return {}
    path = max(databases, key=lambda path: int(path.stem[6:]))
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
        if not columns:
            return {}
        names = "name" if "name" in columns else "NULL"
        times = [
            f"NULLIF({column}, 0)"
            for column in ("recency_at_ms", "updated_at_ms") if column in columns
        ]
        updated = ", ".join([*times, "updated_at * 1000", "0"])
        records = db.execute(f"""
            SELECT id, cwd, source, archived, rollout_path, {names} AS name,
                   SUBSTR(title, 1, 240) AS title, COALESCE({updated}) AS updated
            FROM threads
        """)
        return {row["id"]: row for row in records if THREAD_ID.fullmatch(row["id"] or "")}


def rollout_files(home):
    files = {}
    for folder in ("archived_sessions", "sessions"):
        for path in (home / folder).rglob("*.jsonl"):
            if not path.name.startswith("rollout-") or path.is_symlink():
                continue
            thread_id = path.stem[-36:]
            if THREAD_ID.fullmatch(thread_id):
                files.setdefault(thread_id, {})[str(path)] = (path, folder == "archived_sessions")
    return files


def read_metadata(path, thread_id):
    try:
        with path.open("rb") as stream:
            first = json.loads(stream.readline(2 * 1024 * 1024))
        if first.get("type") == "session_meta" and first["payload"].get("id") == thread_id:
            return first["payload"]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return {}


def source_label(source):
    if isinstance(source, str) and source.startswith("{"):
        try:
            source = json.loads(source)
        except ValueError:
            return "Other"
    if isinstance(source, dict):
        return "Subagent" if "subagent" in source else "Other"
    labels = {"cli": "CLI", "vscode": "App / IDE", "exec": "Exec"}
    return labels.get(source, "Other") if isinstance(source, str) else "Other"


def load_catalog(home):
    stored = read_state(home)
    files = rollout_files(home)
    titles = read_titles(home / "session_index.jsonl")
    for thread_id in sorted(stored.keys() | files.keys()):
        state = stored.get(thread_id)
        paths = files.get(thread_id, {})
        if state and state["rollout_path"] in paths:
            path, archived = paths[state["rollout_path"]]
        else:
            path, archived = next(iter(paths.values()), (None, False))
        if path:
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
        if state:
            fallback = state["name"] or titles.get(thread_id) or state["title"]
            cwd, updated, source = state["cwd"], state["updated"], state["source"]
            if not path:
                archived = bool(state["archived"])
        else:
            meta = read_metadata(path, thread_id)
            fallback = titles.get(thread_id)
            cwd, updated, source = meta.get("cwd", ""), stat.st_mtime_ns // 1_000_000, meta.get("source")
        title = " ".join((fallback or "").split()) or f"Session {thread_id[:8]}"
        yield {
            "id": thread_id, "title": title[:240],
            "original_title": title[:240], "cwd": cwd or "", "updated": updated,
            "source": source_label(source), "archived": bool(archived),
            "path": path, "stat": stat if path else None,
        }
