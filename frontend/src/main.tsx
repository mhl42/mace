import React, { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { formatRoute, parseRoute, type Route } from "./route";
import Markdown, { defaultUrlTransform } from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ArrowUpRight,
  Bell,
  BookOpen,
  Check,
  ChevronRight,
  ClipboardType,
  Clock3,
  Database,
  HeartPulse,
  ListTree,
  Inbox,
  Download,
  Package,
  Hash,
  FileText,
  Folder,
  History,
  Layers3,
  Link2,
  Network,
  LockKeyhole,
  FolderInput,
  Archive,
  LockKeyholeOpen,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  ShieldCheck,
  Sparkles,
  Upload,
  X,
} from "lucide-react";
import { api, allItems, ApiError, setCsrf } from "./api";
import agentConnectionsGuide from "../../docs/guides/connect-agents.md?raw";
import ingestionGuide from "../../docs/guides/add-knowledge.md?raw";
import "./style.css";
import { PageHistory } from "./PageHistory";
import { ProjectScope } from "./ProjectScope";
import {
  AgentClients,
  CapabilityPicker,
  capabilitySummary,
  type Capability,
} from "./AgentAccess";
import { Vault } from "./Vault";
import { VaultApproval } from "./VaultApproval";
import { Combobox } from "./Combobox";
import { MoreMenu } from "./MoreMenu";
import { isWikiPage, PageList, SUPPORT_LABEL, supportHint } from "./PageList";
import { Review } from "./Review";
import { ScheduleSettings } from "./Schedule";
import { WikiHealth, topicFolder } from "./WikiHealth";
import { usePageEvidence } from "./FindEvidence";
import { Reviews } from "./Reviews";
import {
  ConnectionReviews,
  ConnectionsHealth,
  WorkspaceConnections,
  OtherProjects,
} from "./Connections";
// The graph's heading and filters come with the app; its drawing libraries load only
// when the Graph view opens.
import { Graph } from "./Graph";
import {
  ActivityStatus,
  NotificationBell,
  useActivity,
  useWaitingAlerts,
} from "./Activity";
import {
  ManageTags,
  readTags,
  TagField,
  TagFilters,
  writeTags,
  type TagStats,
} from "./TagTools";
import { applyTheme, saveTheme, savedTheme, type Theme } from "./theme";
import { dialogOpen, useDialog } from "./useDialog";

applyTheme();

type Project = {
  id: string;
  name: string;
  description: string;
  archived: boolean;
  connected?: boolean;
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
  status?: string;
  replaced_by?: string | null;
  verification?: "verified" | "stale" | "unverified";
  verified_by?: string | null;
  verified_at?: string | null;
  verification_asserted?: boolean;
  support?: "supported" | "partial" | "unsupported";
  uncited_blocks?: number;
  uncited?: Uncited[];
  cross_links?: CrossLink[];
};
// A mace:// link to a page of another project, as the server resolved it.
type CrossLink = {
  href: string;
  state: "linked" | "outside" | "unknown";
  project_id?: string;
  project_name?: string;
  concept_id?: string;
  title?: string;
};
// Markdown links keep mace:// so that links to other projects can be resolved.
const keepMaceLinks = (url: string) =>
  url.startsWith("mace://") ? url : defaultUrlTransform(url);
// The guides shown in the app link to other docs pages by relative path: open those on GitHub.
const DOCS_GUIDES = "https://github.com/mhl42/mace/blob/main/docs/guides/";
const guideLinks = (url: string) =>
  /^[a-z][a-z0-9+.-]*:|^#/i.test(url)
    ? defaultUrlTransform(url)
    : new URL(url, DOCS_GUIDES).href;
type View =
  | "projects"
  | "wiki"
  | "graph"
  | "ingest"
  | "sources"
  | "health"
  | "reviews"
  | "settings"
  | "vault";
type Provider = "openai" | "anthropic" | "local";
const providers: Record<
  Provider,
  {
    label: string;
    summary: string;
    privacy: string;
    models: { id: string; label: string }[];
  }
> = {
  // Responses API + Structured Outputs support checked against OpenAI docs, 2026-10-23.
  openai: {
    label: "OpenAI",
    summary: "Hosted · billed per token",
    privacy:
      "Source text and relevant project excerpts are sent to OpenAI during ingestion.",
    models: [
      { id: "gpt-5.6-terra", label: "GPT-5.6 Terra (recommended)" },
      { id: "gpt-5.4-mini", label: "GPT-5.4 Mini (lower cost)" },
      { id: "gpt-6-astra", label: "GPT-6 Astra" },
    ],
  },
  // Structured outputs support checked against Claude API docs, 2026-12-19; the 5.6 models
  // on 2026-12-23. A model saved before stays selectable, so earlier choices keep working.
  anthropic: {
    label: "Anthropic (Claude)",
    summary: "Hosted · billed per token",
    privacy:
      "Source text and relevant project excerpts are sent to Anthropic during ingestion.",
    models: [
      { id: "claude-opus-5-6", label: "Claude Opus 5.6 (recommended)" },
      { id: "claude-sonnet-5-6", label: "Claude Sonnet 5.6 (lower cost)" },
      { id: "claude-haiku-5-5", label: "Claude Haiku 5.5 (lowest cost)" },
      { id: "claude-fable-5-2", label: "Claude Fable 5.2 (most capable)" },
    ],
  },
  local: {
    label: "Local server (LM Studio, Ollama, llama.cpp)",
    summary: "Runs on your computer · no cost per token",
    privacy:
      "Source text and relevant project excerpts are sent to the server at the URL below. On this computer, nothing leaves it.",
    models: [],
  },
};
// Budgets follow the model unless the owner set their own.
const customBudgets = (settings: any): boolean =>
  settings.custom_budgets ??
  (settings.budgets.input_custom || settings.budgets.output_custom);
const fmtDate = (v: string) =>
  new Date(v).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
const freshPage =
  "---\ntype: Concept\ntitle: Untitled concept\ndescription: A short description\ntags: []\n---\n\n# Untitled concept\n\nStart writing here.\n";

// Rendered Markdown. Links between pages open in the app; images never load.
type Uncited = { start_line: number; end_line: number; excerpt?: string };
const FRONTMATTER_BLOCK = /^---\r?\n[\s\S]*?\r?\n---\r?\n/;
const squash = (t: string) =>
  t
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim()
    .toLowerCase();
// Uncited ranges as lines of the rendered body. The service counts lines of the whole
// Markdown file; when an excerpt is not on those lines it is looked up by its text, so a
// highlight never lands on the wrong paragraph.
function bodyRanges(markdown: string, uncited: Uncited[]): [number, number][] {
  const fm = markdown.match(FRONTMATTER_BLOCK)?.[0] || "";
  const offset = fm ? fm.split("\n").length - 1 : 0;
  const body = markdown.split("\n").slice(offset).map(squash);
  const out: [number, number][] = [];
  for (const u of uncited) {
    const want = squash(u.excerpt || "").slice(0, 40);
    const at = (shift: number) =>
      body.slice(u.start_line - 1 - shift, u.end_line - shift).join(" ");
    if (!want || at(offset).includes(want))
      out.push([u.start_line - offset, u.end_line - offset]);
    else if (at(0).includes(want)) out.push([u.start_line, u.end_line]);
    else {
      const i = body.findIndex((l) => l && l.includes(want.slice(0, 24)));
      if (i >= 0) out.push([i + 1, i + 1 + (u.end_line - u.start_line)]);
    }
  }
  return out;
}

function Reader({
  markdown,
  cid,
  prefix,
  onOpenPage,
  highlight = [],
  crossLinks = [],
  onOpenCross,
}: {
  markdown: string;
  cid: string;
  prefix: string;
  onOpenPage: (cid: string) => void;
  crossLinks?: CrossLink[];
  onOpenCross?: (projectId: string, cid: string) => void;
  // Lines of the rendered body whose blocks are marked as lacking evidence.
  highlight?: [number, number][];
}) {
  const body = markdown.replace(FRONTMATTER_BLOCK, "");
  // Blocks whose source lines overlap a highlighted range are marked.
  const marked = (Tag: any) =>
    function Block({ node, className, ...props }: any) {
      const start = node?.position?.start.line ?? 0;
      const end = node?.position?.end.line ?? 0;
      const hit = highlight.some(([a, b]) => start <= b && end >= a);
      return (
        <Tag
          {...props}
          className={
            [className, hit ? "uncited-block" : ""].filter(Boolean).join(" ") ||
            undefined
          }
        />
      );
    };
  const highlightKey = JSON.stringify(highlight);
  const blocks = useMemo(
    () =>
      highlight.length
        ? Object.fromEntries(
            ["p", "li", "blockquote", "pre", "table", "h2", "h3", "h4"].map(
              (t) => [t, marked(t)],
            ),
          )
        : {},
    [highlightKey],
  );
  return (
    <div className="prose">
      <Markdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        urlTransform={keepMaceLinks}
        components={{
          ...blocks,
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
            if (href.startsWith("mace://")) {
              const link = crossLinks.find((l) => l.href === href);
              if (link?.state === "linked" && onOpenCross)
                return (
                  <a
                    href={href}
                    className="cross-link"
                    onClick={(e) => {
                      e.preventDefault();
                      onOpenCross(link.project_id!, link.concept_id!);
                    }}
                  >
                    {children}
                    <span className="project-chip">{link.project_name}</span>
                  </a>
                );
              return (
                <span className="cross-link outside">
                  {children}{" "}
                  <small>
                    (
                    {link?.state === "unknown"
                      ? "outside this bundle"
                      : "outside this project"}
                    )
                  </small>
                </span>
              );
            }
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
                    onOpenPage(decodeURIComponent(resolved.slice(1, -3)));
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

// A button that opens the file chooser: reachable by keyboard and visibly disabled.
function FilePicker({
  children,
  className = "",
  accept,
  multiple = false,
  disabled = false,
  title,
  onFiles,
}: {
  children: React.ReactNode;
  className?: string;
  accept?: string;
  multiple?: boolean;
  disabled?: boolean;
  title?: string;
  onFiles: (files: File[]) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <button
        type="button"
        className={className}
        disabled={disabled}
        title={title}
        onClick={() => input.current?.click()}
      >
        {children}
      </button>
      <input
        ref={input}
        type="file"
        accept={accept}
        multiple={multiple}
        hidden
        tabIndex={-1}
        disabled={disabled}
        onChange={(e) => {
          const files = Array.from(e.target.files || []);
          e.target.value = "";
          if (files.length) onFiles(files);
        }}
      />
    </>
  );
}

// A modal dialog with the shared keyboard behaviour (focus, Tab trap, Escape).
function Dialog({
  labelledBy,
  className = "modal",
  onClose,
  children,
}: {
  labelledBy: string;
  className?: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  const ref = useDialog<HTMLElement>(onClose);
  return (
    <div className="modal-backdrop">
      <section
        className={className}
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy}
      >
        {children}
      </section>
    </div>
  );
}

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
  const [theme, setTheme] = useState<Theme>(savedTheme);
  const [query, setQuery] = useState("");
  const searchBox = useRef<HTMLInputElement>(null);
  const [filterType, setFilterType] = useState("");
  const [filterTags, setFilterTags] = useState<string[]>([]);
  const [tagStats, setTagStats] = useState<TagStats>({ tags: [], types: [] });
  const [tagsOpen, setTagsOpen] = useState(false);
  // The folder a page's evidence banner sent the owner to fix in Wiki health.
  const [healthFocus, setHealthFocus] = useState<string | null>(null);
  const [filterSupport, setFilterSupport] = useState("");
  const [showUncited, setShowUncited] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [serviceVersion, setServiceVersion] = useState("");
  const [filterStatus, setFilterStatus] = useState("");
  const [results, setResults] = useState<any[] | null>(null);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [originalDraft, setOriginalDraft] = useState("");
  const [conceptId, setConceptId] = useState("");
  const [creating, setCreating] = useState(false);
  const [preview, setPreview] = useState(false);
  const [conflict, setConflict] = useState<Page | null>(null);
  const [modal, setModal] = useState<
    "create" | "rename" | "move" | "deprecate" | null
  >(null);
  const [outdatedReason, setOutdatedReason] = useState("");
  const [replacedBy, setReplacedBy] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [jobs, setJobs] = useState<any[]>([]);
  const [urls, setUrls] = useState("");
  const [text, setText] = useState("");
  const [sourceTitle, setSourceTitle] = useState("");
  const [sources, setSources] = useState<any[]>([]);
  const [sourceFilter, setSourceFilter] = useState<"captured" | "page">(
    "captured",
  );
  const [review, setReview] = useState<any | null>(null);
  const [graphScope, setGraphScope] = useState<"project" | "workspace">(
    "project",
  );
  const [diagnostics, setDiagnostics] = useState<any[]>([]);
  const [settings, setSettings] = useState<any | null>(null);
  const [apiKey, setApiKey] = useState("");
  const [localModels, setLocalModels] = useState<string[]>([]);
  const [oauthRequestId, setOauthRequestId] = useState(() =>
    new URLSearchParams(location.search).get("oauth_request"),
  );
  const [oauthRequest, setOauthRequest] = useState<any | null>(null);
  const [vaultRequestId] = useState(() =>
    new URLSearchParams(location.search).get("vault_request"),
  );
  const [oauthCaps, setOauthCaps] = useState<Capability[]>([]);
  // null: every project. A list: only those projects.
  const [oauthScope, setOauthScope] = useState<string[] | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const dirty = editing && draft !== originalDraft;
  const activeProject = useRef<string | null>(null);
  const pageRequest = useRef(0);
  const prefix = project ? "/projects/" + project.id : "";
  // The evidence banner's Find evidence: its button, and its estimate below the banner's heading.
  const pageEvidence = usePageEvidence({
    prefix,
    conceptId: page?.concept_id || "",
    disabled: busy || !!project?.archived,
    readOnly: !!project?.archived,
    onStarted: async (message) => {
      setJobs(await allItems(prefix + "/jobs"));
      setNotice(message);
    },
    onError: setError,
  });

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
  async function refreshProjects() {
    const list = (await allItems("/projects")) as Project[];
    setProjects(list);
    return list;
  }
  async function refreshProject(id = project?.id) {
    if (!id) return;
    const [p, list, diagnostic, stats] = await Promise.all([
      api<Project>("/projects/" + id),
      allItems("/projects/" + id + "/pages"),
      api("/projects/" + id + "/diagnostics"),
      api<TagStats>("/projects/" + id + "/tags"),
    ]);
    if (activeProject.current === id) {
      setProject(p);
      setPages(list);
      setDiagnostics(diagnostic.items);
      setTagStats(stats);
    }
    await refreshProjects();
  }
  // The wiki lists knowledge pages only: sources live in the Source library.
  const wikiPages = pages.filter((p) => isWikiPage(p.concept_id));
  const hasEvidence = wikiPages.some((p) => p.support);
  const visiblePages = wikiPages.filter(
    (p) =>
      (!filterType || p.type === filterType) &&
      filterTags.every((t) => p.tags.includes(t)) &&
      (!filterStatus || p.verification === filterStatus) &&
      (!filterSupport || p.support === filterSupport),
  );
  // Filter counts follow the wiki's own pages, not sources or the log.
  const wikiStats: TagStats = (() => {
    const count = (names: string[]) => {
      const m = new Map<string, number>();
      for (const n of names) m.set(n, (m.get(n) || 0) + 1);
      return [...m]
        .map(([name, count]) => ({ name, count }))
        .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
    };
    return {
      tags: count(wikiPages.flatMap((p) => p.tags || [])),
      types: count(wikiPages.map((p) => p.type).filter(Boolean)),
    };
  })();
  // "/" jumps to search from anywhere outside a text field.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      if (
        e.key !== "/" ||
        e.metaKey ||
        e.ctrlKey ||
        target.closest("input, textarea, select, [contenteditable=true]") ||
        dialogOpen()
      )
        return;
      if (!searchBox.current) return;
      e.preventDefault();
      searchBox.current.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);
  async function loadPage(id: string, pid = project?.id) {
    if (!pid) return;
    const request = ++pageRequest.current;
    const loaded = await api<Page>(
      "/projects/" + pid + "/page?concept_id=" + encodeURIComponent(id),
    );
    if (activeProject.current !== pid || request !== pageRequest.current)
      return;
    setPage(loaded);
    setShowUncited(false);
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
  // Switch screens; callers that already asked canLeave() use this directly.
  function go(next: View) {
    setEditing(false);
    setView(next);
    setError("");
    setNotice("");
  }
  function navigate(next: View) {
    if (canLeave()) go(next);
  }
  function openLinked(cid: string) {
    if (canLeave()) void run(() => loadPage(cid));
  }
  // A page of another project, from a mace:// link, a connection, or the workspace graph.
  function openCross(projectId: string, cid: string) {
    if (projectId === project?.id) return openLinked(cid);
    const target = projects.find((p) => p.id === projectId);
    if (!target) {
      setNotice("That project is no longer available.");
      return;
    }
    if (canLeave())
      void run(() => openProject(target, { view: "wiki", pageId: cid }));
  }
  async function selectProject(p: Project) {
    if (canLeave()) await openProject(p);
  }
  async function openProject(p: Project, target: Route = { view: "wiki" }) {
    activeProject.current = p.id;
    setProject(p);
    setPage(null);
    setPages([]);
    setJobs([]);
    setSources([]);
    setQuery("");
    setResults(null);
    setFilterType("");
    setFilterTags([]);
    setFilterStatus("");
    setTagStats({ tags: [], types: [] });
    setEditing(false);
    setView("wiki");
    setReview(null);
    await refreshProject(p.id);
    if (target.pageId) {
      try {
        await loadPage(target.pageId, p.id);
      } catch {
        setNotice(`The page ${target.pageId} is not in this project any more.`);
        await loadPage("index", p.id);
      }
    } else await loadPage("index", p.id);
    if (target.view !== "wiki") setView(target.view);
  }
  // Opens what an address names: on startup, and when the back or forward button changes it.
  async function openRoute(route: Route, list = projects) {
    await openRouteView(route, list);
    // What the address adds to the screen: the open review and the graph's scope.
    setGraphScope(route.graphScope === "workspace" ? "workspace" : "project");
    if (route.jobId && route.projectId) {
      if (review?.job_id !== route.jobId)
        try {
          setReview(
            await api(
              "/projects/" +
                route.projectId +
                "/jobs/" +
                route.jobId +
                "/review",
            ),
          );
        } catch {
          setReview(null);
          setNotice("That review is no longer waiting.");
        }
    } else setReview(null);
  }
  async function openRouteView(route: Route, list = projects) {
    if (!route.projectId) {
      setEditing(false);
      setView(route.view);
      return;
    }
    let target = list.find((p) => p.id === route.projectId);
    // A project made since the list was loaded (by an agent, or in another tab): look again.
    if (!target)
      target = (await refreshProjects().catch(() => list)).find(
        (p) => p.id === route.projectId,
      );
    if (!target) {
      setView("projects");
      setNotice("That project is no longer available.");
      return;
    }
    if (target.id !== project?.id) return openProject(target, route);
    setEditing(false);
    if (
      route.view === "wiki" &&
      route.pageId &&
      route.pageId !== page?.concept_id
    )
      await loadPage(route.pageId, target.id);
    else setView(route.view);
  }
  const routed = useRef(false);
  // An open review shows over any screen; its address is the review's, so a reload reopens it.
  const currentHash = formatRoute({
    view: review && project ? "reviews" : view,
    projectId: project?.id,
    pageId: creating ? undefined : page?.concept_id,
    jobId: review && project ? review.job_id : undefined,
    graphScope: graphScope === "workspace" ? "workspace" : undefined,
  });
  // While the app opens an address, its in-between screens (a project's wiki on the way
  // to its graph, say) write nothing: the address stays the one being opened, so a reload
  // or a copied link mid-way still leads there. Once it is open, the address is set to
  // what the screen shows, in the same history entry.
  const following = useRef(false);
  // Each opening has a number, so the end of an earlier one cannot end a later one.
  const followSeq = useRef(0);
  const [settled, setSettled] = useState(0);
  // An address the owner went to while an action ran: opened once the action ends.
  const pendingHash = useRef<string | null>(null);
  function startFollowing() {
    following.current = true;
    return ++followSeq.current;
  }
  async function follow(hash: string) {
    const seq = startFollowing();
    try {
      await run(() => openRoute(parseRoute(hash)));
    } finally {
      // A state change, so the address is written after the screen it opened renders.
      setSettled(seq);
    }
  }
  useEffect(() => {
    if (!settled || settled !== followSeq.current) return;
    following.current = false;
    if (!pendingHash.current && location.hash !== currentHash)
      history.replaceState(null, "", currentHash);
  }, [settled]);
  useEffect(() => {
    // Each screen, project, page, or review the user opens becomes a browser history entry.
    if (
      !routed.current ||
      following.current ||
      pendingHash.current ||
      location.hash === currentHash
    )
      return;
    history.pushState(null, "", currentHash);
  }, [currentHash]);
  useEffect(() => {
    function changed() {
      if (location.hash === currentHash) return;
      if (busy) {
        // Not lost: opened when the running action ends.
        pendingHash.current = location.hash;
        return;
      }
      if (!canLeave()) {
        history.pushState(null, "", currentHash);
        return;
      }
      void follow(location.hash);
    }
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  });
  useEffect(() => {
    const hash = pendingHash.current;
    if (busy || !hash) return;
    pendingHash.current = null;
    if (hash === location.hash && hash !== currentHash) void follow(hash);
    else if (location.hash !== currentHash)
      history.replaceState(null, "", currentHash);
  }, [busy]);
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
        const list = await refreshProjects();
        setLimits(await api("/limits"));
        if (!routed.current) {
          const seq = startFollowing();
          try {
            await openRoute(parseRoute(location.hash), list);
          } finally {
            routed.current = true;
            setSettled(seq);
          }
        }
      });
  }, [connected, oauthRequestId, vaultRequestId]);
  // Agents get no approval link, so the workspace itself must show what waits.
  const { activity, waiting } = useActivity(
    !!connected && !oauthRequestId && !vaultRequestId,
  );
  // A file dropped outside a drop zone would otherwise open in the tab and leave MACE.
  useEffect(() => {
    const block = (e: DragEvent) => {
      if (e.dataTransfer?.types.includes("Files")) e.preventDefault();
    };
    window.addEventListener("dragover", block);
    window.addEventListener("drop", block);
    return () => {
      window.removeEventListener("dragover", block);
      window.removeEventListener("drop", block);
    };
  }, []);
  // Proposals waiting for review, per project: badges on the cards, the picker and the nav.
  const reviewsByProject: Record<string, number> = {};
  for (const r of waiting?.reviews || [])
    reviewsByProject[r.project_id] = (reviewsByProject[r.project_id] || 0) + 1;
  // Proposed connections are reviewed on the same screen.
  for (const c of waiting?.connection_reviews || [])
    reviewsByProject[c.project_id] =
      (reviewsByProject[c.project_id] || 0) + c.count;
  const projectReviews = (project && reviewsByProject[project.id]) || 0;
  const otherReviews = Object.entries(reviewsByProject)
    .filter(([id]) => id !== project?.id)
    .reduce((n, [, c]) => n + c, 0);
  const allReviews = Object.values(reviewsByProject).reduce((a, b) => a + b, 0);
  const reviewLabel = (n: number) =>
    n === 1
      ? "1 proposal waiting for review"
      : n + " proposals waiting for review";
  const vaultPending = waiting?.counts.vault_requests ?? 0;
  // New waiting items get their own toast, so they never replace a result message.
  const [alert, setAlert] = useState("");
  useWaitingAlerts(waiting, setAlert);
  useEffect(() => {
    if (!alert) return;
    const t = setTimeout(() => setAlert(""), 6000);
    return () => clearTimeout(t);
  }, [alert]);
  // Pages of this project that a running job is changing.
  const updating = new Set(
    (activity?.items || [])
      .filter((j) => j.project_id === project?.id && j.state !== "needs_review")
      .flatMap((j) => j.pages || []),
  );
  // When a job of the open project leaves the active list (published, in review, failed or
  // cancelled), refresh the project's pages once; stage changes alone don't need it.
  const activeIds = (activity?.items || [])
    .filter((j) => j.project_id === project?.id)
    .map((j) => j.job_id);
  const lastActive = useRef<{ pid?: string; ids: string[] }>({ ids: [] });
  const refreshTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => {
    const before = lastActive.current;
    lastActive.current = { pid: project?.id, ids: activeIds };
    if (!project || before.pid !== project.id) return;
    if (!before.ids.some((id) => !activeIds.includes(id))) return;
    clearTimeout(refreshTimer.current);
    refreshTimer.current = setTimeout(
      () => void refreshProject().catch(() => {}),
      400,
    );
  }, [activeIds.join(), project?.id]);
  useEffect(() => () => clearTimeout(refreshTimer.current), []);
  // Find connections runs across projects: its controls are on All projects.
  function openConnections() {
    navigate("projects");
  }
  async function openFromBell(
    projectId: string,
    then: (pid: string) => Promise<void> = async () => {},
    target: Route = { view: "ingest" } as Route,
  ) {
    const p = projects.find((x) => x.id === projectId);
    if (!p) return setError("That project is no longer available.");
    if (!canLeave()) return;
    if (project?.id !== projectId) await openProject(p, target);
    else go(target.view);
    await then(projectId);
  }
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
  const jobsUnfinished =
    (view === "ingest" || view === "health" || view === "reviews") &&
    jobs.some(
      (j) =>
        !["completed", "failed", "cancelled", "needs_review"].includes(j.state),
    );
  useEffect(() => {
    if (!project) return;
    let cancelled = false;
    const pid = project.id;
    async function update() {
      try {
        if (view === "ingest" || view === "health" || view === "reviews") {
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
    // The lists follow the activity poll, whose version changes when a job moves. A job
    // can finish between two activity polls, so the job list also polls while one of its
    // jobs is unfinished. Hidden tabs don't poll.
    void update();
    const timer = jobsUnfinished
      ? setInterval(() => {
          if (!document.hidden) void update();
        }, 2000)
      : undefined;
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [view, project?.id, activity?.version, jobsUnfinished]);
  useEffect(() => {
    if (!connected) return;
    api<{ version?: string }>("/health")
      .then((h) => setServiceVersion(h.version || ""))
      .catch(() => {});
  }, [connected]);
  // Result messages fade like alerts; errors stay until dismissed.
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(
      () => setNotice(""),
      notice.length > 120 ? 10000 : 6000,
    );
    return () => clearTimeout(t);
  }, [notice]);
  useEffect(() => {
    if (view === "settings")
      void run(async () => {
        setSettings(await api("/settings"));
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
          filterTags.map((t) => "&tags=" + encodeURIComponent(t)).join("") +
          (filterStatus ? "&verification=" + filterStatus : "") +
          (filterSupport ? "&support=" + filterSupport : ""),
      )
        .then((r) => {
          if (!cancelled)
            setResults(
              r.filter(
                (p: any) =>
                  isWikiPage(p.concept_id) &&
                  (!filterSupport || !p.support || p.support === filterSupport),
              ),
            );
        })
        .catch((e) => {
          if (!cancelled) setError(e.message);
        });
    }, 200);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [
    query,
    project?.id,
    filterType,
    filterTags.join(","),
    filterStatus,
    filterSupport,
  ]);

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
              <p className="unverified-note">
                Client name supplied by the agent — unverified. Check its client
                ID and callback before approving.
              </p>
              <label>
                Client ID
                <code className="endpoint">{oauthRequest.client_id}</code>
              </label>
              <label>
                Return to
                <code className="endpoint">{oauthRequest.redirect_uri}</code>
              </label>
              <CapabilityPicker
                value={oauthCaps}
                onChange={setOauthCaps}
                allowed={[
                  ...(oauthRequest.requested_scopes.includes("mace:write")
                    ? (["ingest", "pages", "messages"] as Capability[])
                    : []),
                  ...(oauthRequest.requested_scopes.includes("mace:vault")
                    ? (["vault"] as Capability[])
                    : []),
                ]}
              />
              <ProjectScope
                label="Project access"
                projects={projects}
                value={oauthScope}
                onChange={setOauthScope}
              />
              <p>
                {capabilitySummary(oauthCaps)}. Page changes wait for your
                review in Reviews.
              </p>
              <p className="muted small">
                You can change the projects or revoke access in Settings &
                agents. This does not grant access to API keys or
                administration.
              </p>
              <div className="actions consent-actions">
                {[false, true].map((allow) => (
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
                                capabilities: oauthCaps,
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
            className="link-button back-link"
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
            className="brand-logo on-light"
            src="/assets-ui/brand/mace-logo.svg"
            alt=""
            width="164"
            height="41"
          />
          <img
            className="brand-logo on-dark"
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
          {allReviews > 0 && (
            <span
              className="nav-dot"
              role="img"
              aria-label={reviewLabel(allReviews) + " across projects"}
              title={reviewLabel(allReviews) + " across projects"}
            />
          )}
          <span className="nav-count">{projects.length}</span>
        </button>
        <div className="nav-heading">WORKSPACE</div>
        <Combobox
          className="project-switcher"
          label="Active project"
          value={project?.id || ""}
          placeholder="Select a project"
          searchPlaceholder="Find a project…"
          searchable={projects.length > 4}
          disabled={busy}
          options={projects.map((p) => ({
            value: p.id,
            label: p.name,
            description: p.archived ? "Archived" : undefined,
            badge: reviewsByProject[p.id] || 0,
            badgeLabel: reviewLabel(reviewsByProject[p.id] || 0),
            leading: (
              <span className="project-initial" aria-hidden="true">
                {p.name.trim().charAt(0).toUpperCase() || "?"}
              </span>
            ),
          }))}
          onChange={(id) => {
            const p = projects.find((p) => p.id === id);
            if (p) void run(() => selectProject(p));
          }}
          triggerExtra={
            otherReviews > 0 ? (
              <span
                className="nav-dot"
                role="img"
                aria-label={reviewLabel(otherReviews) + " in other projects"}
                title={reviewLabel(otherReviews) + " in other projects"}
              />
            ) : undefined
          }
          actions={[
            {
              label: "All projects",
              icon: <Folder size={15} strokeWidth={1.75} />,
              run: () => navigate("projects"),
            },
          ]}
        />
        {(
          ["wiki", "graph", "reviews", "ingest", "sources", "health"] as View[]
        ).map((v, i) => (
          <button
            key={v}
            disabled={!project || busy}
            className={"nav-item " + (view === v ? "active" : "")}
            onClick={() => {
              if (v === "health") setHealthFocus(null);
              navigate(v);
            }}
          >
            {
              [
                <BookOpen size={18} />,
                <Network size={18} />,
                <Inbox size={18} />,
                <Upload size={18} />,
                <Database size={18} />,
                <HeartPulse size={18} />,
              ][i]
            }
            {
              [
                "Knowledge wiki",
                "Graph",
                "Reviews",
                "Add knowledge",
                "Source library",
                "Wiki health",
              ][i]
            }
            {v === "reviews" && projectReviews > 0 && (
              <span
                className="nav-count pending"
                aria-label={projectReviews + " proposals waiting for review"}
              >
                {projectReviews}
              </span>
            )}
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
            <span className="status-dot" /> Local service
            {serviceVersion && (
              <span className="service-version">v{serviceVersion}</span>
            )}
          </div>
        </div>
      </aside>
      <main className="main">
        <header className="topbar">
          <div className="breadcrumb">
            <button
              className="crumb"
              title="Back to the project list"
              disabled={busy}
              onClick={() => navigate("projects")}
            >
              Workspace
            </button>{" "}
            <ChevronRight size={14} />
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
            <ActivityStatus
              activity={activity}
              onOpenJob={(pid) => void run(() => openFromBell(pid))}
              onOpenConnections={openConnections}
            />
            <NotificationBell
              waiting={waiting}
              onReview={(pid, jid) =>
                void run(() =>
                  openFromBell(
                    pid,
                    async (id) =>
                      setReview(
                        await api(
                          "/projects/" + id + "/jobs/" + jid + "/review",
                        ),
                      ),
                    { view: "reviews" } as Route,
                  ),
                )
              }
              onVault={() => navigate("vault")}
              onFailed={(pid) => void run(() => openFromBell(pid))}
              onConnections={(pid) =>
                void run(() =>
                  openFromBell(pid, async () => {}, {
                    view: "reviews",
                  } as Route),
                )
              }
              onOpenConnections={openConnections}
              onDismiss={async (pid, jid) => {
                try {
                  await api(
                    "/projects/" + pid + "/jobs/" + jid + "/dismiss",
                    "POST",
                  );
                } catch (e) {
                  setError((e as Error).message);
                  throw e;
                }
              }}
            />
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
        {alert && !review && (
          <div
            className={
              "banner success alert-toast" + (notice ? " stacked" : "")
            }
            aria-live="polite"
          >
            <Bell size={16} />
            {alert}
            <button aria-label="Dismiss alert" onClick={() => setAlert("")}>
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
                disabled={busy}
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
              <FilePicker
                className="subtle"
                accept=".zip"
                disabled={busy}
                onFiles={([file]) =>
                  void run(async () => {
                    const form = new FormData();
                    form.append("file", file);
                    const result = await api("/import", "POST", form);
                    await refreshProjects();
                    await selectProject(result.project);
                    setNotice("Imported. " + result.warnings.join(" "));
                  })
                }
              >
                <Upload size={15} /> Import bundle
              </FilePicker>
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
                  disabled={busy}
                  onClick={() => {
                    setName("");
                    setDescription("");
                    setModal("create");
                  }}
                >
                  <Plus size={16} /> Create your first project
                </button>
                <p className="small muted">
                  Write and browse locally. Connect OpenAI, Claude, or a local
                  model when you're ready to synthesize sources.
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
                          <Folder size={18} />
                        </span>
                        {reviewsByProject[p.id] ? (
                          <span
                            className="card-pending"
                            aria-label={reviewLabel(reviewsByProject[p.id])}
                          >
                            <Inbox size={14} aria-hidden="true" />
                            {reviewsByProject[p.id]} to review
                          </span>
                        ) : (
                          <ArrowUpRight size={18} />
                        )}
                      </div>
                      <h2>
                        {p.name}{" "}
                        {p.archived && <span className="pill">Archived</span>}
                      </h2>
                      <p
                        className="card-description"
                        title={p.description || undefined}
                      >
                        {p.description ||
                          "A shared knowledge base for this project."}
                      </p>
                      <div className="card-counts">
                        <span>
                          <FileText size={14} />
                          {p.page_count} {p.page_count === 1 ? "page" : "pages"}
                        </span>
                        <span>
                          <Database size={14} />
                          {p.source_count}{" "}
                          {p.source_count === 1 ? "source" : "sources"}
                        </span>
                      </div>
                      <footer>Updated {fmtDate(p.updated_at)}</footer>
                    </button>
                  </article>
                ))}
              </div>
            )}
            <WorkspaceConnections
              version={activity?.version}
              onOpenProjectReviews={(pid) =>
                void run(() =>
                  openFromBell(pid, async () => {}, {
                    view: "reviews",
                  } as Route),
                )
              }
              onError={setError}
            />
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
                  ref={searchBox}
                  aria-label="Search knowledge"
                  aria-keyshortcuts="/"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  onKeyDown={(e) => {
                    const first = results?.[0];
                    if (e.key === "Enter" && first && canLeave()) {
                      e.preventDefault();
                      void run(() => loadPage(first.concept_id));
                    } else if (e.key === "ArrowDown") {
                      e.preventDefault();
                      document
                        .querySelector<HTMLElement>(
                          '.page-tree nav [data-index="0"]',
                        )
                        ?.focus();
                    } else if (e.key === "Escape") {
                      setQuery("");
                    }
                  }}
                  placeholder="Search this project…"
                />
                <kbd aria-hidden="true">/</kbd>
              </label>
              <TagFilters
                stats={wikiStats}
                type={filterType}
                tags={filterTags}
                onType={setFilterType}
                onTags={setFilterTags}
                status={filterStatus}
                onStatus={setFilterStatus}
                support={filterSupport}
                onSupport={
                  hasEvidence || filterSupport ? setFilterSupport : undefined
                }
              />
              <p className="tree-label">
                {query.trim() ? "SEARCH RESULTS" : "PAGES"}{" "}
                <span>{(results || visiblePages).length}</span>
              </p>
              {/* The generated index is hidden from the tree with the other system pages,
                  so it gets its own entry: the one map of the whole project. */}
              {!results && pages.some((x) => x.concept_id === "index") && (
                <button
                  className={
                    "pinned-index" +
                    (!creating && page?.concept_id === "index" ? " active" : "")
                  }
                  aria-current={
                    !creating && page?.concept_id === "index"
                      ? "page"
                      : undefined
                  }
                  onClick={() => {
                    if (canLeave()) void run(() => loadPage("index"));
                  }}
                >
                  <ListTree size={15} aria-hidden="true" /> Knowledge index
                </button>
              )}
              <PageList
                key={project.id}
                projectId={project.id}
                onLeaveTop={() => searchBox.current?.focus()}
                pages={visiblePages}
                results={results}
                query={query}
                selectedId={creating ? undefined : page?.concept_id}
                updating={updating}
                onOpen={(cid) => {
                  if (canLeave()) void run(() => loadPage(cid));
                }}
              />
              <div className="tree-footer">
                <button
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await api(prefix + "/rescan", "POST");
                      await refreshProject();
                      setNotice("Files rescanned.");
                    })
                  }
                >
                  <RefreshCw size={13} aria-hidden="true" /> Rescan files
                </button>
                <button disabled={busy} onClick={() => setTagsOpen(true)}>
                  <Hash size={13} aria-hidden="true" /> Tags
                </button>
                <button
                  disabled={busy}
                  onClick={() => {
                    setName(project.name);
                    setDescription(project.description);
                    setModal("rename");
                  }}
                >
                  <Settings2 size={13} aria-hidden="true" /> Manage project
                </button>
                <a href={"/api" + prefix + "/export?full=true"}>
                  <Download size={13} aria-hidden="true" /> Export project
                </a>
                <a href={"/api" + prefix + "/export"}>
                  <Package size={13} aria-hidden="true" /> Export OKF bundle
                </a>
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
                  <TagField
                    tags={readTags(draft)}
                    known={tagStats.tags}
                    disabled={project.archived}
                    onChange={(tags) => setDraft(writeTags(draft, tags))}
                  />
                  {preview ? (
                    <Reader
                      markdown={draft}
                      cid={(creating ? conceptId : page?.concept_id) || "index"}
                      prefix={prefix}
                      onOpenPage={openLinked}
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
                    <div
                      className="breadcrumb page-path"
                      title={page.concept_id + ".md"}
                    >
                      <FileText size={15} aria-hidden="true" />
                      <span>{page.concept_id}.md</span>
                    </div>
                    <div className="actions">
                      {!page.read_only && (
                        <>
                          <button
                            disabled={busy}
                            onClick={() => setHistoryOpen(true)}
                          >
                            <History size={15} /> History
                          </button>
                          {(page.verification !== "verified" ||
                            page.verification_asserted) && (
                            <button
                              disabled={busy || project.archived}
                              title="Confirm that you checked this version of the page"
                              onClick={() =>
                                void run(async () => {
                                  setPage(
                                    await api(
                                      prefix + "/verification",
                                      "POST",
                                      {
                                        concept_id: page.concept_id,
                                        expected_revision: page.revision,
                                      },
                                    ),
                                  );
                                  await refreshProject();
                                  setNotice("Marked as verified.");
                                })
                              }
                            >
                              <ShieldCheck size={15} /> Mark as verified
                            </button>
                          )}
                          <button
                            className="primary"
                            disabled={busy || project.archived}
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
                          <MoreMenu
                            label="More page actions"
                            disabled={busy || project.archived}
                            items={[
                              ...(page.concept_id.startsWith("concepts/") &&
                              page.sources?.length > 0
                                ? [
                                    {
                                      label: "Refresh from sources",
                                      icon: (
                                        <RefreshCw
                                          size={15}
                                          aria-hidden="true"
                                        />
                                      ),
                                      hint: "Rewrite this page from all the sources it cites, in one model call. Other pages are left alone.",
                                      run: () =>
                                        void run(async () => {
                                          await api(
                                            prefix + "/pages/refresh",
                                            "POST",
                                            { concept_id: page.concept_id },
                                          );
                                          setJobs(
                                            await allItems(prefix + "/jobs"),
                                          );
                                          setNotice(
                                            "Refreshing this page from its sources. You'll see the result in Ingestion activity.",
                                          );
                                        }),
                                    },
                                  ]
                                : []),
                              {
                                label: page.protected
                                  ? "Allow automatic edits"
                                  : "Protect page",
                                icon: page.protected ? (
                                  <LockKeyholeOpen
                                    size={15}
                                    aria-hidden="true"
                                  />
                                ) : (
                                  <LockKeyhole size={15} aria-hidden="true" />
                                ),
                                hint: page.protected
                                  ? "Let synthesis update this page without waiting for your review"
                                  : "Make every automatic change to this page wait for your review",
                                run: () =>
                                  void run(async () => {
                                    setPage(
                                      await api(
                                        prefix + "/protection",
                                        "POST",
                                        {
                                          concept_id: page.concept_id,
                                          expected_revision: page.revision,
                                          protected: !page.protected,
                                        },
                                      ),
                                    );
                                    await refreshProject();
                                  }),
                              },
                              {
                                label: "Move or rename",
                                icon: (
                                  <FolderInput size={15} aria-hidden="true" />
                                ),
                                run: () => {
                                  setName(page.concept_id);
                                  setModal("move");
                                },
                              },
                              ...(page.status !== "deprecated"
                                ? [
                                    {
                                      label: "Mark as out of date",
                                      icon: (
                                        <Archive size={15} aria-hidden="true" />
                                      ),
                                      hint: "Keep the page and its history, but leave it out of search and agent context",
                                      run: () => {
                                        setOutdatedReason("");
                                        setReplacedBy("");
                                        setModal("deprecate");
                                      },
                                    },
                                  ]
                                : []),
                            ]}
                          />
                        </>
                      )}
                    </div>
                  </div>
                  <div className="document-body">
                    <div className="metadata-row">
                      <span className="pill type-pill">{page.type}</span>
                      {page.verification && !page.read_only && (
                        <span
                          className={"verify-badge " + page.verification}
                          title={
                            page.verification === "verified"
                              ? page.verification_asserted
                                ? "Verified by a hand-written entry, not by you in MACE"
                                : "You verified this version" +
                                  (page.verified_at
                                    ? " on " + fmtDate(page.verified_at)
                                    : "")
                              : page.verification === "stale"
                                ? "The page changed after it was verified"
                                : "Nobody has verified this page"
                          }
                        >
                          {page.verification === "verified"
                            ? "Verified"
                            : page.verification === "stale"
                              ? "Changed since verified"
                              : "Unverified"}
                        </span>
                      )}
                      {page.support && SUPPORT_LABEL[page.support] && (
                        <span
                          className={"evidence-badge " + page.support}
                          title={supportHint(page)}
                        >
                          {SUPPORT_LABEL[page.support]}
                        </span>
                      )}
                      {page.protected && (
                        <span className="pill">
                          <LockKeyhole size={12} /> Protected
                        </span>
                      )}
                      {page.tags.map((t) => (
                        <button
                          className="tag"
                          key={t}
                          title={"Show pages tagged " + t}
                          onClick={() =>
                            setFilterTags(
                              filterTags.includes(t)
                                ? filterTags
                                : [...filterTags, t],
                            )
                          }
                        >
                          #{t}
                        </button>
                      ))}
                    </div>
                    {page.status === "deprecated" && (
                      <section
                        className="uncited-banner outdated-banner"
                        aria-labelledby="outdated-title"
                      >
                        <div className="uncited-head">
                          <p id="outdated-title">
                            <strong>This page is out of date.</strong>{" "}
                            {page.metadata?.mace?.deprecated?.reason}
                            {page.replaced_by && (
                              <>
                                {" "}
                                Replaced by
                                <button
                                  className="link-button"
                                  onClick={() =>
                                    void loadPage(page.replaced_by!)
                                  }
                                >
                                  {pages.find(
                                    (p) => p.concept_id === page.replaced_by,
                                  )?.title ?? page.replaced_by}
                                </button>
                              </>
                            )}
                          </p>
                          {!page.read_only && (
                            <div className="actions">
                              <button
                                disabled={busy || project.archived}
                                onClick={() =>
                                  void run(async () => {
                                    setPage(
                                      await api(
                                        prefix + "/deprecation",
                                        "POST",
                                        {
                                          concept_id: page.concept_id,
                                          expected_revision: page.revision,
                                          deprecated: false,
                                        },
                                      ),
                                    );
                                    await refreshProject();
                                    setNotice("Marked as current again.");
                                  })
                                }
                              >
                                Mark as current again
                              </button>
                            </div>
                          )}
                        </div>
                      </section>
                    )}
                    {!!page.uncited?.length && (
                      <section
                        className="uncited-banner"
                        aria-labelledby="uncited-title"
                      >
                        <div className="uncited-head">
                          <p id="uncited-title">
                            <strong>
                              {page.uncited.length} paragraph
                              {page.uncited.length === 1 ? " has" : "s have"} no
                              supporting evidence
                            </strong>
                          </p>
                          <div className="actions">
                            <button
                              aria-expanded={showUncited}
                              aria-controls="uncited-list"
                              onClick={() => setShowUncited(!showUncited)}
                            >
                              {showUncited ? "Hide" : "Show"}
                            </button>
                            {!page.read_only && (
                              <>
                                <button
                                  className="link-button"
                                  disabled={busy}
                                  onClick={() => {
                                    if (!canLeave()) return;
                                    setHealthFocus(
                                      topicFolder(page.concept_id) ||
                                        "concepts",
                                    );
                                    go("health");
                                  }}
                                >
                                  <HeartPulse size={15} /> Open Wiki health
                                </button>
                                {pageEvidence.button}
                              </>
                            )}
                          </div>
                        </div>
                        {!page.read_only && pageEvidence.view}
                        {showUncited && (
                          <ol id="uncited-list" className="uncited-list">
                            {page.uncited.map((u, i) => (
                              <li key={i}>
                                <span className="mono-label">
                                  {u.start_line === u.end_line
                                    ? `Line ${u.start_line}`
                                    : `Lines ${u.start_line}–${u.end_line}`}
                                </span>
                                <span>{u.excerpt || "(no excerpt)"}</span>
                              </li>
                            ))}
                          </ol>
                        )}
                      </section>
                    )}
                    <Reader
                      markdown={page.markdown}
                      cid={page.concept_id}
                      prefix={prefix}
                      onOpenPage={openLinked}
                      crossLinks={page.cross_links}
                      onOpenCross={openCross}
                      highlight={
                        showUncited && page.uncited?.length
                          ? bodyRanges(page.markdown, page.uncited)
                          : []
                      }
                    />
                    {!page.read_only && (
                      <OtherProjects
                        projectId={project.id}
                        conceptId={page.concept_id}
                        version={page.revision}
                        onOpenCross={openCross}
                      />
                    )}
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
                            cid={page.concept_id}
                            prefix={prefix}
                            onOpenPage={openLinked}
                          />
                        ))}
                      </div>
                    )}
                    {page.backlinks.some(isWikiPage) && (
                      <div className="backlinks">
                        <h3>Linked from</h3>
                        {page.backlinks.filter(isWikiPage).map((id) => (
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
            </div>
            <div className="privacy-note">
              <ShieldCheck size={18} />
              <span>
                Ingestion sends extracted source content and relevant project
                excerpts to the synthesis provider chosen in Settings. Browsing
                and manual editing stay local.
              </span>
            </div>
            <details className="panel connection-guide">
              <summary>
                Ingestion guide: sources, browser and MCP workflows
              </summary>
              <div className="document-body prose">
                <Markdown remarkPlugins={[remarkGfm]} urlTransform={guideLinks}>
                  {ingestionGuide}
                </Markdown>
              </div>
            </details>
            <div className="intake-grid">
              <section
                className={
                  "panel intake-card dropzone" + (dragging ? " over" : "")
                }
                aria-labelledby="intake-files-title"
                // Every browser needs both cancelled to accept a drop (Safari checks dragenter),
                // and "copy" shows the plus cursor instead of a refusal.
                onDragEnter={(e) => {
                  if (!e.dataTransfer.types.includes("Files")) return;
                  e.preventDefault();
                  e.dataTransfer.dropEffect = "copy";
                  setDragging(true);
                }}
                onDragOver={(e) => {
                  if (!e.dataTransfer.types.includes("Files")) return;
                  e.preventDefault();
                  e.dataTransfer.dropEffect = "copy";
                  setDragging(true);
                }}
                onDragLeave={(e) => {
                  if (!e.currentTarget.contains(e.relatedTarget as Node))
                    setDragging(false);
                }}
                onDrop={(e) => {
                  e.preventDefault();
                  setDragging(false);
                  if (project.archived)
                    setError(
                      "This project is archived and read-only. Unarchive it in Manage project to add sources.",
                    );
                  else if (busy)
                    setError("Wait for the current action to finish.");
                  else if (e.dataTransfer.files.length) {
                    const files = Array.from(e.dataTransfer.files);
                    setNotice(
                      files.length === 1
                        ? "Uploading " + files[0].name + "…"
                        : "Uploading " + files.length + " files…",
                    );
                    void run(() => uploadFiles(files));
                  } else
                    setError(
                      "Nothing to add: drop files from your computer, or paste text below.",
                    );
                }}
              >
                <div className="intake-head">
                  <span className="intake-icon" aria-hidden="true">
                    <Upload size={18} strokeWidth={1.75} />
                  </span>
                  <div>
                    <h2 id="intake-files-title">Drop in your documents</h2>
                    <p>PDF, Office, text, HTML, EPUB, and document images.</p>
                  </div>
                </div>
                <div className="intake-body">
                  <span className="mono-label">Files</span>
                  <div className="drop-target">
                    <span>{dragging ? "Drop to add" : "Drag files here"}</span>
                    <small>
                      {limits.max_input_mib} MiB per file · {limits.batch_items}{" "}
                      per batch
                    </small>
                  </div>
                </div>
                <div className="intake-foot">
                  <FilePicker
                    className="primary"
                    multiple
                    disabled={busy || project.archived}
                    onFiles={(files) => void run(() => uploadFiles(files))}
                  >
                    Choose files
                  </FilePicker>
                  <small>
                    {project.archived
                      ? "This project is archived, so it takes no sources."
                      : "Scanned images need Tesseract for OCR."}
                  </small>
                </div>
              </section>
              <form
                className="panel intake-card"
                aria-labelledby="intake-urls-title"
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
                <div className="intake-head">
                  <span className="intake-icon" aria-hidden="true">
                    <Link2 size={18} strokeWidth={1.75} />
                  </span>
                  <div>
                    <h2 id="intake-urls-title">Capture public URLs</h2>
                    <p>One web page or downloadable document per URL.</p>
                  </div>
                </div>
                <label className="intake-body">
                  <span className="mono-label">URLs, one per line</span>
                  <textarea
                    value={urls}
                    onChange={(e) => setUrls(e.target.value)}
                    placeholder={
                      "https://example.com/documentation\nhttps://example.com/guide.pdf"
                    }
                    rows={4}
                    required
                  />
                </label>
                <div className="intake-foot">
                  <button
                    className="primary"
                    disabled={busy || project.archived}
                  >
                    Add URLs <ChevronRight size={16} />
                  </button>
                  <small>
                    Each page is captured once and kept as a source.
                  </small>
                </div>
              </form>
            </div>
            <details className="panel text-intake">
              <summary>
                <span className="intake-icon" aria-hidden="true">
                  <ClipboardType size={18} strokeWidth={1.75} />
                </span>
                <span>
                  <strong>Or paste source text</strong>
                  <small>Notes, transcripts or anything without a file.</small>
                </span>
                <ChevronRight
                  size={16}
                  className="summary-chevron"
                  aria-hidden="true"
                />
              </summary>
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
                <div className="intake-foot">
                  <button
                    className="primary"
                    disabled={busy || project.archived}
                  >
                    Synthesize text
                  </button>
                </div>
              </form>
            </details>
            <div className="section-heading">
              <h2>
                Ingestion activity <span>{jobs.length}</span>
              </h2>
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
                          {j.cancel_requested &&
                          !["cancelled", "completed", "failed"].includes(
                            j.state,
                          )
                            ? "cancelling"
                            : j.state.replaceAll("_", " ")}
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
                      {j.state === "waiting" && j.waiting_reason && (
                        <p className="small muted waiting-reason">
                          <Clock3 size={13} /> {j.waiting_reason}
                        </p>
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
                        <button onClick={() => navigate("reviews")}>
                          <Inbox size={15} /> Open in Reviews
                        </button>
                      )}
                      {j.state === "completed" && (
                        <button
                          disabled={project.archived}
                          title="Ask the model again with this job's stored source and the current pages. Costs another call; a proposal that touches pages you edited waits for review."
                          onClick={() =>
                            void run(async () => {
                              await api(
                                prefix + "/jobs/" + j.id + "/resynthesize",
                                "POST",
                              );
                              setJobs(await allItems(prefix + "/jobs"));
                              setNotice("Synthesizing again.");
                            })
                          }
                        >
                          Synthesize again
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
                        "needs_review",
                      ].includes(j.state) && (
                        <button
                          disabled={
                            busy || project.archived || j.cancel_requested
                          }
                          onClick={() => {
                            if (
                              j.state === "needs_review" &&
                              !window.confirm(
                                "Discard this proposal? Its changes are not published. You can synthesize the source again later.",
                              )
                            )
                              return;
                            void run(async () => {
                              await api(
                                prefix + "/jobs/" + j.id + "/cancel",
                                "POST",
                              );
                              setJobs(await allItems(prefix + "/jobs"));
                            });
                          }}
                        >
                          {j.cancel_requested
                            ? "Cancelling…"
                            : j.state === "needs_review"
                              ? "Discard proposal"
                              : "Cancel"}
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
            {sources.some((s) => s.kind === "page") && (
              <div
                className="segmented source-filter"
                role="group"
                aria-label="Show sources"
              >
                {(
                  [
                    ["captured", "Captured sources"],
                    ["page", "Page snapshots"],
                  ] as const
                ).map(([k, label]) => (
                  <button
                    key={k}
                    aria-pressed={sourceFilter === k}
                    onClick={() => setSourceFilter(k)}
                  >
                    {label}{" "}
                    <span className="count">
                      {
                        sources.filter(
                          (s) => (s.kind === "page") === (k === "page"),
                        ).length
                      }
                    </span>
                  </button>
                ))}
              </div>
            )}
            {sourceFilter === "page" &&
              sources.some((s) => s.kind === "page") && (
                <p className="muted small source-filter-note">
                  Copies of wiki pages that Reorganise kept as evidence, so a
                  claim can be traced to the page text it came from.
                </p>
              )}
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
              sources
                .filter(
                  (s) =>
                    !sources.some((x) => x.kind === "page") ||
                    (s.kind === "page") === (sourceFilter === "page"),
                )
                .map((s) => (
                  <article className="panel source-card" key={s.source_id}>
                    <div>
                      <Database size={22} />
                      <h2>{s.title}</h2>
                    </div>
                    <p className="muted">
                      {s.kind === "page" && (
                        <span className="pill source-kind">Page snapshot</span>
                      )}{" "}
                      {s.origin ||
                        (s.kind === "page"
                          ? "A wiki page kept as evidence"
                          : "Local document or pasted text")}
                    </p>
                    <FilePicker
                      className="subtle"
                      disabled={busy || project.archived}
                      onFiles={([file]) =>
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
                        })
                      }
                    >
                      Add replacement version
                    </FilePicker>
                    <button
                      className="subtle"
                      disabled={busy || project.archived}
                      title="Ask the model again with the stored capture and the current pages. Nothing is fetched again."
                      onClick={() =>
                        void run(async () => {
                          await api(
                            prefix +
                              "/sources/" +
                              s.source_id +
                              "/resynthesize",
                            "POST",
                            {},
                          );
                          setJobs(await allItems(prefix + "/jobs"));
                          setNotice("Synthesizing this source again.");
                          setView("ingest");
                        })
                      }
                    >
                      Synthesize again
                    </button>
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

        {view === "reviews" && project && (
          <Reviews
            jobs={jobs}
            proposals={(waiting?.reviews || []).filter(
              (r) => r.project_id === project.id,
            )}
            readOnly={project.archived}
            busy={busy}
            onReview={(id) =>
              void run(async () =>
                setReview(await api(prefix + "/jobs/" + id + "/review")),
              )
            }
            onDiscard={(id) => {
              if (
                !window.confirm(
                  "Discard this proposal? Its changes are not published. You can synthesize the source again later.",
                )
              )
                return;
              void run(async () => {
                await api(prefix + "/jobs/" + id + "/cancel", "POST");
                setJobs(await allItems(prefix + "/jobs"));
              });
            }}
            onOpenPage={openLinked}
          />
        )}
        {view === "reviews" && project && (
          <ConnectionReviews
            projectId={project.id}
            readOnly={project.archived}
            version={activity?.version}
            onOpenCross={openCross}
            onChanged={setNotice}
            onError={setError}
          />
        )}
        {view === "graph" && project && (
          <Graph
            key={project.id}
            prefix={prefix}
            projectName={project.name}
            version={activity?.version}
            connected={!!project.connected}
            scope={graphScope}
            onScope={setGraphScope}
            onOpenPage={(cid, pid) =>
              pid && pid !== project.id ? openCross(pid, cid) : openLinked(cid)
            }
            onOpenHealth={() => {
              setHealthFocus(null);
              navigate("health");
            }}
          />
        )}
        {view === "health" && project && (
          <WikiHealth
            prefix={prefix}
            readOnly={project.archived}
            pages={wikiPages}
            jobs={jobs}
            hostedModels={Object.fromEntries(
              Object.entries(providers).map(([id, p]) => [id, p.models]),
            )}
            focus={healthFocus}
            version={activity?.version}
            onStarted={async (message) => {
              setJobs(await allItems(prefix + "/jobs"));
              setNotice(message);
            }}
            onError={setError}
            onOpenSettings={() => navigate("settings")}
            onOpenPage={openLinked}
            onReview={(id) =>
              void run(async () =>
                setReview(await api(prefix + "/jobs/" + id + "/review")),
              )
            }
            onAddSource={() => navigate("ingest")}
            onChanged={() => refreshProject()}
          >
            <ConnectionsHealth
              project={project}
              readOnly={project.archived}
              version={activity?.version}
              onProject={(p) => {
                setProject({ ...project, ...p });
                setProjects(
                  projects.map((q) => (q.id === p.id ? { ...q, ...p } : q)),
                );
              }}
              onOpenReviews={() => navigate("reviews")}
              onOpenWorkspace={openConnections}
              onError={setError}
            />
          </WikiHealth>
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
              <div className="field theme-field">
                <span className="field-label">Appearance</span>
                <Combobox
                  label="Appearance"
                  value={theme}
                  searchable={false}
                  options={[
                    { value: "system", label: "Match this computer" },
                    { value: "light", label: "Light" },
                    { value: "dark", label: "Dark" },
                  ]}
                  onChange={(value) => {
                    setTheme(value as Theme);
                    saveTheme(value as Theme);
                  }}
                />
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
                        ...(settings.provider === "local"
                          ? { base_url: settings.base_url }
                          : {}),
                        ...(customBudgets(settings)
                          ? {
                              input_budget: Number(settings.input_budget),
                              output_budget: Number(settings.output_budget),
                            }
                          : { automatic_budgets: true }),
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
                    <Sparkles size={20} /> Synthesis provider
                  </h2>
                  <span className="pill">
                    {settings.key_configured
                      ? "Key configured · …" + settings.key_suffix
                      : "No key configured"}
                  </span>
                </div>
                <div className="field">
                  <span className="field-label">Provider</span>
                  <Combobox
                    label="Provider"
                    value={settings.provider}
                    disabled={busy}
                    searchable={false}
                    options={(Object.keys(providers) as Provider[]).map(
                      (id) => ({
                        value: id,
                        label: providers[id].label,
                        description: providers[id].summary,
                      }),
                    )}
                    onChange={(value) => {
                      const provider = value as Provider;
                      void run(async () => {
                        // Keys and models belong to one provider: switch on the server so
                        // the key status and model list match the selection.
                        setSettings(
                          await api("/settings", "PUT", { provider }),
                        );
                        setApiKey("");
                        setLocalModels([]);
                        setNotice(
                          "Switched to " +
                            providers[provider].label +
                            ". Choose a model and save settings.",
                        );
                      });
                    }}
                  />
                </div>
                <p>
                  {providers[settings.provider as Provider].privacy} Reading,
                  search, and manual editing work without a provider.
                </p>
                {settings.environment_override && (
                  <p className="warning">
                    {settings.environment_variable} is overriding the saved key.
                  </p>
                )}
                {settings.provider === "local" && (
                  <label>
                    Server URL
                    <input
                      value={settings.base_url}
                      onChange={(e) =>
                        setSettings({ ...settings, base_url: e.target.value })
                      }
                      placeholder="http://127.0.0.1:1234/v1"
                      aria-describedby="local-server-help"
                    />
                  </label>
                )}
                {settings.provider === "local" && (
                  <p id="local-server-help" className="muted small">
                    The OpenAI-compatible address of your model server: LM
                    Studio uses http://127.0.0.1:1234/v1 and Ollama
                    http://127.0.0.1:11434/v1. Load a model there that supports
                    JSON-schema output, with a context length that fits the
                    input budget below.
                  </p>
                )}
                <label>
                  {settings.provider === "openai"
                    ? "API key"
                    : "API key (optional)"}
                  <input
                    type="password"
                    autoComplete="new-password"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder="Enter a key to set or replace it"
                  />
                </label>
                {settings.provider === "anthropic" && (
                  <p className="muted small">
                    Without a saved key, MACE uses ANTHROPIC_API_KEY or the
                    sign-in from running <code>ant auth login</code> on this
                    computer.
                  </p>
                )}
                <div className="field">
                  <span className="field-label" id="synthesis-model-label">
                    Synthesis model
                  </span>
                  {settings.provider === "local" ? (
                    <input
                      list="local-models"
                      aria-labelledby="synthesis-model-label"
                      value={settings.model}
                      onChange={(e) =>
                        setSettings({ ...settings, model: e.target.value })
                      }
                      placeholder="Model ID as the server lists it"
                      aria-describedby="synthesis-model-help"
                    />
                  ) : (
                    <Combobox
                      label="Synthesis model"
                      value={settings.model}
                      placeholder="Choose a synthesis model"
                      searchPlaceholder="Find a model…"
                      searchable
                      options={[
                        ...(settings.model &&
                        !providers[settings.provider as Provider].models.some(
                          (model) => model.id === settings.model,
                        )
                          ? [
                              {
                                value: settings.model,
                                label: settings.model,
                                description: "Saved model",
                              },
                            ]
                          : []),
                        ...providers[settings.provider as Provider].models.map(
                          (model) => ({
                            value: model.id,
                            label: model.label,
                            meta: model.id,
                          }),
                        ),
                      ]}
                      onChange={(model) => setSettings({ ...settings, model })}
                    />
                  )}
                </div>
                {settings.provider === "local" && (
                  <>
                    <datalist id="local-models">
                      {localModels.map((id) => (
                        <option key={id} value={id} />
                      ))}
                    </datalist>
                    <div className="actions">
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void run(async () => {
                            const d = await api("/settings/models");
                            setLocalModels(d.items);
                            setNotice(
                              d.items.length
                                ? d.items.length +
                                    " models found. Pick one in the model field."
                                : "The server lists no models. Load one there first.",
                            );
                          })
                        }
                      >
                        Load models from saved server
                      </button>
                    </div>
                  </>
                )}
                <p id="synthesis-model-help" className="muted small">
                  Choose a model, save settings, then test the saved connection
                  to confirm access. This selects MACE’s model for synthesis and
                  optional vault field extraction; connected agents choose their
                  own models.
                </p>
                <label className="vault-check">
                  <input
                    type="checkbox"
                    checked={!customBudgets(settings)}
                    onChange={(e) =>
                      setSettings({
                        ...settings,
                        custom_budgets: !e.target.checked,
                      })
                    }
                  />
                  Set budgets from the model
                </label>
                {customBudgets(settings) ? (
                  <div className="two-columns">
                    <label>
                      Input budget (bytes)
                      <input
                        type="number"
                        min="512"
                        max={settings.budgets.max_input}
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
                      Output budget (model tokens)
                      <input
                        type="number"
                        min="512"
                        max={settings.budgets.max_output}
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
                ) : (
                  <p className="muted small" aria-live="polite">
                    Input {Number(settings.input_budget).toLocaleString()} bytes
                    · output {Number(settings.output_budget).toLocaleString()}{" "}
                    tokens.
                  </p>
                )}
                <p className="muted small">
                  {settings.budgets.model_known
                    ? "Budgets come from this model's published limits: a " +
                      settings.budgets.context_tokens.toLocaleString() +
                      "-token window."
                    : "MACE does not know this model's limits, so the automatic budgets are a safe guess. If you know its window, set custom budgets."}{" "}
                  Input is counted in bytes, which is never less than the
                  model's tokens. Saved settings apply to the selected model;
                  larger inputs cost more with hosted providers.
                </p>
                <div className="actions">
                  <button className="primary" disabled={busy}>
                    Save settings
                  </button>
                  <button
                    type="button"
                    disabled={
                      busy ||
                      !settings.model ||
                      (settings.provider === "openai" &&
                        !settings.key_configured)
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
                  The connection test makes a small API call, billable with
                  hosted providers. Keys are stored server-side in an owner-only
                  file; they are excluded from exports.
                </p>
              </form>
            )}
            {settings && (
              <ScheduleSettings
                projects={projects}
                onNotice={setNotice}
                onError={setError}
              />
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
                browser if needed, then choose what the agent can do. No
                external account is required.
              </p>
              <details className="connection-guide">
                <summary>
                  Connection setup: Claude, Codex, Pi, OpenCode, and other
                  agents
                </summary>
                <div className="document-body prose">
                  <Markdown
                    remarkPlugins={[remarkGfm]}
                    urlTransform={guideLinks}
                  >
                    {agentConnectionsGuide}
                  </Markdown>
                </div>
              </details>
              <AgentClients
                projects={projects}
                onNotice={setNotice}
                onError={setError}
              />
            </section>
            <button
              className="subtle"
              onClick={() =>
                void run(async () => {
                  await api("/logout", "POST");
                  setCsrf("");
                  location.reload();
                })
              }
            >
              Disconnect this browser
            </button>
          </section>
        )}
      </main>
      {modal === "deprecate" && page && (
        <Dialog
          labelledBy="outdated-modal-title"
          onClose={() => {
            if (!busy) setModal(null);
          }}
        >
          <button
            className="close"
            aria-label="Close dialog"
            disabled={busy}
            onClick={() => setModal(null)}
          >
            <X size={20} />
          </button>
          <h2 id="outdated-modal-title">Mark as out of date</h2>
          <p className="muted">
            The page and its history stay, and links to it keep working. Search
            and agents leave it out, and point to the page that replaces it.
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                setPage(
                  await api(prefix + "/deprecation", "POST", {
                    concept_id: page.concept_id,
                    expected_revision: page.revision,
                    deprecated: true,
                    reason: outdatedReason,
                    replaced_by: replacedBy || null,
                  }),
                );
                await refreshProject();
                setModal(null);
                setNotice("Marked as out of date.");
              });
            }}
          >
            <label>
              Why (optional)
              <textarea
                autoFocus
                rows={3}
                maxLength={2000}
                value={outdatedReason}
                onChange={(e) => setOutdatedReason(e.target.value)}
              />
            </label>
            <div className="field">
              <span className="field-label">Replaced by (optional)</span>
              <Combobox
                label="Replaced by"
                value={replacedBy}
                placeholder="No replacement"
                searchPlaceholder="Find a page…"
                searchable
                options={[
                  { value: "", label: "No replacement" },
                  ...pages
                    .filter(
                      (p) =>
                        p.concept_id.startsWith("concepts/") &&
                        p.concept_id !== page.concept_id &&
                        p.status !== "deprecated",
                    )
                    .map((p) => ({
                      value: p.concept_id,
                      label: p.title,
                      description: p.concept_id,
                    })),
                ]}
                onChange={setReplacedBy}
              />
            </div>
            <div className="actions">
              <button
                type="button"
                disabled={busy}
                onClick={() => setModal(null)}
              >
                Cancel
              </button>
              <button className="primary" disabled={busy}>
                Mark as out of date
              </button>
            </div>
          </form>
        </Dialog>
      )}
      {modal && modal !== "deprecate" && (
        <Dialog
          labelledBy="modal-title"
          onClose={() => {
            if (!busy) setModal(null);
          }}
        >
          <button
            className="close"
            aria-label="Close dialog"
            disabled={busy}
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
              <button
                type="button"
                disabled={busy}
                onClick={() => setModal(null)}
              >
                Cancel
              </button>
              <button className="primary" disabled={busy}>
                {modal === "create" ? "Create project" : "Save changes"}
              </button>
            </div>
          </form>
          {modal === "rename" && (
            <div className="manage-links">
              <button
                type="button"
                className="subtle"
                disabled={busy}
                title="Everything MACE recorded for this project: ingestion, edits and reviews"
                onClick={() =>
                  void run(async () => {
                    await loadPage("log");
                    setModal(null);
                  })
                }
              >
                <Clock3 size={15} /> Activity log
              </button>
            </div>
          )}
          {modal === "rename" && (
            <button
              className="archive-button"
              disabled={busy}
              onClick={() => {
                if (
                  !project?.archived &&
                  !window.confirm(
                    "Archive this project? It becomes read-only until you unarchive it.",
                  )
                )
                  return;
                void run(async () => {
                  await api(prefix, "PATCH", {
                    archived: !project?.archived,
                  });
                  await refreshProject();
                  setModal(null);
                });
              }}
            >
              {project?.archived
                ? "Unarchive project"
                : "Archive project (make read-only)"}
            </button>
          )}
        </Dialog>
      )}
      {tagsOpen && project && (
        <ManageTags
          prefix={prefix}
          readOnly={project.archived}
          onClose={() => setTagsOpen(false)}
          onChanged={async (message, renamed) => {
            setNotice(message);
            await refreshProject();
            if (!editing) {
              if (page) await loadPage(page.concept_id);
              return;
            }
            // Keep the draft: rename its tags the same way, and take the page's new
            // revision so saving doesn't conflict with the tag change itself.
            const rename = (md: string) =>
              writeTags(md, [
                ...new Set(
                  readTags(md).map((t) =>
                    renamed.sources.includes(t) ? renamed.target : t,
                  ),
                ),
              ]);
            const touched = readTags(originalDraft).some((t) =>
              renamed.sources.includes(t),
            );
            if (readTags(draft).some((t) => renamed.sources.includes(t)))
              setDraft(rename(draft));
            if (!creating && page && touched) {
              const fresh = await api<Page>(
                prefix +
                  "/page?concept_id=" +
                  encodeURIComponent(page.concept_id),
              );
              setPage(fresh);
              setOriginalDraft(rename(originalDraft));
            }
          }}
          onFilter={(tag) => {
            setFilterTags([tag]);
            setTagsOpen(false);
          }}
        />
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
      {review && project && (
        <Review
          review={review}
          prefix={prefix}
          readOnly={project.archived}
          protectedPages={
            new Set(pages.filter((p) => p.protected).map((p) => p.concept_id))
          }
          render={(markdown, cid) => (
            <Reader
              markdown={markdown}
              cid={cid}
              prefix={prefix}
              onOpenPage={openLinked}
            />
          )}
          onClose={() => setReview(null)}
          onReload={async () => {
            const jid = review.job_id;
            const fresh = await api(prefix + "/jobs/" + jid + "/review");
            // The owner may have closed or switched reviews meanwhile.
            setReview((current: any) =>
              current && current.job_id === jid ? fresh : current,
            );
          }}
          onDone={async (message) => {
            setReview(null);
            setJobs(await allItems(prefix + "/jobs"));
            await refreshProject();
            setNotice(message);
          }}
        />
      )}
    </div>
  );
}

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
