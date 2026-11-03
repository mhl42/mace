import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import {
  base64,
  changePassphrase,
  createVault,
  MAX_FILE,
  MAX_VAULT,
  opaqueId,
  readDocument,
  seal,
  unlockVault,
  updateCatalog,
  type Entry,
  type Envelope,
  type Session,
} from "./vault-crypto";

type Snapshot = {
  envelope: Envelope | null;
  revision: string | null;
  damaged?: boolean;
};
type AccessRequest = {
  id: string;
  client_id: string;
  client_label: string;
  purpose: string;
  mode: "fields" | "document";
  fields: string[];
};
type Requests = {
  epoch: number;
  items: AccessRequest[];
  limits?: { max_document_bytes: number; max_upload_bytes: number };
};
type FailureCode =
  | "FILE_TOO_LARGE"
  | "DECRYPTION_FAILED"
  | "DOCUMENT_UNAVAILABLE"
  | "FIELDS_UNAVAILABLE"
  | "DELIVERY_FAILED";
class DeliveryError extends Error {
  constructor(
    public code: FailureCode,
    message: string,
  ) {
    super(message);
  }
}
const IDLE_MS = 5 * 60 * 1000;

function download(bytes: BlobPart, filename: string) {
  const url = URL.createObjectURL(
    new Blob([bytes], { type: "application/octet-stream" }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  // Release the URL without retaining decrypted content in the app.
  URL.revokeObjectURL(url);
}

export function Vault() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [requests, setRequests] = useState<Requests>({ epoch: 0, items: [] });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [secret, setSecret] = useState("");
  const [confirm, setConfirm] = useState("");
  const [recovery, setRecovery] = useState(false);
  const [recoveryKey, setRecoveryKey] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<Record<string, string>>({});
  const [title, setTitle] = useState("");
  const [tags, setTags] = useState("");
  const [fieldText, setFieldText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [backup, setBackup] = useState<File | null>(null);
  const [replace, setReplace] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);
  const session = useRef<Session | null>(null);
  const abort = useRef(new AbortController());
  const generation = useRef(0);
  const lastActivity = useRef(Date.now());
  const fileInput = useRef<HTMLInputElement>(null);
  const backupInput = useRef<HTMLInputElement>(null);
  const activeDelivery = useRef<string | null>(null);
  const maxAgentFile = requests.limits?.max_document_bytes ?? MAX_FILE;
  const maxUpload = Math.min(
    MAX_FILE,
    requests.limits?.max_upload_bytes ?? MAX_FILE,
  );
  const uploadTooLarge = !!file && file.size > maxUpload;
  const sharingTooLarge = !!file && file.size > maxAgentFile;
  const fileWarning = uploadTooLarge
    ? `This file exceeds the ${maxUpload / 1024 / 1024} MiB storage limit and cannot be added. Choose a smaller file.`
    : sharingTooLarge
      ? `This file can be stored, but exceeds the ${maxAgentFile / 1024 / 1024} MiB agent retrieval limit. Only selected fields can be shared with agents.`
      : "";

  function lock() {
    lastActivity.current = Date.now();
    generation.current++;
    abort.current.abort();
    abort.current = new AbortController();
    session.current = null;
    setEntries(null);
    setSecret("");
    setConfirm("");
    setNewPassword("");
    setRecoveryKey("");
    setQuery("");
    setSelected({});
    setTitle("");
    setTags("");
    setFieldText("");
    setFile(null);
    setBackup(null);
    setReplace(false);
    setDeleting(null);
    setError("");
    setNotice("");
    setBusy(false);
    if (fileInput.current) fileInput.current.value = "";
    if (backupInput.current) backupInput.current.value = "";
    const requestId = activeDelivery.current;
    activeDelivery.current = null;
    void api(
      "/vault/lock",
      "POST",
      requestId ? { request_id: requestId } : undefined,
    ).catch(() => {});
  }
  useEffect(() => {
    let cancelled = false;
    async function poll() {
      try {
        const value = await api<Requests>("/vault/requests");
        if (!cancelled) setRequests(value);
      } catch {
        /* Other authenticated API actions report connection errors. */
      }
    }
    void api<Snapshot>("/vault")
      .then((s) => {
        if (!cancelled) setSnapshot(s);
      })
      .catch((e) => {
        if (!cancelled) setError(e.message);
      });
    void poll();
    const timer = setInterval(() => {
      void poll();
      if (Date.now() - lastActivity.current >= IDLE_MS) lock();
    }, 2000);
    const activity = () => {
      lastActivity.current = Date.now();
    };
    const hide = () => {
      if (document.visibilityState === "hidden") lock();
    };
    const leave = () => lock();
    document.addEventListener("pointerdown", activity);
    document.addEventListener("keydown", activity);
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", leave);
    return () => {
      cancelled = true;
      clearInterval(timer);
      lock();
      document.removeEventListener("pointerdown", activity);
      document.removeEventListener("keydown", activity);
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("pagehide", leave);
    };
  }, []);

  async function run(action: (check: () => void) => Promise<void>) {
    const current = generation.current;
    const check = () => {
      if (current !== generation.current) throw new Error("Vault locked.");
    };
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action(check);
    } catch (e) {
      if (current === generation.current)
        setError((e as Error).message || "Vault operation failed.");
    } finally {
      if (current === generation.current) setBusy(false);
    }
  }
  function activate(value: Session) {
    session.current = value;
    setEntries(value.entries);
    setSnapshot({ envelope: value.envelope, revision: value.revision });
    setSecret("");
    setConfirm("");
    lastActivity.current = Date.now();
  }
  async function save(value: Session, check: () => void) {
    if (JSON.stringify(value.envelope).length > MAX_VAULT)
      throw new Error("Vault capacity is 64 MiB of encrypted data.");
    check();
    const result = await api<{ revision: string }>("/vault", "PUT", {
      envelope: value.envelope,
      expected_revision: value.revision,
    });
    check();
    activate({ ...value, revision: result.revision });
  }
  async function unlock(check: () => void) {
    const current = await api<Snapshot>("/vault");
    check();
    if (!current.envelope)
      throw new Error("No vault found. Reload to create one.");
    const value = await unlockVault(
      current.envelope,
      secret,
      recovery,
      abort.current.signal,
    );
    check();
    activate({ ...value, revision: current.revision });
  }
  async function upload(check: () => void) {
    const value = session.current;
    if (!value || !file) throw new Error("Choose a document.");
    if (file.size > maxUpload)
      throw new Error(
        `Documents must be at most ${maxUpload / 1024 / 1024} MiB.`,
      );
    if (value.entries.length >= 200)
      throw new Error("A vault holds at most 200 documents.");
    const fields = Object.fromEntries(
      fieldText
        .split("\n")
        .filter((l) => l.trim())
        .map((line) => {
          const split = line.indexOf("=");
          if (split < 1)
            throw new Error("Write fields as name=value, one per line.");
          return [line.slice(0, split).trim(), line.slice(split + 1).trim()];
        }),
    );
    if (
      Object.keys(fields).length > 20 ||
      Object.entries(fields).some(
        ([k, v]) => !k || k.length > 100 || v.length > 4096,
      )
    )
      throw new Error(
        "Use up to 20 fields, with names up to 100 characters and values up to 4096 characters.",
      );
    const id = opaqueId();
    const bytes = new Uint8Array(await file.arrayBuffer());
    try {
      const encrypted = await seal(
        value.key,
        value.envelope,
        `document:${id}`,
        bytes,
      );
      check();
      const entry: Entry = {
        id,
        title: title.trim() || file.name,
        filename: file.name,
        tags,
        size: file.size,
        fields,
      };
      await save(
        await updateCatalog(value, [...value.entries, entry], {
          ...value.envelope.documents,
          [id]: encrypted,
        }),
        check,
      );
      setFile(null);
      setTitle("");
      setTags("");
      setFieldText("");
      if (fileInput.current) fileInput.current.value = "";
      setNotice("Document encrypted and saved.");
    } finally {
      bytes.fill(0);
    }
  }
  async function restore(check: () => void) {
    if (!backup || backup.size > MAX_VAULT)
      throw new Error("Choose an encrypted MACE vault backup up to 64 MiB.");
    if (snapshot?.revision && !replace)
      throw new Error("Confirm replacement of the current vault.");
    const envelope = JSON.parse(await backup.text());
    check();
    const value = await unlockVault(
      envelope,
      secret,
      recovery,
      abort.current.signal,
    );
    for (const entry of value.entries) {
      check();
      const bytes = await readDocument(value, entry.id);
      try {
        if (bytes.length !== entry.size)
          throw new Error("Backup contains a damaged document.");
      } finally {
        bytes.fill(0);
      }
    }
    check();
    await save({ ...value, revision: snapshot?.revision || null }, check);
    setBackup(null);
    setReplace(false);
    setNotice("Encrypted backup verified and restored.");
    if (backupInput.current) backupInput.current.value = "";
  }
  async function decide(
    request: AccessRequest,
    allow: boolean,
    check: () => void,
  ) {
    activeDelivery.current = request.id;
    try {
      let payload: Record<string, unknown> | undefined;
      if (allow) {
        const value = session.current;
        const entry = value?.entries.find((e) => e.id === selected[request.id]);
        if (!value || !entry)
          throw new DeliveryError(
            "DOCUMENT_UNAVAILABLE",
            "Choose an available document to share.",
          );
        if (request.mode === "fields") {
          if (request.fields.some((f) => !Object.hasOwn(entry.fields, f)))
            throw new DeliveryError(
              "FIELDS_UNAVAILABLE",
              "This document does not contain every requested field. The agent will be notified.",
            );
          payload = {
            fields: Object.fromEntries(
              request.fields.map((f) => [f, entry.fields[f]]),
            ),
          };
        } else {
          if (entry.size > maxAgentFile)
            throw new DeliveryError(
              "FILE_TOO_LARGE",
              `Agent file sharing supports documents up to ${maxAgentFile / 1024 / 1024} MiB. The agent will be notified.`,
            );
          let bytes: Uint8Array<ArrayBuffer>;
          try {
            bytes = await readDocument(value, entry.id);
          } catch {
            throw new DeliveryError(
              "DECRYPTION_FAILED",
              "Document authentication failed. The encrypted file may be damaged. The agent will be notified.",
            );
          }
          try {
            if (bytes.length > maxAgentFile)
              throw new DeliveryError(
                "FILE_TOO_LARGE",
                "Document exceeds the agent retrieval limit. The agent will be notified.",
              );
            payload = { filename: entry.filename, data_base64: base64(bytes) };
          } finally {
            bytes.fill(0);
          }
        }
      }
      check();
      await api("/vault/requests/" + request.id, "POST", {
        allow,
        epoch: requests.epoch,
        ...(payload ? { payload } : {}),
      });
      check();
    } catch (failure) {
      check();
      // Send only an allowlisted code; local exception text may contain secrets.
      const code =
        failure instanceof DeliveryError ? failure.code : "DELIVERY_FAILED";
      await api("/vault/requests/" + request.id, "POST", {
        allow: false,
        epoch: requests.epoch,
        error_code: code,
      }).catch(() => {});
      check();
      setRequests((current) => ({
        ...current,
        items: current.items.filter((item) => item.id !== request.id),
      }));
      throw failure;
    } finally {
      if (activeDelivery.current === request.id) activeDelivery.current = null;
    }
    setRequests((current) => ({
      ...current,
      items: current.items.filter((item) => item.id !== request.id),
    }));
    setNotice(
      allow
        ? "Shared once with the requesting agent. Uncollected access expires within 60 seconds."
        : "Request denied.",
    );
  }

  return (
    <section className="content vault">
      <div className="page-heading">
        <div>
          <p className="eyebrow">CONFIDENTIAL DOCUMENTS</p>
          <h1>Vault</h1>
          <p>Encrypted documents, unlocked only in this browser.</p>
        </div>
        {entries && <button onClick={lock}>Lock vault</button>}
      </div>
      <p className="muted">
        Locks after five minutes without activity, when this tab is hidden, or
        when you leave Vault. Downloads and information shared with agents leave
        vault protection.
      </p>
      {error && (
        <div className="banner error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="banner success" role="status">
          {notice}
        </div>
      )}
      {busy && <p role="status">Working securely…</p>}
      {!snapshot ? (
        <p>Loading vault…</p>
      ) : !entries ? (
        <div className="panel">
          <h2>
            {snapshot.damaged
              ? "Restore a damaged vault"
              : snapshot.envelope
                ? "Unlock your vault"
                : "Create an encrypted vault"}
          </h2>
          {snapshot.damaged ? (
            <p>
              The stored vault is damaged. Restore a verified encrypted backup
              below.
            </p>
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void run(async (check) => {
                  if (snapshot.envelope) await unlock(check);
                  else {
                    if (secret !== confirm)
                      throw new Error("Passphrases do not match.");
                    const result = await createVault(
                      secret,
                      abort.current.signal,
                    );
                    check();
                    await save(result.session, check);
                    setRecoveryKey(result.recoveryKey);
                  }
                });
              }}
            >
              {snapshot.envelope && (
                <label className="vault-check">
                  <input
                    type="checkbox"
                    checked={recovery}
                    onChange={(e) => {
                      setRecovery(e.target.checked);
                      setSecret("");
                    }}
                  />
                  Use recovery key
                </label>
              )}
              <label>
                {recovery && snapshot.envelope
                  ? "Recovery key"
                  : "Vault passphrase"}
                <input
                  type="password"
                  autoComplete="off"
                  value={secret}
                  onChange={(e) => setSecret(e.target.value)}
                  required
                  maxLength={1024}
                />
              </label>
              {!snapshot.envelope && (
                <>
                  <label>
                    Confirm vault passphrase
                    <input
                      type="password"
                      autoComplete="off"
                      value={confirm}
                      onChange={(e) => setConfirm(e.target.value)}
                      required
                      maxLength={1024}
                    />
                  </label>
                  <p>
                    Use a unique passphrase of at least 12 characters. Store the
                    recovery key separately; MACE cannot reset a lost passphrase
                    without it.
                  </p>
                </>
              )}
              <button className="primary" disabled={busy}>
                {snapshot.envelope ? "Unlock vault" : "Create vault"}
              </button>
            </form>
          )}
        </div>
      ) : (
        <>
          {recoveryKey && (
            <div className="panel">
              <h2>Save your recovery key</h2>
              <p>
                Store this key somewhere safe, separate from the encrypted
                backup. It unlocks every document.
              </p>
              <code className="vault-secret">{recoveryKey}</code>
              <div className="vault-actions">
                <button
                  onClick={() =>
                    download(recoveryKey, "mace-vault-recovery-key.txt")
                  }
                >
                  Download recovery key
                </button>
                <button onClick={() => setRecoveryKey("")}>
                  I saved the recovery key
                </button>
              </div>
            </div>
          )}
          <div className="panel">
            <h2>Add a confidential document</h2>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void run(upload);
              }}
            >
              <label>
                Document file
                <input
                  ref={fileInput}
                  type="file"
                  required
                  aria-describedby={
                    fileWarning ? "vault-file-warning" : undefined
                  }
                  onChange={(e) => setFile(e.target.files?.[0] || null)}
                />
              </label>
              {fileWarning && (
                <p
                  id="vault-file-warning"
                  className="banner error"
                  role="alert"
                >
                  {fileWarning}
                </p>
              )}
              <label>
                Document title
                <input
                  value={title}
                  maxLength={200}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </label>
              <label>
                Tags
                <input
                  value={tags}
                  maxLength={500}
                  onChange={(e) => setTags(e.target.value)}
                />
              </label>
              <label>
                Confidential fields
                <textarea
                  placeholder={"name=Jane Doe\nexpiry_date=2030-01-01"}
                  value={fieldText}
                  onChange={(e) => setFieldText(e.target.value)}
                  rows={3}
                />
              </label>
              <p className="muted">
                Optional fields let you share specific information with an
                agent. Files up to {maxUpload / 1024 / 1024} MiB; agent
                retrieval up to {maxAgentFile / 1024 / 1024} MiB; vault capacity
                64 MiB encrypted.
              </p>
              <button className="primary" disabled={busy || uploadTooLarge}>
                Encrypt and save document
              </button>
            </form>
          </div>
          <div className="panel">
            <h2>Your documents</h2>
            <label>
              Search vault
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
            {entries.length === 0 && <p>No confidential documents yet.</p>}
            {entries
              .filter((e) =>
                `${e.title} ${e.tags}`
                  .toLowerCase()
                  .includes(query.toLowerCase()),
              )
              .map((entry) => (
                <article className="vault-entry" key={entry.id}>
                  <h3>{entry.title}</h3>
                  <p className="muted">
                    {entry.filename} · {Math.ceil(entry.size / 1024)} KiB ·{" "}
                    {entry.tags}
                  </p>
                  {Object.keys(entry.fields).length > 0 && (
                    <details>
                      <summary>Confidential fields</summary>
                      <dl>
                        {Object.entries(entry.fields).map(([k, v]) => (
                          <div key={k}>
                            <dt>{k}</dt>
                            <dd>{v}</dd>
                          </div>
                        ))}
                      </dl>
                    </details>
                  )}
                  <div className="vault-actions">
                    <button
                      disabled={busy}
                      onClick={() =>
                        void run(async (check) => {
                          const value = session.current!;
                          const bytes = await readDocument(value, entry.id);
                          try {
                            check();
                            download(bytes, entry.filename);
                          } finally {
                            bytes.fill(0);
                          }
                        })
                      }
                    >
                      Download document
                    </button>
                    <button
                      disabled={busy}
                      onClick={() => setDeleting(entry.id)}
                    >
                      Delete document
                    </button>
                  </div>
                  {deleting === entry.id && (
                    <div>
                      <p>
                        Delete “{entry.title}” from this vault? Existing backups
                        retain their copies.
                      </p>
                      <button
                        disabled={busy}
                        onClick={() =>
                          void run(async (check) => {
                            const value = session.current!;
                            const documents = { ...value.envelope.documents };
                            delete documents[entry.id];
                            await save(
                              await updateCatalog(
                                value,
                                value.entries.filter((e) => e.id !== entry.id),
                                documents,
                              ),
                              check,
                            );
                            setDeleting(null);
                          })
                        }
                      >
                        Confirm deletion
                      </button>
                      <button onClick={() => setDeleting(null)}>
                        Cancel deletion
                      </button>
                    </div>
                  )}
                </article>
              ))}
          </div>
          <details className="panel">
            <summary>Change vault passphrase</summary>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void run(async (check) => {
                  if (newPassword !== confirm)
                    throw new Error("Passphrases do not match.");
                  await save(
                    await changePassphrase(
                      session.current!,
                      secret,
                      recovery,
                      newPassword,
                      abort.current.signal,
                    ),
                    check,
                  );
                  setNewPassword("");
                  setNotice(
                    "Passphrase updated. Older backups still use their previous passphrase.",
                  );
                });
              }}
            >
              <label className="vault-check">
                <input
                  type="checkbox"
                  checked={recovery}
                  onChange={(e) => {
                    setRecovery(e.target.checked);
                    setSecret("");
                  }}
                />
                Use recovery key to change passphrase
              </label>
              <label>
                {recovery ? "Current recovery key" : "Current passphrase"}
                <input
                  type="password"
                  autoComplete="off"
                  required
                  value={secret}
                  onChange={(e) => setSecret(e.target.value)}
                />
              </label>
              <label>
                New passphrase
                <input
                  type="password"
                  autoComplete="off"
                  required
                  minLength={12}
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                />
              </label>
              <label>
                Confirm new passphrase
                <input
                  type="password"
                  autoComplete="off"
                  required
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value)}
                />
              </label>
              <button disabled={busy}>Change passphrase</button>
            </form>
          </details>
        </>
      )}
      {snapshot && (
        <details className="panel">
          <summary>Encrypted backup and restore</summary>
          <p>
            Backups contain encrypted files and metadata. Keep the passphrase or
            recovery key separately. Restoring replaces the entire vault.
          </p>
          {snapshot.envelope && (
            <button
              disabled={busy}
              onClick={() =>
                download(
                  JSON.stringify(snapshot.envelope),
                  "mace-vault.encrypted.json",
                )
              }
            >
              Download encrypted backup
            </button>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void run(restore);
            }}
          >
            <label>
              Encrypted vault backup
              <input
                ref={backupInput}
                type="file"
                accept=".json"
                required
                onChange={(e) => setBackup(e.target.files?.[0] || null)}
              />
            </label>
            <label className="vault-check">
              <input
                type="checkbox"
                checked={recovery}
                onChange={(e) => {
                  setRecovery(e.target.checked);
                  setSecret("");
                }}
              />
              Restore using recovery key
            </label>
            <label>
              Backup passphrase or recovery key
              <input
                type="password"
                autoComplete="off"
                required
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
              />
            </label>
            {snapshot.revision && (
              <label className="vault-check">
                <input
                  type="checkbox"
                  required
                  checked={replace}
                  onChange={(e) => setReplace(e.target.checked)}
                />
                Replace my current vault with this backup
              </label>
            )}
            <button disabled={busy}>Verify and restore backup</button>
          </form>
        </details>
      )}
      <div className="panel">
        <h2>Agent access requests</h2>
        <p>
          Agents cannot browse the vault. Approve each disclosure here. Shared
          information may enter the agent’s model context and logs; revoking
          access cannot retract it.
        </p>
        {requests.items.length === 0 && (
          <p className="muted">
            No pending requests. Agents can request access using
            request_vault_access.
          </p>
        )}
        {requests.items.map((request) => {
          const entry = entries?.find((e) => e.id === selected[request.id]);
          return (
            <article className="vault-entry" key={request.id}>
              <h3>{request.client_label}</h3>
              <small>Connection: {request.client_id}</small>
              <p>Agent-stated purpose: {request.purpose}</p>
              <p>
                {request.mode === "document"
                  ? `Requests the entire document (up to ${maxAgentFile / 1024 / 1024} MiB).`
                  : `Requests fields: ${request.fields.join(", ")}`}
              </p>
              {entries ? (
                <>
                  <label>
                    Document to share
                    <select
                      value={selected[request.id] || ""}
                      onChange={(e) =>
                        setSelected({
                          ...selected,
                          [request.id]: e.target.value,
                        })
                      }
                    >
                      <option value="">Choose a document</option>
                      {entries.map((entry) => (
                        <option value={entry.id} key={entry.id}>
                          {entry.title}
                        </option>
                      ))}
                    </select>
                  </label>
                  {entry && request.mode === "fields" && (
                    <dl>
                      {request.fields.map((f) => (
                        <div key={f}>
                          <dt>{f}</dt>
                          <dd>
                            {Object.hasOwn(entry.fields, f)
                              ? entry.fields[f]
                              : "Field unavailable"}
                          </dd>
                        </div>
                      ))}
                    </dl>
                  )}
                  <button
                    className="primary"
                    disabled={busy || !entry}
                    onClick={() =>
                      void run((check) => decide(request, true, check))
                    }
                  >
                    {request.mode === "fields"
                      ? "Share requested fields once"
                      : "Share entire document once"}
                  </button>
                </>
              ) : (
                <p>Unlock the vault to review and approve.</p>
              )}
              <button
                disabled={busy}
                onClick={() =>
                  void run((check) => decide(request, false, check))
                }
              >
                Deny request
              </button>
            </article>
          );
        })}
      </div>
    </section>
  );
}
