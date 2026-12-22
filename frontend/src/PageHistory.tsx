import { useEffect, useState } from "react";
import { X } from "lucide-react";
import { api, allItems } from "./api";
import { useDialog } from "./useDialog";

type Entry = {
  seq: number;
  revision: string | null;
  at: string;
  actor: string;
  actor_label: string | null;
  message: string;
  deleted: boolean;
  current: boolean;
};
type Detail = Entry & {
  markdown: string | null;
  diff: string;
  diff_simplified?: boolean;
};

const actorName = (entry: Entry) =>
  entry.actor_label
    ? entry.actor_label + " (" + entry.actor + ")"
    : entry.actor === "human:owner"
      ? "You"
      : entry.actor === "external:filesystem"
        ? "Edit outside MACE"
        : entry.actor;

export function PageHistory({
  prefix,
  conceptId,
  currentRevision,
  readOnly,
  onClose,
  onRestored,
}: {
  prefix: string;
  conceptId: string;
  currentRevision: string;
  readOnly: boolean;
  onClose: () => void;
  onRestored: (page: any) => void;
}) {
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const query = "concept_id=" + encodeURIComponent(conceptId);
  const dialog = useDialog<HTMLElement>(() => {
    if (!busy) onClose();
  });

  async function run(action: () => Promise<void>) {
    setError("");
    setBusy(true);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void run(async () =>
      setEntries(await allItems(prefix + "/history?" + query)),
    );
  }, [prefix, conceptId]);

  return (
    <div className="modal-backdrop">
      <section
        className="modal wide"
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-labelledby="history-title"
      >
        <button className="close" aria-label="Close history" onClick={onClose}>
          <X size={20} />
        </button>
        <h2 id="history-title">Page history</h2>
        <p>
          Each change to this page, with the person or agent that made it.
          History stays on this computer and is not part of an export.
        </p>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div className="history-layout">
          <div className="history-list">
            {entries?.map((entry) => (
              <button
                className={
                  "history-item" +
                  (detail?.seq === entry.seq ? " selected" : "")
                }
                key={entry.seq}
                disabled={busy}
                onClick={() =>
                  void run(async () =>
                    setDetail({
                      ...entry,
                      ...(await api<Detail>(
                        prefix + "/history/" + entry.seq + "?" + query,
                      )),
                    }),
                  )
                }
              >
                <strong>
                  {entry.message || "Change"}
                  {entry.current ? " · Current" : ""}
                  {entry.deleted ? " · Deleted" : ""}
                </strong>
                <small>
                  {actorName(entry)} · {new Date(entry.at).toLocaleString()}
                </small>
              </button>
            ))}
            {entries?.length === 0 && (
              <p className="muted small">
                No changes are recorded for this page yet.
              </p>
            )}
            {entries && entries.length > 1 && (
              <button
                className="subtle"
                disabled={busy}
                onClick={() => {
                  if (
                    window.confirm(
                      "Permanently delete the earlier versions of this page? The current page stays.",
                    )
                  )
                    void run(async () => {
                      setEntries(
                        (await api(prefix + "/history?" + query, "DELETE"))
                          .items,
                      );
                      setDetail(null);
                    });
                }}
              >
                Delete earlier versions
              </button>
            )}
          </div>
          <div className="history-detail">
            {detail ? (
              <>
                <h3>What this change did</h3>
                {detail.diff_simplified && (
                  <p className="muted small">
                    This change is too large to compare line by line. It shows
                    every line between the first and the last change as removed
                    and added.
                  </p>
                )}
                {detail.diff ? (
                  <pre className="diff" aria-label="Change">
                    {detail.diff.split("\n").map((line, index) => (
                      <span
                        key={index}
                        className={
                          line.startsWith("+") && !line.startsWith("+++")
                            ? "added"
                            : line.startsWith("-") && !line.startsWith("---")
                              ? "removed"
                              : ""
                        }
                      >
                        {line + "\n"}
                      </span>
                    ))}
                  </pre>
                ) : (
                  <p className="muted small">No text changed.</p>
                )}
                {detail.markdown !== null && (
                  <details>
                    <summary>Full page at this version</summary>
                    <pre>{detail.markdown}</pre>
                  </details>
                )}
                <div className="actions">
                  <button
                    className="primary"
                    disabled={
                      busy ||
                      readOnly ||
                      detail.current ||
                      detail.markdown === null
                    }
                    onClick={() =>
                      void run(async () =>
                        onRestored(
                          await api(prefix + "/restore", "POST", {
                            concept_id: conceptId,
                            seq: detail.seq,
                            expected_revision: currentRevision,
                          }),
                        ),
                      )
                    }
                  >
                    Restore this version
                  </button>
                </div>
              </>
            ) : (
              <p className="muted">Select a change to see it.</p>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
