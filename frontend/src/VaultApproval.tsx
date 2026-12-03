import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { sendVaultDecision, type Approval } from "./vault-access";
import {
  unlockVault,
  parseFields,
  type Entry,
  type Envelope,
  type Session,
} from "./vault-crypto";

export function VaultApproval({ requestId }: { requestId: string }) {
  const [vaults, setVaults] = useState<{ id: string; name: string }[]>([]);
  const [vaultId, setVaultId] = useState("");
  const loaded = useRef(false);
  const [importFields, setImportFields] = useState("");
  const importInitialized = useRef(false);
  const [request, setRequest] = useState<Approval | null>(null);
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [selected, setSelected] = useState("");
  const [secret, setSecret] = useState("");
  const [recovery, setRecovery] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [unavailable, setUnavailable] = useState(false);
  const session = useRef<Session | null>(null);
  const abort = useRef(new AbortController());
  const generation = useRef(0);
  const active = useRef(false);
  const terminal = useRef(false);
  const activity = useRef(Date.now());
  const path = "/vault/requests/" + encodeURIComponent(requestId);

  function clearLocal() {
    generation.current++;
    abort.current.abort();
    abort.current = new AbortController();
    session.current = null;
    setEntries(null);
    setSelected("");
    setImportFields("");
    importInitialized.current = false;
    setSecret("");
    setBusy(false);
    activity.current = Date.now();
  }
  function lock() {
    const wasActive = active.current;
    active.current = false;
    clearLocal();
    // A finished approval must remain collectible. Closing this page only
    // cancels its own delivery when that delivery was still in progress.
    if (wasActive)
      void api("/vault/lock", "POST", {
        request_id: requestId,
        request_only: true,
      }).catch(() => {});
  }
  function show(info: Approval) {
    const { import_preview: preview, ...safe } = info;
    setRequest(info.status === "pending" ? info : safe);
    if (preview && info.status === "pending" && !importInitialized.current) {
      setImportFields(
        Object.entries(preview.fields)
          .map(([k, v]) => `${k}=${v.replace(/[\r\n]+/g, " ")}`)
          .join("\n"),
      );
      importInitialized.current = true;
    }
    if (info.status !== "pending") {
      terminal.current = true;
      active.current = false;
      clearLocal();
    }
  }
  useEffect(() => {
    let cancelled = false;
    terminal.current = false;
    async function poll() {
      if (terminal.current) return;
      try {
        const info = await api<Approval>(path);
        if (!cancelled && !terminal.current) {
          if (!loaded.current) {
            const all = await api<{ items: { id: string; name: string }[] }>(
              "/vaults",
            );
            if (cancelled) return;
            setVaults(all.items);
            setVaultId(info.vault_id || all.items[0]?.id || "");
            loaded.current = true;
          }
          show(info);
        }
      } catch (e) {
        if (!cancelled && !terminal.current) {
          lock();
          terminal.current = true;
          setUnavailable(true);
          setError(
            (e as Error).message ||
              "Approval unavailable. Reload to try again.",
          );
        }
      }
    }
    void poll();
    const timer = setInterval(() => {
      void poll();
      if (Date.now() - activity.current >= 5 * 60 * 1000) lock();
    }, 2000);
    const touch = () => {
      activity.current = Date.now();
    };
    const hide = () => {
      if (document.visibilityState === "hidden") lock();
    };
    const leave = () => lock();
    document.addEventListener("pointerdown", touch);
    document.addEventListener("keydown", touch);
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", leave);
    return () => {
      cancelled = true;
      clearInterval(timer);
      lock();
      document.removeEventListener("pointerdown", touch);
      document.removeEventListener("keydown", touch);
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("pagehide", leave);
    };
  }, [requestId]);

  async function unlock() {
    const current = generation.current;
    const signal = abort.current.signal;
    const check = () => {
      if (generation.current !== current) throw new Error("Vault locked.");
    };
    setBusy(true);
    setError("");
    try {
      const info = await api<Approval>(path);
      check();
      show(info);
      if (info.status !== "pending") return;
      const snapshot = await api<{
        envelope: Envelope | null;
        damaged?: boolean;
        revision: string;
        vault_epoch: number;
      }>("/vaults/" + vaultId);
      check();
      if (!snapshot.envelope || snapshot.damaged)
        throw new Error(
          "No readable vault is available. Open the workspace to create or restore it.",
        );
      const value = await unlockVault(
        snapshot.envelope,
        secret,
        recovery,
        signal,
      );
      check();
      session.current = {
        ...value,
        revision: snapshot.revision,
        vaultId,
        vaultEpoch: snapshot.vault_epoch,
      };
      setEntries(value.entries);
      activity.current = Date.now();
    } catch (e) {
      if (generation.current === current)
        setError((e as Error).message || "Could not unlock the vault.");
    } finally {
      if (generation.current === current) {
        setBusy(false);
        setSecret("");
      }
    }
  }
  async function decide(allow: boolean) {
    if (!request || request.status !== "pending") return;
    const current = generation.current;
    const check = () => {
      if (generation.current !== current) throw new Error("Vault locked.");
    };
    setBusy(true);
    setError("");
    active.current = true;
    try {
      await sendVaultDecision({
        request,
        allow,
        session: session.current,
        entry: session.current?.entries.find((e) => e.id === selected),
        epoch: request.epoch,
        maxFile: request.limits.max_document_bytes,
        check,
        ...(allow && request.mode === "import"
          ? { importFields: parseFields(importFields) }
          : {}),
      });
      check();
      show({ ...request, status: allow ? "approved" : "denied" });
    } catch (e) {
      if (generation.current !== current) return;
      active.current = false;
      setError((e as Error).message || "Could not deliver this approval.");
      try {
        const info = await api<Approval>(path);
        check();
        show(info);
      } catch {
        if (generation.current === current) lock();
      }
    } finally {
      if (generation.current === current) {
        active.current = false;
        setBusy(false);
      }
    }
  }

  const entry = entries?.find((e) => e.id === selected);
  const pending = request?.status === "pending" && !unavailable;
  const finished = request && request.status !== "pending";
  return (
    <main className="pair-shell">
      <section
        className="pair-card oauth-consent vault-approval"
        aria-labelledby="vault-approval-title"
      >
        <img
          className="pair-logo"
          src="/assets-ui/brand/mace-logo.svg"
          alt="MACE"
          width="180"
          height="45"
        />
        <p className="eyebrow">
          CONFIDENTIAL DOCUMENT{" "}
          {request?.mode === "import" ? "IMPORT" : "REQUEST"}
        </p>
        <h1 id="vault-approval-title">
          {unavailable
            ? "Approval unavailable"
            : request?.status === "approved"
              ? request.mode === "import"
                ? "Document imported"
                : "Vault access approved"
              : request?.status === "denied"
                ? "Vault request denied"
                : request?.status === "failed"
                  ? "Vault delivery failed"
                  : request?.mode === "import"
                    ? "Approve document import?"
                    : "Approve vault access?"}
        </h1>
        {!request && !unavailable && <p>Loading approval request…</p>}
        {request && (
          <>
            <p>
              <strong>{request.client_label}</strong> requests{" "}
              {request.mode === "import"
                ? "to import a confidential document"
                : request.mode === "document"
                  ? "an entire confidential document"
                  : "selected confidential fields"}
              .
            </p>
            <p className="muted small">
              Connection: <code className="endpoint">{request.client_id}</code>
            </p>
            <p>Agent-stated purpose: {request.purpose}</p>
            {request.vault_name && (
              <p>
                Requested vault: <strong>{request.vault_name}</strong>
              </p>
            )}
            {request.unknown_vault_name && (
              <p role="note" className="error">
                The agent named a vault that does not exist:{" "}
                <strong>{request.unknown_vault_name}</strong>. The agent does
                not know this. Deny the request unless one of your vaults is the
                correct source.
              </p>
            )}
            {request.mode === "fields" && (
              <p>Requested fields: {request.fields.join(", ")}</p>
            )}
          </>
        )}
        {(request?.error?.message || error) && (
          <p role="alert" className="error">
            {request?.error?.message || error}
          </p>
        )}
        {pending && (
          <>
            <label>
              Vault
              <select
                aria-label="Vault"
                value={vaultId}
                disabled={busy || !!request.vault_id}
                onChange={(e) => {
                  lock();
                  setVaultId(e.target.value);
                }}
              >
                <option value="">Choose a vault</option>
                {vaults
                  .filter((v) => !request.vault_id || v.id === request.vault_id)
                  .map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.name}
                    </option>
                  ))}
              </select>
            </label>
            {!vaults.length && (
              <p>
                Create a vault in the workspace before approving this request.
              </p>
            )}
            {request.import_preview && (
              <div>
                <h2>Review import</h2>
                <p>
                  {request.import_preview.title} ·{" "}
                  {request.import_preview.filename} ·{" "}
                  {Math.ceil(request.import_preview.size / 1024)} KiB
                </p>
                <p>
                  The agent supplied these fields. Review and correct them
                  before saving.
                </p>
              </div>
            )}
            <p className="muted small">
              Approval expires in {request.expires_in} seconds. Shared
              information may enter the agent’s context and logs.
            </p>
            {!entries ? (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void unlock();
                }}
              >
                <h2>Unlock vault to review</h2>
                <p>
                  Your passphrase stays in this browser. Unlocking does not
                  approve access.
                </p>
                <label className="vault-approval-check">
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
                <label>
                  {recovery ? "Recovery key" : "Vault passphrase"}
                  <input
                    autoFocus
                    type="password"
                    autoComplete="off"
                    required
                    maxLength={1024}
                    value={secret}
                    onChange={(e) => setSecret(e.target.value)}
                  />
                </label>
                <button className="primary" disabled={busy || !vaultId}>
                  Unlock vault
                </button>
              </form>
            ) : (
              <>
                {request.mode === "import" ? (
                  <>
                    <label>
                      Suggested confidential fields
                      <textarea
                        aria-label="Suggested confidential fields"
                        value={importFields}
                        onChange={(e) => setImportFields(e.target.value)}
                        rows={6}
                        disabled={busy}
                      />
                    </label>
                    <button
                      className="primary"
                      disabled={busy}
                      onClick={() => void decide(true)}
                    >
                      Encrypt and save to vault
                    </button>
                  </>
                ) : (
                  <>
                    <label>
                      Document to share
                      <select
                        aria-label="Document to share"
                        value={selected}
                        onChange={(e) => setSelected(e.target.value)}
                        disabled={busy}
                      >
                        <option value="">Choose a document</option>
                        {entries.map((e) => (
                          <option key={e.id} value={e.id}>
                            {e.title}
                          </option>
                        ))}
                      </select>
                    </label>
                    {entries.length === 0 && (
                      <p>No documents are stored in this vault.</p>
                    )}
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
                    {entry && request.mode === "document" && (
                      <p>
                        Share the entire file <strong>{entry.filename}</strong>{" "}
                        ({Math.ceil(entry.size / 1024)} KiB). Limit:{" "}
                        {request.limits.max_document_bytes / 1024 / 1024} MiB.
                      </p>
                    )}
                    <button
                      className="primary"
                      disabled={busy || !entry}
                      onClick={() => void decide(true)}
                    >
                      {request.mode === "fields"
                        ? "Share requested fields once"
                        : "Share entire document once"}
                    </button>
                  </>
                )}
                <button disabled={busy} onClick={lock}>
                  Lock vault
                </button>
              </>
            )}
            <button disabled={busy} onClick={() => void decide(false)}>
              Deny request
            </button>
          </>
        )}
        {busy && <p role="status">Working securely…</p>}
        {finished && (
          <p role="status">
            {request.status === "approved"
              ? request.mode === "import"
                ? "The document was encrypted and saved. The agent can collect the import receipt within 60 seconds."
                : "The requesting agent can collect the approved information once, within 60 seconds."
              : request.status === "denied"
                ? "No information was shared."
                : "The requesting agent can retrieve the delivery error."}{" "}
            The vault is locked. You can close this tab.
          </p>
        )}
        <p>
          <a href="/">Open workspace</a>
        </p>
        {unavailable && (
          <button onClick={() => location.reload()}>
            Reload approval page
          </button>
        )}
      </section>
    </main>
  );
}
