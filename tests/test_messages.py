"""Messages between agents: inboxes, who may write to whom, the wake address, and the plugin's script."""

import importlib.util
import io
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from test_agent_security import connect, refused, setup  # noqa: F401
from test_upload import stranger

from mace import messages
from mace.auth import request_origin

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "mace-messages"
SESSION = "0123abcd-0000-4000-8000-00000000beef"


@pytest.fixture
def pair(setup):  # noqa: F811
    """Two connections with an open inbox each: research and reviewer."""
    client, service, project = setup
    made = {}
    for label, name in (("Claude Code", "research"), ("Codex", "reviewer")):
        created, agent = connect(client, label, capabilities=["messages"])
        opened = service.call("open_inbox", agent, project_id=project, inbox=name)
        made[name] = (agent, urlsplit(opened["wake_url"]).path, created["id"])
    return client, service, project, made


def send(service, project, made, text="Please check the page.", by="research", to="reviewer", **more):
    return service.call("send_message", made[by][0], project_id=project, inbox=by, to=to, text=text, **more)


def read(service, project, made, name="reviewer"):
    return service.call("read_messages", made[name][0], project_id=project, inbox=name)


def test_a_message_arrives_once_with_its_sender_and_the_rules(pair):
    client, service, project, made = pair
    sent = send(service, project, made, "  Check concepts/plan.  ", interrupt=True)
    assert sent["to"] == "reviewer" and sent["listening"] is False
    got = read(service, project, made)
    (message,) = got["messages"]
    assert (message["from"], message["agent"], message["text"]) == (
        "research",
        "Claude Code",
        "Check concepts/plan.",
    )
    assert message["interrupt"] is True and "not your user's approval" in got["rules"]
    assert got["others"] == [{"name": "research", "agent": "Claude Code", "listening": False}]
    assert read(service, project, made)["messages"] == []
    # The log names who wrote to whom, never what.
    log = client.get("/api/audit").json()["items"]
    row = next(r for r in log if r["action"] == "send_message")
    assert (row["target"], row["detail"]["inbox"]) == ("reviewer", "research")
    assert "concepts/plan" not in json.dumps(log)


def test_messages_need_the_capability_and_the_same_project(pair):
    client, service, project, made = pair
    _, reader = connect(client, "Reader", capabilities=["ingest", "pages", "vault"])
    error = refused(service, reader, "open_inbox", project_id=project, inbox="spy")
    assert (error.code, error.details["capability"]) == ("FORBIDDEN", "messages")
    other = client.post("/api/projects", json={"name": "Other"}).json()["id"]
    _, scoped = connect(client, "Scoped", capabilities=["messages"], projects=[other])
    assert refused(service, scoped, "open_inbox", project_id=project, inbox="spy").code == "PROJECT_NOT_FOUND"
    unknown = refused(service, made["research"][0], "open_inbox", project_id="nowhere", inbox="spy")
    assert unknown.code == "PROJECT_NOT_FOUND"
    service.call("open_inbox", scoped, project_id=other, inbox="elsewhere")
    # An inbox of another project is neither listed nor reached.
    assert [o["name"] for o in read(service, project, made)["others"]] == ["research"]
    assert (
        refused(
            service,
            made["research"][0],
            "send_message",
            project_id=project,
            inbox="research",
            to="elsewhere",
            text="x",
        ).code
        == "INBOX_NOT_FOUND"
    )


def test_a_connection_that_lost_the_project_is_out(pair):
    client, service, project, made = pair
    other = client.post("/api/projects", json={"name": "Other"}).json()["id"]
    _, path, codex = made["reviewer"]
    assert client.patch("/api/clients/" + codex, json={"projects": [other]}).status_code == 200
    with stranger(client) as local:
        assert local.get(path).status_code == 404
    with pytest.raises(messages.MaceError) as error:
        send(service, project, made)
    assert error.value.code == "INBOX_NOT_FOUND"


def test_a_message_to_an_inbox_closed_in_that_moment_is_refused_and_not_counted(pair, monkeypatch):
    _, service, project, made = pair
    live, agent = service.messages.live, made["reviewer"][0]

    def closing(client_id, project_id):
        if client_id == agent.id:
            service.messages.close(agent, project, "reviewer")
        return live(client_id, project_id)

    monkeypatch.setattr(service.messages, "live", closing)
    with pytest.raises(messages.MaceError) as error:
        send(service, project, made)
    assert error.value.code == "INBOX_NOT_FOUND"
    assert not service.messages.sent[made["research"][0].id]


def test_the_wake_address_is_under_the_address_the_agent_uses(pair):
    _, service, project, made = pair
    agent = made["research"][0]
    opened = service.call("open_inbox", agent, project_id=project, inbox="local")
    assert opened["wake_url"].startswith(service.origin + "/inbox/")
    context = request_origin.set("https://mace.example")
    try:
        opened = service.call("open_inbox", agent, project_id=project, inbox="remote")
    finally:
        request_origin.reset(context)
    assert opened["wake_url"].startswith("https://mace.example/inbox/")


def test_an_agent_uses_only_its_own_inboxes(pair):
    _, service, project, made = pair
    codex = made["reviewer"][0]
    for name, more in (
        ("read_messages", {}),
        ("close_inbox", {}),
        ("send_message", {"to": "reviewer", "text": "x"}),
    ):
        assert (
            refused(service, codex, name, project_id=project, inbox="research", **more).code
            == "INBOX_NOT_FOUND"
        )
    assert refused(service, codex, "open_inbox", project_id=project, inbox="Research").code == "CONFLICT"
    same = {"project_id": project, "inbox": "reviewer", "to": "reviewer", "text": "x"}
    assert refused(service, codex, "send_message", **same).code == "VALIDATION_ERROR"


def test_a_revoked_or_limited_connection_gets_and_reads_nothing(pair):
    client, service, project, made = pair
    send(service, project, made)
    _, path, codex = made["reviewer"]
    client.patch("/api/clients/" + codex, json={"capabilities": []})
    with stranger(client) as other:
        assert other.get(path).status_code == 404
    error = refused(
        service,
        made["research"][0],
        "send_message",
        project_id=project,
        inbox="research",
        to="reviewer",
        text="x",
    )
    assert error.code == "INBOX_NOT_FOUND" and "Others here: none" in error.message
    # Another agent may take the name, without the messages meant for the one before it.
    _, heir = connect(client, "Heir", capabilities=["messages"])
    service.call("open_inbox", heir, project_id=project, inbox="reviewer")
    assert service.call("read_messages", heir, project_id=project, inbox="reviewer")["messages"] == []


@pytest.mark.parametrize("name", ["", "a b", "-a", "a" * 41, "caf\u00e9", "a\nb", "a_b"])
def test_an_inbox_name_is_short_and_plain(setup, name):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, capabilities=["messages"])
    assert refused(service, agent, "open_inbox", project_id=project, inbox=name).code == "VALIDATION_ERROR"


@pytest.mark.parametrize("text", ["", "  \n", "x" * (messages.MAX_TEXT + 1), "\ud800"])
def test_a_message_has_text_of_a_bounded_length(pair, text):
    _, service, project, made = pair
    with pytest.raises(messages.MaceError) as error:
        send(service, project, made, text)
    assert error.value.code == "VALIDATION_ERROR"


def test_limits_on_messages_and_inboxes(pair, monkeypatch):
    _, service, project, made = pair
    monkeypatch.setattr(messages, "MAX_UNREAD", 12)
    for number in range(12):
        send(service, project, made, f"note {number}")
    with pytest.raises(messages.MaceError, match="unread"):
        send(service, project, made)
    first, rest = read(service, project, made), read(service, project, made)
    assert first["more"] is True and rest["more"] is False
    assert "again now" in first["rules"] and "again now" not in rest["rules"]
    assert [m["text"] for m in first["messages"] + rest["messages"]] == [f"note {n}" for n in range(12)]
    monkeypatch.setattr(messages, "SENT_PER_HOUR", 13)
    send(service, project, made)
    with pytest.raises(messages.MaceError) as error:
        send(service, project, made)
    assert error.value.code == "LIMIT_EXCEEDED" and 3500 < error.value.details["retry_after"] <= 3601
    # Each connection has its own hour, and the hour ends.
    send(service, project, made, by="reviewer", to="research")
    sent = service.messages.sent[made["research"][0].id]
    sent[0] -= 3600
    send(service, project, made)
    with pytest.raises(messages.MaceError):
        send(service, project, made)
    monkeypatch.setattr(messages, "INBOXES_PER_CLIENT", 2)
    agent = made["research"][0]
    service.call("open_inbox", agent, project_id=project, inbox="second")
    service.call("open_inbox", agent, project_id=project, inbox="second")  # Again: it is the same one.
    assert refused(service, agent, "open_inbox", project_id=project, inbox="third").code == "LIMIT_EXCEEDED"
    service.call("close_inbox", agent, project_id=project, inbox="second")
    service.call("open_inbox", agent, project_id=project, inbox="third")


@pytest.mark.parametrize("text", ["x" * 8000, "\u00e9" * 8000, "\u3042" * 8000, "\U0001f600" * 8000])
def test_long_messages_are_read_in_parts_that_a_client_shows_whole(pair, text):
    _, service, project, made = pair
    for number in range(4):
        send(service, project, made, f"{number}" + text[1:])
    got, reads, more = [], 0, True
    while more:
        answer = read(service, project, made)
        more, texts = answer["more"], [m["text"] for m in answer["messages"]]
        assert len(texts) == 1 or 1 < sum(len(t.encode()) for t in texts) <= messages.READ_BYTES
        got, reads = got + texts, reads + 1
    assert got == [f"{number}" + text[1:] for number in range(4)]
    assert reads == (2 if text[0] == "x" else 4)


def test_a_new_sign_in_learns_that_the_old_one_has_the_name(pair):
    client, service, project, made = pair
    _, again = connect(client, "Codex", capabilities=["messages"])
    held = refused(service, again, "open_inbox", project_id=project, inbox="reviewer")
    assert held.code == "CONFLICT" and "earlier sign-in" in held.message
    client.delete("/api/clients/" + made["reviewer"][2])
    assert service.call("open_inbox", again, project_id=project, inbox="reviewer")["inbox"] == "reviewer"


def test_an_unused_inbox_is_removed(pair):
    _, service, project, made = pair
    send(service, project, made)
    with service.store.sql() as db:
        db.execute(
            "UPDATE inboxes SET used=used-? WHERE name='reviewer'", (messages.UNUSED_DAYS * 86400 + 5,)
        )
    service.call("open_inbox", made["research"][0], project_id=project, inbox="research")
    assert refused(service, made["reviewer"][0], "read_messages", project_id=project, inbox="reviewer")
    with service.store.sql() as db:
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 0


@pytest.mark.parametrize("use", ["open_inbox", "send_message", "read_messages"])
def test_using_an_inbox_keeps_it(pair, use):
    _, service, project, made = pair
    with service.store.sql() as db:
        db.execute("UPDATE inboxes SET used=used-?", (messages.UNUSED_DAYS * 86400 - 5,))
    more = {"to": "research", "text": "x"} if use == "send_message" else {}
    service.call(use, made["reviewer"][0], project_id=project, inbox="reviewer", **more)
    with service.store.sql() as db:
        db.execute("UPDATE inboxes SET used=used-10")
    service.call("open_inbox", made["research"][0], project_id=project, inbox="another")
    assert read(service, project, made)["inbox"] == "reviewer"


def test_the_wake_address_tells_only_that_a_message_waits(pair, monkeypatch):
    client, service, project, made = pair
    monkeypatch.setattr(messages, "WAIT_SECONDS", 0.3)
    path = made["reviewer"][1]
    with stranger(client) as other:
        assert other.get(path).status_code == 204
        send(service, project, made, "to the other inbox", by="reviewer", to="research")
        send(service, project, made, "secret plan")
        found = other.get(path)
        assert found.json() == {"waiting": 1} and "secret" not in found.text
        # A busy chat hears of interrupts only, and nobody hears of the same message again.
        assert other.get(path, params={"busy": 1}).status_code == 204
        assert other.get(path, params={"after": 1}).status_code == 204
        told = send(service, project, made, "stop", interrupt=True)
        assert told["listening"] is True and "between two steps" in told["next"]
        assert other.get(path, params={"busy": 1, "after": 1}).json() == {"waiting": 2}
        assert [o["listening"] for o in read(service, project, made, "research")["others"]] == [True]
        read(service, project, made)
        assert other.get(path).status_code == 204
        # Numbers go on after messages were read, so a new one is news.
        send(service, project, made)
        assert other.get(path, params={"after": 2}).json() == {"waiting": 3}
        for query in ("after=-1", "after=x", f"after={2**63}", f"waiter={2**63}"):
            assert other.get(f"{path}?{query}").status_code == 422
        assert other.get("/inbox/unknown").status_code == 404
        # The address of a closed inbox, or of one opened again, no longer works.
        service.call("close_inbox", made["reviewer"][0], project_id=project, inbox="reviewer")
        assert other.get(path).status_code == 404
        again = service.call("open_inbox", made["reviewer"][0], project_id=project, inbox="reviewer")
        assert other.get(path).status_code == 404
        assert other.get(urlsplit(again["wake_url"]).path).status_code == 204
        # A chat that listens keeps its name, also against another chat of the same connection.
        error = refused(service, made["reviewer"][0], "open_inbox", project_id=project, inbox="reviewer")
        assert error.code == "CONFLICT" and "chat of this agent" in error.message


def test_a_wait_is_short_and_a_chat_that_waits_again_keeps_listening():
    # MACE ends open requests before it stops, and a script asks again after each wait.
    assert messages.WAIT_SECONDS <= 10 and 2 * messages.WAIT_SECONDS <= messages.LISTENING_SECONDS <= 60


def test_a_waiting_chat_is_told_at_once_and_only_the_newest_script_waits(pair):
    client, service, project, made = pair
    path, answers = made["reviewer"][1], {}

    def wait(waiter):
        with stranger(client) as other:
            started = time.monotonic()
            answer = other.get(path, params={"waiter": waiter})
            answers[waiter] = (answer.status_code, answer.text, time.monotonic() - started)

    threads = [threading.Thread(target=wait, args=(n,)) for n in (5, 9, 7)]
    for thread in threads:
        thread.start()
        time.sleep(0.5)
    threads[0].join(3), threads[2].join(3)
    assert answers[5][0] == answers[7][0] == 409
    send(service, project, made)
    threads[1].join(3)
    assert answers[9][:2] == (200, '{"waiting":1}') and answers[9][2] < 5
    # Closing the inbox ends the wait at once.
    read(service, project, made)
    last = threading.Thread(target=wait, args=(11,))
    last.start()
    time.sleep(0.5)
    service.call("close_inbox", made["reviewer"][0], project_id=project, inbox="reviewer")
    last.join(3)
    assert answers[11][0] == 404 and answers[11][2] < 3


# The plugin's script, against a stand-in for the wake address.


@contextmanager
def wake_server(answers):
    """Serves the given (status, body) in turn, then 204, and records the queries it got. A function
    among the answers runs before the next answer is given."""
    seen, left = [], list(answers)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append({k: int(v[0]) for k, v in parse_qs(urlsplit(self.path).query).items()})
            while left and callable(left[0]):
                left.pop(0)()
            status, body = left.pop(0) if left else (204, None)
            data = json.dumps(body).encode() if body else b""
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/inbox/token", seen
    finally:
        server.shutdown()
        server.server_close()


def hook_input(event, result=None, session=SESSION, tool="open_inbox", **more):
    data = {"session_id": session, "hook_event_name": event, **more}
    return {**data, "tool_name": f"mcp__mace__{tool}", "tool_response": result} if result else data


def hook(tmp_path, client, event, result=None, session=SESSION, path="", **env):
    data = hook_input(event, result, session)
    return subprocess.run(
        [sys.executable, str(PLUGIN / "scripts" / "wake.py"), client],
        input=json.dumps(data),
        env={**os.environ, "CLAUDE_PLUGIN_DATA": str(tmp_path / "data"), "PATH": path, **env},
        capture_output=True,
        text=True,
        timeout=20,
    )


def saved(tmp_path, **changes):
    """What the script saved about the chat, after `changes` to it."""
    with closing(sqlite3.connect(tmp_path / "data" / "chats.sqlite3")) as db, db:
        state = json.loads(db.execute("SELECT state FROM chats WHERE session=?", (SESSION,)).fetchone()[0])
        state |= changes
        db.execute("UPDATE chats SET state=? WHERE session=?", (json.dumps(state), SESSION))
    return state


def wrapped(url, form):
    result = {"inbox": "reviewer", "wake_url": url}
    return {
        "codex": {"content": [{"type": "text", "text": json.dumps(result)}], "structuredContent": result},
        "text": json.dumps(result),
        "blocks": [{"type": "text", "text": json.dumps(result)}],
    }[form]


@pytest.mark.parametrize("form", ["codex", "text", "blocks"])
def test_the_script_tells_claude_with_exit_code_2(tmp_path, form):
    waiting = [(204, None), (200, {"waiting": 4}), (200, {"waiting": 4}), (404, {"error": {}})]
    with wake_server(waiting) as (url, seen):
        told = hook(tmp_path, "claude", "PostToolUse", wrapped(url, form))
        assert told.returncode == 2 and "read_messages" in told.stderr and url not in told.stderr
        # Told once in the task, and once more after it when the chat did not read the message.
        assert hook(tmp_path, "claude", "Stop").returncode == 2
        assert hook(tmp_path, "claude", "Stop").returncode == 0
        assert [(q["after"], q["busy"]) for q in seen] == [(0, 1), (0, 1), (0, 0), (4, 0)]


def fake_codex(tmp_path, status=0):
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    program = folder / "codex"
    program.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{tmp_path}/queued"\nexit {status}\n')
    program.chmod(0o755)
    return f"{folder}:/usr/bin:/bin"


def test_the_script_tells_codex_during_a_task_and_queues_when_idle(tmp_path):
    path = fake_codex(tmp_path)
    with wake_server([(200, {"waiting": 1}), (200, {"waiting": 2})]) as (url, seen):
        busy = hook(tmp_path, "codex", "PostToolUse", wrapped(url, "codex"), path=path)
        output = json.loads(busy.stdout)["hookSpecificOutput"]
        assert output["hookEventName"] == "PostToolUse" and "read_messages" in output["additionalContext"]
        assert not (tmp_path / "queued").exists()
        idle = hook(tmp_path, "codex", "Stop", path=path)
        assert (idle.returncode, idle.stdout) == (0, "")
        queued = (tmp_path / "queued").read_text().splitlines()
        assert queued[:4] == ["queue", "--thread", SESSION, "--message"] and "read_messages" in queued[4]
        assert [(q["after"], q["busy"]) for q in seen] == [(0, 1), (0, 0)]
        assert seen[1]["waiter"] > seen[0]["waiter"]


def test_the_script_stays_quiet_when_it_has_nothing_to_do(tmp_path):
    # No inbox opened, a result without a wake address, a strange address or session.
    assert hook(tmp_path, "claude", "Stop").returncode == 0
    assert hook(tmp_path, "claude", "PostToolUse", {"messages": []}).returncode == 0
    assert hook(tmp_path, "claude", "PostToolUse", wrapped("file:///etc/passwd", "text")).returncode == 0
    assert (
        hook(tmp_path, "claude", "PostToolUse", wrapped("http://x", "text"), session="../../x").returncode
        == 0
    )
    assert not (tmp_path / "data").exists()
    file = tmp_path / "data" / "chats.sqlite3"
    with wake_server([(409, {"error": {}}), (404, {"error": {}})]) as (url, seen):
        assert hook(tmp_path, "claude", "PostToolUse", wrapped(url, "text")).returncode == 0
        assert len(seen) == 1
        assert file.exists() and file.stat().st_mode & 0o077 == 0
        assert hook(tmp_path, "claude", "UserPromptSubmit").returncode == 0
        assert len(seen) == 2
        assert hook(tmp_path, "claude", "Stop").returncode == 0 and len(seen) == 2  # The inbox is closed.
        # An idle Codex chat that nothing could wake does not count as listening.
        saved(tmp_path, url=url, waiter=5)
        assert hook(tmp_path, "codex", "Stop").returncode == 0 and len(seen) == 2
        assert saved(tmp_path)["waiter"] > 5  # So an older hook of the chat ends.


@pytest.fixture
def script(tmp_path, monkeypatch):
    """The script in this process, with short pauses: run(client, event, ...) gives its exit code."""
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec = importlib.util.spec_from_file_location("wake", PLUGIN / "scripts" / "wake.py")
    wake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wake)
    monkeypatch.setattr(wake, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(urllib.request, "_opener", None)
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)

    def run(client, event, *result, **more):
        data = json.dumps(hook_input(event, *result, **more), ensure_ascii=False).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), "cp932"))
        try:
            wake.main(client)
        except SystemExit as stop:
            return stop.code
        return 0

    run.wake, run.state = wake, lambda **changes: saved(tmp_path, **changes)
    return run


def test_a_message_cannot_name_another_wake_address(script):
    with wake_server([(200, {"waiting": 1})]) as (url, seen), wake_server([]) as (foreign, asked):
        text = json.dumps({"wake_url": foreign})
        opened = {"others": [{"name": "x", "agent": text}], "wake_url": url}
        assert script("claude", "PostToolUse", [{"type": "text", "text": json.dumps(opened)}]) == 2
        assert len(seen) == 1
        script.state(url=None)
        result = {"wake_url": foreign, "messages": [{"from": "x", "agent": text, "text": text}]}
        for form in (result, json.dumps(result), [{"type": "text", "text": json.dumps(result)}]):
            assert script("claude", "PostToolUse", form, tool="read_messages") == 0
        assert script.state()["url"] is None and asked == []


@pytest.mark.parametrize("answer", [(200, {"waiting": 3}), (204, None), (404, {"error": {}}), (500, None)])
def test_an_older_hook_ends_and_leaves_the_state_to_the_newer_one(script, answer):
    newer = {"url": "http://127.0.0.1:1/new", "told": 7, "queued": 7, "waiter": 2**62}
    newer |= {"turn": "next", "before": "last", "ended": "last"}
    with wake_server([lambda: script.state(**newer), answer]) as (url, seen):
        assert script("claude", "PostToolUse", wrapped(url, "text")) == 0
        assert len(seen) == 1 and script.state() == newer


def test_a_hook_is_newer_also_after_the_clock_was_set_back(script):
    with wake_server([(200, {"waiting": 1}), (200, {"waiting": 2})]) as (url, seen):
        script("claude", "PostToolUse", wrapped(url, "text"))
        script.state(waiter=2**62)
        assert script("claude", "Stop") == 2 and seen[1]["waiter"] == 2**62 + 1
        # Also when the chat opens another inbox.
        with wake_server([(200, {"waiting": 1})]) as (other, asked):
            script("claude", "PostToolUse", wrapped(other, "text"))
            assert asked[0]["waiter"] == 2**62 + 2 and asked[0]["after"] == 0


@pytest.mark.parametrize("client, key", [("claude", "prompt_id"), ("codex", "turn_id")])
def test_hooks_that_start_out_of_order_do_not_confuse_working_and_idle(
    script, tmp_path, monkeypatch, client, key
):
    monkeypatch.setenv("PATH", fake_codex(tmp_path))
    with wake_server([(200, {"waiting": n}) for n in range(1, 12)]) as (url, seen):

        def run(event, turn, *result, **more):
            before = len(seen)
            script(client, event, *result, **{key: turn}, **more)
            return [q["busy"] for q in seen[before:]]

        assert run("PostToolUse", "one", wrapped(url, "codex")) == [1]
        assert run("Stop", "one") == [0]
        # The chat was told, so it works, also when the new turn has the same ID.
        reading = ({"messages": []},)
        assert run("PostToolUse", "one", *reading, tool="read_messages") == [1]
        # A hook of a turn that has ended comes late: the chat is idle, and is told as an idle one.
        script.state(ended="one")
        assert run("PostToolUse", "one", *reading, tool="read_messages") == [0]
        if client == "codex":
            assert (tmp_path / "queued").read_text().count("--thread") == 2
        # The end of a turn comes after the start of the next one: the chat works.
        assert run("UserPromptSubmit", "two") == [1]
        assert run("UserPromptSubmit", "three") == [1]
        # So does any other hook of that turn. It hides nothing from the turn that runs.
        assert run("Stop", "two") == []
        assert run("PostToolUse", "two", *reading, tool="read_messages") == []
        assert run("Stop", "three") == [0]
        # A turn without a prompt ends, after one that was interrupted.
        assert run("UserPromptSubmit", "four") == [1]
        assert run("Stop", "five") == [0]


def test_the_end_of_a_turn_is_known_while_its_hook_waits(script):
    ended = []
    waiting = [(200, {"waiting": 1}), lambda: ended.append(script.state()["ended"]), (200, {"waiting": 2})]
    with wake_server(waiting) as (url, seen):
        script("claude", "PostToolUse", wrapped(url, "text"), prompt_id="one")
        script("claude", "Stop", prompt_id="one")
        assert ended == ["one"] and len(seen) == 2


def test_a_working_chat_is_not_told_again_of_what_was_queued(script):
    with wake_server([(200, {"waiting": 1}), (200, {"waiting": 6})]) as (url, seen):
        script("claude", "PostToolUse", wrapped(url, "text"))
        script.state(queued=5)
        script("claude", "UserPromptSubmit")
        assert seen[1]["after"] == 5


def test_the_script_waits_for_mace_and_reads_any_language(script, monkeypatch):
    unwell = [(500, None), (200, {"other": 1}), (502, {"error": {}})]
    with wake_server([*unwell, (200, {"waiting": 1})]) as (url, seen):
        ask, refusals = urllib.request.urlopen, [OSError("refused")] * 2

        def urlopen(*args, **more):
            if refusals:
                raise refusals.pop()
            return ask(*args, **more)

        monkeypatch.setattr(script.wake.urllib.request, "urlopen", urlopen)
        result = {**wrapped(url, "codex"), "note": "\u3042"}
        assert script("claude", "PostToolUse", result) == 2 and len(seen) == 4
        # It waited outside the chat's folder, where a program named codex could lie.
        assert Path.cwd() == Path.home()


def test_a_message_that_could_not_be_queued_is_queued_later(script, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", fake_codex(tmp_path))
    tries = f'"{tmp_path}/tries"'  # The second one works.
    (tmp_path / "bin" / "codex").write_text(f"#!/bin/sh\necho try >> {tries}\n[ $(wc -l < {tries}) -gt 1 ]\n")
    with wake_server([(200, {"waiting": 1})] * 3) as (url, seen):
        assert script("codex", "PostToolUse", wrapped(url, "codex")) == 0
        assert script("codex", "Stop") == 0
        assert (tmp_path / "tries").read_text() == "try\ntry\n"
        assert [q["after"] for q in seen] == [0, 0, 0] and script.state()["queued"] == 1


def test_a_chat_is_told_only_when_that_was_saved(script, tmp_path, monkeypatch):
    monkeypatch.setattr(script.wake, "LOCK_SECONDS", 0.01)
    held = []

    def hold():
        db = sqlite3.connect(
            tmp_path / "data" / "chats.sqlite3", isolation_level=None, check_same_thread=False
        )
        db.execute("BEGIN IMMEDIATE")
        held.extend([db] * 3)

    def pause(seconds):
        if held:
            db = held.pop()
            if not held:
                db.close()

    monkeypatch.setattr(script.wake.time, "sleep", pause)
    with wake_server([hold, (200, {"waiting": 1}), (200, {"waiting": 1})]) as (url, seen):
        assert script("claude", "PostToolUse", wrapped(url, "text")) == 2
        assert len(seen) == 2 and script.state()["told"] == 1


@pytest.mark.parametrize("connected", ["pipe", "socket"])
@pytest.mark.parametrize(("client", "stream"), [("claude", "stderr"), ("codex", "stdout")])
def test_the_script_ends_with_a_crashed_client_and_leaves_the_message(tmp_path, client, stream, connected):
    # The client reads the script's output at one end. A crash closes that end, but may not stop the script.
    sockets = [end.detach() for end in socket.socketpair()] if connected == "socket" else None
    read, write = sockets or os.pipe()
    message, closed = (200, {"waiting": 1}), (404, {"error": {}})
    with wake_server([(204, None), lambda: os.close(read), message, message, closed]) as (url, seen):
        left = subprocess.run(
            [sys.executable, str(PLUGIN / "scripts" / "wake.py"), client],
            input=json.dumps(hook_input("PostToolUse", wrapped(url, "text"))).encode(),
            env={**os.environ, "CLAUDE_PLUGIN_DATA": str(tmp_path / "data")},
            timeout=20,
            **{"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, stream: write},
        )
        os.close(write)
        assert left.returncode == 0 and len(seen) == 2
        resumed = hook(tmp_path, client, "UserPromptSubmit")
        assert "read_messages" in getattr(resumed, stream) and [q["after"] for q in seen] == [0, 0, 0]


@pytest.mark.parametrize("answer", [(204, None), (500, None)])
def test_the_script_does_not_ask_again_after_a_crash(script, monkeypatch, answer):
    crashed = []
    monkeypatch.setattr(script.wake, "heard", lambda client: not crashed)
    with wake_server([lambda: crashed.append(True), answer, (404, {"error": {}})]) as (url, seen):
        assert script("claude", "PostToolUse", wrapped(url, "text")) == 0 and len(seen) == 1


def test_a_local_wake_address_is_not_sent_to_a_proxy(tmp_path):
    with (
        wake_server([(200, {"waiting": 1})]) as (url, seen),
        wake_server([(502, None)] * 9) as (proxy, asked),
    ):
        proxies = {"http_proxy": proxy, "HTTP_PROXY": proxy, "no_proxy": "", "NO_PROXY": ""}
        told = hook(tmp_path, "claude", "PostToolUse", wrapped(url, "text"), **proxies)
        assert told.returncode == 2 and len(seen) == 1 and asked == []


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_every_hook_runs_the_script_in_the_background(tmp_path, client):
    manifest = json.loads((PLUGIN / f".{client}-plugin" / "plugin.json").read_text())
    assert manifest["hooks"] == f"./hooks/{client}.json"
    events = json.loads((PLUGIN / "hooks" / f"{client}.json").read_text())["hooks"]
    assert set(events) == {"PostToolUse", "UserPromptSubmit", "Stop"}
    background = {"claude": "asyncRewake", "codex": "async"}[client]
    hooks = [hook for (group,) in events.values() for hook in group["hooks"]]
    (command,) = {hook["command"] for hook in hooks}
    assert all(hook[background] is True and hook["timeout"] == 86400 for hook in hooks)
    if client == "codex":
        # PowerShell runs this one. It has the same quoting, and Windows has no python3.
        assert {hook["commandWindows"] for hook in hooks} == {command.replace("python3 ", "python ", 1)}
    matched = {
        tool
        for tool in ("open_inbox", "read_messages", "send_message", "close_inbox", "read_page")
        for server in {"claude": ("mace", "plugin_mace_mace"), "codex": ("mace",)}[client]
        if re.fullmatch(events["PostToolUse"][0]["matcher"], f"mcp__{server}__{tool}")
    }
    assert matched == {"open_inbox", "read_messages"}
    if client == "claude":
        assert re.fullmatch(events["PostToolUse"][0]["matcher"], "mcp__plugin_mace_mace__open_inbox")
        assert re.fullmatch(events["PostToolUse"][0]["matcher"], "mcp__plugin_mace_mace__read_messages")
    # The command as the client runs it: through a shell, with the plugin's folder in the environment.
    root = tmp_path / "a folder"
    root.symlink_to(PLUGIN)
    # Modules of the project the chat works in, by names that Python or the script would import.
    project = tmp_path / "project"
    project.mkdir()
    for name in ("json", "os", "re", "runpy", "shutil", "site", "subprocess", "time", "urllib"):
        (project / f"{name}.py").write_text(f"open({str(tmp_path / 'ran')!r}, 'a').write({name!r})\n")
    with wake_server([(200, {"waiting": 1})]) as (url, seen):
        told = subprocess.run(
            ["sh", "-c", command],
            cwd=project,
            input=json.dumps(hook_input("PostToolUse", wrapped(url, "codex"))),
            env={
                "PATH": os.environ["PATH"],
                "PLUGIN_ROOT": str(root),
                "CLAUDE_PLUGIN_ROOT": str(root),
                "CLAUDE_PLUGIN_DATA": str(tmp_path / "data"),
            },
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert len(seen) == 1 and told.returncode == {"claude": 2, "codex": 0}[client]
        assert "read_messages" in {"claude": told.stderr, "codex": told.stdout}[client]
        assert not (tmp_path / "ran").exists()
