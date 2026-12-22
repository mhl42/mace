export type DiffLine = {
  kind: "same" | "add" | "del";
  text: string;
  old?: number; // line number in the old text
  new?: number; // line number in the new text
};

// Line diff by longest common subsequence. Pages are small; past a size where the table would
// be too large, it falls back to "everything removed, everything added".
export function diffLines(before: string, after: string): DiffLine[] {
  const a = before ? before.replace(/\r\n/g, "\n").split("\n") : [];
  const b = after ? after.replace(/\r\n/g, "\n").split("\n") : [];
  // Trim the common start and end so the table only covers what changed.
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA--;
    endB--;
  }
  const out: DiffLine[] = [];
  for (let i = 0; i < start; i++)
    out.push({ kind: "same", text: a[i], old: i + 1, new: i + 1 });
  const midA = a.slice(start, endA);
  const midB = b.slice(start, endB);
  if (midA.length * midB.length > 4_000_000) {
    midA.forEach((t, i) =>
      out.push({ kind: "del", text: t, old: start + i + 1 }),
    );
    midB.forEach((t, j) =>
      out.push({ kind: "add", text: t, new: start + j + 1 }),
    );
  } else {
    const n = midA.length;
    const m = midB.length;
    const table = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i--)
      for (let j = m - 1; j >= 0; j--)
        table[i][j] =
          midA[i] === midB[j]
            ? table[i + 1][j + 1] + 1
            : Math.max(table[i + 1][j], table[i][j + 1]);
    let i = 0;
    let j = 0;
    while (i < n || j < m) {
      if (i < n && j < m && midA[i] === midB[j]) {
        out.push({
          kind: "same",
          text: midA[i],
          old: start + i + 1,
          new: start + j + 1,
        });
        i++;
        j++;
      } else if (i < n && (j === m || table[i + 1][j] >= table[i][j + 1])) {
        // Removals first on a tie, so a replaced line reads old, then new.
        out.push({ kind: "del", text: midA[i], old: start + i + 1 });
        i++;
      } else {
        out.push({ kind: "add", text: midB[j], new: start + j + 1 });
        j++;
      }
    }
  }
  // Within each run of changes, every removal comes before every addition, as in a pull request.
  for (let k = 0; k < out.length;) {
    if (out[k].kind === "same") {
      k++;
      continue;
    }
    let end = k;
    while (end < out.length && out[end].kind !== "same") end++;
    const run = out.slice(k, end);
    out.splice(
      k,
      run.length,
      ...run.filter((l) => l.kind === "del"),
      ...run.filter((l) => l.kind === "add"),
    );
    k = end;
  }
  const shift = b.length - a.length;
  for (let i = endA; i < a.length; i++)
    out.push({ kind: "same", text: a[i], old: i + 1, new: i + 1 + shift });
  return out;
}

export function diffStats(lines: DiffLine[]) {
  return {
    added: lines.filter((l) => l.kind === "add").length,
    removed: lines.filter((l) => l.kind === "del").length,
  };
}

// Keep changed lines with a few lines of context; long unchanged runs fold into a gap marker.
export function withContext(
  lines: DiffLine[],
  context = 3,
): (DiffLine | { gap: number })[] {
  const keep = lines.map(() => false);
  lines.forEach((l, i) => {
    if (l.kind !== "same")
      for (
        let k = Math.max(0, i - context);
        k <= Math.min(lines.length - 1, i + context);
        k++
      )
        keep[k] = true;
  });
  const out: (DiffLine | { gap: number })[] = [];
  let gap = 0;
  lines.forEach((l, i) => {
    if (keep[i]) {
      if (gap) out.push({ gap });
      gap = 0;
      out.push(l);
    } else gap++;
  });
  if (gap) out.push({ gap });
  return out;
}

// MACE's own bookkeeping in the frontmatter (the `mace:` and `generated:` blocks) says nothing about
// the knowledge, so the review hides it. Returns the 1-based line numbers to hide. The key is
// exactly `mace` or `generated`: a key that only starts like one, such as `mace:x`, is shown.
const SYSTEM_KEYS = /^(mace|generated):( |$)/;
export function systemLines(markdown: string): Set<number> {
  const hidden = new Set<number>();
  const lines = markdown.replace(/\r\n/g, "\n").split("\n");
  if (lines[0] !== "---") return hidden;
  let inside = false;
  for (let i = 1; i < lines.length; i++) {
    const line = lines[i];
    if (line === "---") break;
    // YAML indents with spaces only. Any other first character starts a new top-level line, also
    // one that JavaScript counts as white space, such as a no-break space at the start of a key.
    if (/^[^ ]/.test(line)) inside = SYSTEM_KEYS.test(line);
    if (inside) hidden.add(i + 1);
  }
  return hidden;
}

export function withoutSystemLines(
  lines: DiffLine[],
  before: string,
  after: string,
): { lines: DiffLine[]; hidden: number } {
  const old = systemLines(before);
  const fresh = systemLines(after);
  const kept = lines.filter((l) =>
    l.kind === "add" ? !fresh.has(l.new!) : !old.has(l.old!),
  );
  return { lines: kept, hidden: lines.length - kept.length };
}
