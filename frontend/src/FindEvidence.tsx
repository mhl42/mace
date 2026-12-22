import { useState } from "react";
import { SearchCheck } from "lucide-react";
import { api, ApiError } from "./api";
import { tokensText } from "./estimate";

// What finding evidence would send, from POST /find-evidence without confirm.
export type EvidenceEstimate = {
  title: string;
  pages: number;
  paragraphs: number;
  searched: number;
  without_passages: number;
  too_large: string[];
  capped?: boolean;
  capped_paragraphs?: number;
  model_calls: number;
  input_bytes: number;
  approx_input_tokens: number;
  max_output_tokens: number | null;
  model: string | null;
  note: string;
};

// A paragraph a run found nothing for, or found contradicted, from GET /evidence.
export type EvidenceResult = {
  concept_id: string;
  page_title: string;
  revision: string;
  excerpt: string;
  outcome: "contradicted" | "not_found";
  source_id: string | null;
  source_title: string | null;
  section: string;
  quote: string;
  explanation: string;
  searched: boolean;
};

// Which pages a run checks: every folder, some folders, or one page.
export type EvidenceTarget =
  | { scope: "all" }
  | { scope: "folders"; folders: string[] }
  | { scope: "page"; concept_id: string };

const fmt = (n: number | undefined | null) => (n ?? 0).toLocaleString();
const plural = (n: number, one: string, many = one + "s") =>
  `${fmt(n)} ${n === 1 ? one : many}`;

export const evidenceEstimate = (
  prefix: string,
  target: EvidenceTarget,
  model?: string,
) =>
  api<EvidenceEstimate>(prefix + "/find-evidence", "POST", {
    ...target,
    ...(model ? { model } : {}),
    confirm: false,
  });

export const startEvidence = (
  prefix: string,
  target: EvidenceTarget,
  model?: string,
) =>
  api(prefix + "/find-evidence", "POST", {
    ...target,
    ...(model ? { model } : {}),
    confirm: true,
  });

export const EVIDENCE_STARTED =
  "Finding evidence. Proposed citations wait for your review under the bell.";

// The estimate of a Find evidence run and its Start, where the run was asked for.
export function EvidenceEstimateView({
  data,
  settingsModel,
  busy,
  readOnly,
  starting,
  onCancel,
  onStart,
}: {
  data: EvidenceEstimate;
  settingsModel?: string;
  busy: boolean;
  readOnly: boolean;
  starting: boolean;
  onCancel: () => void;
  onStart: () => void;
}) {
  const nothing = data.paragraphs === 0;
  return (
    <div className="estimate" role="status" aria-label="Estimate">
      {nothing ? (
        <p>Every paragraph here already cites a source.</p>
      ) : (
        <>
          <p>
            <strong>
              {plural(data.paragraphs, "paragraph")} without a citation ·{" "}
              {plural(data.model_calls, "model call")}
            </strong>
            {data.pages > 1 && ` on ${plural(data.pages, "page")}`}
          </p>
          {data.without_passages > 0 && (
            <p className="muted small">
              {data.without_passages === data.paragraphs
                ? data.paragraphs === 1
                  ? "No source in this project shares its words, so nothing goes to the model: it will be listed as having no evidence."
                  : "No source in this project shares their words, so nothing goes to the model: they will be listed as having no evidence."
                : `${plural(data.without_passages, "paragraph")} share${data.without_passages === 1 ? "s" : ""} no words with any source and will be listed as having no evidence, without a model call.`}
            </p>
          )}
          {data.capped && (
            <p className="muted small">
              This estimate is partial:{" "}
              {plural(data.capped_paragraphs ?? 0, "paragraph")} could only be
              compared with part of the sources, so a better passage may be
              missed.
            </p>
          )}
          {data.model_calls > 0 && (
            <p className="muted small">
              Input up to {tokensText(data.approx_input_tokens)}
              {data.max_output_tokens
                ? ` and at most ${fmt(data.max_output_tokens)} output tokens`
                : ""}
              , with {data.model || settingsModel || "the model in Settings"}.
              Only citations are proposed, never new wording, and you review
              them first.
            </p>
          )}
        </>
      )}
      <div className="actions">
        <button disabled={busy} onClick={onCancel}>
          Cancel
        </button>
        <button
          className="primary"
          disabled={busy || readOnly || nothing}
          onClick={onStart}
        >
          {starting ? "Starting…" : "Start"}
        </button>
      </div>
    </div>
  );
}

function message(e: unknown) {
  if (e instanceof ApiError && e.status === 404)
    return "This MACE service can't find evidence yet. Update MACE, then try again.";
  return e instanceof Error ? e.message : "Something went wrong.";
}

// "Find evidence" for one page, for the page view's evidence banner: its button, and its
// estimate with Start, which the banner shows below its heading.
export function usePageEvidence({
  prefix,
  conceptId,
  disabled,
  readOnly,
  onStarted,
  onError,
}: {
  prefix: string;
  conceptId: string;
  disabled: boolean;
  readOnly: boolean;
  onStarted: (message: string) => Promise<void> | void;
  onError: (message: string) => void;
}) {
  const [estimate, setEstimate] = useState<{
    cid: string;
    data: EvidenceEstimate;
  } | null>(null);
  const [pending, setPending] = useState<"estimate" | "start" | null>(null);
  const target: EvidenceTarget = { scope: "page", concept_id: conceptId };
  // An estimate belongs to the page it was made for.
  const data = estimate?.cid === conceptId ? estimate.data : null;
  async function run(kind: "estimate" | "start") {
    setPending(kind);
    try {
      if (kind === "estimate")
        setEstimate({
          cid: conceptId,
          data: await evidenceEstimate(prefix, target),
        });
      else {
        await startEvidence(prefix, target);
        setEstimate(null);
        await onStarted(EVIDENCE_STARTED);
      }
    } catch (e) {
      onError(message(e));
    } finally {
      setPending(null);
    }
  }
  const button = (
    <button
      className="primary"
      disabled={disabled || pending !== null}
      aria-expanded={!!data}
      onClick={() => (data ? setEstimate(null) : void run("estimate"))}
    >
      <SearchCheck size={15} />
      {pending === "estimate" ? "Estimating…" : "Find evidence"}
    </button>
  );
  const view = data && (
    <EvidenceEstimateView
      data={data}
      busy={pending !== null}
      readOnly={readOnly}
      starting={pending === "start"}
      onCancel={() => setEstimate(null)}
      onStart={() => void run("start")}
    />
  );
  return { button, view };
}
