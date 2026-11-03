import { api } from "./api";
import { base64, readDocument, type Entry, type Session } from "./vault-crypto";

export type AccessRequest = {
  id: string;
  client_id: string;
  client_label: string;
  purpose: string;
  mode: "fields" | "document";
  fields: string[];
};
export type Requests = {
  epoch: number;
  items: AccessRequest[];
  limits?: { max_document_bytes: number; max_upload_bytes: number };
};
export type Approval = AccessRequest & {
  epoch: number;
  status: "pending" | "approved" | "denied" | "failed";
  expires_in: number;
  limits: { max_document_bytes: number; max_upload_bytes: number };
  error?: { code: string; message: string };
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

// Both browser approval surfaces use the same disclosure checks and failure path.
export async function sendVaultDecision({
  request,
  allow,
  session,
  entry,
  epoch,
  maxFile,
  check,
}: {
  request: AccessRequest;
  allow: boolean;
  session: Session | null;
  entry: Entry | undefined;
  epoch: number;
  maxFile: number;
  check: () => void;
}) {
  try {
    let payload: Record<string, unknown> | undefined;
    if (allow) {
      if (!session || !entry)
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
        if (entry.size > maxFile)
          throw new DeliveryError(
            "FILE_TOO_LARGE",
            `Agent file sharing supports documents up to ${maxFile / 1024 / 1024} MiB. The agent will be notified.`,
          );
        let bytes: Uint8Array<ArrayBuffer>;
        try {
          bytes = await readDocument(session, entry.id);
        } catch {
          throw new DeliveryError(
            "DECRYPTION_FAILED",
            "Document authentication failed. The encrypted file may be damaged. The agent will be notified.",
          );
        }
        try {
          if (bytes.length > maxFile)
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
      epoch,
      ...(payload ? { payload } : {}),
    });
    check();
  } catch (failure) {
    check();
    // Never send local exception text, which may contain confidential data.
    const code =
      failure instanceof DeliveryError ? failure.code : "DELIVERY_FAILED";
    await api("/vault/requests/" + request.id, "POST", {
      allow: false,
      epoch,
      error_code: code,
    }).catch(() => {});
    check();
    throw failure;
  }
}
