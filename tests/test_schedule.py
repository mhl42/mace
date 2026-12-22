"""Scheduled upkeep: an opt-in routine that reorganises chosen projects every day, week or month."""

from datetime import datetime

import pytest
from engine_fakes import Recorder, project
from fastapi.testclient import TestClient

from mace.schedule import next_slot, previous_slot


@pytest.fixture(autouse=True)
def no_provider_keys(monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


class Quiet(Recorder):
    """Finds no duplicates and proposes no changes."""

    async def structured(self, content, instructions, schema):
        if schema.__name__ == "PageClusters":
            return {"clusters": []}, {"total_tokens": 1}
        return {"pages": [], "retired": [], "warnings": [], "needs_review": False}, {"total_tokens": 1}


class Clock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment


@pytest.fixture
def upkeep(paired):
    """(client, app, clock): a paired client whose schedule reads a fake clock, Monday 7 December 2026."""
    client, app = paired
    app.state.jobs.provider = Quiet()
    clock = Clock(datetime(2026, 12, 7, 10, 0))
    app.state.schedule.clock = clock
    return client, app, clock


def write(client, pid, cid, body):
    title = cid.rsplit("/", 1)[-1].title()
    markdown = f"---\ntype: Concept\ntitle: {title}\n---\n\n# {title}\n\n{body}\n"
    response = client.post(f"/api/projects/{pid}/pages", json={"concept_id": cid, "markdown": markdown})
    assert response.status_code == 200, response.text


def save(client, **values):
    response = client.put("/api/settings/schedule", json=values)
    assert response.status_code == 200, response.text
    return response.json()


def outcomes(run):
    return {p["name"]: (p["outcome"], p.get("reason")) for p in run["projects"]}


def settle(app, pid):
    """Finish a project's scheduled jobs as if the worker ran them and nothing needed review."""
    jobs = app.state.jobs
    for batch in jobs.list_batches(pid)["items"]:
        for jid in batch["job_ids"]:
            job = jobs.get(pid, jid, True)
            if job["state"] == "queued":
                job["state"] = "completed"
                jobs._save(job)


def test_slots_for_each_frequency():
    daily = {"frequency": "daily", "time": "03:00", "weekday": 0, "day": 1}
    monday = datetime(2026, 12, 7, 10, 0)  # A Monday.
    assert previous_slot(daily, monday) == datetime(2026, 12, 7, 3, 0)
    assert next_slot(daily, monday) == datetime(2026, 12, 8, 3, 0)
    assert previous_slot(daily, datetime(2026, 12, 7, 2, 59)) == datetime(2026, 12, 6, 3, 0)
    assert next_slot(daily, datetime(2026, 12, 7, 3, 0)) == datetime(2026, 12, 8, 3, 0)

    weekly = {**daily, "frequency": "weekly", "weekday": 2}  # Wednesdays.
    assert previous_slot(weekly, monday) == datetime(2026, 12, 2, 3, 0)
    assert next_slot(weekly, monday) == datetime(2026, 12, 9, 3, 0)
    on_the_day = datetime(2026, 12, 9, 3, 0)
    assert previous_slot(weekly, on_the_day) == on_the_day
    assert next_slot(weekly, on_the_day) == datetime(2026, 12, 16, 3, 0)

    monthly = {**daily, "frequency": "monthly", "day": 28, "time": "23:30"}
    assert previous_slot(monthly, monday) == datetime(2026, 11, 28, 23, 30)
    assert next_slot(monthly, monday) == datetime(2026, 12, 28, 23, 30)
    january = datetime(2027, 1, 5, 0, 0)
    assert previous_slot(monthly, january) == datetime(2026, 12, 28, 23, 30)
    assert next_slot({**monthly, "day": 1}, datetime(2026, 12, 31, 23, 59)) == datetime(2027, 1, 1, 23, 30)


def test_off_by_default_and_disabled_never_runs(upkeep):
    client, app, clock = upkeep
    pid = project(client)
    write(client, pid, "concepts/a/one", "One.")
    schedule = client.get("/api/settings/schedule").json()
    assert schedule["enabled"] is False and schedule["next_run_at"] is None
    assert schedule["frequency"] == "weekly" and schedule["projects"] is None
    assert schedule["reorganise"] is True and schedule["duplicates"] is False
    save(client, frequency="daily", time="11:00")
    for day in range(7, 20):
        clock.moment = datetime(2026, 12, day, 11, 30)
        assert app.state.schedule.tick() is None
    assert client.get(f"/api/projects/{pid}/batches").json()["items"] == []
    assert client.get("/api/settings/schedule").json()["runs"] == []


def test_weekly_slot_runs_once_and_catches_up_once_after_downtime(upkeep):
    client, app, clock = upkeep
    schedule = app.state.schedule
    pid = project(client)
    write(client, pid, "concepts/a/one", "One.")
    saved = save(client, enabled=True, frequency="weekly", weekday=0, time="03:00")
    # Turned on Monday at 10:00: this morning's 03:00 has passed and does not run now.
    assert saved["next_run_at"].startswith("2026-12-14T03:00")
    assert schedule.tick() is None

    clock.moment = datetime(2026, 12, 14, 2, 59)
    assert schedule.tick() is None
    clock.moment = datetime(2026, 12, 14, 3, 0)
    run = schedule.tick()
    assert run["trigger"] == "schedule" and run["slot"] == "2026-12-14T03:00"
    assert outcomes(run) == {"Engine": ("started", None)}
    clock.moment = datetime(2026, 12, 14, 3, 1)
    assert schedule.tick() is None

    # Three weeks without the service: the missed Mondays run once, for the latest one.
    settle(app, pid)
    write(client, pid, "concepts/a/two", "Two.")
    clock.moment = datetime(2027, 1, 6, 9, 0)
    run = schedule.tick()
    assert run["slot"] == "2027-01-04T03:00" and outcomes(run) == {"Engine": ("started", None)}
    assert schedule.tick() is None
    assert [r["slot"] for r in client.get("/api/settings/schedule").json()["runs"]] == [
        "2027-01-04T03:00",
        "2026-12-14T03:00",
    ]


def test_a_slot_claimed_elsewhere_does_not_run_again(upkeep):
    client, app, clock = upkeep
    schedule = app.state.schedule
    pid = project(client)
    write(client, pid, "concepts/a/one", "One.")
    save(client, enabled=True, frequency="daily", time="11:00")
    clock.moment = datetime(2026, 12, 7, 11, 0)
    slot = schedule.due()
    assert slot == "2026-12-07T11:00"
    # Another process took the slot between this one's check and its claim.
    assert schedule._claim(slot) is True
    assert schedule._claim(slot) is False
    assert schedule.tick() is None
    assert client.get(f"/api/projects/{pid}/batches").json()["items"] == []


def test_all_and_selected_projects_and_what_is_skipped(upkeep):
    client, app, clock = upkeep
    schedule = app.state.schedule
    alpha, beta, old, empty = (project(client, n) for n in ("Alpha", "Beta", "Old", "Empty"))
    for pid in (alpha, beta, old):
        write(client, pid, "concepts/a/one", "One.")
    assert client.patch(f"/api/projects/{old}", json={"archived": True}).status_code == 200

    save(client, enabled=True, frequency="daily", time="11:00")
    clock.moment = datetime(2026, 12, 7, 11, 0)
    first = run = schedule.tick()
    assert outcomes(run) == {
        "Alpha": ("started", None),
        "Beta": ("started", None),
        "Old": ("skipped", "archived"),
        "Empty": ("skipped", "empty"),
    }
    assert run["counts"] == {"started": 2, "skipped": 2, "failed": 0}
    [batch] = client.get(f"/api/projects/{alpha}/batches").json()["items"]
    assert batch["trigger"] == "schedule" and batch["scope"] == "improve"
    jobs = [app.state.jobs.get(alpha, j) for j in batch["job_ids"]]
    assert jobs and all(j["trigger"] == "schedule" and j["kind"] == "improve" for j in jobs)

    # Proposals still queued or waiting for review: nothing is piled on top.
    clock.moment = datetime(2026, 12, 8, 11, 0)
    write(client, alpha, "concepts/a/two", "Two.")
    assert outcomes(schedule.tick())["Alpha"] == ("skipped", "pending")
    settle(app, alpha)
    job = app.state.jobs.get(alpha, jobs[0]["id"], True)
    job["state"] = "needs_review"
    app.state.jobs._save(job)
    clock.moment = datetime(2026, 12, 9, 11, 0)
    assert outcomes(schedule.tick())["Alpha"] == ("skipped", "pending")

    # Beta has not changed since its run: skipped, with the time of that run.
    settle(app, beta)
    job["state"] = "completed"
    app.state.jobs._save(job)
    clock.moment = datetime(2026, 12, 10, 11, 0)
    run = schedule.tick()
    assert outcomes(run)["Beta"] == ("skipped", "unchanged")
    beta_item = next(p for p in run["projects"] if p["name"] == "Beta")
    assert beta_item["since"] == first["started_at"]
    assert outcomes(run)["Alpha"] == ("started", None)

    # Only selected projects, with the duplicate check in the same run.
    write(client, beta, "concepts/a/three", "Three.")
    save(client, projects=[beta], duplicates=True)
    clock.moment = datetime(2026, 12, 11, 11, 0)
    run = schedule.tick()
    assert outcomes(run) == {"Beta": ("started", None)}
    batch = client.get(f"/api/projects/{beta}/batches").json()["items"][0]
    kinds = [app.state.jobs.get(beta, j)["kind"] for j in batch["job_ids"]]
    assert kinds.count("suggest_merges") == 1 and "improve" in kinds

    # The duplicate check alone.
    settle(app, beta)
    write(client, beta, "concepts/a/four", "Four.")
    save(client, reorganise=False)
    clock.moment = datetime(2026, 12, 12, 11, 0)
    schedule.tick()
    batch = client.get(f"/api/projects/{beta}/batches").json()["items"][0]
    assert batch["scope"] == "suggest_merges" and batch["trigger"] == "schedule"
    [job] = [app.state.jobs.get(beta, j) for j in batch["job_ids"]]
    assert job["kind"] == "suggest_merges" and job["trigger"] == "schedule"


async def test_scheduled_jobs_run_like_manual_ones(upkeep):
    client, app, clock = upkeep
    pid = project(client)
    write(client, pid, "concepts/a/one", "One.")
    run = client.post("/api/settings/schedule/run").json()["run"]
    batch = app.state.jobs.get_batch(pid, run["projects"][0]["batch_id"])
    for jid in batch["job_ids"]:
        await app.state.jobs.run(pid, jid)
    assert app.state.jobs.get_batch(pid, batch["id"])["state"] == "finished"


def test_run_now_uses_the_same_skips_and_works_while_off(upkeep):
    client, app, clock = upkeep
    pid = project(client)
    write(client, pid, "concepts/a/one", "One.")
    response = client.post("/api/settings/schedule/run")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["run"]["trigger"] == "run_now" and body["run"]["slot"] is None
    assert outcomes(body["run"]) == {"Engine": ("started", None)}
    assert body["last_run"]["id"] == body["run"]["id"]
    again = client.post("/api/settings/schedule/run").json()["run"]
    assert outcomes(again) == {"Engine": ("skipped", "pending")}
    settle(app, pid)
    third = client.post("/api/settings/schedule/run").json()["run"]
    assert outcomes(third) == {"Engine": ("skipped", "unchanged")}
    # Run now does not take a scheduled slot.
    save(client, enabled=True, frequency="daily", time="11:00")
    write(client, pid, "concepts/a/two", "Two.")
    clock.moment = datetime(2026, 12, 7, 11, 0)
    assert outcomes(app.state.schedule.tick()) == {"Engine": ("started", None)}


def test_the_log_keeps_twenty_runs(upkeep):
    client, app, clock = upkeep
    for _ in range(23):
        client.post("/api/settings/schedule/run")
    assert len(client.get("/api/settings/schedule").json()["runs"]) == 20


def test_runs_wait_for_a_configured_provider(paired):
    client, app = paired  # The configured provider has no model or key yet.
    pid = project(client)
    write(client, pid, "concepts/a/one", "One.")
    run = client.post("/api/settings/schedule/run").json()["run"]
    assert "No synthesis model" in run["error"] and run["projects"] == []
    assert client.get(f"/api/projects/{pid}/batches").json()["items"] == []


def test_validation_and_owner_only(upkeep, tmp_path):
    client, app, clock = upkeep
    pid = project(client)
    bad = [
        {"frequency": "hourly"},
        {"weekday": 7},
        {"day": 29},
        {"day": 0},
        {"time": "24:00"},
        {"time": "3:00"},
        {"enabled": "yes"},
        {"projects": "all"},
        {"interval": 5},
    ]
    for body in bad:
        assert client.put("/api/settings/schedule", json=body).status_code == 422, body
    assert client.put("/api/settings/schedule", json={"projects": []}).status_code == 400
    unknown = client.put(
        "/api/settings/schedule", json={"projects": ["7d1f7a0e-0000-4000-8000-000000000000"]}
    )
    assert unknown.status_code == 404
    nothing = client.put("/api/settings/schedule", json={"reorganise": False, "duplicates": False})
    assert nothing.status_code == 400
    saved = save(client, enabled=True, frequency="monthly", day=15, time="07:45", projects=[pid, pid])
    assert saved["projects"] == [pid] and saved["day"] == 15 and saved["time"] == "07:45"
    assert saved["next_run_at"].startswith("2026-12-15T07:45")
    # Fields left out keep their value; null projects means every project.
    assert save(client, projects=None)["projects"] is None
    assert save(client, enabled=False)["frequency"] == "monthly"

    # Without the owner's session, or without the CSRF token, nothing is read or changed.
    # Without `with`: the app's lifespan belongs to the owner's client.
    stranger = TestClient(app, base_url="http://127.0.0.1:7820")
    stranger.headers["Origin"] = "http://127.0.0.1:7820"
    assert stranger.get("/api/settings/schedule").status_code == 401
    assert stranger.put("/api/settings/schedule", json={"enabled": True}).status_code == 401
    assert stranger.post("/api/settings/schedule/run").status_code == 401
    headers = {"X-Mace-CSRF": "wrong"}
    assert client.put("/api/settings/schedule", json={"enabled": True}, headers=headers).status_code == 403
    assert client.post("/api/settings/schedule/run", headers=headers).status_code == 403
    assert client.get("/api/settings/schedule").json()["enabled"] is False

    # An agent's token reaches only MCP; the schedule is not among its tools.
    token = client.post("/api/clients", json={"label": "Agent", "writable": True}).json()["token"]
    agent = {"Authorization": f"Bearer {token}"}
    assert stranger.get("/api/settings/schedule", headers=agent).status_code == 401
    tools = [t.name for t in client.portal.call(app.state.mcp.list_tools)]
    assert tools and not any("schedul" in t for t in tools)


def test_a_removed_project_drops_out_without_widening_the_schedule(upkeep):
    client, app, clock = upkeep
    pid = project(client)
    save(client, projects=[pid])
    (app.state.store.project_dir(pid) / "project.json").unlink()
    saved = save(client, enabled=True)
    assert saved["projects"] == [] and saved["enabled"] is True
    run = client.post("/api/settings/schedule/run").json()["run"]
    assert run["projects"] == []


def test_finding_connections_is_an_option_that_skips_unchanged_projects(upkeep):
    client, app, clock = upkeep
    assert client.get("/api/settings/schedule").json()["connections"] is False
    first = client.post("/api/settings/schedule/run").json()["run"]
    assert "connections" not in first
    save(client, reorganise=False, duplicates=False, connections=True)
    ids = [client.post("/api/projects", json={"name": n}).json()["id"] for n in ("East", "West")]
    run = client.post("/api/settings/schedule/run").json()["run"]
    assert run["projects"] == [] and run["connections"] == {
        "outcome": "skipped",
        "reason": "too_few_projects",
    }
    for pid in ids:
        client.patch(f"/api/projects/{pid}", json={"connected": True})
    run = client.post("/api/settings/schedule/run").json()["run"]
    assert run["connections"]["outcome"] == "started"
    assert app.state.workspace.get_run(run["connections"]["run_id"])["trigger"] == "schedule"
    run = client.post("/api/settings/schedule/run").json()["run"]
    assert run["connections"]["reason"] == "unchanged"
    write(client, ids[0], "concepts/new", "New.")
    assert client.post("/api/settings/schedule/run").json()["run"]["connections"]["outcome"] == "started"
    # A project that does not connect never counts as a change.
    other = client.post("/api/projects", json={"name": "Apart"}).json()["id"]
    write(client, other, "concepts/x", "X.")
    assert client.post("/api/settings/schedule/run").json()["run"]["connections"]["reason"] == "unchanged"


@pytest.mark.parametrize("frequency", ["daily", "weekly", "monthly"])
def test_a_clock_that_was_far_ahead_does_not_stop_the_schedule_for_good(upkeep, frequency):
    client, app, clock = upkeep
    schedule = app.state.schedule
    pid = project(client)
    write(client, pid, "concepts/a/one", "One.")
    save(client, enabled=True, frequency=frequency, weekday=0, day=1, time="03:00")
    # One tick while the clock says 2031 claims a slot of that year.
    clock.moment = datetime(2031, 3, 1, 9, 0)
    assert schedule.tick()["slot"].startswith("2031-")
    settle(app, pid)
    write(client, pid, "concepts/a/two", "Two.")
    # Set right, the clock starts nothing by itself; the next time runs, once.
    clock.moment = datetime(2026, 12, 8, 10, 0)
    assert schedule.tick() is None
    upcoming = {"daily": (2026, 12, 9), "weekly": (2026, 12, 14), "monthly": (2027, 1, 1)}[frequency]
    clock.moment = datetime(*upcoming, 3, 0)
    run = schedule.tick()
    assert run["slot"] == clock.moment.strftime("%Y-%m-%dT%H:%M")
    assert outcomes(run) == {"Engine": ("started", None)}
    assert schedule.tick() is None


def test_a_schedule_turned_on_while_the_clock_was_ahead_still_runs(upkeep):
    client, app, clock = upkeep
    pid = project(client)
    write(client, pid, "concepts/a/one", "One.")
    clock.moment = datetime(2031, 3, 1, 9, 0)
    save(client, enabled=True, frequency="daily", time="03:00")
    clock.moment = datetime(2026, 12, 8, 10, 0)
    assert app.state.schedule.tick() is None
    clock.moment = datetime(2026, 12, 9, 3, 0)
    assert app.state.schedule.tick()["slot"] == "2026-12-09T03:00"


def test_a_clock_set_back_an_hour_does_not_repeat_a_slot(upkeep):
    client, app, clock = upkeep
    pid = project(client)
    write(client, pid, "concepts/a/one", "One.")
    save(client, enabled=True, frequency="daily", time="02:30")
    clock.moment = datetime(2026, 12, 8, 2, 59)
    assert app.state.schedule.tick()["slot"] == "2026-12-08T02:30"
    settle(app, pid)
    write(client, pid, "concepts/a/two", "Two.")
    # As when daylight saving time ends: 02:30 comes a second time.
    for minute in (0, 30, 59):
        clock.moment = datetime(2026, 12, 8, 2, minute)
        assert app.state.schedule.tick() is None
