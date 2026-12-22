"""Scheduled upkeep: reorganise chosen projects every day, week or month, when the owner turns it on.

Off by default: nothing runs on its own until the owner enables it in Settings. A run starts the same
batches as Wiki health's "Reorganise all folders" (and optionally a merge check), so every proposal
waits for review as usual. Times are the server's local wall-clock time.
"""

import asyncio
import json
import logging
import threading
import time
import uuid
from datetime import datetime, timedelta

from . import okf
from .errors import MaceError
from .jobs import ACTIVE, AGENT_KIND, OWNER_ACTOR, PAGE_KINDS
from .store import SNAPSHOT_KIND
from .util import digest, dumps, now

log = logging.getLogger("mace.schedule")

FREQUENCIES = ("daily", "weekly", "monthly")
CONFIG = {
    "enabled": False,
    "frequency": "weekly",
    # Monday is 0, as in Python.
    "weekday": 0,
    # Days 1–28 exist in every month.
    "day": 1,
    "time": "03:00",
    # None: every project, including new ones. A list: only those projects.
    "projects": None,
    "reorganise": True,
    "duplicates": False,
    # Also find connections and conflicts across the projects that connect with others.
    "connections": False,
}
# How many runs the log keeps.
RUNS_KEPT = 20
# Jobs of these states still hold proposals the owner has not seen: a run adds none on top.
PENDING = ("queued", "waiting", *ACTIVE, "needs_review")
# Page jobs that hold back the upkeep; an agent's proposed page change does not.
UPKEEP_KINDS = tuple(k for k in PAGE_KINDS if k != AGENT_KIND)
TRIGGER = "schedule"
SLOT_FORMAT = "%Y-%m-%dT%H:%M"


def _at(config, day):
    hour, minute = (int(x) for x in config["time"].split(":"))
    return datetime(day.year, day.month, day.day, hour, minute)


def _month(day, months):
    """The first day of the month `months` away from `day`'s month."""
    index = day.year * 12 + day.month - 1 + months
    return datetime(index // 12, index % 12 + 1, 1)


def previous_slot(config, moment):
    """The latest scheduled time at or before `moment` (naive local time)."""
    if config["frequency"] == "daily":
        slot = _at(config, moment)
        return slot if slot <= moment else slot - timedelta(days=1)
    if config["frequency"] == "weekly":
        slot = _at(config, moment - timedelta(days=(moment.weekday() - config["weekday"]) % 7))
        return slot if slot <= moment else slot - timedelta(days=7)
    slot = _at(config, _month(moment, 0).replace(day=config["day"]))
    return slot if slot <= moment else _at(config, _month(moment, -1).replace(day=config["day"]))


def next_slot(config, moment):
    """The first scheduled time after `moment` (naive local time)."""
    if config["frequency"] == "daily":
        slot = _at(config, moment)
        return slot if slot > moment else slot + timedelta(days=1)
    if config["frequency"] == "weekly":
        slot = _at(config, moment + timedelta(days=(config["weekday"] - moment.weekday()) % 7))
        return slot if slot > moment else slot + timedelta(days=7)
    slot = _at(config, _month(moment, 0).replace(day=config["day"]))
    return slot if slot > moment else _at(config, _month(moment, 1).replace(day=config["day"]))


def _timing(config):
    return (config["enabled"], config["frequency"], config["weekday"], config["day"], config["time"])


class Schedule:
    """The owner's upkeep schedule, its persisted state and run log, and the task that keeps it."""

    def __init__(self, store, jobs, clock=None):
        self.store, self.jobs = store, jobs
        # Set by the app: the Find connections runs across projects.
        self.workspace = None
        # Naive local wall-clock time: "03:00" means 03:00 on this computer's clock, also across DST.
        self.clock = clock or datetime.now
        self._state_lock = threading.RLock()
        self._run_lock = threading.Lock()

    # Persisted state: the owner's configuration, the claimed slot, per-project marks, and the run log.

    def _load(self):
        with self.store.sql() as db:
            row = db.execute("SELECT data FROM schedule WHERE id=1").fetchone()
        stored = json.loads(row["data"]) if row else {}
        return {
            **CONFIG,
            # The scheduled time before this one never runs: enabling or changing the timing starts here.
            "since": None,
            "last_slot": None,
            "marks": {},
            "runs": [],
            **stored,
        }

    def _write(self, state):
        with self.store.sql() as db:
            db.execute(
                "INSERT INTO schedule VALUES (1,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                (dumps(state),),
            )

    def get(self):
        state = self._load()
        config = {k: state[k] for k in CONFIG}
        upcoming = None
        if state["enabled"]:
            # astimezone() reads the offset this computer's clock has on that date.
            upcoming = next_slot(config, self.clock()).astimezone().isoformat()
        return {
            **config,
            "next_run_at": upcoming,
            "last_run": state["runs"][0] if state["runs"] else None,
            "runs": state["runs"],
            "running": self._run_lock.locked(),
            "timezone": time.strftime("%Z"),
        }

    def update(self, **values):
        """Change the configuration; keys left out keep their value."""
        with self._state_lock:
            state = self._load()
            before = _timing(state)
            config = {**{k: state[k] for k in CONFIG}, **values}
            if config["frequency"] not in FREQUENCIES:
                raise MaceError("VALIDATION_ERROR", "Frequency must be daily, weekly or monthly.")
            if not 0 <= config["weekday"] <= 6:
                raise MaceError("VALIDATION_ERROR", "Weekday must be 0 (Monday) to 6 (Sunday).")
            if not 1 <= config["day"] <= 28:
                raise MaceError("VALIDATION_ERROR", "Day of the month must be 1–28.")
            try:
                if datetime.strptime(config["time"], "%H:%M").strftime("%H:%M") != config["time"]:
                    raise ValueError
            except (TypeError, ValueError):
                raise MaceError("VALIDATION_ERROR", "Time must be HH:MM, 00:00–23:59.") from None
            if not (config["reorganise"] or config["duplicates"] or config["connections"]):
                raise MaceError(
                    "VALIDATION_ERROR",
                    "Choose what runs: reorganising, the duplicate check, or finding connections.",
                )
            if config["projects"] is not None and "projects" not in values:
                # A project removed since it was selected must not block other changes. With none left
                # the schedule reorganises nothing: it never widens to every project on its own.
                config["projects"] = [
                    i for i in config["projects"] if self.store.project_summary(i) is not None
                ]
            elif config["projects"] is not None:
                ids = list(dict.fromkeys(config["projects"]))
                if not ids:
                    raise MaceError("VALIDATION_ERROR", "Select at least one project, or all projects.")
                for project_id in ids:
                    self.store.project(project_id)  # An unknown project is refused.
                config["projects"] = ids
            if _timing(config) != before:
                # A schedule turned on or moved at 10:00 must not run at once for an earlier slot.
                state["since"] = self.clock().strftime(SLOT_FORMAT)
            state.update(config)
            self._write(state)
        return self.get()

    # Running

    def _unstick(self):
        """Forget times that this computer's clock recorded while it was wrong and far ahead.

        A claimed slot lies in the past, and `since` is the moment of a change, so with a right clock
        neither is ever later than the next slot. One that is would block every slot until its date,
        maybe years away. The latest slot counts as done: a corrected clock starts no run by itself.
        """
        with self._state_lock:
            state = self._load()
            moment = self.clock()
            upcoming = next_slot(state, moment).strftime(SLOT_FORMAT)
            ahead = [k for k in ("since", "last_slot") if state[k] and state[k] > upcoming]
            if not ahead:
                return
            log.warning("The clock was set back: the schedule goes on from the next time, %s", upcoming)
            latest = previous_slot(state, moment).strftime(SLOT_FORMAT)
            with self.store.sql() as db:
                for key in ahead:
                    # Only the value read above: another process may have claimed a slot meanwhile.
                    db.execute(
                        f"UPDATE schedule SET data=json_set(data,'$.{key}',?) "
                        f"WHERE id=1 AND json_extract(data,'$.{key}')=?",
                        (latest, state[key]),
                    )

    def due(self):
        """The scheduled slot that should run now, or None."""
        state = self._load()
        if not state["enabled"]:
            return None
        slot = previous_slot(state, self.clock()).strftime(SLOT_FORMAT)
        if state["since"] and slot <= state["since"]:
            return None
        if state["last_slot"] and slot <= state["last_slot"]:
            return None
        return slot

    def _claim(self, slot):
        """Take a slot for this process; one that another process or an earlier tick took runs once."""
        with self._state_lock, self.store.sql() as db:
            return bool(
                db.execute(
                    """UPDATE schedule SET data=json_set(data,'$.last_slot',?)
                    WHERE id=1 AND coalesce(json_extract(data,'$.last_slot'),'') < ?""",
                    (slot, slot),
                ).rowcount
            )

    def tick(self):
        """Run the schedule if a slot is due. After downtime, the missed slots run once, not each."""
        self._unstick()
        slot = self.due()
        if slot is None or not self._claim(slot):
            return None
        return self.run(slot=slot)

    def run(self, slot=None):
        """Run the schedule now; `slot` is None for the owner's Run now. Returns the run record."""
        if not self._run_lock.acquire(blocking=False):
            raise MaceError(
                "SCHEDULE_RUNNING", "A scheduled run is already starting. Try again shortly.", 409
            )
        try:
            return self._run(slot)
        finally:
            self._run_lock.release()

    def _ready(self):
        """Why synthesis cannot run, or None: no paid call is queued only to fail."""
        credentials = getattr(self.jobs.provider, "credentials", None)
        if credentials is None:
            return None
        settings = credentials.settings(raw=True)
        if not settings["model"]:
            return "No synthesis model is set. Choose one under Synthesis provider."
        if settings["provider"] != "local" and not settings["api_key"]:
            return "No API key is configured for the synthesis provider."
        return None

    def _targets(self, config):
        if config["projects"] is not None:
            return list(config["projects"])
        ids, cursor = [], None
        while True:
            page = self.store.projects(cursor, 200)
            ids += [p["id"] for p in page["items"]]
            cursor = page["next_cursor"]
            if not cursor:
                return ids

    def fingerprint(self, project_id):
        """A digest of every page and source revision. Page snapshots that a run takes itself do not count."""
        with self.store.sql() as db:
            rows = db.execute(
                """SELECT id,revision FROM pages WHERE project=?
                AND NOT (id GLOB 'references/*' AND coalesce(json_extract(metadata,'$.mace.source.kind'),'')=?)
                ORDER BY id""",
                (project_id, SNAPSHOT_KIND),
            ).fetchall()
        return digest(
            "\n".join(
                f"{r['id']} {r['revision']}" for r in rows if not okf.reserved(r["id"] + ".md")
            ).encode()
        )

    def _pending(self, project_id):
        with self.store.sql() as db:
            return bool(
                db.execute(
                    f"""SELECT 1 FROM jobs WHERE project=? AND state IN ({",".join("?" * len(PENDING))})
                    AND json_extract(data,'$.kind') IN ({",".join("?" * len(UPKEEP_KINDS))}) LIMIT 1""",
                    (project_id, *PENDING, *UPKEEP_KINDS),
                ).fetchone()
            )

    def _project(self, project_id, config, marks, started):
        """Start one project's upkeep, or say why it is skipped."""
        summary = self.store.project_summary(project_id)
        if summary is None:
            return {"project_id": project_id, "name": None, "outcome": "skipped", "reason": "missing"}
        outcome = {"project_id": project_id, "name": summary["name"]}
        if summary["archived"]:
            return {**outcome, "outcome": "skipped", "reason": "archived"}
        if self._pending(project_id):
            return {**outcome, "outcome": "skipped", "reason": "pending"}
        fingerprint = self.fingerprint(project_id)
        mark = marks.get(project_id)
        if mark and mark["fingerprint"] == fingerprint:
            return {**outcome, "outcome": "skipped", "reason": "unchanged", "since": mark["at"]}
        try:
            if config["reorganise"]:
                if not self.jobs.estimate_improve(project_id, "all")["folders"]:
                    marks[project_id] = {"fingerprint": fingerprint, "at": started}
                    return {**outcome, "outcome": "skipped", "reason": "empty"}
                batch = self.jobs.start_improve(
                    project_id, OWNER_ACTOR, "all", trigger=TRIGGER, merges=config["duplicates"]
                )
            else:
                batch = self.jobs.start_merge_check(project_id, OWNER_ACTOR, trigger=TRIGGER)
        except MaceError as exc:
            return {**outcome, "outcome": "failed", "reason": exc.code, "message": exc.message}
        marks[project_id] = {"fingerprint": fingerprint, "at": started}
        return {**outcome, "outcome": "started", "batch_id": batch["id"], "jobs": len(batch["job_ids"])}

    def _connections(self, marks, started):
        """Start a Find connections run, or say why it is skipped: none of its projects changed."""
        if self.workspace is None:
            return {"outcome": "skipped", "reason": "unavailable"}
        projects = self.store.connected_projects()
        if len(projects) < 2:
            return {"outcome": "skipped", "reason": "too_few_projects"}
        fingerprint = digest("\n".join(f"{p} {self.fingerprint(p)}" for p in projects).encode())
        mark = marks.get("*connections")
        if mark and mark["fingerprint"] == fingerprint:
            return {"outcome": "skipped", "reason": "unchanged", "since": mark["at"]}
        try:
            run = self.workspace.start(OWNER_ACTOR, trigger=TRIGGER)
        except MaceError as exc:
            return {"outcome": "failed", "reason": exc.code, "message": exc.message}
        marks["*connections"] = {"fingerprint": fingerprint, "at": started}
        return {"outcome": "started", "run_id": run["id"]}

    def _run(self, slot):
        state = self._load()
        config = {k: state[k] for k in CONFIG}
        started = now()
        record = {
            "id": str(uuid.uuid4()),
            "trigger": "schedule" if slot else "run_now",
            "slot": slot,
            "started_at": started,
            "finished_at": None,
            "error": None,
            "projects": [],
        }
        marks = dict(state["marks"])
        record["error"] = self._ready()
        if record["error"] is None:
            for project_id in self._targets(config) if (config["reorganise"] or config["duplicates"]) else []:
                try:
                    record["projects"].append(self._project(project_id, config, marks, started))
                except Exception as exc:
                    # One broken project never stops the others.
                    log.exception("Scheduled upkeep of project %s failed", project_id)
                    record["projects"].append(
                        {
                            "project_id": project_id,
                            "name": None,
                            "outcome": "failed",
                            "reason": "UNEXPECTED",
                            "message": str(exc)[:300],
                        }
                    )
        if record["error"] is None and config["connections"]:
            try:
                record["connections"] = self._connections(marks, started)
            except Exception as exc:
                log.exception("Scheduled Find connections failed")
                record["connections"] = {
                    "outcome": "failed",
                    "reason": "UNEXPECTED",
                    "message": str(exc)[:300],
                }
        record["finished_at"] = now()
        counts = {"started": 0, "skipped": 0, "failed": 0}
        for item in record["projects"]:
            counts[item["outcome"]] += 1
        record["counts"] = counts
        with self._state_lock:
            current = self._load()
            current["marks"] = {**current["marks"], **marks}
            current["runs"] = [record, *current["runs"]][:RUNS_KEPT]
            self._write(current)
        log.info("Scheduled upkeep %s: %s", record["trigger"], counts)
        return record

    async def loop(self):
        """Wake every minute and run a due slot; stops with the service."""
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except Exception:
                log.exception("Scheduled upkeep check failed; trying again in a minute")
            await asyncio.sleep(60 - datetime.now().second + 1)
