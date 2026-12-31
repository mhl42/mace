import { useEffect, useState } from "react";
import { Activity, Plus, ShieldAlert } from "lucide-react";
import { api } from "./api";
import { Combobox } from "./Combobox";
import { ProjectScope, scopeSummary } from "./ProjectScope";

export type Capability = "ingest" | "pages" | "vault" | "messages";
type ScopeProject = { id: string; name: string; archived: boolean };

export const CAPABILITIES: {
  value: Capability;
  label: string;
  detail: string;
}[] = [
  {
    value: "ingest",
    label: "Add sources",
    detail:
      "ingest_text and ingest_url: each source is synthesized for review.",
  },
  {
    value: "pages",
    label: "Propose page changes",
    detail:
      "New pages, edits, moves and deletions wait in Reviews; merge suggestions; cancel its own jobs.",
  },
  {
    value: "vault",
    label: "Request vault access",
    detail:
      "Ask for confidential fields, documents or imports. You approve each request.",
  },
  {
    value: "messages",
    label: "Message your other agents",
    detail:
      "Send and receive requests between chats. A message can start a turn in the other chat, which uses your plan or credits.",
  },
];

export function capabilitySummary(caps: Capability[], direct = false) {
  const names = CAPABILITIES.filter((c) => caps.includes(c.value)).map((c) =>
    c.label.toLowerCase(),
  );
  const text = names.length ? "Read, " + names.join(", ") : "Read only";
  return direct && caps.includes("pages")
    ? text + " (publishes directly)"
    : text;
}

// Reading is always allowed; every other capability is the owner's choice.
export function CapabilityPicker({
  value,
  onChange,
  allowed = ["ingest", "pages", "vault", "messages"],
  direct,
  onDirect,
  disabled = false,
  legend = "What this agent can do",
}: {
  value: Capability[];
  onChange: (value: Capability[]) => void;
  allowed?: Capability[];
  direct?: boolean;
  onDirect?: (value: boolean) => void;
  disabled?: boolean;
  legend?: string;
}) {
  return (
    <fieldset className="capabilities" disabled={disabled}>
      <legend>{legend}</legend>
      <label className="check is-fixed">
        <input type="checkbox" checked disabled />
        <span>
          <strong>Search and read</strong>
          <small>Always: pages, context and captured sources.</small>
        </span>
      </label>
      {CAPABILITIES.filter((c) => allowed.includes(c.value)).map((c) => (
        <div className="capability" key={c.value}>
          <label className="check">
            <input
              type="checkbox"
              checked={value.includes(c.value)}
              onChange={(e) =>
                onChange(
                  e.target.checked
                    ? CAPABILITIES.map((x) => x.value).filter(
                        (x) => x === c.value || value.includes(x),
                      )
                    : value.filter((x) => x !== c.value),
                )
              }
            />
            <span>
              <strong>{c.label}</strong>
              <small>{c.detail}</small>
            </span>
          </label>
          {c.value === "pages" && onDirect && value.includes("pages") && (
            <label className="check is-nested">
              <input
                type="checkbox"
                checked={!!direct}
                onChange={(e) => onDirect(e.target.checked)}
              />
              <span>
                <strong>Publish page changes directly</strong>
                <small>
                  New pages and edits skip Reviews. Pages you protected, moves
                  and deletions always wait for you.
                </small>
              </span>
            </label>
          )}
        </div>
      ))}
    </fieldset>
  );
}

// Text an agent wrote for the owner: shown as a quote, capped, never as instructions.
export function AgentText({
  label = "Purpose stated by the agent",
  text,
  limit = 280,
}: {
  label?: string;
  text: string;
  limit?: number;
}) {
  const [open, setOpen] = useState(false);
  const long = text.length > limit;
  return (
    <figure className="agent-text">
      <figcaption>
        {label} <span className="unverified">unverified</span>
      </figcaption>
      <blockquote>
        {long && !open ? text.slice(0, limit).trimEnd() + "…" : text}
      </blockquote>
      {long && (
        <button
          type="button"
          className="link-button small"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
        >
          {open
            ? "Show less"
            : `Show all ${text.length.toLocaleString()} characters`}
        </button>
      )}
    </figure>
  );
}

export type ConnectionInfo = {
  id: string;
  label: string;
  method: "oauth" | "token";
  name_unverified: boolean;
  capabilities: Capability[];
  projects: string[] | null;
  project_names: string[];
};

// Who is asking: the connection as Settings shows it, with what it may do and where.
export function ConnectionSummary({
  connection,
}: {
  connection: ConnectionInfo;
}) {
  return (
    <dl className="connection-summary">
      <div>
        <dt>Connection</dt>
        <dd>
          <strong>{connection.label}</strong>{" "}
          <span className="muted small">
            {connection.method === "oauth" ? "OAuth" : "Client token"} ·{" "}
            <code>{connection.id}</code>
          </span>
          {connection.name_unverified && (
            <span className="unverified-note">
              <ShieldAlert size={13} strokeWidth={1.75} aria-hidden="true" />{" "}
              Client name supplied by the agent — unverified
            </span>
          )}
        </dd>
      </div>
      <div>
        <dt>Can</dt>
        <dd>{capabilitySummary(connection.capabilities)}</dd>
      </div>
      <div>
        <dt>Projects</dt>
        <dd>
          {connection.projects === null
            ? "All projects"
            : connection.project_names.join(", ") || "None"}
        </dd>
      </div>
    </dl>
  );
}

type Client = {
  id: string;
  label: string;
  method: "oauth" | "token";
  revoked: number;
  created: string;
  projects: string[] | null;
  capabilities: Capability[];
  direct_publish: boolean;
  expires_at: string | null;
  expired: boolean;
  never_expires: boolean;
  last_used_at: string | null;
};
type AuditRow = {
  seq: number;
  at: string;
  actor: string;
  label: string | null;
  action: string;
  project_id: string | null;
  target: string | null;
  outcome: string;
  detail: Record<string, any>;
};

const fmt = (v: string) =>
  new Date(v).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
const day = (v: string) =>
  new Date(v).toLocaleDateString(undefined, { dateStyle: "medium" });

const EXPIRY = [
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "365", label: "1 year" },
  { value: "never", label: "Never" },
];
const ACTIONS: Record<string, string> = {
  "connection.create": "Connection created",
  "connection.update": "Connection changed",
  "connection.revoke": "Connection revoked",
  "vault.decision": "Vault decision",
  "proposal.accepted": "Proposal accepted",
  "proposal.partial": "Proposal partly accepted",
  "proposal.rejected": "Proposal rejected",
  "proposal.cancelled": "Proposal discarded",
};

// Settings → Agent connections: manual tokens and every connection's capabilities, use and activity.
export function AgentClients({
  projects,
  onNotice,
  onError,
}: {
  projects: ScopeProject[];
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const [clients, setClients] = useState<Client[]>([]);
  const [busy, setBusy] = useState(false);
  const [label, setLabel] = useState("");
  const [caps, setCaps] = useState<Capability[]>([]);
  const [direct, setDirect] = useState(false);
  const [scope, setScope] = useState<string[] | null>(null);
  const [expiry, setExpiry] = useState("90");
  const [token, setToken] = useState("");
  const [edit, setEdit] = useState<{
    id: string;
    projects: string[] | null;
    capabilities: Capability[];
    direct: boolean;
  } | null>(null);
  const [activity, setActivity] = useState<string | null>(null);

  async function reload() {
    setClients((await api("/clients")).items);
  }
  async function run(action: () => Promise<void>) {
    setBusy(true);
    onError("");
    try {
      await action();
    } catch (e) {
      onError(e instanceof Error ? e.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void run(reload);
  }, []);
  const active = clients.filter((c) => !c.revoked);
  const nudge = active.filter((c) => c.never_expires).length;

  return (
    <>
      <h3>Manual client token</h3>
      <p className="muted small">
        For clients that require a fixed authentication header.
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void run(async () => {
            const d = await api("/clients", "POST", {
              label,
              capabilities: caps,
              direct_publish: caps.includes("pages") && direct,
              projects: scope,
              expires_days: expiry === "never" ? null : Number(expiry),
            });
            setToken(d.token);
            setLabel("");
            setCaps([]);
            setDirect(false);
            setScope(null);
            await reload();
          });
        }}
      >
        <div className="two-columns">
          <label>
            Client label
            <input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="e.g. Research assistant"
              required
              maxLength={100}
            />
          </label>
          <div className="field">
            <span className="field-label">Expires after</span>
            <Combobox
              label="Expires after"
              className="input-sized"
              value={expiry}
              searchable={false}
              options={EXPIRY}
              onChange={setExpiry}
            />
          </div>
        </div>
        <CapabilityPicker
          value={caps}
          onChange={setCaps}
          direct={direct}
          onDirect={setDirect}
        />
        <ProjectScope
          label="Project access"
          projects={projects}
          value={scope}
          onChange={setScope}
        />
        <button className="primary" disabled={busy || scope?.length === 0}>
          <Plus size={16} /> Create client token
        </button>
      </form>
      {token && (
        <div className="token-box">
          <strong>Copy this token now. It is shown only once.</strong>
          <code>{token}</code>
          <button
            onClick={() =>
              void run(async () => {
                await navigator.clipboard.writeText(token);
                onNotice("Token copied.");
              })
            }
          >
            Copy token
          </button>
          <button onClick={() => setToken("")}>Dismiss</button>
          <p className="small">
            Send it as <code>Authorization: Bearer TOKEN</code>.
          </p>
        </div>
      )}
      {nudge > 0 && (
        <p className="banner" role="note">
          {nudge === 1
            ? "One client token never expires: it was"
            : `${nudge} client tokens never expire: they were`}{" "}
          made before tokens could expire. Create a replacement with an expiry,
          then revoke the old one.
        </p>
      )}
      <div className="client-list">
        {clients.map((c) => (
          <div
            className={"client" + (c.revoked ? " is-revoked" : "")}
            key={c.id}
          >
            <span>
              <strong>{c.label}</strong>
              <small>
                {c.method === "oauth" ? "OAuth · " : "Token · "}
                {c.revoked
                  ? "Revoked"
                  : capabilitySummary(c.capabilities, c.direct_publish)}{" "}
                · {scopeSummary(c.projects, projects)}
              </small>
              <small>
                {c.last_used_at
                  ? "Last used " + fmt(c.last_used_at)
                  : "Never used"}
                {" · "}
                {c.method === "oauth"
                  ? "Created " + day(c.created)
                  : c.expired
                    ? "Expired " + day(c.expires_at!)
                    : c.expires_at
                      ? "Expires " + day(c.expires_at)
                      : "Never expires"}
              </small>
            </span>
            <span className="client-actions">
              <button
                aria-expanded={activity === c.id}
                aria-label={"Activity of " + c.label}
                onClick={() => setActivity(activity === c.id ? null : c.id)}
              >
                <Activity size={13} strokeWidth={1.75} aria-hidden="true" />{" "}
                Activity
              </button>
              <button
                disabled={!!c.revoked || busy}
                aria-expanded={edit?.id === c.id}
                aria-label={"Change access for " + c.label}
                onClick={() =>
                  setEdit(
                    edit?.id === c.id
                      ? null
                      : {
                          id: c.id,
                          projects: c.projects,
                          capabilities: c.capabilities,
                          direct: c.direct_publish,
                        },
                  )
                }
              >
                Access
              </button>
              <button
                disabled={!!c.revoked || busy}
                onClick={() =>
                  void run(async () => {
                    await api("/clients/" + c.id, "DELETE");
                    await reload();
                    setEdit(null);
                    onNotice("Connection revoked.");
                  })
                }
              >
                Revoke
              </button>
            </span>
            {edit && edit.id === c.id && (
              <div className="client-scope">
                <CapabilityPicker
                  legend={"What " + c.label + " can do"}
                  value={edit.capabilities}
                  // An OAuth grant can lose capabilities, never gain ones it was not approved for.
                  allowed={
                    c.method === "oauth"
                      ? c.capabilities
                      : ["ingest", "pages", "vault", "messages"]
                  }
                  onChange={(v) => setEdit({ ...edit, capabilities: v })}
                  direct={edit.direct}
                  onDirect={(v) => setEdit({ ...edit, direct: v })}
                />
                {c.method === "oauth" && (
                  <p className="muted small">
                    To give an OAuth agent more, reconnect it and approve again.
                  </p>
                )}
                <ProjectScope
                  label={"Project access for " + c.label}
                  projects={projects}
                  value={edit.projects}
                  onChange={(value) => setEdit({ ...edit, projects: value })}
                />
                <button
                  className="primary"
                  disabled={busy || edit.projects?.length === 0}
                  onClick={() =>
                    void run(async () => {
                      await api("/clients/" + c.id, "PATCH", {
                        projects: edit.projects,
                        capabilities: edit.capabilities,
                        direct_publish:
                          edit.capabilities.includes("pages") && edit.direct,
                      });
                      await reload();
                      setEdit(null);
                      onNotice("Access updated.");
                    })
                  }
                >
                  Save access
                </button>
              </div>
            )}
            {activity === c.id && <ConnectionActivity clientId={c.id} />}
          </div>
        ))}
      </div>
    </>
  );
}

function describe(row: AuditRow) {
  const name = ACTIONS[row.action] ?? row.action;
  const d = row.detail || {};
  const parts: string[] = [];
  if (row.target) parts.push(row.target);
  // A message names both chats; other uses of an inbox name only that one.
  if (d.inbox) parts.push(row.target ? "from " + d.inbox : d.inbox);
  if (d.fields?.length) parts.push("fields: " + d.fields.join(", "));
  if (d.capabilities)
    parts.push("can: " + (d.capabilities.join(", ") || "read"));
  if (d.decision) parts.push(d.decision);
  if (d.job_id && d.job_id !== row.target)
    parts.push("proposal " + d.job_id.slice(0, 8));
  return { name, extra: parts.join(" · ") };
}

// The latest 200 rows of one connection's audit log, 50 at a time.
export function ConnectionActivity({ clientId }: { clientId: string }) {
  const [rows, setRows] = useState<AuditRow[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  async function load(after: string | null) {
    setLoading(true);
    try {
      const page = await api(
        "/audit?limit=50&client_id=" +
          encodeURIComponent(clientId) +
          (after ? "&cursor=" + after : ""),
      );
      setRows((r) => [...(after ? r : []), ...page.items]);
      setCursor(page.next_cursor);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    void load(null);
  }, [clientId]);
  return (
    <section className="connection-activity" aria-label="Activity">
      {error && <p className="error">{error}</p>}
      {!loading && !rows.length && !error && (
        <p className="muted small">No activity recorded in the last 90 days.</p>
      )}
      {rows.length > 0 && (
        <table>
          <thead>
            <tr>
              <th>When</th>
              <th>Action</th>
              <th>Details</th>
              <th>Outcome</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const { name, extra } = describe(r);
              const failed = ![
                "ok",
                "approved",
                "accepted",
                "partial",
              ].includes(r.outcome);
              return (
                <tr key={r.seq}>
                  <td>{fmt(r.at)}</td>
                  <td>
                    <code>{name}</code>
                  </td>
                  <td className="muted">{extra}</td>
                  <td>
                    <span className={"outcome" + (failed ? " is-failed" : "")}>
                      {r.outcome}
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {cursor && rows.length < 200 && (
        <button disabled={loading} onClick={() => void load(cursor)}>
          Show older
        </button>
      )}
      <p className="muted small">
        Kept for 90 days. Tool calls, vault requests and decisions, and
        proposals; never page text, queries or vault values.
      </p>
    </section>
  );
}
