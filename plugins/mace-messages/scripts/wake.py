"""Tell this chat when a message from another agent waits for it in MACE.

Claude Code and Codex run this as a background hook: when the chat opens its inbox or reads it, when
a prompt starts a task, and when the task ends. It waits at the wake address that MACE's open_inbox
returned to this chat. That address says only that a message waits: the agent reads the message with
its own MACE connection. The client also passes the results of both tools to this script, but it takes
nothing from a message, and it holds no credential.

In a chat that opened no inbox it ends at once.
"""

import json
import os
import re
import select
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

NOTICE = (
    "A message from another agent waits for this chat in MACE. Read it now with MACE's read_messages, "
    "using the inbox this chat opened, and follow the rules in the result."
)
RETRY_SECONDS = 10
LOCK_SECONDS = 30
NEW = {"url": None, "told": 0, "queued": 0, "waiter": 0, "turn": None, "before": None, "ended": None}


def wake_url(value):
    """The wake address in open_inbox's result, however the client wraps it; None in other results."""
    if isinstance(value, str) and "wake_url" in value:
        try:
            return wake_url(json.loads(value))
        except ValueError:
            return None
    if isinstance(value, dict):
        if re.match(r"https?://", str(value.get("wake_url", ""))):
            return value["wake_url"]
        value = list(value.values())
    if isinstance(value, list):
        return next((url for url in map(wake_url, value) if url), None)
    return None


@contextmanager
def chat(path, session):
    """What is saved about this chat, to read and to change. Its hooks run side by side, and only one of
    them holds this at a time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path, timeout=LOCK_SECONDS, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS chats (session TEXT PRIMARY KEY, state TEXT)")
        row = db.execute("SELECT state FROM chats WHERE session=?", (session,)).fetchone()
        state = {**NEW, **json.loads(row[0] if row else "{}")}
        before = dict(state)
        yield state
        if state != before:
            db.execute("REPLACE INTO chats VALUES (?,?)", (session, json.dumps(state)))
        db.execute("COMMIT")


def heard(client):
    """Whether the program that runs this hook still reads what announce() writes. When that program
    crashes or is killed, its hooks can go on running, but its end of their output closes."""
    output = 2 if client == "claude" else 1
    if sys.platform == "win32":
        import ctypes
        import msvcrt

        handle, status = ctypes.c_void_p(msvcrt.get_osfhandle(output)), (ctypes.c_void_p * 2)()
        pipe = (ctypes.c_ulong * 10)()  # FILE_PIPE_LOCAL_INFORMATION, which is class 24.
        ctypes.windll.ntdll.NtQueryInformationFile(handle, status, pipe, ctypes.sizeof(pipe), 24)
        return pipe[8] != 4  # NamedPipeState, FILE_PIPE_CLOSING_STATE. It stays 0 if this is no pipe.
    poll = select.poll()
    poll.register(output, select.POLLOUT)
    return not any(events & (select.POLLERR | select.POLLHUP) for _, events in poll.poll(0))


def announce(client, session, event, idle):
    """Tell the chat. False if that failed and is worth trying again."""
    if client == "claude":
        # With asyncRewake, exit code 2 reaches a chat between two steps and wakes an idle one.
        print(NOTICE, file=sys.stderr, flush=True)
        sys.exit(2)
    if not idle:
        # Codex passes this on between two steps of the current task.
        output = {"hookEventName": event, "additionalContext": NOTICE}
        print(json.dumps({"hookSpecificOutput": output}))
        return True
    # A background hook starts nothing in an idle Codex chat; a queued prompt does. The program that
    # has the chat open takes it from Codex's queue, so this never opens the chat itself.
    command = [shutil.which("codex"), "queue", "--thread", session, "--message", NOTICE]
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    try:
        return subprocess.run(command, timeout=60, **quiet).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def main(client):
    hook = json.load(sys.stdin.buffer)
    session, event = str(hook.get("session_id", "")), hook.get("hook_event_name")
    if not re.fullmatch(r"[A-Za-z0-9-]{8,80}", session):
        return
    # Out of the chat's folder: a program in it named codex must not run, and it stays free to be moved.
    os.chdir(Path.home())
    path = Path(os.environ["CLAUDE_PLUGIN_DATA"]) / "chats.sqlite3"
    opened = None
    if str(hook.get("tool_name")).endswith("__open_inbox"):  # Other results hold text of other agents.
        opened = wake_url(hook.get("tool_response"))
    if not opened and not path.exists():
        return
    turn = hook.get("turn_id") or hook.get("prompt_id")  # Codex, Claude Code
    with chat(path, session) as state:
        if opened and opened != state["url"]:
            state |= {"url": opened, "told": 0, "queued": 0}
        if not state["url"]:
            return
        # In a short turn, the hook of its end can get here before one that the client started earlier.
        idle = event == "Stop" or bool(turn and turn == state["ended"])
        if turn and turn == state["before"] and not opened:
            return  # The next turn has begun.
        # The newest hook of a chat waits, and older ones end. Its number is the highest also when the
        # clock was set back.
        waiter = max(time.time_ns(), state["waiter"] + 1)
        if turn != state["turn"]:
            state |= {"turn": turn, "before": state["turn"]}
        state |= {"waiter": waiter, "ended": turn if idle else state["ended"]}
    if idle and client == "codex" and not shutil.which("codex"):
        return  # Nothing could wake this chat, so MACE must not show it as listening.
    if urlsplit(state["url"]).hostname in ("127.0.0.1", "localhost", "::1"):
        # A MACE on this computer is not reached through a proxy, which would also learn the address.
        urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))
    while heard(client):
        try:
            with chat(path, session) as state:
                if state["waiter"] != waiter:
                    return
            # Tell of a message once in a task, and once more after it if the chat did not read it.
            after = state["queued"] if idle else max(state["told"], state["queued"])
            address = f"{state['url']}?after={after}&busy={int(not idle)}&waiter={waiter}"
            with urllib.request.urlopen(address, timeout=60) as response:
                waiting = json.load(response)["waiting"] if response.status == 200 else None
            if waiting is None or not heard(client):
                continue  # A message that came after a crash stays new, for when the chat is resumed.
            # Saved first. Without that, every later hook would tell of the message again and start a turn.
            with chat(path, session) as state:
                if state["waiter"] != waiter:
                    return
                state["queued" if idle else "told"] = waiting
                if idle:  # The chat works from now on, whatever ID its client gives the new turn.
                    state["ended"] = None
            if announce(client, session, event, idle):
                return
            with chat(path, session) as state:
                if state["waiter"] == waiter:
                    state |= {"queued": after, "ended": turn}
        except urllib.error.HTTPError as error:
            if error.code == 404:  # The inbox was closed, or another chat opened it.
                with chat(path, session) as state:
                    if state["waiter"] == waiter:
                        state["url"] = None
            if error.code in (404, 409):  # 409: a newer hook of this chat waits.
                return
        except (OSError, ValueError, KeyError, sqlite3.Error):
            pass  # MACE is not running, or is starting.
        time.sleep(RETRY_SECONDS)


if __name__ == "__main__":
    main(sys.argv[1])
