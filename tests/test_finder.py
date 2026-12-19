"""Run the picker and the local browser against a fictional Codex home."""

import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen


FINDER = Path(__file__).resolve().parents[1] / "bin/codex-thread-finder"
PARSER = "00000000-0000-4000-8000-000000000001"
LAYOUT = "00000000-0000-4000-8000-000000000002"


class FinderTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.home = self.root / "codex"
        self.home.mkdir()
        self.cwd = self.root / "Parser's tests"
        self.cwd.mkdir()
        self.env = {**os.environ, "CODEX_HOME": str(self.home)}
        self.state = self.home / "state_5.sqlite"
        sessions = self.home / "sessions"
        sessions.mkdir()
        rollout = sessions / f"rollout-fictional-{PARSER}.jsonl"
        events = [
            {"type": "session_meta", "payload": {"id": PARSER, "cwd": str(self.cwd), "source": "cli"}},
            {"type": "response_item", "payload": {
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "Check the fictional marzipan grammar."}],
            }},
        ]
        rollout.write_text("".join(json.dumps(event) + "\n" for event in events))
        with sqlite3.connect(self.state) as db:
            db.execute("""CREATE TABLE threads (
                id TEXT, cwd TEXT, title TEXT, updated_at INTEGER, source TEXT,
                archived INTEGER, rollout_path TEXT
            )""")
            db.executemany("INSERT INTO threads VALUES (?, ?, ?, ?, 'cli', 0, ?)", [
                (PARSER, str(self.cwd), "Parser tests", 1000, str(rollout)),
                (LAYOUT, str(self.root), "Button spacing", 2000, ""),
            ])

    def list(self, *arguments):
        return subprocess.check_output(
            [FINDER, "--list", *arguments], env=self.env, text=True, timeout=10
        )

    def test_live_catalog_and_frequency(self):
        self.assertIn("1. Button spacing", self.list())
        self.assertIn("1. Parser tests", self.list("pArSeR"))
        (self.home / "resume-codex-launches.log").write_text(PARSER + "\n")
        self.assertIn("1. Parser tests", self.list())
        with sqlite3.connect(self.state) as db:
            db.execute("UPDATE threads SET title = 'Parser regressions' WHERE id = ?", (PARSER,))
        self.assertIn("1. Parser regressions", self.list("regressions"))

    def test_launch_uses_saved_folder_and_id(self):
        codex = self.root / "codex-bin"
        codex.mkdir()
        executable = codex / "codex"
        executable.write_text("#!/bin/sh\npwd\nprintf '%s\\n' \"$@\"\n")
        executable.chmod(0o755)
        env = {**self.env, "PATH": f"{codex}:{self.env['PATH']}"}
        output = subprocess.check_output([FINDER, "--resume", PARSER], env=env, text=True, timeout=10)
        self.assertEqual(output.splitlines(), [str(self.cwd), "resume", PARSER])

    def test_browser_search_and_access(self):
        log = self.root / "browser-output"
        with log.open("w") as output:
            process = subprocess.Popen(
                [FINDER, "--no-open"], env=self.env, stdout=output, stderr=output
            )
            try:
                url = None
                for _ in range(100):
                    match = re.search(r"Private URL: (\S+)", log.read_text())
                    if match or process.poll() is not None:
                        url = match[1] if match else None
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(url, "The browser did not start.")
                address = urlsplit(url)
                base = f"{address.scheme}://{address.netloc}"
                token = parse_qs(address.fragment)["access"][0]
                headers = {"X-Session-Browser-Token": token}
                with self.assertRaises(HTTPError) as unauthenticated:
                    urlopen(f"{base}/api/sessions", timeout=3)
                self.assertEqual(unauthenticated.exception.code, 401)
                unauthenticated.exception.close()

                items = []
                for _ in range(100):
                    query = Request(f"{base}/api/sessions?q=marzipan", headers=headers)
                    with urlopen(query, timeout=3) as response:
                        items = json.load(response)["items"]
                    if items:
                        break
                    time.sleep(0.05)
                self.assertEqual([item["id"] for item in items], [PARSER])
                request = Request(f"{base}/api/chat?id={PARSER}", headers=headers)
                with urlopen(request, timeout=3) as response:
                    chat = json.load(response)
                self.assertIn("marzipan", chat["messages"][0]["body"])
                self.assertIn(PARSER, chat["command"])
                index = self.home / "thread-finder/index.sqlite"
                self.assertEqual(index.parent.stat().st_mode & 0o777, 0o700)
                self.assertEqual(index.stat().st_mode & 0o777, 0o600)
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
