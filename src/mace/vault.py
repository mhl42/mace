"""Opaque encrypted storage and bounded, owner-approved agent disclosures.

No decryption keys or plaintext documents enter the durable store. Disclosures
exist only in this process, expire, and can be collected once by their requester.
"""

import base64
import binascii
import json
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
MAX_VAULTS = 32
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
    "IMPORT_FAILED": "The browser could not encrypt and save the import. Request import again.",
}
BrowserFailure = Literal[
    "FILE_TOO_LARGE",
    "DECRYPTION_FAILED",
    "DOCUMENT_UNAVAILABLE",
    "FIELDS_UNAVAILABLE",
    "DELIVERY_FAILED",
    "IMPORT_FAILED",
]


# The service gives agents no approval link. A link that an agent shows to the owner
# cannot be told apart from a link to a look-alike page that collects the passphrase.
# The service itself can show the page: see Vault.opener.
OWNER_ACTION = (
    "MACE shows the approval page in the owner's browser when it can. If no page opens, "
    "ask the owner to open the MACE workspace in their own browser and select Vault. "
    "Do not give the owner a link for this request."
)
OPEN_INTERVAL = 10  # Seconds between pages, so an agent cannot flood the owner's browser.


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


class VaultCreate(Strict):
    name: str = Field(min_length=1, max_length=100)
    envelope: Envelope


class VaultRename(Strict):
    name: str = Field(min_length=1, max_length=100)
    expected_revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class Decision(Strict):
    allow: bool
    epoch: int
    # Selected fields or base64 document, never persisted or logged.
    payload: dict | None = None
    error_code: BrowserFailure | None = None
    vault_id: str | None = None
    vault_epoch: int | None = None
    vault_write: VaultWrite | None = None


class Lock(Strict):
    request_id: str | None = Field(default=None, max_length=48)
    request_only: bool = False
    vault_id: str | None = None


def decode(value):
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise MaceError("VALIDATION_ERROR", "Invalid base64 encoding.") from None


class Vault:
    def __init__(self, store, origin="http://127.0.0.1:7820"):
        self.store = store
        self.origin = origin.rstrip("/")
        self.opener = None  # Set by the running service only: callable(url).
        self.opened = None
        self.lock = threading.RLock()
        self.requests = {}
        self.epoch = 0
        self.vault_epochs = {}
        self.names = {}

    def _path(self, vault_id):
        if vault_id != "default" and not re.fullmatch(r"[a-f0-9]{32}", vault_id):
            raise MaceError("NOT_FOUND", "Vault not found.", 404)
        return safe_path(self.store.root, f"vault/{'encrypted' if vault_id == 'default' else vault_id}.json")

    def list(self):
        """Names are owner-visible metadata; document metadata remains encrypted."""
        with self.lock:
            directory = self.store.root / "vault"
            items = []
            for path in sorted(directory.glob("*.json")):
                vault_id = "default" if path.stem == "encrypted" else path.stem
                if vault_id != "default" and not re.fullmatch(r"[a-f0-9]{32}", vault_id):
                    continue
                stat = self._path(vault_id).stat()
                stamp = (stat.st_mtime_ns, stat.st_size)
                cached = self.names.get(vault_id)
                if not cached or cached[0] != stamp:
                    snapshot = self.read(vault_id)
                    name = snapshot.get(
                        "name",
                        cached[1]
                        if cached
                        else "Personal"
                        if vault_id == "default"
                        else f"Damaged vault {vault_id[:8]}",
                    )
                    self.names[vault_id] = (stamp, name)
                items.append({"id": vault_id, "name": self.names[vault_id][1]})
            return {"items": items, "max_vaults": MAX_VAULTS}

    def snapshot(self, vault_id):
        with self.lock:
            value = self.read(vault_id)
            if value["revision"] is None:
                raise MaceError("NOT_FOUND", "Vault not found.", 404)
            return {
                **value,
                "id": vault_id,
                "name": value.get(
                    "name",
                    self.names.get(
                        vault_id,
                        (None, "Personal" if vault_id == "default" else f"Damaged vault {vault_id[:8]}"),
                    )[1],
                ),
                "vault_epoch": self.vault_epochs.get(vault_id, 0),
            }

    def _name(self, name, exclude=None):
        name = name.strip()
        if not name or len(name) > 100 or any(ord(c) < 32 for c in name):
            raise MaceError("VALIDATION_ERROR", "Use a vault name of 1–100 characters.")
        if any(v["id"] != exclude and v["name"].casefold() == name.casefold() for v in self.list()["items"]):
            raise MaceError("CONFLICT", "A vault already has this name.", 409)
        return name

    def create(self, name, envelope):
        with self.lock:
            name = self._name(name)
            if len(self.list()["items"]) >= MAX_VAULTS:
                raise MaceError("LIMIT_EXCEEDED", "Create at most 32 vaults.", 413)
            vault_id = secrets.token_hex(16)
            self.write(envelope, None, vault_id, name)
            return self.snapshot(vault_id)

    def rename(self, vault_id, name, expected_revision):
        with self.lock:
            current = self.snapshot(vault_id)
            if current.get("damaged"):
                raise MaceError("CONFLICT", "Restore the damaged vault before renaming it.", 409)
            name = self._name(name, vault_id)
            if current["revision"] != expected_revision:
                raise MaceError("CONFLICT", "Vault changed. Reload before renaming.", 409)
            path = self._path(vault_id)
            value = json.loads(path.read_bytes())
            envelope = value.get("envelope", value)
            atomic_write(path, dumps({"name": name, "envelope": envelope}).encode())
            self.clear_disclosures(vault_id=vault_id, cause="VAULT_CHANGED")
            for entry in self.requests.values():
                if entry.get("vault_id") == vault_id and entry["status"] == "pending":
                    self._fail(entry, "VAULT_CHANGED")
            return self.snapshot(vault_id)

    def remove(self, vault_id, expected_revision):
        with self.lock:
            if self.snapshot(vault_id)["revision"] != expected_revision:
                raise MaceError("CONFLICT", "Vault changed. Reload before deleting.", 409)
            self._path(vault_id).unlink()
            self.clear_disclosures(vault_id=vault_id, cause="VAULT_CHANGED")
            for entry in self.requests.values():
                if entry.get("vault_id") == vault_id and entry["status"] == "pending":
                    self._fail(entry, "VAULT_CHANGED")
            return {"ok": True}

    def read(self, vault_id="default"):
        with self.lock:
            path = self._path(vault_id)
            if not path.exists():
                return {"envelope": None, "revision": None}
            data = path.read_bytes()
            revision = digest(data)
            name = None
            try:
                if len(data) > MAX_VAULT + 2048:
                    raise ValueError()
                value = json.loads(data)
                if not isinstance(value, dict):
                    raise ValueError()
                candidate = value.get("name")
                if candidate is not None and (
                    not isinstance(candidate, str) or not candidate.strip() or len(candidate) > 100
                ):
                    raise ValueError()
                name = candidate
                envelope = Envelope.model_validate(value.get("envelope", value)).model_dump()
            except ValueError:
                # Preserve the revision so a verified backup can replace damaged
                # storage without disabling concurrency protection.
                return {
                    "envelope": None,
                    "revision": revision,
                    "damaged": True,
                    **({"name": name} if name else {}),
                }
            return {"envelope": envelope, "revision": revision, **({"name": name} if name else {})}

    def write(self, envelope, expected_revision, vault_id="default", name=None):
        value = envelope.model_dump()
        data = dumps(value).encode()
        if len(data) > MAX_VAULT:
            raise MaceError("LIMIT_EXCEEDED", "Encrypted vault exceeds 64 MiB.", 413)
        if len(decode(value["salt"])) != 16:
            raise MaceError("VALIDATION_ERROR", "Invalid vault salt.")
        for document_id in value["documents"]:
            if not re.fullmatch(r"[a-f0-9]{32}", document_id):
                raise MaceError("VALIDATION_ERROR", "Invalid opaque document identifier.")
        for role, blob in [
            ("password", value["password"]),
            ("recovery", value["recovery"]),
            ("catalog", value["catalog"]),
            *value["documents"].items(),
        ]:
            size = len(decode(blob["data"]))
            if len(decode(blob["iv"])) != 12 or size < 16:
                raise MaceError("VALIDATION_ERROR", "Invalid encrypted payload.")
            if role in ("password", "recovery") and size != 48:
                raise MaceError("VALIDATION_ERROR", "Invalid wrapped vault key.")
        with self.lock:
            current = self.read(vault_id)
            if current["revision"] != expected_revision:
                raise MaceError("CONFLICT", "Vault changed. Lock and unlock again before saving.", 409)
            name = (
                name
                or current.get("name")
                or (self.names.get(vault_id, (None, None))[1] if vault_id != "default" else None)
            )
            if name:
                data = dumps({"name": name, "envelope": value}).encode()
            atomic_write(self._path(vault_id), data)
            # Mutations invalidate previously approved, uncollected disclosures.
            self.clear_disclosures(
                cause="VAULT_CHANGED", vault_id=vault_id if vault_id != "default" or name else None
            )
            return {"revision": digest(data), "vault_epoch": self.vault_epochs.get(vault_id, 0)}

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
        entry.pop("import_payload", None)
        entry.pop("payload_size", None)
        entry.update(status="failed", error_code=code, deadline=time.monotonic() + RESPONSE_SECONDS)

    def _reject(self, entry, code, status=400):
        self._fail(entry, code)
        raise MaceError(code, FAILURES[code], status)

    def _show(self, request_id):
        """Open the approval page from the service. The address comes from the configured
        origin and never passes through the agent, and the response does not report it."""
        if not self.opener or (self.opened is not None and time.monotonic() - self.opened < OPEN_INTERVAL):
            return
        self.opened = time.monotonic()
        try:
            self.opener(f"{self.origin}/?vault_request={request_id}")
        except Exception:
            pass  # The workspace still lists the request.

    def request(self, principal, purpose, mode="fields", fields=None, vault_name=None):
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
            target = None
            if vault_name is not None:
                if not isinstance(vault_name, str) or not vault_name.strip() or len(vault_name) > 100:
                    raise MaceError("VALIDATION_ERROR", "Supply a vault name of 1–100 characters.")
                target = next(
                    (
                        v
                        for v in self.list()["items"]
                        if v["name"].casefold() == vault_name.strip().casefold()
                    ),
                    None,
                )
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
                **({"vault_id": target["id"], "vault_name": target["name"]} if target else {}),
                # An unknown name gives the agent the same answer as a known one, so the
                # tool is not an oracle for vault names. Only the owner sees the mismatch.
                **({"unknown_vault_name": vault_name.strip()} if vault_name and not target else {}),
            }
            self._show(request_id)
            return {
                "request_id": request_id,
                "owner_action": OWNER_ACTION,
                "status": "pending",
                "expires_in": REQUEST_SECONDS,
                "limits": limits(),
            }

    def request_import(
        self, principal, purpose, filename, data_base64, fields, title="", tags="", vault_name=None
    ):
        authorize(principal, None, "write")
        if (
            not isinstance(filename, str)
            or not filename.strip()
            or len(filename) > 255
            or any(ord(c) < 32 for c in filename)
            or "/" in filename
            or "\\" in filename
            or not isinstance(title, str)
            or len(title) > 200
            or not isinstance(tags, str)
            or len(tags) > 500
        ):
            raise MaceError("VALIDATION_ERROR", "Invalid import filename, title, or tags.")
        fields = validate_fields(fields)
        if not isinstance(data_base64, str) or len(data_base64) > 4 * ((MAX_DOCUMENT + 2) // 3):
            raise MaceError("FILE_TOO_LARGE", FAILURES["FILE_TOO_LARGE"], 413)
        size = len(decode(data_base64))
        if not 0 < size <= MAX_DOCUMENT:
            raise MaceError("FILE_TOO_LARGE", "Import a nonempty file up to 20 MiB.", 413)
        payload = {
            "filename": filename,
            "data_base64": data_base64,
            "fields": fields,
            "title": title or filename,
            "tags": tags,
        }
        payload_size = len(dumps(payload).encode())
        with self.lock:
            self.prune()
            if (
                sum(r.get("payload_size", 0) for r in self.requests.values()) + payload_size
                > MAX_PENDING_BYTES
            ):
                raise MaceError("CAPACITY_EXCEEDED", FAILURES["CAPACITY_EXCEEDED"], 429)
            result = self.request(principal, purpose, "document", vault_name=vault_name)
            entry = self.requests[result["request_id"]]
            entry.update(
                mode="import",
                fields=list(fields),
                import_payload=payload,
                payload_size=payload_size,
                size=size,
            )
            return result

    def import_document(self, request_id):
        with self.lock:
            self.prune()
            entry = self.requests.get(request_id)
            if not entry or entry["status"] != "pending" or entry["mode"] != "import":
                raise MaceError("NOT_FOUND", "Import unavailable or already decided.", 404)
            return entry["import_payload"]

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
            for key in ("vault_id", "vault_name", "unknown_vault_name"):
                if key in entry:
                    result[key] = entry[key]
            if entry["mode"] == "import" and "import_payload" in entry:
                result["import_preview"] = {
                    k: v for k, v in entry["import_payload"].items() if k != "data_base64"
                }
                result["import_preview"]["size"] = entry["size"]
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
                    self.approval(r["id"]) for r in list(self.requests.values()) if r["status"] == "pending"
                ],
            }

    def decide(
        self,
        request_id,
        allow,
        epoch,
        payload=None,
        error_code=None,
        vault_id=None,
        vault_epoch=None,
        vault_write=None,
    ):
        with self.lock:
            self.prune()
            entry = self.requests.get(request_id)
            if not entry or entry["status"] != "pending":
                raise MaceError("NOT_FOUND", "Vault request expired or already decided.", 404)
            if epoch != self.epoch:
                self._reject(entry, "VAULT_CHANGED", 409)
            if allow and vault_id is not None:
                if vault_epoch != self.vault_epochs.get(vault_id, 0):
                    self._reject(entry, "VAULT_CHANGED", 409)
                self.snapshot(vault_id)
                if entry.get("vault_id", vault_id) != vault_id:
                    self._reject(entry, "VALIDATION_ERROR")
            elif allow and entry.get("vault_id"):
                self._reject(entry, "VALIDATION_ERROR")
            if error_code:
                if allow or payload is not None or error_code not in get_args(BrowserFailure):
                    self._reject(entry, "VALIDATION_ERROR")
                self._fail(entry, error_code)
                return {"status": "failed", "error": {"code": error_code, "message": FAILURES[error_code]}}
            if allow and entry["mode"] == "import":
                if not vault_id or vault_write is None or payload is not None:
                    self._reject(entry, "VALIDATION_ERROR")
                write = VaultWrite.model_validate(vault_write)
                self.write(write.envelope, write.expected_revision, vault_id, self.snapshot(vault_id)["name"])
                entry["payload"] = {"imported": True, "vault_name": self.snapshot(vault_id)["name"]}
                entry["payload_size"] = len(dumps(entry["payload"]).encode())
            elif allow:
                if vault_write is not None:
                    self._reject(entry, "VALIDATION_ERROR")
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
            if allow and vault_id is not None:
                entry["vault_id"] = vault_id
            entry.pop("import_payload", None)
            if not allow:
                entry.pop("payload_size", None)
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

    def clear_disclosures(self, request_id=None, cause="VAULT_LOCKED", request_only=False, vault_id=None):
        with self.lock:
            if request_only and not request_id:
                raise MaceError("VALIDATION_ERROR", "A request ID is required for a scoped lock.")
            if not request_only and vault_id is not None:
                self._path(vault_id)
                self.vault_epochs[vault_id] = self.vault_epochs.get(vault_id, 0) + 1
            elif not request_only:
                self.epoch += 1
            for key, entry in list(self.requests.items()):
                if request_only and key != request_id:
                    continue
                if vault_id is not None and entry.get("vault_id", vault_id) != vault_id:
                    continue
                if entry["status"] == "approved" and entry["mode"] == "import":
                    continue  # A completed import receipt contains no confidential document data.
                if entry["status"] == "approved" or (key == request_id and entry["status"] == "pending"):
                    self._fail(entry, cause)
        return {"ok": True}


def validate_fields(fields):
    if (
        not isinstance(fields, dict)
        or len(fields) > 20
        or any(
            not isinstance(k, str)
            or not k.strip()
            or len(k) > 100
            or "\n" in k
            or "=" in k
            or not isinstance(v, str)
            or len(v) > 4096
            for k, v in fields.items()
        )
    ):
        raise MaceError(
            "VALIDATION_ERROR",
            "Use up to 20 fields with names up to 100 characters and values up to 4096 characters.",
        )
    return fields
