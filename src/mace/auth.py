import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass

from .errors import MaceError
from .util import atomic_write, dumps, now


@dataclass(frozen=True)
class Principal:
    id: str
    label: str
    writable: bool
    owner: bool = False


principal_context = ContextVar("mace_principal", default=None)
OWNER = Principal("owner", "human:owner", True, True)
BROWSER_SESSION_SECONDS = 365 * 86400


def authorize(principal, project_id, action):
    if principal is None:
        raise MaceError("AUTH_REQUIRED", "Pair this browser or provide a client token.", 401)
    if action == "admin" and not principal.owner:
        raise MaceError("FORBIDDEN", "Only the paired owner can manage settings.", 403)
    if action == "write" and not principal.writable:
        raise MaceError("FORBIDDEN", "This client is read-only.", 403)
    # All clients currently act for one owner. Project-scoped lookups remain mandatory.


class Credentials:
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.failures = []
        self.pairing_code = None
        self.pairing_deadline = 0
        with self.store.sql() as db:
            db.execute("DELETE FROM browser_sessions WHERE expires <= ?", (time.time(),))
        self.new_pairing_code()

    def new_pairing_code(self):
        with self.lock:
            self.pairing_code = secrets.token_urlsafe(18)
            self.pairing_deadline = time.monotonic() + 600
            return self.pairing_code

    def pair(self, code):
        """Exchange a one-time code from the owner's terminal for a browser session.

        Loopback access alone proves nothing: every local process and every agent
        that can send an HTTP request has it. The code travels through a channel
        that only the operating-system account can read.
        """
        with self.lock:
            self.failures = [t for t in self.failures if time.monotonic() - t < 60]
            if len(self.failures) >= 5:
                raise MaceError("LIMIT_EXCEEDED", "Too many pairing attempts. Wait one minute.", 429)
            if (
                not self.pairing_code
                or time.monotonic() > self.pairing_deadline
                or not hmac.compare_digest(code.encode(), self.pairing_code.encode())
            ):
                self.failures.append(time.monotonic())
                raise MaceError(
                    "AUTH_REQUIRED", "Invalid or expired pairing code. Run mace pair locally.", 401
                )
            session, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with self.store.sql() as db:
                db.execute("DELETE FROM browser_sessions WHERE expires <= ?", (time.time(),))
                db.execute(
                    "INSERT INTO browser_sessions VALUES (?,?,?)",
                    (
                        hashlib.sha256(session.encode()).hexdigest(),
                        csrf,
                        int(time.time()) + BROWSER_SESSION_SECONDS,
                    ),
                )
            self.pairing_code = None
            return session, csrf

    def session(self, token, remember=False):
        if not token:
            return None
        key = hashlib.sha256(token.encode()).hexdigest()
        with self.store.sql() as db:
            entry = db.execute(
                "SELECT csrf FROM browser_sessions WHERE hash=? AND expires>?", (key, time.time())
            ).fetchone()
            if entry and remember:
                db.execute(
                    "UPDATE browser_sessions SET expires=? WHERE hash=?",
                    (int(time.time()) + BROWSER_SESSION_SECONDS, key),
                )
        return entry["csrf"] if entry else None

    def logout(self, token):
        with self.store.sql() as db:
            db.execute(
                "DELETE FROM browser_sessions WHERE hash=?", (hashlib.sha256(token.encode()).hexdigest(),)
            )

    def create_client(self, label, writable=False):
        if not label.strip() or len(label) > 100:
            raise MaceError("VALIDATION_ERROR", "Client label must contain 1–100 characters.")
        token, client_id = secrets.token_urlsafe(40), secrets.token_hex(12)
        with self.store.sql() as db:
            db.execute(
                "INSERT INTO clients(id,label,hash,writable,created) VALUES(?,?,?,?,?)",
                (client_id, label.strip(), hashlib.sha256(token.encode()).hexdigest(), writable, now()),
            )
        return {"id": client_id, "token": token, "label": label, "writable": writable}

    def client(self, token):
        with self.store.sql() as db:
            row = db.execute(
                "SELECT * FROM clients WHERE hash=? AND revoked=0",
                (hashlib.sha256(token.encode()).hexdigest(),),
            ).fetchone()
        if not row:
            raise MaceError("AUTH_REQUIRED", "Invalid or revoked client token.", 401)
        return Principal(row["id"], "agent:" + row["id"], bool(row["writable"]))

    def clients(self):
        with self.store.sql() as db:
            return {
                "items": [
                    {**dict(r), "method": "oauth" if r["id"].startswith("oauth-") else "token"}
                    for r in db.execute(
                        "SELECT id,label,writable,revoked,created FROM clients ORDER BY created DESC"
                    )
                ]
            }

    def revoke(self, client_id):
        with self.store.sql() as db:
            db.execute("UPDATE clients SET revoked=1 WHERE id=?", (client_id,))
        return {"id": client_id, "revoked": True}

    def settings(self, raw=False):
        root = self.store.root
        settings = (
            json.loads((root / "settings.json").read_text()) if (root / "settings.json").exists() else {}
        )
        values = {
            "model": "",
            "input_budget": 100000,
            "output_budget": 12000,
            "open_vault_requests": True,
            **settings,
        }
        saved = (
            json.loads((root / "secrets.json").read_text()).get("openai_key", "")
            if (root / "secrets.json").exists()
            else ""
        )
        key = os.environ.get("OPENAI_API_KEY") or saved
        if raw:
            return {**values, "api_key": key}
        return {
            **values,
            "key_configured": bool(key),
            "key_suffix": key[-4:] if key else "",
            "environment_override": bool(os.environ.get("OPENAI_API_KEY")),
            "version": "0.1.0",
        }

    def save_settings(
        self,
        model=None,
        api_key=None,
        remove_key=False,
        input_budget=None,
        output_budget=None,
        open_vault_requests=None,
    ):
        with self.lock:
            values = self.settings(raw=True)
            values.pop("api_key")
            if model is not None:
                if len(model) > 150:
                    raise MaceError("VALIDATION_ERROR", "Model identifier is too long.")
                values["model"] = model.strip()
            for field, value, maximum in [
                ("input_budget", input_budget, 100000),
                ("output_budget", output_budget, 64000),
            ]:
                if value is not None:
                    if not 512 <= value <= maximum:
                        raise MaceError("VALIDATION_ERROR", f"{field} must be 512–{maximum}.")
                    values[field] = value
            if open_vault_requests is not None:
                values["open_vault_requests"] = bool(open_vault_requests)
            if api_key is not None or remove_key:
                if api_key and (len(api_key) > 512 or "\n" in api_key):
                    raise MaceError("VALIDATION_ERROR", "Invalid API key.")
                atomic_write(
                    self.store.root / "secrets.json",
                    dumps({"openai_key": "" if remove_key else api_key.strip()}).encode(),
                )
            atomic_write(self.store.root / "settings.json", dumps(values).encode())
            return self.settings()
