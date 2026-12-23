import { useEffect, useMemo, useRef, useState } from "react";
import { List, Maximize2, Network, X, ZoomIn, ZoomOut } from "lucide-react";
import { api } from "./api";
import { Combobox } from "./Combobox";
import { SUPPORT_LABEL } from "./PageList";
import { folderName } from "./WikiHealth";

export type GraphNode = {
  id: string;
  kind: "page" | "source";
  title: string;
  folder: string;
  tags: string[];
  evidence: "supported" | "partial" | "unsupported" | null;
  degree: number;
  summary?: string;
  status?: string;
  source_id?: string;
  // Set on nodes of another project, in the workspace graph and for cross-project links.
  project_id?: string;
  project_name?: string;
  concept_id?: string;
  external?: boolean;
};
export type GraphEdge = {
  source: string;
  target: string;
  kind: "link" | "cites" | "connection" | "conflict";
  relation?: string;
};
export type GraphData = {
  nodes: GraphNode[];
  edges: GraphEdge[];
  truncated: boolean;
};

// The graph is drawn on a dark "space" in both themes. Calm categories that read on it:
// soft blue, sage, warm orange, light grey first. Gold stays the one accent, for the
// selected page.
const CANVAS = "#121314";
const PALETTE = [
  "#7b9fd4",
  "#8fb996",
  "#e0a36c",
  "#c9ccd1",
  "#b49bd1",
  "#6fb7b2",
  "#d68f9c",
  "#bfb77c",
];
const UNLINKED = "#5f656e";
const SOURCE_COLOR = "#8d939b";
const GOLD = "#f5c518";
const CONFLICT = "#e0685f";
const CROSS = "#7b9fd4";
const EDGE = "#c8ced8";
const LABEL = "rgba(236,232,224,0.86)";
const MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
// At most this many folders (or projects) get a label at their cluster's centre.
const CLUSTER_LABELS = 8;

const EVIDENCE_LABEL: Record<string, string> = {
  supported: "Supported",
  partial: "Partly supported",
  unsupported: "No evidence",
};
// Colour by evidence: green, amber and rose for how well sources back a page; grey for
// a page MACE has not checked yet.
const EVIDENCE_COLOR: Record<string, string> = {
  supported: "#8fb996",
  partial: "#e0a36c",
  unsupported: "#d68f9c",
};
const UNCHECKED = "#8d939b";
// Pages titled without zooming in: the best connected ones, at most this many.
const HUB_LABELS = 14;
const LABEL_FONT = "Inter, ui-sans-serif, sans-serif";

const idOf = (v: any): string => (typeof v === "object" && v ? v.id : v);
// Hubs clearly bigger, leaves small, unlinked pages tiny.
const radius = (n: GraphNode) =>
  n.kind === "source"
    ? 1.6
    : n.degree === 0
      ? 2
      : 1.6 + Math.sqrt(n.degree) * 2.1;

function reducedMotion() {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
}
function hasWebGL() {
  try {
    const c = document.createElement("canvas");
    return !!(c.getContext("webgl2") || c.getContext("webgl"));
  } catch {
    return false;
  }
}
// "#rrggbb" with an alpha, for dimming nodes that are not near the hovered one.
function fade(hex: string, alpha: number) {
  if (!hex.startsWith("#") || hex.length !== 7) return hex;
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${alpha})`;
}
function nodeLabel(n: GraphNode) {
  const div = document.createElement("div");
  div.className = "graph-tooltip";
  const strong = document.createElement("strong");
  strong.textContent = n.title;
  const small = document.createElement("small");
  small.textContent =
    n.kind === "source"
      ? "Source"
      : [
          n.project_name,
          folderName(n.folder),
          n.evidence ? EVIDENCE_LABEL[n.evidence] : "",
        ]
          .filter(Boolean)
          .join(" · ");
  div.append(strong, small);
  return div;
}

// A force that pulls each folder's linked pages towards its own anchor, so folders form
// lobes, and holds unlinked pages on a loose ring around the whole cluster.
function clusterForce(dims: 2 | 3, groupOf: (n: any) => string | null) {
  let nodes: any[] = [];
  let halo = 100;
  const anchors = new Map<string, number[]>();
  const force: any = (alpha: number) => {
    // The halo sits just outside the linked pages, wherever they have settled.
    let reach = 0;
    for (const n of nodes)
      if (n.degree > 0 && n.x !== undefined)
        reach = Math.max(reach, Math.hypot(n.x, n.y, dims === 3 ? n.z : 0));
    if (reach) halo = reach * 1.08 + 12;
    for (const n of nodes) {
      if (n.kind === "page" && n.degree === 0) {
        const d = Math.hypot(n.x, n.y, dims === 3 ? n.z : 0) || 1;
        const k = ((halo - d) / d) * 0.3 * alpha;
        n.vx += n.x * k;
        n.vy += n.y * k;
        if (dims === 3) n.vz += n.z * k;
        continue;
      }
      const a = anchors.get(groupOf(n) || "");
      if (!a) continue;
      const k = 0.05 * alpha;
      n.vx += (a[0] - n.x) * k;
      n.vy += (a[1] - n.y) * k;
      if (dims === 3) n.vz += (a[2] - n.z) * k;
    }
  };
  force.initialize = (all: any[]) => {
    nodes = all;
    const sizes = new Map<string, number>();
    for (const n of all) {
      const g = groupOf(n);
      if (g && n.degree > 0) sizes.set(g, (sizes.get(g) || 0) + 1);
    }
    const groups = [...sizes.keys()].sort(
      (a, b) => sizes.get(b)! - sizes.get(a)! || a.localeCompare(b),
    );
    const linked = [...sizes.values()].reduce((a, b) => a + b, 0);
    const spread = groups.length > 1 ? 14 + 7 * Math.sqrt(linked) : 0;
    anchors.clear();
    groups.forEach((g, i) => {
      if (dims === 2) {
        const t = (2 * Math.PI * i) / groups.length;
        anchors.set(g, [Math.cos(t) * spread, Math.sin(t) * spread, 0]);
      } else {
        // Points spread evenly over a sphere.
        const y = groups.length > 1 ? 1 - (2 * i) / (groups.length - 1) : 0;
        const r = Math.sqrt(1 - y * y);
        const t = i * Math.PI * (3 - Math.sqrt(5));
        anchors.set(g, [
          Math.cos(t) * r * spread,
          y * spread,
          Math.sin(t) * r * spread,
        ]);
      }
    });
    halo = spread + 30 + 9 * Math.sqrt(linked || 1);
  };
  return force;
}

// The centre of each labelled folder's linked pages.
function clusterCentres(
  nodes: any[],
  groupOf: (n: any) => string | null,
  names: Map<string, string>,
) {
  const sums = new Map<string, number[]>();
  for (const n of nodes) {
    const g = groupOf(n);
    if (!g || n.degree === 0 || !names.has(g) || n.x === undefined) continue;
    const s = sums.get(g) || [0, 0, 0, 0];
    s[0] += n.x;
    s[1] += n.y;
    s[2] += n.z || 0;
    s[3] += 1;
    sums.set(g, s);
  }
  return [...sums].map(([g, [x, y, z, c]]) => ({
    key: g,
    text: names.get(g)!,
    x: x / c,
    y: y / c,
    z: z / c,
  }));
}

// Where each labelled folder's linked pages sit in 2D: the middle across, and the top.
function clusterBounds(
  nodes: any[],
  groupOf: (n: any) => string | null,
  names: Map<string, string>,
) {
  const spans = new Map<string, number[]>();
  for (const n of nodes) {
    const g = groupOf(n);
    if (!g || n.degree === 0 || !names.has(g) || n.x === undefined) continue;
    const s = spans.get(g) || [Infinity, -Infinity, Infinity, -Infinity];
    s[0] = Math.min(s[0], n.x);
    s[1] = Math.max(s[1], n.x);
    s[2] = Math.min(s[2], n.y - radius(n));
    s[3] = Math.max(s[3], n.y + radius(n));
    spans.set(g, s);
  }
  return [...spans].map(([g, [lo, hi, top, bottom]]) => ({
    key: g,
    text: names.get(g)!,
    x: (lo + hi) / 2,
    top,
    bottom,
  }));
}

// The glow behind 3D nodes: one additive soft spot per node, sized with the node, all
// drawn in a single call.
function glowMaterial(THREE: any) {
  return new THREE.ShaderMaterial({
    uniforms: { scale: { value: 500 } },
    vertexShader: `
      attribute float glowSize;
      attribute vec3 glowColor;
      uniform float scale;
      varying vec3 vColor;
      void main() {
        vColor = glowColor;
        vec4 mv = modelViewMatrix * vec4(position, 1.0);
        gl_PointSize = glowSize * scale / -mv.z;
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      varying vec3 vColor;
      void main() {
        float d = length(gl_PointCoord - vec2(0.5)) * 2.0;
        float a = pow(max(0.0, 1.0 - d), 2.2);
        gl_FragColor = vec4(vColor * a, 1.0);
      }`,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
  });
}

export function folderLabel(folder: string) {
  if (folder === "references") return "Sources";
  return folderName(folder);
}

const loadWorkspace = () => api<GraphData>("/workspace/graph");

export function Graph({
  prefix,
  projectName,
  connected = false,
  onOpenPage,
  onOpenHealth,
  version,
  scope = "project",
  onScope,
}: {
  prefix: string;
  projectName?: string;
  // The project connects with others: the workspace graph is on offer too.
  connected?: boolean;
  onOpenPage: (cid: string, projectId?: string) => void;
  onOpenHealth?: () => void;
  version?: unknown;
  // Kept in the address by the app, so a reload reopens the same graph.
  scope?: "project" | "workspace";
  onScope: (scope: "project" | "workspace") => void;
}) {
  const load = connected && scope === "workspace" ? loadWorkspace : undefined;
  const colorBy = load ? "project" : "folder";
  const title = load ? "Workspace graph" : "Graph";
  const eyebrow = load ? "HOW PROJECTS CONNECT" : "HOW PAGES CONNECT";
  const [data, setData] = useState<GraphData | null>(null);
  const [error, setError] = useState("");
  const [mode, setMode] = useState<"2d" | "3d">("2d");
  const [showSources, setShowSources] = useState(false);
  const [folder, setFolder] = useState("");
  const [tag, setTag] = useState("");
  const [evidence, setEvidence] = useState("");
  const [focusDepth, setFocusDepth] = useState(0);
  // Colour pages by their folder (or project), or by how well sources back them.
  const [colorMode, setColorMode] = useState<"group" | "evidence">("group");
  const [showUnlinked, setShowUnlinked] = useState(true);
  const [selected, setSelected] = useState<string | null>(null);
  const [listView, setListView] = useState(false);
  const [webgl] = useState(hasWebGL);
  const [ready, setReady] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const clusterBox = useRef<HTMLDivElement>(null);
  const graph = useRef<any>(null);
  const hovered = useRef<string | null>(null);
  const selectedRef = useRef<string | null>(null);
  selectedRef.current = selected;

  useEffect(() => {
    let live = true;
    setError("");
    (load
      ? load()
      : api<GraphData>(prefix + "/graph?sources=" + (showSources ? 1 : 0))
    )
      .then((d) => live && setData(d))
      .catch((e) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [prefix, showSources, version, scope, connected]);
  useEffect(() => {
    setSelected(null);
    setFolder("");
    setFocusDepth(0);
  }, [scope]);

  const byId = useMemo(
    () => new Map((data?.nodes || []).map((n) => [n.id, n])),
    [data],
  );
  const pageCount = (data?.nodes || []).filter((n) => n.kind === "page").length;
  const pageLinks = (data?.edges || []).filter(
    (e) => e.kind !== "cites",
  ).length;
  const folders = useMemo(
    () =>
      [
        ...new Set(
          (data?.nodes || [])
            .filter((n) => n.kind === "page")
            .map((n) => (colorBy === "project" ? n.project_id! : n.folder)),
        ),
      ].sort(),
    [data, colorBy],
  );
  const colorOf = useMemo(() => {
    const index = new Map(folders.map((f, i) => [f, i]));
    return (n: GraphNode) =>
      n.kind === "source"
        ? SOURCE_COLOR
        : colorMode === "evidence"
          ? (n.evidence && EVIDENCE_COLOR[n.evidence]) || UNCHECKED
          : n.degree === 0 && !n.external
            ? UNLINKED
            : PALETTE[
                (index.get(colorBy === "project" ? n.project_id! : n.folder) ||
                  0) % PALETTE.length
              ];
  }, [folders, colorBy, colorMode]);
  const unlinkedCount = (data?.nodes || []).filter(
    (n) => n.kind === "page" && !n.degree,
  ).length;
  const tags = useMemo(
    () =>
      [...new Set((data?.nodes || []).flatMap((n) => n.tags))].sort((a, b) =>
        a.localeCompare(b),
      ),
    [data],
  );
  const neighboursRef = useRef(new Map<string, Set<string>>());
  const neighbours = useMemo(() => {
    const m = new Map<string, Set<string>>();
    for (const e of data?.edges || []) {
      if (!m.has(e.source)) m.set(e.source, new Set());
      if (!m.has(e.target)) m.set(e.target, new Set());
      m.get(e.source)!.add(e.target);
      m.get(e.target)!.add(e.source);
    }
    neighboursRef.current = m;
    return m;
  }, [data]);

  // The nodes and edges the filters and focus leave.
  const shown = useMemo(() => {
    if (!data) return { nodes: [] as GraphNode[], edges: [] as GraphEdge[] };
    let keep = new Set(
      data.nodes
        .filter(
          (n) =>
            n.kind === "page" &&
            (!folder ||
              (colorBy === "project" ? n.project_id : n.folder) === folder) &&
            (!tag || n.tags.includes(tag)) &&
            (!evidence || n.evidence === evidence) &&
            (showUnlinked || n.degree > 0 || n.id === selected),
        )
        .map((n) => n.id),
    );
    if (focusDepth && selected && byId.get(selected)?.kind === "page") {
      let frontier = new Set([selected]);
      const near = new Set([selected]);
      for (let d = 0; d < focusDepth; d++) {
        const next = new Set<string>();
        for (const id of frontier)
          for (const n of neighbours.get(id) || [])
            if (!near.has(n) && byId.get(n)?.kind === "page") {
              near.add(n);
              next.add(n);
            }
        frontier = next;
      }
      keep = new Set([...near].filter((id) => keep.has(id) || id === selected));
    }
    // A source stays when a page it supports stays.
    for (const e of data.edges)
      if (e.kind === "cites" && keep.has(e.source)) keep.add(e.target);
    return {
      nodes: data.nodes.filter((n) => keep.has(n.id)),
      edges: data.edges.filter((e) => keep.has(e.source) && keep.has(e.target)),
    };
  }, [
    data,
    folder,
    tag,
    evidence,
    focusDepth,
    selected,
    byId,
    neighbours,
    colorBy,
    showUnlinked,
  ]);
  // The best connected pages shown carry their title at any zoom.
  const hubs = useMemo(() => {
    const pages = shown.nodes.filter((n) => n.kind === "page" && n.degree > 0);
    const count = Math.min(HUB_LABELS, Math.ceil(pages.length / 5));
    return new Set(
      [...pages]
        .sort((a, b) => b.degree - a.degree || a.title.localeCompare(b.title))
        .slice(0, count)
        .map((n) => n.id),
    );
  }, [shown]);
  // One label per top folder (or project), at the centre of its cluster.
  const clusterNames = useMemo(() => {
    const sizes = new Map<string, number>();
    for (const n of shown.nodes)
      if (n.kind === "page" && n.degree > 0) {
        const g = colorBy === "project" ? n.project_id! : n.folder;
        sizes.set(g, (sizes.get(g) || 0) + 1);
      }
    const narrow = (box.current?.clientWidth || 1000) < 600;
    return new Map(
      [...sizes]
        .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
        .slice(0, narrow ? 5 : CLUSTER_LABELS)
        .map(([g]) => [
          g,
          colorBy === "project"
            ? shown.nodes.find((n) => n.project_id === g)?.project_name || g
            : folderLabel(g),
        ]),
    );
  }, [shown, colorBy]);
  const groupOf = useMemo(
    () => (n: any) =>
      n.kind !== "page"
        ? null
        : colorBy === "project"
          ? n.project_id
          : n.folder,
    [colorBy],
  );

  const lit = (id: string) => {
    const h = hovered.current || selectedRef.current;
    if (!h) return true;
    return id === h || !!neighbours.get(h)?.has(id);
  };
  // A folder's name is written in its colour, so it reads as that cluster's.
  const folderColor = (key: string) =>
    colorMode === "group"
      ? PALETTE[Math.max(0, folders.indexOf(key)) % PALETTE.length]
      : LABEL;
  const helpers = useRef({
    lit,
    colorOf,
    clusterNames,
    groupOf,
    hubs,
    folderColor,
  });
  helpers.current = { lit, colorOf, clusterNames, groupOf, hubs, folderColor };

  const lastClick = useRef({ id: "", at: 0 });
  const openRef = useRef((_: GraphNode) => {});
  openRef.current = (n: GraphNode) =>
    onOpenPage(n.concept_id || n.id, n.project_id);

  // Titles and folder names in 2D, drawn together so that none covers another. The
  // selected and hovered pages come first, then the pages linked to them, then the
  // folder names and the best connected pages; once zoomed in, every lit page.
  function drawLabels(
    ctx: CanvasRenderingContext2D,
    scale: number,
    nodes: any[],
  ) {
    const { lit, hubs, clusterNames, groupOf, folderColor } = helpers.current;
    const chosen = selectedRef.current;
    const h = hovered.current || chosen;
    const near = h ? neighboursRef.current.get(h) : undefined;
    const taken: number[][] = [];
    const fits = (b: number[]) =>
      !taken.some(
        (t) => b[0] < t[2] && b[2] > t[0] && b[1] < t[3] && b[3] > t[1],
      );
    const px = 1 / scale;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.lineJoin = "round";
    const place = (
      text: string,
      x: number,
      y: number,
      font: string,
      fill: string,
      force = false,
    ) => {
      ctx.font = font;
      const w = ctx.measureText(text).width;
      const box = [x - w / 2 - 3 * px, y - px, x + w / 2 + 3 * px, y + 14 * px];
      if (!force && !fits(box)) return false;
      taken.push(box);
      ctx.lineWidth = 3.5 * px;
      ctx.strokeStyle = fade(CANVAS, 0.9);
      ctx.strokeText(text, x, y);
      ctx.fillStyle = fill;
      ctx.fillText(text, x, y);
      return true;
    };
    // A folder name goes above its cluster, or below it when that is taken.
    const folder = (c: ReturnType<typeof clusterBounds>[number]) => {
      const fill = folderColor(c.key);
      return (
        place(c.text.toUpperCase(), c.x, c.top - 18 * px, folderFont, fill) ||
        place(c.text.toUpperCase(), c.x, c.bottom + 6 * px, folderFont, fill)
      );
    };
    // Nodes count as taken, so a label never sits on a page.
    for (const n of nodes)
      if (n.x !== undefined) {
        const r = radius(n) + px;
        taken.push([n.x - r, n.y - r, n.x + r, n.y + r]);
      }
    const short = (t: string) => (t.length > 30 ? t.slice(0, 28) + "…" : t);
    const title = (n: any, strong: boolean, force = false) =>
      place(
        short(n.title),
        n.x,
        n.y + radius(n) + 3 * px,
        `${strong ? 600 : 500} ${11.5 * px}px ${LABEL_FONT}`,
        strong ? "#faf6ee" : LABEL,
        force,
      );
    const byId = new Map(nodes.map((n) => [n.id, n]));
    // The hovered page's title is in its tooltip; the selected one's is written out.
    if (chosen && byId.get(chosen)?.x !== undefined)
      title(byId.get(chosen), true, true);
    // Folder names sit just above their cluster.
    const folderFont = `600 ${10.5 * px}px ${MONO}`;
    const clusters = clusterBounds(nodes, groupOf, clusterNames);
    if (!h) for (const c of clusters) folder(c);
    const rest = nodes
      .filter(
        (n) =>
          n.kind === "page" &&
          n.x !== undefined &&
          n.id !== chosen &&
          (h
            ? near?.has(n.id)
            : hubs.has(n.id) || (scale >= 2.4 && n.degree > 0)),
      )
      .sort((a, b) => b.degree - a.degree);
    for (const n of rest) if (lit(n.id)) title(n, false);
    if (h) {
      ctx.globalAlpha = 0.35;
      for (const c of clusters) folder(c);
      ctx.globalAlpha = 1;
    }
  }

  const empty = !!data && (pageCount === 0 || pageLinks === 0);
  const canRender = mode === "2d" || webgl;
  const rotation = useRef({ timer: 0, controls: null as any });

  // One graph instance per mode, made after its library loads on demand.
  useEffect(() => {
    if (!box.current || empty || !canRender || !data) return;
    let cancelled = false;
    let frame = 0;
    const el = box.current;
    const labels = clusterBox.current;
    const still = reducedMotion();
    const dims = mode === "2d" ? 2 : 3;
    setReady(false);
    const loading =
      mode === "2d"
        ? Promise.all([import("force-graph"), null])
        : Promise.all([import("3d-force-graph"), import("three")]);
    loading.then(([module, THREE]: any[]) => {
      if (cancelled) return;
      const Kind = module.default;
      const g =
        mode === "2d" ? new Kind(el) : new Kind(el, { controlType: "orbit" });
      // A link is faint until a page it touches is hovered or selected.
      const linkColor = (l: any) => {
        const h = hovered.current || selectedRef.current;
        const near = !h || [idOf(l.source), idOf(l.target)].includes(h);
        if (l.kind === "conflict") return fade(CONFLICT, near ? 0.85 : 0.15);
        if (l.kind === "connection") return fade(CROSS, near ? 0.6 : 0.08);
        const base = dims === 3 ? 0.2 : 0.16;
        return fade(EDGE, !h ? base : near ? 0.7 : 0.04);
      };
      g.width(el.clientWidth)
        .height(el.clientHeight)
        .backgroundColor(CANVAS)
        .nodeId("id")
        .nodeLabel((n: GraphNode) => nodeLabel(n))
        .linkColor(linkColor)
        .onNodeHover((n: GraphNode | null) => {
          hovered.current = n ? n.id : null;
          el.style.cursor = n ? "pointer" : "";
          if (mode === "3d") {
            pauseRotation(!!n);
            repaint3d(g);
          } else g.linkWidth(g.linkWidth()); // redraw the dimming and labels
        })
        .onNodeClick((n: GraphNode) => {
          // A second click on the same page within a moment opens it.
          const now = Date.now();
          const last = lastClick.current;
          lastClick.current = { id: n.id, at: now };
          if (last.id === n.id && now - last.at < 400 && n.kind === "page")
            openRef.current(n);
          else setSelected(n.id);
        })
        .onBackgroundClick(() => setSelected(null))
        .d3Force("cluster", clusterForce(dims, helpers.current.groupOf));
      // Unlinked pages push others away less, so they settle on the halo.
      g.d3Force("charge")?.strength((n: any) =>
        n.kind === "page" && !n.degree ? -6 : -30,
      );
      const many = shown.nodes.length > 1500;
      if (still) g.warmupTicks(300).cooldownTicks(0);
      else g.warmupTicks(many ? 20 : 80).cooldownTime(5000);
      let first = true;
      g.onEngineTick(() => {
        if (!first) return;
        first = false;
        fit(g, 0);
      });
      if (mode === "2d") {
        g.linkLineDash((l: any) =>
          l.kind === "connection" || l.kind === "conflict" ? [3, 2] : null,
        )
          .linkWidth((l: any) => {
            const h = hovered.current || selectedRef.current;
            const near = h && [idOf(l.source), idOf(l.target)].includes(h);
            return l.kind === "conflict" || near ? 1.2 : 0.6;
          })
          .nodeRelSize(1)
          .nodeVal((n: GraphNode) => radius(n) ** 2)
          .linkDirectionalArrowLength((l: any) => {
            // Arrows show which way the links of the hovered or selected page go.
            const h = hovered.current || selectedRef.current;
            return h && [idOf(l.source), idOf(l.target)].includes(h) ? 3.2 : 0;
          })
          .linkDirectionalArrowRelPos(1)
          .linkDirectionalArrowColor(linkColor)
          .nodeCanvasObject(
            (n: any, ctx: CanvasRenderingContext2D, scale: number) => {
              const { lit, colorOf } = helpers.current;
              const r = radius(n);
              const color = colorOf(n);
              ctx.globalAlpha = lit(n.id) ? 1 : 0.14;
              ctx.beginPath();
              ctx.arc(n.x, n.y, r, 0, 2 * Math.PI);
              ctx.fillStyle = n.external ? fade(color, 0.45) : color;
              ctx.fill();
              if (n.external) {
                ctx.beginPath();
                ctx.arc(n.x, n.y, r + 0.9, 0, 2 * Math.PI);
                ctx.lineWidth = 0.6;
                ctx.strokeStyle = fade(EDGE, 0.7);
                ctx.stroke();
              }
              ctx.globalAlpha = 1;
              const ring =
                n.id === selectedRef.current
                  ? GOLD
                  : n.id === hovered.current
                    ? "#faf6ee"
                    : "";
              if (ring) {
                ctx.beginPath();
                ctx.arc(n.x, n.y, r + 2 / Math.min(scale, 2), 0, 2 * Math.PI);
                ctx.lineWidth = 1.5 / scale;
                ctx.strokeStyle = ring;
                ctx.stroke();
              }
            },
          )
          .nodePointerAreaPaint(
            (n: any, color: string, ctx: CanvasRenderingContext2D) => {
              ctx.fillStyle = color;
              ctx.beginPath();
              ctx.arc(n.x, n.y, radius(n) + 2, 0, 2 * Math.PI);
              ctx.fill();
            },
          )
          .onRenderFramePost((ctx: CanvasRenderingContext2D, scale: number) =>
            drawLabels(ctx, scale, g.graphData().nodes),
          )
          .minZoom(0.3)
          .maxZoom(12);
      } else {
        g.showNavInfo(false)
          .optimizeNodeRendering(true)
          .nodeResolution(many ? 6 : 10)
          .nodeRelSize(1)
          .nodeVal((n: GraphNode) => radius(n) ** 3)
          .nodeOpacity(1)
          .linkOpacity(1)
          .linkWidth(0)
          .nodeColor((n: GraphNode) => {
            const { lit, colorOf } = helpers.current;
            if (n.id === selectedRef.current) return GOLD;
            return fade(colorOf(n), lit(n.id) ? 1 : 0.12);
          })
          .lights([
            new THREE.AmbientLight(0xffffff, 2.8),
            new THREE.DirectionalLight(0xffffff, 0.7),
          ]);
        const glow = new THREE.Points(
          new THREE.BufferGeometry(),
          glowMaterial(THREE),
        );
        glow.frustumCulled = false;
        glow.raycast = () => {};
        g.scene().add(glow);
        glowRef.current = { glow, THREE };
        const controls = g.controls();
        rotation.current.controls = controls;
        if (!still) {
          controls.autoRotate = true;
          controls.autoRotateSpeed = 0.45;
          controls.addEventListener("start", () => pauseRotation(true));
          controls.addEventListener("end", () => pauseRotation(false));
        }
        // Folder labels face the camera: HTML over the canvas, moved every frame.
        const spans = new Map<string, HTMLSpanElement>();
        let centres: ReturnType<typeof clusterCentres> = [];
        const step = () => {
          if (cancelled) return;
          const camera = g.camera();
          glow.material.uniforms.scale.value =
            el.clientHeight /
            (2 * Math.tan(((camera.fov / 2) * Math.PI) / 180));
          if (frame++ % 6 === 0) {
            const nodes = g.graphData().nodes;
            const { clusterNames, groupOf } = helpers.current;
            centres = clusterCentres(nodes, groupOf, clusterNames);
            updateGlow(nodes);
            if (labels) {
              for (const [k, span] of spans)
                if (!clusterNames.has(k)) {
                  span.remove();
                  spans.delete(k);
                }
              labels.classList.toggle(
                "dim",
                !!(hovered.current || selectedRef.current),
              );
            }
          }
          if (labels)
            for (const c of centres) {
              let span = spans.get(c.key);
              if (!span) {
                span = document.createElement("span");
                span.textContent = c.text;
                labels.append(span);
                spans.set(c.key, span);
              }
              const p = g.graph2ScreenCoords(c.x, c.y, c.z);
              span.style.transform = `translate(${Math.round(p.x)}px, ${Math.round(p.y)}px) translate(-50%, -50%)`;
            }
          requestAnimationFrame(step);
        };
        requestAnimationFrame(step);
      }
      g.graphData({
        nodes: shown.nodes.map((n) => ({ ...n })),
        links: shown.edges.map((e) => ({ ...e })),
      });
      g.onEngineStop(() => fitOnce(g));
      drawnKey.current = shown.nodes.map((n) => n.id).join("\n");
      graph.current = g;
      setReady(true);
    });
    const resize = new ResizeObserver(() => {
      graph.current?.width(el.clientWidth).height(el.clientHeight);
    });
    resize.observe(el);
    return () => {
      cancelled = true;
      resize.disconnect();
      window.clearTimeout(rotation.current.timer);
      rotation.current.controls = null;
      glowRef.current = null;
      graph.current?._destructor?.();
      graph.current = null;
      el.replaceChildren();
      labels?.replaceChildren();
    };
    // The instance is rebuilt for a new mode or a new data set; filters update it below.
  }, [mode, data, empty, canRender]);

  const glowRef = useRef<{ glow: any; THREE: any } | null>(null);
  // Positions and colours of the glow follow the nodes; dimmed ones barely glow.
  function updateGlow(nodes: any[]) {
    const ref = glowRef.current;
    if (!ref) return;
    const { glow, THREE } = ref;
    const { lit, colorOf } = helpers.current;
    const pos = new Float32Array(nodes.length * 3);
    const col = new Float32Array(nodes.length * 3);
    const size = new Float32Array(nodes.length);
    const c = new THREE.Color();
    nodes.forEach((n, i) => {
      pos[i * 3] = n.x || 0;
      pos[i * 3 + 1] = n.y || 0;
      pos[i * 3 + 2] = n.z || 0;
      const linked = n.kind !== "page" || n.degree > 0;
      size[i] = radius(n) * (linked ? 6 : 4);
      const strength = (linked ? 0.55 : 0.25) * (lit(n.id) ? 1 : 0.15);
      c.set(n.id === selectedRef.current ? GOLD : colorOf(n));
      col[i * 3] = c.r * strength;
      col[i * 3 + 1] = c.g * strength;
      col[i * 3 + 2] = c.b * strength;
    });
    glow.geometry.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    glow.geometry.setAttribute("glowColor", new THREE.BufferAttribute(col, 3));
    glow.geometry.setAttribute("glowSize", new THREE.BufferAttribute(size, 1));
  }

  // The camera turns slowly around the graph until someone uses it; it starts again
  // a few seconds after they let go, unless a page is selected.
  function pauseRotation(pause: boolean) {
    const r = rotation.current;
    if (!r.controls || reducedMotion()) return;
    window.clearTimeout(r.timer);
    if (pause) r.controls.autoRotate = false;
    else
      r.timer = window.setTimeout(() => {
        if (r.controls && !selectedRef.current && !hovered.current)
          r.controls.autoRotate = true;
      }, 5000);
  }

  // Centre the graph and fill the space, with room for the caption below.
  function fit(g: any, ms: number) {
    const el = box.current;
    if (!el) return;
    // Room for the caption and the 2D / 3D switch at the bottom.
    const padding = el.clientWidth < 600 ? 56 : 92;
    // Every node shown, the ring of unlinked pages included, so none hides under
    // the legend or the caption.
    const all = g.graphData().nodes;
    if (mode === "2d") {
      // Like zoomToFit, but a handful of pages is not blown up to fill the space.
      const b = g.getGraphBbox();
      if (!b) return;
      const w = Math.max(b.x[1] - b.x[0], 1);
      const h = Math.max(b.y[1] - b.y[0], 1);
      const k = Math.min(
        (el.clientWidth - 2 * 40) / w,
        (el.clientHeight - 2 * padding) / h,
        4,
      );
      g.centerAt((b.x[0] + b.x[1]) / 2, (b.y[0] + b.y[1]) / 2, ms);
      g.zoom(Math.max(0.3, k), ms);
      return;
    }
    // The library cannot measure instanced nodes, so the 3D fit is done here: a
    // sphere around every node, which stays about in view as the camera turns.
    const nodes = all.filter((n: any) => n.x !== undefined);
    if (!nodes.length) return;
    const lo = [Infinity, Infinity, Infinity];
    const hi = [-Infinity, -Infinity, -Infinity];
    for (const n of nodes)
      [n.x, n.y, n.z].forEach((v, i) => {
        lo[i] = Math.min(lo[i], v);
        hi[i] = Math.max(hi[i], v);
      });
    const c = lo.map((v, i) => (v + hi[i]) / 2);
    let reach = 1;
    for (const n of nodes)
      reach = Math.max(
        reach,
        Math.hypot(n.x - c[0], n.y - c[1], n.z - c[2]) + radius(n),
      );
    const camera = g.camera();
    const vHalf =
      (((camera.fov / 2) * Math.PI) / 180) *
      Math.max(0.3, 1 - (2 * padding) / el.clientHeight);
    const hHalf = Math.atan(Math.tan(vHalf) * camera.aspect);
    const distance = reach / Math.tan(Math.min(vHalf, hHalf));
    const at = g.cameraPosition();
    let dir = [at.x - at.lookAt.x, at.y - at.lookAt.y, at.z - at.lookAt.z];
    const len = Math.hypot(dir[0], dir[1], dir[2]);
    dir = len > 1e-6 ? dir.map((v) => v / len) : [0, 0, 1];
    g.cameraPosition(
      {
        x: c[0] + dir[0] * distance,
        y: c[1] + dir[1] * distance,
        z: c[2] + dir[2] * distance,
      },
      { x: c[0], y: c[1], z: c[2] },
      ms,
    );
  }
  const fitted = useRef(false);
  function fitOnce(g: any) {
    if (fitted.current) return;
    fitted.current = true;
    fit(g, reducedMotion() ? 0 : 600);
  }
  useEffect(() => {
    fitted.current = false;
  }, [mode, data]);

  // Filters and focus change which nodes the instance draws, without a new layout for the rest.
  const shownKey = useMemo(
    () => shown.nodes.map((n) => n.id).join("\n"),
    [shown],
  );
  const drawnKey = useRef("");
  useEffect(() => {
    const g = graph.current;
    if (!g || !ready || drawnKey.current === shownKey) return;
    drawnKey.current = shownKey;
    const current = new Map<string, any>(
      g.graphData().nodes.map((n: any) => [n.id, n]),
    );
    g.graphData({
      nodes: shown.nodes.map((n) => current.get(n.id) || { ...n }),
      links: shown.edges.map((e) => ({ ...e })),
    });
    // Frame what is left once a filter or focus changes it.
    const t = window.setTimeout(
      () => graph.current === g && fit(g, reducedMotion() ? 0 : 500),
      60,
    );
    return () => window.clearTimeout(t);
  }, [shownKey, ready]);

  function repaint3d(g: any) {
    g.nodeColor(g.nodeColor()).linkColor(g.linkColor());
    updateGlow(g.graphData().nodes);
  }
  // A new selection redraws the highlight; in 3D the colours are rebuilt.
  useEffect(() => {
    const g = graph.current;
    if (!g) return;
    if (mode === "3d") {
      repaint3d(g);
      pauseRotation(!!selected);
    } else g.linkWidth(g.linkWidth());
  }, [selected, mode, colorMode]);

  // Esc lets go of the selected page.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || !selectedRef.current) return;
      const t = e.target as HTMLElement | null;
      if (t?.closest("input, textarea, [role=listbox], [role=dialog]")) return;
      setSelected(null);
      setFocusDepth(0);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function zoomBy(factor: number) {
    const g = graph.current;
    if (!g) return;
    const ms = reducedMotion() ? 0 : 250;
    if (mode === "2d") {
      g.zoom(Math.min(12, Math.max(0.3, g.zoom() * factor)), ms);
      return;
    }
    const at = g.cameraPosition();
    const l = at.lookAt || { x: 0, y: 0, z: 0 };
    g.cameraPosition(
      {
        x: l.x + (at.x - l.x) / factor,
        y: l.y + (at.y - l.y) / factor,
        z: l.z + (at.z - l.z) / factor,
      },
      l,
      ms,
    );
  }

  function focusOn(id: string) {
    setSelected(id);
    const g = graph.current;
    if (!g) return;
    const node = g.graphData().nodes.find((n: any) => n.id === id);
    if (!node || node.x === undefined) return;
    const ms = reducedMotion() ? 0 : 600;
    if (mode === "2d") {
      g.centerAt(node.x, node.y, ms);
      g.zoom(Math.max(g.zoom(), 2.2), ms);
    } else {
      const distance = 90;
      const ratio =
        1 + distance / Math.max(1, Math.hypot(node.x, node.y, node.z));
      g.cameraPosition(
        { x: node.x * ratio, y: node.y * ratio, z: node.z * ratio },
        node,
        ms,
      );
    }
  }

  const sel = selected ? byId.get(selected) : undefined;
  const outgoing = (data?.edges || []).filter(
    (e) => sel && e.source === sel.id,
  );
  const incoming = (data?.edges || []).filter(
    (e) => sel && e.target === sel.id,
  );
  const options = (data?.nodes || [])
    .filter((n) => n.kind === "page")
    .map((n) => ({
      value: n.id,
      label: n.title,
      description: n.project_name || folderLabel(n.folder),
    }));
  const chip = (id: string, kind?: string) => {
    const n = byId.get(id);
    if (!n) return null;
    return (
      <button
        key={id + (kind || "")}
        className={"chip static" + (kind === "conflict" ? " conflict" : "")}
        onClick={() => focusOn(id)}
        title={kind === "conflict" ? "Open conflict" : undefined}
      >
        {n.title}
        {n.project_name && <small>{n.project_name}</small>}
      </button>
    );
  };

  return (
    <section className="content graph-content">
      <div className="page-heading">
        <div>
          <p className="eyebrow">{eyebrow}</p>
          <h1>{title}</h1>
          <p>
            {!data
              ? "Loading…"
              : data.truncated
                ? "Showing the 5,000 best connected nodes."
                : "Select a page for its links; double-click to open it."}
          </p>
        </div>
        <div className="graph-modes">
          {connected && (
            <div className="segmented" role="group" aria-label="Graph scope">
              {(
                [
                  ["project", "This project"],
                  ["workspace", "Workspace"],
                ] as const
              ).map(([k, label]) => (
                <button
                  key={k}
                  aria-pressed={scope === k}
                  onClick={() => onScope(k)}
                >
                  {label}
                </button>
              ))}
            </div>
          )}
          <button
            aria-pressed={listView}
            className={listView ? "toggle-on" : ""}
            onClick={() => setListView(!listView)}
          >
            {listView ? <Network size={16} /> : <List size={16} />}
            {listView ? "Graph" : "List view"}
          </button>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      {data && !empty && (
        <div className="graph-toolbar">
          <Combobox
            className="graph-search"
            label="Find a page"
            value={
              selected && byId.get(selected)?.kind === "page" ? selected : ""
            }
            placeholder="Find a page…"
            searchPlaceholder="Page title…"
            searchable
            options={options}
            onChange={focusOn}
          />
          <Combobox
            className="filter-picker"
            label={colorBy === "project" ? "Project" : "Folder"}
            value={folder}
            placeholder={colorBy === "project" ? "All projects" : "All folders"}
            options={[
              {
                value: "",
                label: colorBy === "project" ? "All projects" : "All folders",
              },
              ...folders.map((f) => ({
                value: f,
                label:
                  colorBy === "project"
                    ? data.nodes.find((n) => n.project_id === f)
                        ?.project_name || f
                    : folderLabel(f),
                leading: (
                  <span
                    className="graph-swatch"
                    style={{
                      background: PALETTE[folders.indexOf(f) % PALETTE.length],
                    }}
                  />
                ),
              })),
            ]}
            onChange={setFolder}
          />
          {tags.length > 0 && (
            <Combobox
              className="filter-picker"
              label="Tag"
              value={tag}
              placeholder="All tags"
              options={[
                { value: "", label: "All tags" },
                ...tags.map((t) => ({ value: t, label: t })),
              ]}
              onChange={setTag}
            />
          )}
          <Combobox
            className="filter-picker"
            label="Evidence"
            value={evidence}
            placeholder="Any evidence"
            options={[
              { value: "", label: "Any evidence" },
              ...Object.entries(EVIDENCE_LABEL).map(([value, label]) => ({
                value,
                label,
              })),
            ]}
            onChange={setEvidence}
          />
          <div className="segmented" role="group" aria-label="Focus">
            {(
              [
                [0, "All"],
                [1, "Focus 1"],
                [2, "Focus 2"],
              ] as const
            ).map(([d, label]) => (
              <button
                key={d}
                aria-pressed={focusDepth === d}
                disabled={d > 0 && !sel}
                title={
                  d
                    ? `Only the selected page and pages within ${d} link${d > 1 ? "s" : ""}`
                    : "Every page"
                }
                onClick={() => setFocusDepth(d)}
              >
                {label}
              </button>
            ))}
          </div>
          {unlinkedCount > 0 && (
            <label className="graph-check">
              <input
                type="checkbox"
                checked={showUnlinked}
                onChange={(e) => setShowUnlinked(e.target.checked)}
              />
              Unlinked ({unlinkedCount})
            </label>
          )}
          {!load && (
            <label className="graph-check">
              <input
                type="checkbox"
                checked={showSources}
                onChange={(e) => setShowSources(e.target.checked)}
              />
              Sources
            </label>
          )}
        </div>
      )}
      {data && empty && (
        <div className="empty-state">
          <div className="empty-icon">
            <Network size={28} />
          </div>
          <h2>
            {pageCount === 0 ? "No pages yet" : "No links between pages yet"}
          </h2>
          <p>
            {pageCount === 0
              ? "Add knowledge, and the pages MACE writes appear here with the links between them."
              : "Reorganise links related pages."}
          </p>
          {pageCount > 0 && onOpenHealth && (
            <button onClick={onOpenHealth}>Open Wiki health</button>
          )}
        </div>
      )}
      {data && !empty && (
        <div className={"graph-stage" + (sel ? " with-panel" : "")}>
          <div className="graph-space" hidden={listView}>
            <div
              className="graph-canvas"
              ref={box}
              hidden={!canRender}
              role="img"
              aria-label={`Graph of ${shown.nodes.length} nodes and ${shown.edges.length} links. Use List view for a readable list.`}
              data-mode={mode}
              data-ready={ready ? "true" : "false"}
            />
            <div
              className="graph-clusters"
              ref={clusterBox}
              aria-hidden="true"
            />
            {!canRender && (
              <div className="graph-canvas graph-fallback">
                <p>
                  <strong>3D needs WebGL.</strong> This browser has it turned
                  off. The 2D graph works without it.
                </p>
                <button onClick={() => setMode("2d")}>Show 2D</button>
              </div>
            )}
            <div
              className="graph-mode-pill graph-colour"
              role="group"
              aria-label="Colour by"
            >
              {(
                [
                  ["group", colorBy === "project" ? "Project" : "Folder"],
                  ["evidence", "Evidence"],
                ] as const
              ).map(([k, label]) => (
                <button
                  key={k}
                  aria-pressed={colorMode === k}
                  title={
                    k === "evidence"
                      ? "Colour pages by how well sources back them"
                      : `Colour pages by ${label.toLowerCase()}`
                  }
                  onClick={() => setColorMode(k)}
                >
                  {label}
                </button>
              ))}
            </div>
            <ul className="graph-legend" aria-hidden="true">
              {colorMode === "group" &&
                folders.length <= PALETTE.length &&
                folders.map((f, i) => (
                  <li key={f}>
                    <span
                      className="graph-swatch"
                      style={{ background: PALETTE[i] }}
                    />
                    {colorBy === "project"
                      ? data.nodes.find((n) => n.project_id === f)
                          ?.project_name || f
                      : folderLabel(f)}
                  </li>
                ))}
              {colorMode === "evidence" &&
                Object.entries(EVIDENCE_LABEL).map(([k, label]) => (
                  <li key={k}>
                    <span
                      className="graph-swatch"
                      style={{ background: EVIDENCE_COLOR[k] }}
                    />
                    {label}
                  </li>
                ))}
              {colorMode === "evidence" && (
                <li>
                  <span
                    className="graph-swatch"
                    style={{ background: UNCHECKED }}
                  />
                  Not checked
                </li>
              )}
              {colorMode === "group" &&
                shown.nodes.some((n) => n.kind === "page" && !n.degree) && (
                  <li>
                    <span
                      className="graph-swatch small"
                      style={{ background: UNLINKED }}
                    />
                    Unlinked
                  </li>
                )}
              {showSources && (
                <li>
                  <span
                    className="graph-swatch"
                    style={{ background: SOURCE_COLOR }}
                  />
                  Source
                </li>
              )}
              {data.edges.some((e) => e.kind === "connection") && (
                <li>
                  <span className="graph-dash" /> Other project
                </li>
              )}
              {data.edges.some((e) => e.kind === "conflict") && (
                <li>
                  <span className="graph-dash conflict" /> Open conflict
                </li>
              )}
            </ul>
            <div className="graph-dock">
              <p className="graph-caption">
                {[
                  load ? "Workspace" : projectName || "This project",
                  `${pageCount} page${pageCount === 1 ? "" : "s"}`,
                  `${pageLinks} link${pageLinks === 1 ? "" : "s"}`,
                ].join(" · ")}
              </p>
              <div className="graph-controls">
                <div className="graph-mode-pill" role="group" aria-label="Zoom">
                  <button
                    aria-label="Zoom out"
                    title="Zoom out"
                    onClick={() => zoomBy(1 / 1.5)}
                  >
                    <ZoomOut size={15} />
                  </button>
                  <button
                    aria-label="Fit to view"
                    title="Fit to view"
                    onClick={() => graph.current && fit(graph.current, 500)}
                  >
                    <Maximize2 size={14} />
                  </button>
                  <button
                    aria-label="Zoom in"
                    title="Zoom in"
                    onClick={() => zoomBy(1.5)}
                  >
                    <ZoomIn size={15} />
                  </button>
                </div>
                <div
                  className="graph-mode-pill"
                  role="group"
                  aria-label="Graph view"
                >
                  {(
                    [
                      ["2d", "2D"],
                      ["3d", "3D"],
                    ] as const
                  ).map(([k, label]) => (
                    <button
                      key={k}
                      aria-pressed={mode === k}
                      onClick={() => setMode(k)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </div>
          {listView && (
            <div className="graph-list">
              <table>
                <caption className="sr-only">
                  Pages and the pages they link to
                </caption>
                <thead>
                  <tr>
                    <th scope="col">Page</th>
                    <th scope="col">
                      {colorBy === "project" ? "Project" : "Folder"}
                    </th>
                    <th scope="col">Evidence</th>
                    <th scope="col">Links to</th>
                    <th scope="col">Linked from</th>
                  </tr>
                </thead>
                <tbody>
                  {[...shown.nodes]
                    .sort((a, b) => a.title.localeCompare(b.title))
                    .map((n) => (
                      <tr key={n.id}>
                        <th scope="row">
                          <button
                            className="link-button"
                            onClick={() => setSelected(n.id)}
                          >
                            {n.title}
                          </button>
                        </th>
                        <td>
                          {n.kind === "source"
                            ? "Source"
                            : n.project_name || folderLabel(n.folder)}
                        </td>
                        <td>{n.evidence ? EVIDENCE_LABEL[n.evidence] : "—"}</td>
                        <td>
                          {shown.edges
                            .filter((e) => e.source === n.id)
                            .map((e) => byId.get(e.target)?.title)
                            .join(", ") || "—"}
                        </td>
                        <td>
                          {shown.edges
                            .filter((e) => e.target === n.id)
                            .map((e) => byId.get(e.source)?.title)
                            .join(", ") || "—"}
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          )}
          {sel && (
            <aside
              className="graph-panel"
              aria-label={"About " + sel.title}
              role="region"
            >
              <div className="graph-panel-head">
                <div>
                  <p className="eyebrow">
                    {sel.kind === "source"
                      ? "SOURCE"
                      : (sel.project_name ? sel.project_name + " · " : "") +
                        folderLabel(sel.folder).toUpperCase()}
                  </p>
                  <h2>{sel.title}</h2>
                </div>
                <button
                  className="icon-button"
                  aria-label="Close details"
                  onClick={() => setSelected(null)}
                >
                  <X size={16} />
                </button>
              </div>
              {sel.evidence && (
                <p
                  className={
                    "graph-evidence" +
                    (sel.evidence !== "supported" ? " weak" : "")
                  }
                >
                  {SUPPORT_LABEL[sel.evidence] || "Supported by sources"}
                </p>
              )}
              {sel.summary && <p className="graph-summary">{sel.summary}</p>}
              {outgoing.length > 0 && (
                <>
                  <h3>Links to</h3>
                  <div className="chips">
                    {outgoing.map((e) => chip(e.target, e.kind))}
                  </div>
                </>
              )}
              {incoming.length > 0 && (
                <>
                  <h3>Linked from</h3>
                  <div className="chips">
                    {incoming.map((e) => chip(e.source, e.kind))}
                  </div>
                </>
              )}
              {sel.kind === "page" && (
                <button
                  className="primary"
                  onClick={() =>
                    onOpenPage(sel.concept_id || sel.id, sel.project_id)
                  }
                >
                  Open page
                </button>
              )}
            </aside>
          )}
        </div>
      )}
    </section>
  );
}

export default Graph;
