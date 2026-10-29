"""Durable ingestion state machine; extraction and proposals survive restarts."""

import asyncio
import json
import mimetypes
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import okf
from .errors import MaceError
from .extract import extract
from .fetch import MAX_INPUT, fetch_url, validate_url
from .limits import SOURCE_TOKENS
from .provider import Proposal
from .util import atomic_write, digest, dumps, now, paginate, token_count

TERMINAL = {"completed", "cancelled", "failed", "needs_review"}


class Jobs:
    def __init__(self, store, provider):
        self.store, self.provider = store, provider
        self.stop = asyncio.Event()
        self.tasks = {}

    def _save(self, job):
        job["updated_at"] = now()
        with self.store.sql() as db:
            db.execute(
                "INSERT INTO jobs VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state,data=excluded.data",
                (job["id"], job["project_id"], job["state"], dumps(job)),
            )

    def get(self, project_id, job_id, internal=False):
        self.store.project(project_id)
        with self.store.sql() as db:
            row = db.execute(
                "SELECT data FROM jobs WHERE project=? AND id=?", (project_id, job_id)
            ).fetchone()
        if not row:
            raise MaceError("JOB_NOT_FOUND", "Job not found in this project.", 404)
        job = json.loads(row["data"])
        if not internal:
            job.pop("fingerprint", None)
            job.pop("idempotency_key", None)
        return job

    def list(self, project_id, cursor=None, limit=100):
        self.store.project(project_id)
        with self.store.sql() as db:
            rows = [
                json.loads(r["data"])
                for r in db.execute(
                    "SELECT data FROM jobs WHERE project=? ORDER BY rowid DESC", (project_id,)
                )
            ]
        return {
            "project_id": project_id,
            **paginate(
                [
                    {
                        k: v
                        for k, v in j.items()
                        if k not in ("fingerprint", "idempotency_key", "proposal", "context", "bases")
                    }
                    for j in rows
                ],
                cursor,
                limit,
            ),
        }

    def enqueue(
        self, project_id, actor, title, data=None, url=None, idempotency_key=None, force=False, source_id=None
    ):
        with self.store.lock(project_id):
            self.store.ensure_writable(project_id)
            if source_id:
                self.store.read_source(project_id, source_id)
            if not title.strip() or len(title) > 240:
                raise MaceError("VALIDATION_ERROR", "Source title must contain 1–240 characters.")
            if data is not None and (not data or len(data) > MAX_INPUT):
                raise MaceError(
                    "LIMIT_EXCEEDED", f"Each input must contain 1 byte to {MAX_INPUT // 1024**2} MiB."
                )
            if url:
                validate_url(url)
            if idempotency_key and len(idempotency_key) > 200:
                raise MaceError("VALIDATION_ERROR", "Idempotency key is too long.")
            fingerprint = digest((data or b"") + (url or "").encode() + title.encode())
            if idempotency_key:
                with self.store.sql() as db:
                    for row in db.execute("SELECT data FROM jobs WHERE project=?", (project_id,)):
                        old = json.loads(row["data"])
                        if old.get("idempotency_key") == idempotency_key and old["actor"] == actor:
                            if old["fingerprint"] != fingerprint:
                                raise MaceError(
                                    "REVISION_CONFLICT",
                                    "Idempotency key was already used for different input.",
                                    409,
                                )
                            return self.get(project_id, old["id"])
            job_id = str(uuid.uuid4())
            stage = self.store.project_dir(project_id) / "staging" / job_id
            stage.mkdir(parents=True, mode=0o700)
            if data is not None:
                atomic_write(stage / "input.bin", data)
            job = {
                "id": job_id,
                "project_id": project_id,
                "actor": actor,
                "title": Path(title).name,
                "origin": url,
                "state": "queued",
                "created_at": now(),
                "warnings": [],
                "pages": [],
                "usage": {},
                "idempotency_key": idempotency_key,
                "fingerprint": fingerprint,
                "force": force,
                "cancel_requested": False,
                "replacement_source_id": source_id,
            }
            self._save(job)
            return self.get(project_id, job_id)

    def cancel(self, project_id, job_id):
        with self.store.lock(project_id):
            self.store.ensure_writable(project_id)
            job = self.get(project_id, job_id, True)
            if job["state"] == "publishing":
                raise MaceError(
                    "REVISION_CONFLICT", "Publication already started; its transaction must finish.", 409
                )
            if job["state"] == "completed":
                return job
            job["cancel_requested"] = True
            if job["state"] in TERMINAL or job["state"] == "queued":
                job["state"] = "cancelled"
            self._save(job)
            return self.get(project_id, job_id)

    def retry(self, project_id, job_id):
        with self.store.lock(project_id):
            self.store.ensure_writable(project_id)
            job = self.get(project_id, job_id, True)
            if job["state"] not in ("failed", "cancelled"):
                raise MaceError("REVISION_CONFLICT", "Only failed or cancelled jobs can retry.", 409)
            job.update(state="queued", cancel_requested=False)
            job.pop("error", None)
            self._save(job)
            return self.get(project_id, job_id)

    def _transition(self, job, state):
        with self.store.lock(job["project_id"]):
            current = self.get(job["project_id"], job["id"], True)
            if current["cancel_requested"] and state != "completed":
                raise MaceError("CANCELLED", "Cancelled before publication.")
            job["cancel_requested"] = current["cancel_requested"]
            job["state"] = state
            self._save(job)

    async def run(self, project_id, job_id):
        job = self.get(project_id, job_id, True)
        stage = self.store.project_dir(project_id) / "staging" / job_id
        try:
            self.store.ensure_writable(project_id)
            receipt = self.store.receipt(project_id, "job:" + job_id)
            if receipt:
                job["pages"] = [
                    p[5:-3] for p in receipt["paths"] if p.startswith("wiki/concepts/") and p.endswith(".md")
                ]
                job["state"] = "completed"
                self._save(job)
                return
            self._transition(job, "capturing")
            capture = stage / "capture.json"
            if not capture.exists():
                mime = mimetypes.guess_type(job["title"])[0] or ""
                if job["origin"]:
                    data, final_url, mime = await fetch_url(job["origin"])
                    atomic_write(stage / "input.bin", data)
                    filename = Path(urlsplit(final_url).path).name or "page.html"
                else:
                    data, final_url, filename = (stage / "input.bin").read_bytes(), None, job["title"]
                source_id = (
                    job.get("replacement_source_id")
                    or "src-" + digest((job["origin"] or digest(data)).encode())[:24]
                )
                atomic_write(
                    capture,
                    dumps(
                        {
                            "id": source_id,
                            "hash": digest(data),
                            "origin": job["origin"],
                            "final_url": final_url,
                            "filename": filename,
                            "mime": mime,
                            "captured_at": now(),
                            "actor": job["actor"],
                        }
                    ).encode(),
                )
            source = json.loads(capture.read_text())
            job["source_id"], job["source_version"] = source["id"], source["hash"]
            if not job["force"]:
                with self.store.sql() as db:
                    done = [
                        json.loads(r["data"])
                        for r in db.execute(
                            "SELECT data FROM jobs WHERE project=? AND state='completed'", (project_id,)
                        )
                    ]
                duplicate = next((j for j in done if j.get("source_version") == source["hash"]), None)
                if duplicate:
                    job.update(state="completed", pages=duplicate["pages"], duplicate_of=duplicate["id"])
                    self._save(job)
                    return
            self._transition(job, "extracting")
            extracted_file = stage / "extracted.json"
            if not extracted_file.exists():
                extracted = await extract(
                    (stage / "input.bin").read_bytes(), source["filename"], source["mime"]
                )
                if token_count(extracted["text"]) > SOURCE_TOKENS:
                    raise MaceError(
                        "LIMIT_EXCEEDED",
                        f"Normalized source exceeds {SOURCE_TOKENS:,} byte-v1 tokens. Split it; no content was published.",
                    )
                atomic_write(extracted_file, dumps(extracted).encode())
            extracted = json.loads(extracted_file.read_text())
            job["warnings"] = extracted["warnings"]
            proposal_file = stage / "proposal.json"
            if not proposal_file.exists():
                with self.store.lock(project_id):
                    hits = self.store.search(project_id, job["title"] + " " + extracted["text"][:1000], 12)[
                        "items"
                    ]
                    with self.store.sql() as db:
                        dependent = [
                            row["source"]
                            for row in db.execute(
                                "SELECT DISTINCT source FROM edges WHERE project=? AND target GLOB ?",
                                (project_id, "references/" + source["id"] + "/*"),
                            )
                        ]
                    hits = [
                        {"concept_id": cid}
                        for cid in dict.fromkeys(dependent + [hit["concept_id"] for hit in hits])
                    ]
                    context = []
                    for hit in hits:
                        page = self.store.read_page(project_id, hit["concept_id"])
                        if (
                            not page["read_only"]
                            and token_count(context) + token_count(page["markdown"]) < 16000
                        ):
                            context.append(
                                {
                                    "concept_id": hit["concept_id"],
                                    "markdown": page["markdown"],
                                    "revision": page["revision"],
                                    "sources": page["sources"],
                                }
                            )
                    job["bases"] = {p["concept_id"]: p["revision"] for p in context}
                    job["context"] = context
                self._transition(job, "synthesizing")
                ref = f"/references/{source['id']}/{source['hash']}.md"
                evidence = [
                    {"id": source["id"], "resource": ref, "title": job["title"], "text": extracted["text"]}
                ]
                proposal, usage = await self.provider.synthesize(evidence, context)
                atomic_write(proposal_file, dumps({"proposal": proposal, "usage": usage}).encode())
            saved = json.loads(proposal_file.read_text())
            job.update(proposal=saved["proposal"], usage=saved["usage"])
            self._transition(job, "validating")
            pages, bases, extra = self._validate(job, source, extracted)
            if not pages:
                raise MaceError(
                    "NO_KNOWLEDGE",
                    "The model produced no supported knowledge. Review warnings and source quality.",
                )
            if job["proposal"]["needs_review"]:
                job["state"] = "needs_review"
                job["warnings"].append("Model flagged contradictions or uncertainty for review.")
                self._save(job)
                return
            with self.store.lock(project_id):
                self._transition(job, "publishing")
                try:
                    self.store.publish(
                        project_id,
                        pages,
                        bases,
                        job["actor"],
                        "Ingest source",
                        automatic=True,
                        extra=extra,
                        key="job:" + job_id,
                    )
                except MaceError as exc:
                    if exc.code == "REVISION_CONFLICT":
                        job.update(state="needs_review", error=exc.result()["error"])
                        self._save(job)
                        return
                    raise
                job.update(state="completed", pages=list(pages))
                self._save(job)
        except MaceError as exc:
            job.update(
                state="cancelled" if exc.code == "CANCELLED" else "failed", error=exc.result()["error"]
            )
            self._save(job)
        except asyncio.CancelledError:
            # The persisted stage is reconciled on startup; never claim cancellation or success here.
            raise
        except Exception:
            job.update(
                state="failed",
                error={
                    "code": "INGESTION_FAILED",
                    "message": "Unexpected pipeline failure. Captured stages are preserved; retry after checking installation.",
                },
            )
            self._save(job)

    def _validate(self, job, source, extracted):
        try:
            proposal = Proposal.model_validate(job["proposal"]).model_dump()
        except ValueError:
            raise MaceError("VALIDATION_ERROR", "Synthesis proposal has an invalid schema.") from None
        if len(proposal["pages"]) > 50:
            raise MaceError("LIMIT_EXCEEDED", "Proposal exceeds 50 pages.")
        job["warnings"] = list(dict.fromkeys(job["warnings"] + proposal["warnings"]))
        ref = f"/references/{source['id']}/{source['hash']}.md"
        evidence = {source["id"]: {"id": source["id"], "resource": ref, "title": job["title"]}}
        existing = {p["concept_id"]: p for p in job.get("context", [])}
        for p in existing.values():
            for s in p.get("sources", []):
                if s.get("id"):
                    evidence[s["id"]] = s
        pages, bases = {}, {}
        for item in proposal["pages"]:
            cid = item["concept_id"]
            if not cid.startswith("concepts/") or okf.reserved(cid + ".md") or cid in pages:
                raise MaceError("VALIDATION_ERROR", "Synthesis may only propose distinct knowledge concepts.")
            if not item["source_ids"] or any(s not in evidence for s in item["source_ids"]):
                raise MaceError(
                    "VALIDATION_ERROR", "Every machine-authored page must cite supplied evidence."
                )
            labels = set(re.findall(r"\[\^([^\]]+)\]", item["body"]))
            definitions = set(re.findall(r"^\[\^([^\]]+)\]:", item["body"], re.M))
            if not labels or labels != definitions or labels != set(item["source_ids"]):
                raise MaceError(
                    "VALIDATION_ERROR", "Citation labels, definitions, and supplied source IDs must agree."
                )
            meta = okf.parse(existing[cid]["markdown"], cid + ".md")[0] if cid in existing else {}
            if "verified" in meta:
                verified = meta["verified"] if isinstance(meta["verified"], list) else [meta["verified"]]
                meta["verified"] = [v for v in verified if not v.get("by", "").startswith("mace/")]
                meta.setdefault("mace", {})["verification_stale"] = True
            meta.update(
                type=item["type"],
                title=item["title"],
                description=item["description"],
                tags=item["tags"],
                generated={"by": "mace/0.1.0", "at": now()},
                sources=[evidence[s] for s in item["source_ids"]],
            )
            meta.setdefault("mace", {}).update(
                managed=True,
                model=self.provider.credentials.settings()["model"]
                if hasattr(self.provider, "credentials")
                else "test",
                source_hash=source["hash"],
            )
            pages[cid] = okf.render(meta, item["body"])
            bases[cid] = job.get("bases", {}).get(cid)
            okf.parse(pages[cid], cid + ".md")
        stage = self.store.project_dir(job["project_id"]) / "staging" / job["id"]
        reference = okf.render(
            {
                "type": "Reference",
                "title": job["title"],
                "description": "Captured source; untrusted evidence.",
                "mace": {
                    "source": {
                        **source,
                        "converter": extracted["converter"],
                        "warnings": extracted["warnings"],
                    }
                },
            },
            f"[Download original](/assets/{source['id']}/{source['hash']}.bin)\n\n" + extracted["text"],
        )
        extra = {
            "wiki" + ref: reference.encode(),
            f"wiki/assets/{source['id']}/{source['hash']}.bin": (stage / "input.bin").read_bytes(),
        }
        # Immutable source captures are reused byte-for-byte.
        for rel in list(extra):
            if (self.store.project_dir(job["project_id"]) / rel).exists():
                extra.pop(rel)
        return pages, bases, extra

    def review(self, project_id, job_id):
        with self.store.lock(project_id):
            job = self.get(project_id, job_id, True)
            if job["state"] != "needs_review":
                raise MaceError("REVISION_CONFLICT", "Job is not waiting for review.", 409)
            stage = self.store.project_dir(project_id) / "staging" / job_id
            pages, _, _ = self._validate(
                job,
                json.loads((stage / "capture.json").read_text()),
                json.loads((stage / "extracted.json").read_text()),
            )
            items = []
            for cid, md in pages.items():
                try:
                    current = self.store.read_page(project_id, cid)
                except MaceError as exc:
                    if exc.code != "PAGE_NOT_FOUND":
                        raise
                    current = None
                items.append(
                    {
                        "concept_id": cid,
                        "before": current["markdown"] if current else "",
                        "after": md,
                        "expected_revision": current["revision"] if current else None,
                    }
                )
            return {"project_id": project_id, "job_id": job_id, "items": items, "warnings": job["warnings"]}

    def resolve(self, project_id, job_id, accept, expected_revisions=None, edited_pages=None):
        with self.store.lock(project_id):
            self.store.ensure_writable(project_id)
            job = self.get(project_id, job_id, True)
            if job["state"] != "needs_review":
                raise MaceError("REVISION_CONFLICT", "Job is not awaiting review.", 409)
            if not accept:
                job.update(state="cancelled", cancel_requested=True)
                self._save(job)
                return self.get(project_id, job_id)
            stage = self.store.project_dir(project_id) / "staging" / job_id
            pages, _, extra = self._validate(
                job,
                json.loads((stage / "capture.json").read_text()),
                json.loads((stage / "extracted.json").read_text()),
            )
            if edited_pages is not None:
                if set(edited_pages) != set(pages):
                    raise MaceError("VALIDATION_ERROR", "Review must include the same proposed concept IDs.")
                pages = edited_pages
            for cid, md in pages.items():
                meta, body = okf.parse(md, cid + ".md")
                meta.setdefault("mace", {})["protected"] = True
                pages[cid] = okf.render(meta, body)
            self.store.publish(
                project_id,
                pages,
                expected_revisions or {},
                "human:owner",
                "Accept reviewed ingestion",
                extra=extra,
                key="job:" + job_id,
            )
            job.update(state="completed", pages=list(pages))
            self._save(job)
            return self.get(project_id, job_id)

    async def worker(self):
        with self.store.sql() as db:
            interrupted = [
                json.loads(r["data"])
                for r in db.execute(
                    "SELECT data FROM jobs WHERE state NOT IN ('completed','cancelled','failed','needs_review','queued')"
                )
            ]
        for job in interrupted:
            stage = self.store.project_dir(job["project_id"]) / "staging" / job["id"]
            if job["state"] == "synthesizing" and not (stage / "proposal.json").exists():
                job.update(
                    state="failed",
                    error={
                        "code": "PROVIDER_OUTCOME_UNKNOWN",
                        "message": "Interrupted during an OpenAI call. Retry explicitly; another charge is possible.",
                    },
                )
            else:
                job["state"] = "queued"
            self._save(job)
        try:
            while not self.stop.is_set():
                for jid, (_pid, task) in list(self.tasks.items()):
                    if task.done():
                        task.result()
                        del self.tasks[jid]
                with self.store.sql() as db:
                    queued = [
                        (r["project"], r["id"])
                        for r in db.execute("SELECT project,id FROM jobs WHERE state='queued' ORDER BY rowid")
                    ]
                busy = {pid for pid, _ in self.tasks.values()}
                for pid, jid in queued:
                    if len(self.tasks) >= 2:
                        break
                    if pid not in busy and jid not in self.tasks:
                        self.tasks[jid] = (pid, asyncio.create_task(self.run(pid, jid)))
                        busy.add(pid)
                await asyncio.sleep(0.25)
        finally:
            for _, task in self.tasks.values():
                task.cancel()
            await asyncio.gather(*(t for _, t in self.tasks.values()), return_exceptions=True)
