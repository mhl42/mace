"""Opaque encrypted storage and bounded, owner-approved agent disclosures.

No decryption keys or plaintext documents enter the durable store. Disclosures
exist only in this process, expire, and can be collected once by their requester.
"""

import base64
import binascii
import re
import secrets
import threading
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .auth import authorize
from .errors import MaceError
from .util import atomic_write, digest, dumps, safe_path

MAX_VAULT = 64 * 1024 * 1024
MAX_DISCLOSURE = 1024 * 1024
REQUEST_SECONDS = 300
RESPONSE_SECONDS = 60


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Ciphertext(Strict):
    iv: str = Field(min_length=16, max_length=16)
    data: str = Field(min_length=24, max_length=MAX_VAULT)


class Envelope(Strict):
    version: Literal[1]
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    # Fixed Argon2id v19: 64 MiB, three passes, four lanes, 32-byte output.
    kdf: Literal["argon2id-64m-t3-p4"]
    salt: str = Field(min_length=24, max_length=24)
    password: Ciphertext
    recovery: Ciphertext
    catalog: Ciphertext
    documents: dict[str, Ciphertext] = Field(max_length=200)


class VaultWrite(Strict):
    envelope: Envelope
    expected_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class Decision(Strict):
    allow: bool
    epoch: int
    # Selected fields or base64 document, never persisted or logged.
    payload: dict | None = None


def decode(value):
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise MaceError("VALIDATION_ERROR", "Invalid encrypted vault encoding.") from None


class Vault:
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.requests = {}
        self.epoch = 0

    def read(self):
        with self.lock:
            path = safe_path(self.store.root, "vault/encrypted.json")
            if not path.exists():
                return {"envelope": None, "revision": None}
            data = path.read_bytes()
            revision = digest(data)
            try:
                if len(data) > MAX_VAULT:
                    raise ValueError()
                envelope = Envelope.model_validate_json(data).model_dump()
            except ValueError:
                # Preserve the revision so a verified backup can replace damaged
                # storage without disabling concurrency protection.
                return {"envelope": None, "revision": revision, "damaged": True}
            return {"envelope": envelope, "revision": revision}

    def write(self, envelope, expected_revision):
        value = envelope.model_dump()
        data = dumps(value).encode()
        if len(data) > MAX_VAULT:
            raise MaceError("LIMIT_EXCEEDED", "Encrypted vault exceeds 64 MiB.", 413)
        if len(decode(value["salt"])) != 16:
            raise MaceError("VALIDATION_ERROR", "Invalid vault salt.")
        for name in value["documents"]:
            if not re.fullmatch(r"[a-f0-9]{32}", name):
                raise MaceError("VALIDATION_ERROR", "Invalid opaque document identifier.")
        for name, blob in [
            ("password", value["password"]),
            ("recovery", value["recovery"]),
            ("catalog", value["catalog"]),
            *value["documents"].items(),
        ]:
            size = len(decode(blob["data"]))
            if len(decode(blob["iv"])) != 12 or size < 16:
                raise MaceError("VALIDATION_ERROR", "Invalid encrypted payload.")
            if name in ("password", "recovery") and size != 48:
                raise MaceError("VALIDATION_ERROR", "Invalid wrapped vault key.")
        with self.lock:
            if self.read()["revision"] != expected_revision:
                raise MaceError("CONFLICT", "Vault changed. Lock and unlock again before saving.", 409)
            atomic_write(safe_path(self.store.root, "vault/encrypted.json"), data)
            # Mutations invalidate previously approved, uncollected disclosures.
            self.clear_disclosures()
            return {"revision": digest(data)}

    def _client(self, principal):
        authorize(principal, None, "read")
        if principal.owner:
            raise MaceError("FORBIDDEN", "Vault requests require an agent connection.", 403)
        with self.store.sql() as db:
            row = db.execute("SELECT label FROM clients WHERE id=? AND revoked=0", (principal.id,)).fetchone()
        if not row:
            raise MaceError("FORBIDDEN", "Agent connection has been revoked.", 403)
        return row["label"]

    def prune(self):
        with self.lock:
            deadline = time.monotonic()
            with self.store.sql() as db:
                active = {r[0] for r in db.execute("SELECT id FROM clients WHERE revoked=0")}
            for key, entry in list(self.requests.items()):
                if entry["deadline"] <= deadline or entry["client_id"] not in active:
                    del self.requests[key]

    def request(self, principal, purpose, mode="fields", fields=None):
        label = self._client(principal)
        fields = fields or []
        if (
            not isinstance(purpose, str)
            or not purpose.strip()
            or len(purpose) > 1000
            or mode not in ("fields", "document")
            or not isinstance(fields, list)
            or len(fields) > 20
            or any(not isinstance(f, str) or not f.strip() or len(f) > 100 for f in fields)
            or len(set(fields)) != len(fields)
            or (mode == "fields" and not fields)
            or (mode == "document" and fields)
        ):
            raise MaceError("VALIDATION_ERROR", "Specify a purpose and fields, or request a document.")
        with self.lock:
            self.prune()
            if (
                len(self.requests) >= 32
                or sum(r["client_id"] == principal.id for r in self.requests.values()) >= 3
            ):
                raise MaceError("LIMIT_EXCEEDED", "Too many outstanding vault requests.", 429)
            request_id = secrets.token_hex(24)
            self.requests[request_id] = {
                "id": request_id,
                "client_id": principal.id,
                "client_label": label,
                "purpose": purpose.strip(),
                "mode": mode,
                "fields": fields,
                "status": "pending",
                "deadline": time.monotonic() + REQUEST_SECONDS,
            }
            return {"request_id": request_id, "status": "pending", "expires_in": REQUEST_SECONDS}

    def pending(self):
        with self.lock:
            self.prune()
            return {
                "epoch": self.epoch,
                "items": [
                    {k: v for k, v in r.items() if k not in ("deadline", "payload")}
                    for r in self.requests.values()
                    if r["status"] == "pending"
                ],
            }

    def decide(self, request_id, allow, epoch, payload=None):
        with self.lock:
            self.prune()
            if epoch != self.epoch:
                raise MaceError("CONFLICT", "Vault locked or changed. Review the request again.", 409)
            entry = self.requests.get(request_id)
            if not entry or entry["status"] != "pending":
                raise MaceError("NOT_FOUND", "Vault request expired or already decided.", 404)
            if allow:
                if not isinstance(payload, dict) or len(dumps(payload).encode()) > MAX_DISCLOSURE:
                    raise MaceError("LIMIT_EXCEEDED", "Agent disclosures are limited to 1 MiB.", 413)
                if entry["mode"] == "fields":
                    valid = set(payload) == {"fields"} and isinstance(payload.get("fields"), dict)
                    valid = valid and set(payload["fields"]) == set(entry["fields"])
                    valid = valid and all(isinstance(v, str) for v in payload["fields"].values())
                else:
                    valid = set(payload) == {"filename", "data_base64"} and all(
                        isinstance(v, str) for v in payload.values()
                    )
                    if valid:
                        decode(payload["data_base64"])
                if not valid:
                    raise MaceError("VALIDATION_ERROR", "Disclosure does not match requested access.")
                entry["payload"] = payload
            entry["status"] = "approved" if allow else "denied"
            entry["deadline"] = min(entry["deadline"], time.monotonic() + RESPONSE_SECONDS)
            return {"status": entry["status"]}

    def collect(self, principal, request_id):
        self._client(principal)
        with self.lock:
            self.prune()
            entry = self.requests.get(request_id)
            if not entry or entry["client_id"] != principal.id:
                raise MaceError("NOT_FOUND", "Vault request unavailable or expired.", 404)
            result = {"status": entry["status"]}
            if entry["status"] != "pending":
                if entry["status"] == "approved":
                    result["payload"] = entry["payload"]
                del self.requests[request_id]
            return result

    def clear_disclosures(self):
        with self.lock:
            self.epoch += 1
            for key, entry in list(self.requests.items()):
                if entry["status"] != "pending":
                    del self.requests[key]
        return {"ok": True}
