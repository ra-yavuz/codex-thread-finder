# Codex Thread Finder

> Find the Codex thread you were working in and reopen it in its original folder.

Run the terminal picker from any directory. It puts frequently reopened threads
near the top and shows each title beside its saved folder. Search by title,
folder, or thread ID. Pick a number to resume, or enter `c 3` to print the
command for thread 3.

The optional local browser can search message text in saved session logs.
It also lets you star threads, save messages as notes, and copy resume commands.

## Install

Requires Python 3.10+ and the Codex CLI on Linux. Browser mode also needs
SQLite FTS5, which is included in most Linux Python builds, and a desktop browser.
One-click opening from the browser uses Konsole. The copyable command works
in any compatible shell.

```sh
git clone https://github.com/ra-yavuz/codex-thread-finder.git
cd codex-thread-finder
./bin/codex-thread-finder
```

To use it from any directory, keep the checkout and link the executable into
a directory on your PATH:

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/bin/codex-thread-finder" ~/.local/bin/codex-thread-finder
```

## Use

```sh
codex-thread-finder
codex-thread-finder parser
codex-thread-finder --all
codex-thread-finder --list
codex-thread-finder --browser
```

The terminal picker reads the local Codex thread database on each run. It shows
15 results by default and uses local launcher selections, optional Konsole tab
records, and recent activity for ranking. `--all` shows every matching,
unarchived interactive thread. Missing working folders are flagged in the list.

### Search one conversation

Open a session in the browser and use **Find in this chat** or press Ctrl+F.
It searches the full indexed conversation for the text you type, including
partial words and punctuation. Matching ignores case. The counter includes
every occurrence, even when several appear in one message. Use the arrows,
Enter or Shift+Enter to move between matches. Escape clears the search.
The search box at the top keeps your library search.

### Organize favorites

Star a session, then select **Edit title & note**. Give it a short name and
write down what to pick up next. The library search finds your custom title,
the original title, and the session note. Clear the title to restore the
original. Removing the star keeps your edits. Star the session again to edit them.

These changes stay in the local browser index. Codex keeps its original thread
name. The star beside an individual message still saves that message to **Notes**.

### Local storage

Browser mode starts a server protected by a private access token on `127.0.0.1` and
copies searchable message text from local Codex JSONL logs into an index at
`$CODEX_HOME/thread-finder/` (normally `~/.codex/thread-finder/`). Favorites
and saved messages are stored there too. Stop the browser with Ctrl+C in
the terminal that started it. `--no-open` prints the private access URL
instead of opening it. Keep that URL and the index private. The terminal
picker stores selected thread IDs in `resume-codex-launches.log` under your
Codex home. The finder does its lookup and indexing locally and leaves
resuming and unarchiving to Codex.

Supported records come from local Codex state databases and session logs.
Cloud-only threads and history stored without a compatible JSONL rollout are
outside the browser's message search. Codex can change these storage formats.

## Check

```sh
python3 -m unittest discover -s tests
```

[Project page](https://ra-yavuz.github.io/codex-thread-finder/) ·
[Article](https://ramazan-yavuz.tr/articles/find-the-codex-thread-you-meant-to-resume.html)

## License and disclaimer

MIT. Copyright 2026 Ramazan Yavuz. Provided as is, without warranty of any kind.
You accept all risk from installing and using the software.
