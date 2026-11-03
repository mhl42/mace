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
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from .auth import authorize
from .errors import MaceError
from .util import atomic_write, digest, dumps, safe_path

MAX_VAULT = 64 * 1024 * 1024
MAX_DOCUMENT = 20 * 1024 * 1024
MAX_FIELDS = 1024 * 1024
# Base64 expansion plus filename/JSON overhead, independent of plaintext size.
MAX_DISCLOSURE = 4 * ((MAX_DOCUMENT + 2) // 3) + 16 * 1024
MAX_PENDING_BYTES = 64 * 1024 * 1024
REQUEST_SECONDS = 300
RESPONSE_SECONDS = 60
FAILURES = {
    "FILE_TOO_LARGE": "Document exceeds the 20 MiB agent retrieval limit. Request selected fields instead.",
    "DECRYPTION_FAILED": "The browser could not decrypt the selected document. Ask the owner to check or restore it.",
    "DOCUMENT_UNAVAILABLE": "The selected document is no longer available. Request access again.",
    "FIELDS_UNAVAILABLE": "The selected document does not contain every requested field. Revise the requested fields.",
    "DELIVERY_FAILED": "The browser could not deliver the approved information. Request access again.",
    "REQUEST_EXPIRED": "The owner did not complete approval within five minutes. Request access again.",
    "RESPONSE_EXPIRED": "The approved information was not collected within 60 seconds. Request access again.",
    "VAULT_LOCKED": "The vault locked before delivery completed. Ask the owner to unlock it and request access again.",
    "VAULT_CHANGED": "The vault changed before delivery completed. Request access again.",
    "CAPACITY_EXCEEDED": "Too much approved information is awaiting collection. Collect other responses and request access again.",
    "LIMIT_EXCEEDED": "Selected fields exceed the 1 MiB response limit. Request fewer fields.",
    "VALIDATION_ERROR": "The browser supplied an invalid disclosure. Request access again.",
}
BrowserFailure = Literal[
    "FILE_TOO_LARGE", "DECRYPTION_FAILED", "DOCUMENT_UNAVAILABLE", "FIELDS_UNAVAILABLE", "DELIVERY_FAILED"
]


def limits():
    return {"max_document_bytes": MAX_DOCUMENT, "max_upload_bytes": MAX_DOCUMENT}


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
    error_code: BrowserFailure | None = None


class Lock(Strict):
    request_id: str | None = Field(default=None, max_length=48)
    request_only: bool = False


def decode(value):
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise MaceError("VALIDATION_ERROR", "Invalid encrypted vault encoding.") from None


class Vault:
    def __init__(self, store, origin="http://127.0.0.1:7820"):
        self.store = store
        self.origin = origin.rstrip("/")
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
            self.clear_disclosures(cause="VAULT_CHANGED")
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
                if entry["client_id"] not in active:
                    del self.requests[key]
                elif entry["deadline"] <= deadline:
                    if entry["status"] in ("pending", "approved"):
                        self._fail(
                            entry, "REQUEST_EXPIRED" if entry["status"] == "pending" else "RESPONSE_EXPIRED"
                        )
                    else:
                        del self.requests[key]

    def _fail(self, entry, code):
        entry.pop("payload", None)
        entry.pop("payload_size", None)
        entry.update(status="failed", error_code=code, deadline=time.monotonic() + RESPONSE_SECONDS)

    def _reject(self, entry, code, status=400):
        self._fail(entry, code)
        raise MaceError(code, FAILURES[code], status)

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
            return {
                "request_id": request_id,
                "approval_url": f"{self.origin}/?vault_request={request_id}",
                "status": "pending",
                "expires_in": REQUEST_SECONDS,
                "limits": limits(),
            }

    def approval(self, request_id):
        """Owner-only request details. Reading never grants or consumes access."""
        with self.lock:
            self.prune()
            entry = self.requests.get(request_id)
            if not entry:
                raise MaceError("NOT_FOUND", "Vault request unavailable or expired.", 404)
            result = {
                key: entry[key]
                for key in ("id", "client_id", "client_label", "purpose", "mode", "fields", "status")
            }
            result.update(
                epoch=self.epoch,
                limits=limits(),
                expires_in=max(0, int(entry["deadline"] - time.monotonic())),
            )
            if entry["status"] == "failed":
                code = entry["error_code"]
                result["error"] = {"code": code, "message": FAILURES[code]}
            return result

    def pending(self):
        with self.lock:
            self.prune()
            return {
                "epoch": self.epoch,
                "limits": limits(),
                "items": [
                    {k: v for k, v in r.items() if k not in ("deadline", "payload")}
                    for r in self.requests.values()
                    if r["status"] == "pending"
                ],
            }

    def decide(self, request_id, allow, epoch, payload=None, error_code=None):
        with self.lock:
            self.prune()
            entry = self.requests.get(request_id)
            if not entry or entry["status"] != "pending":
                raise MaceError("NOT_FOUND", "Vault request expired or already decided.", 404)
            if epoch != self.epoch:
                self._reject(entry, "VAULT_CHANGED", 409)
            if error_code:
                if allow or payload is not None or error_code not in get_args(BrowserFailure):
                    self._reject(entry, "VALIDATION_ERROR")
                self._fail(entry, error_code)
                return {"status": "failed", "error": {"code": error_code, "message": FAILURES[error_code]}}
            if allow:
                if not isinstance(payload, dict):
                    self._reject(entry, "VALIDATION_ERROR")
                payload_size = len(dumps(payload).encode())
                if entry["mode"] == "fields":
                    if payload_size > MAX_FIELDS:
                        self._reject(entry, "LIMIT_EXCEEDED", 413)
                    valid = set(payload) == {"fields"} and isinstance(payload.get("fields"), dict)
                    valid = valid and set(payload["fields"]) == set(entry["fields"])
                    valid = valid and all(isinstance(v, str) for v in payload["fields"].values())
                else:
                    if payload_size > MAX_DISCLOSURE:
                        self._reject(entry, "FILE_TOO_LARGE", 413)
                    valid = set(payload) == {"filename", "data_base64"} and all(
                        isinstance(v, str) for v in payload.values()
                    )
                    if valid:
                        try:
                            size = len(decode(payload["data_base64"]))
                        except MaceError:
                            self._reject(entry, "VALIDATION_ERROR")
                        if size > MAX_DOCUMENT:
                            self._reject(entry, "FILE_TOO_LARGE", 413)
                if not valid:
                    self._reject(entry, "VALIDATION_ERROR")
                if (
                    sum(r.get("payload_size", 0) for r in self.requests.values()) + payload_size
                    > MAX_PENDING_BYTES
                ):
                    self._reject(entry, "CAPACITY_EXCEEDED", 429)
                entry["payload"] = payload
                entry["payload_size"] = payload_size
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
                del self.requests[request_id]
                if entry["status"] == "failed":
                    code = entry["error_code"]
                    raise MaceError(code, FAILURES[code], request_id=request_id, limits=limits())
                if entry["status"] == "approved":
                    result["payload"] = entry["payload"]
            return result

    def clear_disclosures(self, request_id=None, cause="VAULT_LOCKED", request_only=False):
        with self.lock:
            if request_only and not request_id:
                raise MaceError("VALIDATION_ERROR", "A request ID is required for a scoped lock.")
            if not request_only:
                self.epoch += 1
            for key, entry in list(self.requests.items()):
                if request_only and key != request_id:
                    continue
                if entry["status"] == "approved" or (key == request_id and entry["status"] == "pending"):
                    self._fail(entry, cause)
        return {"ok": True}
