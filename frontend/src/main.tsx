import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ArrowUpRight,
  BookOpen,
  Check,
  ChevronRight,
  Clock3,
  Database,
  Download,
  FileText,
  Folder,
  History,
  Layers3,
  Link2,
  LockKeyhole,
  Plus,
  Search,
  Settings2,
  ShieldCheck,
  Sparkles,
  Upload,
  X,
} from "lucide-react";
import { api, allItems, ApiError, setCsrf } from "./api";
import agentConnectionsGuide from "../../docs/agent-connections.md?raw";
import ingestionGuide from "../../docs/ingestion.md?raw";
import "./style.css";
import { PageHistory } from "./PageHistory";
import { ProjectScope, scopeSummary } from "./ProjectScope";
import { Vault } from "./Vault";
import { VaultApproval } from "./VaultApproval";

type Project = {
  id: string;
  name: string;
  description: string;
  archived: boolean;
  page_count: number;
  source_count: number;
  updated_at: string;
};
type Page = {
  concept_id: string;
  title: string;
  type: string;
  revision: string;
  markdown: string;
  body: string;
  tags: string[];
  sources: any[];
  metadata: any;
  warnings: string[];
  backlinks: string[];
  read_only: boolean;
  protected: boolean;
};
type View = "projects" | "wiki" | "ingest" | "sources" | "settings" | "vault";
// Responses API + Structured Outputs support checked against OpenAI docs, 2026-10-23.
const synthesisModels = [
  { id: "gpt-5.6-terra", label: "GPT-5.6 Terra (recommended)" },
  { id: "gpt-5.4-mini", label: "GPT-5.4 Mini (lower cost)" },
  { id: "gpt-6-astra", label: "GPT-6 Astra" },
];
const fmtDate = (v: string) =>
  new Date(v).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
const freshPage =
  "---\ntype: Concept\ntitle: Untitled concept\ndescription: A short description\ntags: []\n---\n\n# Untitled concept\n\nStart writing here.\n";

function App() {
  const [connected, setConnected] = useState<boolean | null>(null);
  const [needsPairing, setNeedsPairing] = useState(false);
  const [code, setCode] = useState("");
  const [limits, setLimits] = useState({
    max_input_mib: 50,
    batch_items: 20,
    pdf_pages: 200,
    source_tokens: 100000,
    mcp_endpoint: location.origin + "/mcp",
  });
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [view, setView] = useState<View>("projects");
  const [pages, setPages] = useState<any[]>([]);
  const [page, setPage] = useState<Page | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState("");
  const [filterType, setFilterType] = useState("");
  const [filterTag, setFilterTag] = useState("");
  const [results, setResults] = useState<any[] | null>(null);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [originalDraft, setOriginalDraft] = useState("");
  const [conceptId, setConceptId] = useState("");
  const [creating, setCreating] = useState(false);
  const [preview, setPreview] = useState(false);
  const [conflict, setConflict] = useState<Page | null>(null);
  const [modal, setModal] = useState<"create" | "rename" | "move" | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [jobs, setJobs] = useState<any[]>([]);
  const [urls, setUrls] = useState("");
  const [text, setText] = useState("");
  const [sourceTitle, setSourceTitle] = useState("");
  const [sources, setSources] = useState<any[]>([]);
  const [review, setReview] = useState<any | null>(null);
  const [diagnostics, setDiagnostics] = useState<any[]>([]);
  const [settings, setSettings] = useState<any | null>(null);
  const [apiKey, setApiKey] = useState("");
  const [clients, setClients] = useState<any[]>([]);
  const [clientLabel, setClientLabel] = useState("");
  const [writable, setWritable] = useState(false);
  const [newToken, setNewToken] = useState("");
  const [oauthRequestId, setOauthRequestId] = useState(() =>
    new URLSearchParams(location.search).get("oauth_request"),
  );
  const [oauthRequest, setOauthRequest] = useState<any | null>(null);
  const [vaultRequestId] = useState(() =>
    new URLSearchParams(location.search).get("vault_request"),
  );
  const [oauthWritable, setOauthWritable] = useState(false);
  // null: every project. A list: only those projects.
  const [oauthScope, setOauthScope] = useState<string[] | null>(null);
  const [clientScope, setClientScope] = useState<string[] | null>(null);
  const [scopeEdit, setScopeEdit] = useState<{
    id: string;
    projects: string[] | null;
  } | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [vaultPending, setVaultPending] = useState(0);
  const dirty = editing && draft !== originalDraft;
  const activeProject = useRef<string | null>(null);
  const pageRequest = useRef(0);
  const prefix = project ? "/projects/" + project.id : "";

  async function run(action: () => Promise<void>) {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  }
  const refreshProjects = async () => setProjects(await allItems("/projects"));
  async function refreshProject(id = project?.id) {
    if (!id) return;
    const [p, list, diagnostic] = await Promise.all([
      api<Project>("/projects/" + id),
      allItems("/projects/" + id + "/pages"),
      api("/projects/" + id + "/diagnostics"),
    ]);
    if (activeProject.current === id) {
      setProject(p);
      setPages(list);
      setDiagnostics(diagnostic.items);
    }
    await refreshProjects();
  }
  async function loadPage(id: string, pid = project?.id) {
    if (!pid) return;
    const request = ++pageRequest.current;
    const loaded = await api<Page>(
      "/projects/" + pid + "/page?concept_id=" + encodeURIComponent(id),
    );
    if (activeProject.current !== pid || request !== pageRequest.current)
      return;
    setPage(loaded);
    setEditing(false);
    setCreating(false);
    setConflict(null);
    setView("wiki");
  }
  function canLeave() {
    // The navigation controls are disabled during an action, so a click there is not lost silently.
    if (busy) return false;
    return !dirty || window.confirm("Discard your unsaved changes?");
  }
  function navigate(next: View) {
    if (canLeave()) {
      setEditing(false);
      setView(next);
      setError("");
      setNotice("");
    }
  }
  async function selectProject(p: Project) {
    if (!canLeave()) return;
    activeProject.current = p.id;
    setProject(p);
    setPage(null);
    setPages([]);
    setJobs([]);
    setSources([]);
    setQuery("");
    setResults(null);
    setEditing(false);
    setView("wiki");
    setReview(null);
    await refreshProject(p.id);
    await loadPage("index", p.id);
  }
  useEffect(() => {
    api("/session")
      .then((d) => {
        setCsrf(d.csrf);
        setConnected(true);
      })
      .catch((e) => {
        // An unpaired browser is the normal first state, not a failure.
        if (e instanceof ApiError && e.code === "AUTH_REQUIRED")
          setNeedsPairing(true);
        else setError(e.message);
        setConnected(false);
      });
  }, []);
  useEffect(() => {
    if (connected && !oauthRequestId && !vaultRequestId)
      void run(async () => {
        await refreshProjects();
        setLimits(await api("/limits"));
      });
  }, [connected, oauthRequestId, vaultRequestId]);
  useEffect(() => {
    // Agents get no approval link, so the workspace itself must show that a request waits.
    if (!connected || oauthRequestId || vaultRequestId) return;
    let cancelled = false;
    const poll = () =>
      void api("/vault/requests")
        .then((d) => {
          if (!cancelled) setVaultPending(d.items.length);
        })
        .catch(() => {});
    poll();
    const timer = setInterval(poll, 3000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [connected, oauthRequestId, vaultRequestId]);
  useEffect(() => {
    if (!connected || !oauthRequestId) return;
    let cancelled = false;
    Promise.all([
      api("/oauth/requests/" + encodeURIComponent(oauthRequestId)),
      allItems("/projects"),
    ])
      .then(([request, list]) => {
        if (cancelled) return;
        setOauthRequest(request);
        setProjects(list);
      })
      .catch((e) => {
        if (!cancelled) setError(e.message);
      });
    return () => {
      cancelled = true;
    };
  }, [connected, oauthRequestId]);
  useEffect(() => {
    const listener = (e: BeforeUnloadEvent) => {
      if (dirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", listener);
    return () => window.removeEventListener("beforeunload", listener);
  }, [dirty]);
  useEffect(() => {
    if (!modal && !review && !historyOpen) return;
    const previous = document.activeElement as HTMLElement | null;
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    const elements = () =>
      Array.from(
        dialog?.querySelectorAll<HTMLElement>(
          "button:not(:disabled),input:not(:disabled),textarea:not(:disabled),select:not(:disabled),a[href],summary",
        ) || [],
      );
    elements()[0]?.focus();
    const handler = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setModal(null);
        setReview(null);
        setHistoryOpen(false);
      }
      if (event.key !== "Tab") return;
      const list = elements();
      const first = list[0];
      const last = list[list.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last?.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first?.focus();
      }
    };
    document.addEventListener("keydown", handler);
    return () => {
      document.removeEventListener("keydown", handler);
      previous?.focus();
    };
  }, [!!modal, !!review, historyOpen]);
  useEffect(() => {
    if (!project) return;
    let cancelled = false;
    const pid = project.id;
    async function update() {
      try {
        if (view === "ingest") {
          const list = await allItems("/projects/" + pid + "/jobs");
          if (!cancelled) setJobs(list);
        }
        if (view === "sources") {
          const list = await allItems("/projects/" + pid + "/sources");
          if (!cancelled) setSources(list);
        }
      } catch (e) {
        if (!cancelled) setError((e as Error).message);
      }
    }
    void update();
    const timer = setInterval(() => void update(), 2000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [view, project?.id]);
  useEffect(() => {
    if (view === "settings")
      void run(async () => {
        setSettings(await api("/settings"));
        setClients((await api("/clients")).items);
      });
  }, [view]);
  useEffect(() => {
    if (!project || !query.trim()) {
      setResults(null);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(() => {
      void allItems(
        prefix +
          "/search?query=" +
          encodeURIComponent(query) +
          "&type=" +
          encodeURIComponent(filterType) +
          "&tag=" +
          encodeURIComponent(filterTag),
      )
        .then((r) => {
          if (!cancelled) setResults(r);
        })
        .catch((e) => {
          if (!cancelled) setError(e.message);
        });
    }, 200);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [query, project?.id, filterType, filterTag]);

  function Reader({
    markdown,
    cid = page?.concept_id || "index",
  }: {
    markdown: string;
    cid?: string;
  }) {
    const body = markdown.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, "");
    return (
      <div className="prose">
        <Markdown
          remarkPlugins={[remarkGfm]}
          skipHtml
          components={{
            img: ({ src, alt }) => (
              <span className="blocked-image">
                Image: {alt || "source media"}{" "}
                {src && /^https?:\/\//.test(src) && (
                  <a href={src} target="_blank" rel="noreferrer">
                    Open image <ArrowUpRight size={12} />
                  </a>
                )}
              </span>
            ),
            a: ({ href, children, ...props }) => {
              if (!href) return <span>{children}</span>;
              if (href.startsWith("#"))
                return (
                  <a href={href} {...props}>
                    {children}
                  </a>
                );
              if (/^https?:\/\//.test(href))
                return (
                  <a href={href} target="_blank" rel="noreferrer">
                    {children}
                    <ArrowUpRight size={12} />
                  </a>
                );
              if (/^[a-z]+:/i.test(href) || href.startsWith("//"))
                return <span>{children}</span>;
              const resolved = new URL(href, "http://bundle/" + cid + ".md")
                .pathname;
              if (resolved.startsWith("/assets/")) {
                const parts = resolved.split("/");
                return (
                  <a
                    href={
                      "/api" +
                      prefix +
                      "/assets/" +
                      parts[2] +
                      "/" +
                      parts[3]?.replace(/\.bin$/, "")
                    }
                    download
                  >
                    {children}
                  </a>
                );
              }
              if (resolved.endsWith(".md"))
                return (
                  <a
                    href={href}
                    onClick={(e) => {
                      e.preventDefault();
                      if (canLeave())
                        void run(() =>
                          loadPage(decodeURIComponent(resolved.slice(1, -3))),
                        );
                    }}
                  >
                    {children}
                  </a>
                );
              return <span>{children}</span>;
            },
          }}
        >
          {body}
        </Markdown>
      </div>
    );
  }

  async function savePage() {
    try {
      const saved = await api<Page>(
        prefix + "/pages",
        creating ? "POST" : "PUT",
        {
          concept_id: creating ? conceptId : page?.concept_id,
          markdown: draft,
          ...(creating
            ? { idempotency_key: crypto.randomUUID() }
            : { expected_revision: page?.revision }),
        },
      );
      setPage(saved);
      setEditing(false);
      setCreating(false);
      setConflict(null);
      setNotice("Saved. This page is protected from automatic edits.");
      await refreshProject();
    } catch (e) {
      if (
        e instanceof ApiError &&
        e.code === "REVISION_CONFLICT" &&
        !creating &&
        page
      )
        setConflict(
          await api(
            prefix + "/page?concept_id=" + encodeURIComponent(page.concept_id),
          ),
        );
      throw e;
    }
  }
  async function uploadFiles(files: FileList | File[]) {
    if (files.length > limits.batch_items)
      throw new Error(`Choose at most ${limits.batch_items} files per batch.`);
    const form = new FormData();
    Array.from(files).forEach((f) => form.append("files", f));
    const result = await api(prefix + "/ingest/files", "POST", form);
    const failures = result.items.filter((i: any) => i.error);
    if (failures.length)
      setError(failures.map((i: any) => i.error.message).join(" "));
    setJobs(await allItems(prefix + "/jobs"));
    setNotice(`${result.items.length - failures.length} source(s) queued.`);
  }

  if (connected === null)
    return (
      <main className="pair-shell">
        <p>Opening your knowledge workspace…</p>
      </main>
    );
  if (!connected && needsPairing)
    return (
      <main className="pair-shell">
        <div className="pair-card">
          <img
            className="pair-logo"
            src="/assets-ui/brand/mace-logo.svg"
            alt="MACE"
            width="180"
            height="45"
          />
          <p className="eyebrow">MULTI-AGENT CONTEXT ENGINE</p>
          <h1>
            Your knowledge.
            <br />
            Connected.
          </h1>
          <p>
            {oauthRequestId || vaultRequestId
              ? "Pair this browser to review the agent’s access request. Pairing does not approve access."
              : "Pair this browser with your local MACE service to get started."}
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                const d = await api("/pair", "POST", { code: code.trim() });
                setCsrf(d.csrf);
                setCode("");
                setNeedsPairing(false);
                setConnected(true);
              });
            }}
          >
            <label>
              Pairing code
              <input
                autoFocus
                autoComplete="off"
                value={code}
                onChange={(e) => setCode(e.target.value)}
                placeholder="Paste the code from your terminal"
                required
              />
            </label>
            <button className="primary" disabled={busy}>
              Connect workspace <ChevronRight size={16} />
            </button>
          </form>
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <p className="muted small">
            Need a new code? Run <code>mace pair</code> on this computer. Type
            the code yourself; do not give it to an agent. Before you type it,
            check that the address bar shows your MACE address.
          </p>
          <p className="muted small">
            This browser stays paired across MACE restarts. To forget it, use
            Disconnect this browser in Settings & agents.
          </p>
          <div className="local-note">
            <span className="status-dot" /> Runs on your machine. Your files
            stay yours.
          </div>
        </div>
      </main>
    );
  if (!connected)
    return (
      <main className="pair-shell">
        <section className="pair-card">
          <h1>Workspace unavailable</h1>
          <p role="alert">{error || "Could not open the local service."}</p>
          <button onClick={() => location.reload()}>Try again</button>
        </section>
      </main>
    );

  if (vaultRequestId && !oauthRequestId)
    return <VaultApproval requestId={vaultRequestId} />;

  if (oauthRequestId)
    return (
      <main className="pair-shell">
        <section
          className="pair-card oauth-consent"
          aria-labelledby="oauth-title"
        >
          <img
            className="pair-logo"
            src="/assets-ui/brand/mace-logo.svg"
            alt="MACE"
            width="180"
            height="45"
          />
          <p className="eyebrow">CONNECT AN AGENT</p>
          <h1 id="oauth-title">Allow access to MACE?</h1>
          {oauthRequest ? (
            <>
              <p>
                <strong>{oauthRequest.client_name}</strong> wants to access your
                knowledge.
              </p>
              <p className="muted small">
                The name is supplied by the connecting app. Check its client ID
                and callback before approving.
              </p>
              <label>
                Client ID
                <code className="endpoint">{oauthRequest.client_id}</code>
              </label>
              <label>
                Return to
                <code className="endpoint">{oauthRequest.redirect_uri}</code>
              </label>
              <label>
                Access level
                <select
                  value={oauthWritable ? "write" : "read"}
                  onChange={(e) => setOauthWritable(e.target.value === "write")}
                >
                  <option value="read">Read-only</option>
                  {oauthRequest.requested_scopes.includes("mace:write") && (
                    <option value="write">Read and write</option>
                  )}
                </select>
              </label>
              <ProjectScope
                label="Project access"
                projects={projects}
                value={oauthScope}
                onChange={setOauthScope}
              />
              <p>
                {oauthWritable
                  ? "This agent can search and read knowledge, add sources, and create or update wiki pages."
                  : "This agent can search and read wiki pages, context, and captured sources."}
              </p>
              <p className="muted small">
                You can change the projects or revoke access in Settings &
                agents. This does not grant access to API keys or
                administration.
              </p>
              <div className="actions">
                {[true, false].map((allow) => (
                  <button
                    key={String(allow)}
                    className={allow ? "primary" : ""}
                    disabled={busy || (allow && oauthScope?.length === 0)}
                    onClick={() =>
                      void run(async () => {
                        const result = await api(
                          "/oauth/requests/" +
                            encodeURIComponent(oauthRequestId),
                          "POST",
                          allow
                            ? {
                                allow,
                                writable: oauthWritable,
                                projects: oauthScope,
                              }
                            : { allow },
                        );
                        location.assign(result.redirect_uri);
                      })
                    }
                  >
                    {allow ? "Allow access" : "Deny"}
                  </button>
                ))}
              </div>
            </>
          ) : !error ? (
            <p>Loading access request…</p>
          ) : null}
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <button
            className="ghost"
            onClick={() => {
              history.replaceState(null, "", "/");
              setOauthRequestId(null);
              setError("");
            }}
          >
            Return to workspace
          </button>
        </section>
      </main>
    );

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <button
          className="brand"
          aria-label="MACE home"
          disabled={busy}
          onClick={() => navigate("projects")}
        >
          <img
            className="brand-logo"
            src="/assets-ui/brand/mace-logo-light.svg"
            alt=""
            width="164"
            height="41"
          />
          <small>SHARED KNOWLEDGE</small>
        </button>
        <button
          className={"nav-item " + (view === "projects" ? "active" : "")}
          disabled={busy}
          onClick={() => navigate("projects")}
        >
          <Folder size={18} /> All projects{" "}
          <span className="nav-count">{projects.length}</span>
        </button>
        <div className="nav-heading">WORKSPACE</div>
        <label className="sr-only" htmlFor="project-select">
          Active project
        </label>
        <select
          id="project-select"
          value={project?.id || ""}
          onChange={(e) => {
            const p = projects.find((p) => p.id === e.target.value);
            if (p) void run(() => selectProject(p));
          }}
        >
          <option value="" disabled>
            Select a project
          </option>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
              {p.archived ? " (archived)" : ""}
            </option>
          ))}
        </select>
        {(["wiki", "ingest", "sources"] as View[]).map((v, i) => (
          <button
            key={v}
            disabled={!project || busy}
            className={"nav-item " + (view === v ? "active" : "")}
            onClick={() => navigate(v)}
          >
            {
              [
                <BookOpen size={18} />,
                <Upload size={18} />,
                <Database size={18} />,
              ][i]
            }
            {["Knowledge wiki", "Add knowledge", "Source library"][i]}
          </button>
        ))}
        <button
          className={"nav-item " + (view === "vault" ? "active" : "")}
          disabled={busy}
          onClick={() => navigate("vault")}
        >
          <LockKeyhole size={18} /> Vault
          {vaultPending > 0 && (
            <span
              className="nav-count pending"
              aria-label={vaultPending + " pending vault requests"}
            >
              {vaultPending}
            </span>
          )}
        </button>
        <div className="sidebar-bottom">
          <div className="sidebar-note">
            <Link2 size={18} />
            <strong>A shared source of context</strong>
            <p>One wiki for you and every agent working with you.</p>
          </div>
          <button
            className={"nav-item " + (view === "settings" ? "active" : "")}
            disabled={busy}
            onClick={() => navigate("settings")}
          >
            <Settings2 size={18} /> Settings & agents
          </button>
          <div className="service-status">
            <span className="status-dot" /> Local service <span>v0.1</span>
          </div>
        </div>
      </aside>
      <main className="main">
        <header className="topbar">
          <div className="breadcrumb">
            Workspace <ChevronRight size={14} />
            <strong>
              {view === "projects"
                ? "All projects"
                : view === "settings"
                  ? "Settings & agents"
                  : view === "vault"
                    ? "Vault"
                    : project?.name}
            </strong>
            {project?.archived && view !== "projects" && (
              <span className="pill">Archived</span>
            )}
          </div>
          <div className="topbar-right">
            <span className="local-badge">
              <span className="status-dot" /> Local workspace
            </span>
            <span className="avatar">Y</span>
          </div>
        </header>
        {error && (
          <div className="banner error" role="alert">
            {error}
            <button aria-label="Dismiss error" onClick={() => setError("")}>
              <X size={16} />
            </button>
          </div>
        )}
        {notice && (
          <div className="banner success" role="status">
            <Check size={16} />
            {notice}
            <button
              aria-label="Dismiss notification"
              onClick={() => setNotice("")}
            >
              <X size={16} />
            </button>
          </div>
        )}
        {vaultPending > 0 && view !== "vault" && (
          <div className="banner request" role="status">
            <LockKeyhole size={16} />
            {vaultPending === 1
              ? "An agent waits for your decision on a vault request."
              : vaultPending + " agent vault requests wait for your decision."}
            <button disabled={busy} onClick={() => navigate("vault")}>
              Open Vault
            </button>
          </div>
        )}
        {busy && (
          <div role="status" className="progress-line">
            <span className="sr-only">Working…</span>
          </div>
        )}
        {view === "vault" && <Vault />}
        {view === "projects" && (
          <section className="content">
            <div className="page-heading">
              <div>
                <p className="eyebrow">YOUR CONTEXT, COMPOUNDED</p>
                <h1>Knowledge starts here.</h1>
                <p>
                  A place for everything your projects know. Built for you and
                  your agents.
                </p>
              </div>
              <button
                className="primary"
                onClick={() => {
                  setName("");
                  setDescription("");
                  setModal("create");
                }}
              >
                <Plus size={17} /> New project
              </button>
            </div>
            <div className="stat-row">
              <div>
                <Folder size={20} />
                <span>
                  <strong>{projects.length}</strong> Projects
                </span>
              </div>
              <div>
                <FileText size={20} />
                <span>
                  <strong>
                    {projects.reduce((s, p) => s + p.page_count, 0)}
                  </strong>{" "}
                  Wiki pages
                </span>
              </div>
              <div>
                <Database size={20} />
                <span>
                  <strong>
                    {projects.reduce((s, p) => s + p.source_count, 0)}
                  </strong>{" "}
                  Connected sources
                </span>
              </div>
              <div>
                <ShieldCheck size={20} />
                <span>
                  <strong>Yours</strong> Portable Markdown
                </span>
              </div>
            </div>
            <div className="section-heading">
              <h2>
                Your projects <span>{projects.length}</span>
              </h2>
              <label className="button subtle">
                <Upload size={15} /> Import bundle
                <input
                  type="file"
                  accept=".zip"
                  hidden
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file)
                      void run(async () => {
                        const form = new FormData();
                        form.append("file", file);
                        const result = await api("/import", "POST", form);
                        await refreshProjects();
                        await selectProject(result.project);
                        setNotice("Imported. " + result.warnings.join(" "));
                      });
                    e.target.value = "";
                  }}
                />
              </label>
            </div>
            {projects.length === 0 ? (
              <div className="empty-state">
                <div className="empty-icon">
                  <BookOpen size={34} />
                </div>
                <h2>Give your next project a memory.</h2>
                <p>
                  Create a project, add what you know, and give your agents
                  <br />
                  the context they need to do better work.
                </p>
                <button
                  className="primary"
                  onClick={() => {
                    setName("");
                    setDescription("");
                    setModal("create");
                  }}
                >
                  <Plus size={16} /> Create your first project
                </button>
                <p className="small muted">
                  Write and browse locally. Connect OpenAI when you're ready to
                  synthesize sources.
                </p>
              </div>
            ) : (
              <div className="project-grid">
                {projects.map((p) => (
                  <article className="project-card" key={p.id}>
                    <button
                      className="project-open"
                      onClick={() => void run(() => selectProject(p))}
                    >
                      <div className="card-top">
                        <span className="folder-icon">
                          <Folder size={22} />
                        </span>
                        <ArrowUpRight size={20} />
                      </div>
                      <h2>
                        {p.name}{" "}
                        {p.archived && <span className="pill">Archived</span>}
                      </h2>
                      <p>
                        {p.description ||
                          "A shared knowledge base for this project."}
                      </p>
                      <div className="card-counts">
                        <span>
                          <FileText size={14} />
                          {p.page_count} pages
                        </span>
                        <span>
                          <Database size={14} />
                          {p.source_count} sources
                        </span>
                      </div>
                      <footer>Updated {fmtDate(p.updated_at)}</footer>
                    </button>
                  </article>
                ))}
              </div>
            )}
            <div className="principles">
              <div>
                <FileText />
                <h3>Files first</h3>
                <p>Plain Markdown you can read, edit, and take anywhere.</p>
              </div>
              <div>
                <Link2 />
                <h3>Every idea connected</h3>
                <p>Follow sources, concepts, and the links between them.</p>
              </div>
              <div>
                <Layers3 />
                <h3>Ready for your agents</h3>
                <p>Give every agent access to the same durable context.</p>
              </div>
            </div>
          </section>
        )}

        {view === "wiki" && project && (
          <div className="workspace">
            <aside className="page-tree">
              <div className="tree-heading">
                <h2>Knowledge wiki</h2>
                <button
                  title="Create page"
                  aria-label="Create page"
                  disabled={project.archived}
                  onClick={() => {
                    if (canLeave()) {
                      setCreating(true);
                      setEditing(true);
                      setDraft(freshPage);
                      setOriginalDraft("");
                      setConceptId("concepts/");
                      setPreview(false);
                      setConflict(null);
                    }
                  }}
                >
                  <Plus size={18} />
                </button>
              </div>
              <label className="search-field">
                <Search size={16} />
                <input
                  aria-label="Search knowledge"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search this project…"
                />
              </label>
              <div className="filters">
                <input
                  aria-label="Filter by type"
                  placeholder="Type"
                  value={filterType}
                  onChange={(e) => setFilterType(e.target.value)}
                />
                <input
                  aria-label="Filter by tag"
                  placeholder="Tag"
                  value={filterTag}
                  onChange={(e) => setFilterTag(e.target.value)}
                />
              </div>
              <p className="tree-label">
                {query ? "SEARCH RESULTS" : "PAGES"}{" "}
                <span>{(results || pages).length}</span>
              </p>
              <nav>
                {(results || pages)
                  .filter(
                    (p) =>
                      (!filterType || p.type === filterType) &&
                      (!filterTag || p.tags.includes(filterTag)),
                  )
                  .map((p) => (
                    <button
                      className={
                        "page-link " +
                        (page?.concept_id === p.concept_id && !creating
                          ? "selected"
                          : "")
                      }
                      key={p.concept_id}
                      onClick={() => {
                        if (canLeave()) void run(() => loadPage(p.concept_id));
                      }}
                    >
                      <FileText size={15} />
                      <span>
                        {p.title}
                        <small>{p.concept_id}</small>
                      </span>
                      {p.protected && <LockKeyhole size={12} />}
                    </button>
                  ))}
                {results?.length === 0 && (
                  <p className="muted small">No matching knowledge yet.</p>
                )}
              </nav>
              <div className="tree-footer">
                <button
                  onClick={() =>
                    void run(async () => {
                      await api(prefix + "/rescan", "POST");
                      await refreshProject();
                      setNotice("Files rescanned.");
                    })
                  }
                >
                  Rescan files
                </button>
                <button
                  onClick={() => {
                    setName(project.name);
                    setDescription(project.description);
                    setModal("rename");
                  }}
                >
                  Manage project
                </button>
                <a href={"/api" + prefix + "/export?full=true"}>
                  <Download size={14} /> Export project
                </a>
                <a href={"/api" + prefix + "/export"}>Export OKF bundle</a>
              </div>
            </aside>
            <article className="document">
              {diagnostics.length > 0 && (
                <div className="banner error">
                  {diagnostics.length} file diagnostic(s):{" "}
                  {diagnostics
                    .map((d) => `${d.id}: ${d.diagnostic}`)
                    .join("; ")}
                </div>
              )}
              {editing ? (
                <>
                  <div className="document-toolbar">
                    <span className="pill">
                      {creating ? "New concept" : "Editing"} ·{" "}
                      {dirty ? "Unsaved changes" : "Saved"}
                    </span>
                    <div className="actions">
                      <button onClick={() => setPreview(!preview)}>
                        {preview ? "Markdown" : "Preview"}
                      </button>
                      <button
                        onClick={() => {
                          if (canLeave()) {
                            setEditing(false);
                            setCreating(false);
                            setConflict(null);
                          }
                        }}
                      >
                        Cancel
                      </button>
                      <button
                        className="primary"
                        disabled={busy || project.archived}
                        onClick={() => void run(savePage)}
                      >
                        Save page
                      </button>
                    </div>
                  </div>
                  {creating && (
                    <label className="path-field">
                      Concept ID
                      <input
                        value={conceptId}
                        onChange={(e) => setConceptId(e.target.value)}
                        placeholder="concepts/my-topic"
                      />
                    </label>
                  )}
                  {conflict && (
                    <div className="conflict">
                      <h3>This page changed while you were editing.</h3>
                      <p>
                        Your draft is preserved below. Compare the current
                        version, merge what you need, then retry.
                      </p>
                      <details open>
                        <summary>Current saved version</summary>
                        <pre>{conflict.markdown}</pre>
                      </details>
                      <button
                        onClick={() => {
                          setPage(conflict);
                          setConflict(null);
                          setNotice(
                            "Current revision selected. Merge the latest content into your draft before saving.",
                          );
                        }}
                      >
                        Use current revision as save base
                      </button>
                    </div>
                  )}
                  {preview ? (
                    <Reader
                      markdown={draft}
                      cid={creating ? conceptId : page?.concept_id}
                    />
                  ) : (
                    <textarea
                      className="markdown-editor"
                      aria-label="Markdown editor"
                      spellCheck={false}
                      value={draft}
                      onChange={(e) => setDraft(e.target.value)}
                    />
                  )}
                </>
              ) : page ? (
                <>
                  <div className="document-toolbar">
                    <div className="breadcrumb">
                      <FileText size={15} />
                      {page.concept_id}.md
                    </div>
                    <div className="actions">
                      {!page.read_only && (
                        <>
                          <button onClick={() => setHistoryOpen(true)}>
                            <History size={15} /> History
                          </button>
                          <button
                            disabled={project.archived}
                            onClick={() =>
                              void run(async () => {
                                setPage(
                                  await api(prefix + "/protection", "POST", {
                                    concept_id: page.concept_id,
                                    expected_revision: page.revision,
                                    protected: !page.protected,
                                  }),
                                );
                                await refreshProject();
                              })
                            }
                          >
                            {page.protected
                              ? "Allow automatic edits"
                              : "Protect page"}
                          </button>
                          <button
                            disabled={project.archived}
                            onClick={() => {
                              setName(page.concept_id);
                              setModal("move");
                            }}
                          >
                            Move
                          </button>
                          <button
                            className="primary"
                            disabled={project.archived}
                            onClick={() => {
                              setDraft(page.markdown);
                              setOriginalDraft(page.markdown);
                              setEditing(true);
                              setCreating(false);
                              setPreview(false);
                            }}
                          >
                            Edit page
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                  <div className="document-body">
                    <div className="metadata-row">
                      <span className="pill type-pill">{page.type}</span>
                      {page.protected && (
                        <span className="pill">
                          <LockKeyhole size={12} /> Protected
                        </span>
                      )}
                      {page.tags.map((t) => (
                        <span className="tag" key={t}>
                          #{t}
                        </span>
                      ))}
                    </div>
                    <Reader markdown={page.markdown} />
                    {page.read_only && (
                      <p className="readonly-note">
                        <LockKeyhole size={14} />
                        {page.concept_id.startsWith("references/")
                          ? "Captured evidence is immutable. Add a replacement source to correct extraction."
                          : "This index or log is maintained automatically by MACE."}
                      </p>
                    )}
                    {page.warnings.length > 0 && (
                      <details className="provenance">
                        <summary>
                          Trust & freshness{" "}
                          <span>{page.warnings.length} signals</span>
                        </summary>
                        {page.warnings.map((w, i) => (
                          <p key={i}>{w}</p>
                        ))}
                      </details>
                    )}
                    {page.sources.length > 0 && (
                      <div className="source-citations">
                        <h3>
                          <Link2 size={16} /> Sources
                        </h3>
                        {page.sources.map((s, i) => (
                          <Reader
                            key={i}
                            markdown={`[${String(s.title || s.id || "Source").replace(/[\[\]]/g, "")}](${s.resource})`}
                          />
                        ))}
                      </div>
                    )}
                    {page.backlinks.length > 0 && (
                      <div className="backlinks">
                        <h3>Linked from</h3>
                        {page.backlinks.map((id) => (
                          <button
                            key={id}
                            onClick={() => void run(() => loadPage(id))}
                          >
                            <FileText size={14} />
                            {id}
                            <ChevronRight size={14} />
                          </button>
                        ))}
                      </div>
                    )}
                    <div className="document-note">
                      Markdown is the source of truth
                    </div>
                  </div>
                </>
              ) : (
                <div className="empty-state">
                  <BookOpen />
                  <h2>Choose a page to begin.</h2>
                </div>
              )}
            </article>
          </div>
        )}

        {view === "ingest" && project && (
          <section className="content">
            <div className="page-heading">
              <div>
                <p className="eyebrow">BUILD SHARED UNDERSTANDING</p>
                <h1>Add knowledge</h1>
                <p>
                  Turn your source material into connected, cited wiki pages.
                </p>
              </div>
              <span className="pill">
                <Sparkles size={14} /> Assisted synthesis
              </span>
            </div>
            <div className="privacy-note">
              <ShieldCheck size={18} />
              <span>
                Ingestion sends extracted source content and relevant project
                excerpts to OpenAI using your configured key. Browsing and
                manual editing stay local.
              </span>
            </div>
            <details className="panel connection-guide">
              <summary>
                Ingestion guide: sources, browser and MCP workflows
              </summary>
              <div className="document-body prose">
                <Markdown remarkPlugins={[remarkGfm]}>
                  {ingestionGuide}
                </Markdown>
              </div>
            </details>
            <div className="intake-grid">
              <section
                className="panel dropzone"
                onDragOver={(e) => e.preventDefault()}
                onDrop={(e) => {
                  e.preventDefault();
                  if (!project.archived)
                    void run(() => uploadFiles(e.dataTransfer.files));
                }}
              >
                <Upload size={30} />
                <h2>Drop in your documents</h2>
                <p>PDF, Office, text, HTML, EPUB, and document images.</p>
                <label className="button primary">
                  Choose files
                  <input
                    type="file"
                    multiple
                    hidden
                    disabled={busy || project.archived}
                    onChange={(e) => {
                      if (e.target.files)
                        void run(() => uploadFiles(e.target.files!));
                      e.target.value = "";
                    }}
                  />
                </label>
                <small>
                  {limits.max_input_mib} MiB per file · {limits.batch_items}{" "}
                  items per batch · OCR requires Tesseract
                </small>
              </section>
              <form
                className="panel"
                onSubmit={(e) => {
                  e.preventDefault();
                  void run(async () => {
                    const result = await api(prefix + "/ingest/urls", "POST", {
                      urls: urls
                        .split("\n")
                        .map((u) => u.trim())
                        .filter(Boolean),
                    });
                    const failures = result.items.filter((i: any) => i.error);
                    setUrls("");
                    setNotice("URL submissions processed.");
                    if (failures.length)
                      setError(
                        failures.map((i: any) => i.error.message).join(" "),
                      );
                    setJobs(await allItems(prefix + "/jobs"));
                  });
                }}
              >
                <h2>
                  <Link2 size={18} /> Capture public URLs
                </h2>
                <p>One page or downloadable document per URL.</p>
                <label>
                  URLs, one per line
                  <textarea
                    value={urls}
                    onChange={(e) => setUrls(e.target.value)}
                    placeholder="https://example.com/documentation"
                    rows={4}
                    required
                  />
                </label>
                <button className="primary" disabled={busy || project.archived}>
                  Add URLs <ChevronRight size={16} />
                </button>
              </form>
            </div>
            <details className="panel text-intake">
              <summary>Or paste source text</summary>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void run(async () => {
                    await api(prefix + "/ingest/text", "POST", {
                      title: sourceTitle,
                      text,
                      idempotency_key: crypto.randomUUID(),
                    });
                    setText("");
                    setSourceTitle("");
                    setNotice("Text queued.");
                    setJobs(await allItems(prefix + "/jobs"));
                  });
                }}
              >
                <label>
                  Source title
                  <input
                    value={sourceTitle}
                    onChange={(e) => setSourceTitle(e.target.value)}
                    required
                  />
                </label>
                <label>
                  Source text
                  <textarea
                    rows={6}
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                    required
                  />
                </label>
                <button className="primary" disabled={busy || project.archived}>
                  Synthesize text
                </button>
              </form>
            </details>
            <div className="section-heading">
              <h2>
                Ingestion activity <span>{jobs.length}</span>
              </h2>
              <button onClick={() => void run(() => refreshProject())}>
                Refresh wiki
              </button>
            </div>
            {jobs.length === 0 ? (
              <div className="quiet-empty">
                <Clock3 size={24} />
                <p>Your ingestion activity will appear here.</p>
              </div>
            ) : (
              <div className="job-list">
                {jobs.map((j) => (
                  <article className="job" key={j.id}>
                    <div className="job-icon">
                      <FileText size={20} />
                    </div>
                    <div className="job-main">
                      <h3>
                        {j.title}
                        <span className={"pill state-" + j.state}>
                          {j.state.replaceAll("_", " ")}
                        </span>
                      </h3>
                      <p className="small muted">
                        {fmtDate(j.created_at)}{" "}
                        {j.duplicate_of && "· Reused an identical source"} ·{" "}
                        {j.usage?.total_tokens || 0} provider tokens
                      </p>
                      {j.error && (
                        <p className="error small">{j.error.message}</p>
                      )}
                      {j.warnings.map((w: string, i: number) => (
                        <p className="small warning" key={i}>
                          {w}
                        </p>
                      ))}
                      <div className="job-links">
                        {j.pages.map((id: string) => (
                          <button
                            key={id}
                            onClick={() =>
                              void run(async () => {
                                await refreshProject();
                                await loadPage(id);
                              })
                            }
                          >
                            {id}
                            <ArrowUpRight size={12} />
                          </button>
                        ))}
                      </div>
                    </div>
                    <div className="actions">
                      {j.state === "needs_review" && (
                        <button
                          className="primary"
                          onClick={() =>
                            void run(async () =>
                              setReview(
                                await api(prefix + "/jobs/" + j.id + "/review"),
                              ),
                            )
                          }
                        >
                          Review changes
                        </button>
                      )}
                      {["failed", "cancelled"].includes(j.state) && (
                        <button
                          disabled={project.archived}
                          onClick={() =>
                            void run(async () => {
                              await api(
                                prefix + "/jobs/" + j.id + "/retry",
                                "POST",
                              );
                              setJobs(await allItems(prefix + "/jobs"));
                            })
                          }
                        >
                          Retry
                        </button>
                      )}
                      {![
                        "completed",
                        "cancelled",
                        "failed",
                        "publishing",
                      ].includes(j.state) && (
                        <button
                          disabled={project.archived}
                          onClick={() =>
                            void run(async () => {
                              await api(
                                prefix + "/jobs/" + j.id + "/cancel",
                                "POST",
                              );
                              setJobs(await allItems(prefix + "/jobs"));
                            })
                          }
                        >
                          Cancel
                        </button>
                      )}
                    </div>
                  </article>
                ))}
              </div>
            )}
          </section>
        )}

        {view === "sources" && project && (
          <section className="content">
            <div className="page-heading">
              <div>
                <p className="eyebrow">FOLLOW THE EVIDENCE</p>
                <h1>Source library</h1>
                <p>
                  Original captures, extracted text, and every version that
                  informed your wiki.
                </p>
              </div>
              <button
                className="primary"
                disabled={project.archived || busy}
                onClick={() => navigate("ingest")}
              >
                <Plus size={16} /> Add sources
              </button>
            </div>
            {sources.length === 0 ? (
              <div className="empty-state">
                <Database size={36} />
                <h2>No published sources yet.</h2>
                <p>
                  Sources appear here when synthesis publishes its cited
                  knowledge.
                </p>
              </div>
            ) : (
              sources.map((s) => (
                <article className="panel source-card" key={s.source_id}>
                  <div>
                    <Database size={22} />
                    <h2>{s.title}</h2>
                  </div>
                  <p className="muted">
                    {s.origin || "Local document or pasted text"}
                  </p>
                  <label className="button subtle">
                    Add replacement version
                    <input
                      type="file"
                      hidden
                      disabled={busy || project.archived}
                      onChange={(e) => {
                        const file = e.target.files?.[0];
                        if (file)
                          void run(async () => {
                            const form = new FormData();
                            form.append("file", file);
                            await api(
                              prefix + "/sources/" + s.source_id + "/replace",
                              "POST",
                              form,
                            );
                            setNotice(
                              "Replacement queued. Previous source versions are preserved.",
                            );
                            setView("ingest");
                          });
                        e.target.value = "";
                      }}
                    />
                  </label>
                  {s.versions.map((v: any) => (
                    <div className="source-version" key={v.hash}>
                      <span>
                        {fmtDate(v.captured_at)} ·{" "}
                        <code>{v.hash.slice(0, 12)}</code>
                      </span>
                      <div className="actions">
                        <button
                          onClick={() =>
                            void run(async () => {
                              await refreshProject();
                              await loadPage(
                                "references/" + s.source_id + "/" + v.hash,
                              );
                            })
                          }
                        >
                          Read extraction
                        </button>
                        <a
                          className="button"
                          href={
                            "/api" +
                            prefix +
                            "/assets/" +
                            s.source_id +
                            "/" +
                            v.hash
                          }
                        >
                          <Download size={14} /> Original
                        </a>
                      </div>
                    </div>
                  ))}
                </article>
              ))
            )}
          </section>
        )}

        {view === "settings" && (
          <section className="content settings-content">
            <div className="page-heading">
              <div>
                <p className="eyebrow">MAKE IT YOURS</p>
                <h1>Settings & agents</h1>
                <p>
                  Connect synthesis and give your agents access to shared
                  project context.
                </p>
              </div>
            </div>
            {settings && (
              <form
                className="panel"
                onSubmit={(e) => {
                  e.preventDefault();
                  void run(async () => {
                    setSettings(
                      await api("/settings", "PUT", {
                        model: settings.model,
                        input_budget: Number(settings.input_budget),
                        output_budget: Number(settings.output_budget),
                        ...(apiKey ? { api_key: apiKey } : {}),
                      }),
                    );
                    setApiKey("");
                    setNotice("Settings saved.");
                  });
                }}
              >
                <div className="section-heading">
                  <h2>
                    <Sparkles size={20} /> OpenAI synthesis
                  </h2>
                  <span className="pill">
                    {settings.key_configured
                      ? "Key configured · …" + settings.key_suffix
                      : "No key configured"}
                  </span>
                </div>
                <p>
                  Source text and relevant project excerpts are sent to OpenAI
                  during ingestion. Reading, search, and manual editing work
                  without a key.
                </p>
                {settings.environment_override && (
                  <p className="warning">
                    OPENAI_API_KEY is overriding the saved key.
                  </p>
                )}
                <label>
                  API key
                  <input
                    type="password"
                    autoComplete="new-password"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder="Enter a key to set or replace it"
                  />
                </label>
                <label>
                  Synthesis model
                  <select
                    value={settings.model}
                    onChange={(e) =>
                      setSettings({ ...settings, model: e.target.value })
                    }
                    aria-describedby="synthesis-model-help"
                  >
                    <option value="">Choose a synthesis model</option>
                    {settings.model &&
                      !synthesisModels.some(
                        (model) => model.id === settings.model,
                      ) && (
                        <option value={settings.model}>
                          {settings.model} (saved model)
                        </option>
                      )}
                    {synthesisModels.map((model) => (
                      <option key={model.id} value={model.id}>
                        {model.label}
                      </option>
                    ))}
                  </select>
                </label>
                <p id="synthesis-model-help" className="muted small">
                  Choose a model, save settings, then test the saved connection
                  to confirm your API key has access. This selects MACE’s model
                  for synthesis and optional vault field extraction; connected
                  agents choose their own models.
                </p>
                <div className="two-columns">
                  <label>
                    Input budget (byte-v1 tokens)
                    <input
                      type="number"
                      min="512"
                      max="100000"
                      value={settings.input_budget}
                      onChange={(e) =>
                        setSettings({
                          ...settings,
                          input_budget: e.target.value,
                        })
                      }
                    />
                  </label>
                  <label>
                    Output budget (provider tokens)
                    <input
                      type="number"
                      min="512"
                      max="64000"
                      value={settings.output_budget}
                      onChange={(e) =>
                        setSettings({
                          ...settings,
                          output_budget: e.target.value,
                        })
                      }
                    />
                  </label>
                </div>
                <div className="actions">
                  <button className="primary" disabled={busy}>
                    Save settings
                  </button>
                  <button
                    type="button"
                    disabled={
                      busy || !settings.key_configured || !settings.model
                    }
                    onClick={() =>
                      void run(async () => {
                        const d = await api("/settings/test", "POST");
                        setNotice(
                          "Connection and structured output test passed. " +
                            (d.usage.total_tokens || 0) +
                            " provider tokens used.",
                        );
                      })
                    }
                  >
                    Test saved connection
                  </button>
                  <button
                    type="button"
                    disabled={busy || !settings.key_configured}
                    onClick={() =>
                      void run(async () => {
                        setSettings(
                          await api("/settings", "PUT", { remove_key: true }),
                        );
                        setApiKey("");
                        setNotice("Saved key removed.");
                      })
                    }
                  >
                    Remove saved key
                  </button>
                </div>
                <p className="muted small">
                  The connection test makes a small API call. Keys are stored
                  server-side in an owner-only file; they are excluded from
                  exports.
                </p>
              </form>
            )}
            {settings && (
              <section className="panel">
                <div className="section-heading">
                  <h2>
                    <LockKeyhole size={20} /> Vault requests
                  </h2>
                </div>
                <label className="vault-check">
                  <input
                    type="checkbox"
                    checked={settings.open_vault_requests}
                    disabled={busy}
                    onChange={(e) =>
                      void run(async () => {
                        setSettings(
                          await api("/settings", "PUT", {
                            open_vault_requests: e.target.checked,
                          }),
                        );
                        setNotice("Settings saved.");
                      })
                    }
                  />
                  Open the approval page in my browser when an agent makes a
                  vault request
                </label>
                <p className="muted small">
                  MACE opens the page itself, at most one page each 10 seconds.
                  Agents never receive a link. Before you type a passphrase,
                  check that the address bar shows your MACE address. With this
                  setting off, find requests under Vault.
                </p>
              </section>
            )}
            <section className="panel">
              <div className="section-heading">
                <h2>
                  <Layers3 size={20} /> Agent connections
                </h2>
                <span className="pill">Streamable HTTP</span>
              </div>
              <label>
                MCP endpoint
                <code className="endpoint">{limits.mcp_endpoint}</code>
              </label>
              <p>
                For OAuth, add this endpoint without a fixed bearer token, then
                use your agent's Authenticate or Sign in action. Pair the
                browser if needed, then approve read-only or read/write access.
                No external account is required.
              </p>
              <details className="connection-guide">
                <summary>
                  Connection setup: Claude, Codex, Pi, OpenCode, and other
                  agents
                </summary>
                <div className="document-body prose">
                  <Markdown remarkPlugins={[remarkGfm]}>
                    {agentConnectionsGuide}
                  </Markdown>
                </div>
              </details>
              <h3>Manual client token</h3>
              <p className="muted small">
                For clients that require a fixed authentication header.
              </p>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void run(async () => {
                    const d = await api("/clients", "POST", {
                      label: clientLabel,
                      writable,
                      projects: clientScope,
                    });
                    setNewToken(d.token);
                    setClientLabel("");
                    setClientScope(null);
                    setClients((await api("/clients")).items);
                  });
                }}
              >
                <div className="two-columns">
                  <label>
                    Client label
                    <input
                      value={clientLabel}
                      onChange={(e) => setClientLabel(e.target.value)}
                      placeholder="e.g. Research assistant"
                      required
                      maxLength={100}
                    />
                  </label>
                  <label>
                    Capability
                    <select
                      value={writable ? "write" : "read"}
                      onChange={(e) => setWritable(e.target.value === "write")}
                    >
                      <option value="read">Read-only</option>
                      <option value="write">Read and write</option>
                    </select>
                  </label>
                </div>
                <ProjectScope
                  label="Project access"
                  projects={projects}
                  value={clientScope}
                  onChange={setClientScope}
                />
                <button
                  className="primary"
                  disabled={busy || clientScope?.length === 0}
                >
                  <Plus size={16} /> Create client token
                </button>
              </form>
              {newToken && (
                <div className="token-box">
                  <strong>Copy this token now. It is shown only once.</strong>
                  <code>{newToken}</code>
                  <button
                    onClick={() =>
                      void run(async () => {
                        await navigator.clipboard.writeText(newToken);
                        setNotice("Token copied.");
                      })
                    }
                  >
                    Copy token
                  </button>
                  <button onClick={() => setNewToken("")}>Dismiss</button>
                  <p className="small">
                    Send it as <code>Authorization: Bearer TOKEN</code>.
                  </p>
                </div>
              )}
              <div className="client-list">
                {clients.map((c) => (
                  <div className="client" key={c.id}>
                    <span>
                      <strong>{c.label}</strong>
                      <small>
                        {c.method === "oauth" ? "OAuth · " : "Token · "}
                        {c.revoked
                          ? "Revoked"
                          : c.writable
                            ? "Read and write"
                            : "Read-only"}{" "}
                        · {scopeSummary(c.projects, projects)} ·{" "}
                        {fmtDate(c.created)}
                      </small>
                    </span>
                    <span className="client-actions">
                      <button
                        disabled={!!c.revoked || busy}
                        aria-label={"Change projects for " + c.label}
                        onClick={() =>
                          setScopeEdit(
                            scopeEdit?.id === c.id
                              ? null
                              : { id: c.id, projects: c.projects },
                          )
                        }
                      >
                        Projects
                      </button>
                      <button
                        disabled={!!c.revoked || busy}
                        onClick={() =>
                          void run(async () => {
                            await api("/clients/" + c.id, "DELETE");
                            setClients((await api("/clients")).items);
                            setScopeEdit(null);
                            setNotice("Connection revoked.");
                          })
                        }
                      >
                        Revoke
                      </button>
                    </span>
                    {scopeEdit && scopeEdit.id === c.id && (
                      <div className="client-scope">
                        <ProjectScope
                          label={"Project access for " + c.label}
                          projects={projects}
                          value={scopeEdit.projects}
                          onChange={(value) =>
                            setScopeEdit({ id: c.id, projects: value })
                          }
                        />
                        <button
                          className="primary"
                          disabled={busy || scopeEdit.projects?.length === 0}
                          onClick={() =>
                            void run(async () => {
                              await api("/clients/" + c.id, "PATCH", {
                                projects: scopeEdit.projects,
                              });
                              setClients((await api("/clients")).items);
                              setScopeEdit(null);
                              setNotice("Projects updated.");
                            })
                          }
                        >
                          Save projects
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </section>
            <button
              className="subtle"
              onClick={() =>
                void run(async () => {
                  await api("/logout", "POST");
                  setCsrf("");
                  setNewToken("");
                  location.reload();
                })
              }
            >
              Disconnect this browser
            </button>
          </section>
        )}
      </main>
      {modal && (
        <div className="modal-backdrop">
          <section
            className="modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="modal-title"
          >
            <button
              className="close"
              aria-label="Close dialog"
              onClick={() => setModal(null)}
            >
              <X size={20} />
            </button>
            <h2 id="modal-title">
              {modal === "create"
                ? "Create a project"
                : modal === "move"
                  ? "Move concept"
                  : "Manage project"}
            </h2>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void run(async () => {
                  if (modal === "create") {
                    const p = await api("/projects", "POST", {
                      name,
                      description,
                    });
                    await refreshProjects();
                    await selectProject(p);
                  } else if (modal === "move") {
                    await api(prefix + "/move", "POST", {
                      concept_id: page?.concept_id,
                      new_id: name,
                      expected_revision: page?.revision,
                    });
                    await refreshProject();
                    await loadPage(name);
                  } else {
                    await api(prefix, "PATCH", { name, description });
                    await refreshProject();
                  }
                  setModal(null);
                });
              }}
            >
              <label>
                {modal === "move" ? "New concept ID" : "Project name"}
                <input
                  autoFocus
                  required
                  maxLength={modal === "move" ? 240 : 120}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </label>
              {modal !== "move" && (
                <label>
                  Description
                  <textarea
                    rows={3}
                    maxLength={2000}
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                  />
                </label>
              )}
              <div className="actions">
                <button type="button" onClick={() => setModal(null)}>
                  Cancel
                </button>
                <button className="primary" disabled={busy}>
                  {modal === "create" ? "Create project" : "Save changes"}
                </button>
              </div>
            </form>
            {modal === "rename" && (
              <button
                className="archive-button"
                onClick={() =>
                  void run(async () => {
                    await api(prefix, "PATCH", {
                      archived: !project?.archived,
                    });
                    await refreshProject();
                    setModal(null);
                  })
                }
              >
                {project?.archived
                  ? "Unarchive project"
                  : "Archive project (make read-only)"}
              </button>
            )}
          </section>
        </div>
      )}
      {historyOpen && page && project && (
        <PageHistory
          prefix={prefix}
          conceptId={page.concept_id}
          currentRevision={page.revision}
          readOnly={project.archived}
          onClose={() => setHistoryOpen(false)}
          onRestored={(restored) => {
            setPage(restored);
            setHistoryOpen(false);
            setNotice("Version restored as a new protected edit.");
            void refreshProject();
          }}
        />
      )}
      {review && (
        <div className="modal-backdrop">
          <section
            className="modal wide"
            role="dialog"
            aria-modal="true"
            aria-labelledby="review-title"
          >
            <button
              className="close"
              aria-label="Close review"
              onClick={() => setReview(null)}
            >
              <X size={20} />
            </button>
            <h2 id="review-title">Review proposed changes</h2>
            <p>
              Compare against the current pages. You can edit each proposal
              before accepting.
            </p>
            {review.warnings.map((w: string, i: number) => (
              <p className="warning" key={i}>
                {w}
              </p>
            ))}
            {review.items.map((item: any, index: number) => (
              <div className="review-item" key={item.concept_id}>
                <h3>{item.concept_id}</h3>
                <div className="two-columns">
                  <div>
                    <h4>Current version</h4>
                    <pre>{item.before || "New page"}</pre>
                  </div>
                  <label>
                    Proposed Markdown
                    <textarea
                      rows={14}
                      value={item.after}
                      onChange={(e) =>
                        setReview({
                          ...review,
                          items: review.items.map((r: any, i: number) =>
                            i === index ? { ...r, after: e.target.value } : r,
                          ),
                        })
                      }
                    />
                  </label>
                </div>
                <Reader markdown={item.after} cid={item.concept_id} />
              </div>
            ))}
            <div className="actions">
              <button
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await api(
                      prefix + "/jobs/" + review.job_id + "/review",
                      "POST",
                      { accept: false },
                    );
                    setReview(null);
                    setJobs(await allItems(prefix + "/jobs"));
                  })
                }
              >
                Reject change set
              </button>
              <button
                className="primary"
                disabled={busy || project?.archived}
                onClick={() =>
                  void run(async () => {
                    await api(
                      prefix + "/jobs/" + review.job_id + "/review",
                      "POST",
                      {
                        accept: true,
                        expected_revisions: Object.fromEntries(
                          review.items.map((i: any) => [
                            i.concept_id,
                            i.expected_revision,
                          ]),
                        ),
                        edited_pages: Object.fromEntries(
                          review.items.map((i: any) => [i.concept_id, i.after]),
                        ),
                      },
                    );
                    setReview(null);
                    setJobs(await allItems(prefix + "/jobs"));
                    await refreshProject();
                    setNotice("Reviewed changes published and protected.");
                  })
                }
              >
                Accept reviewed changes
              </button>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
