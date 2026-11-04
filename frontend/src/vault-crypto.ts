// Format v1. AAD binds every blob to its vault and role. Plaintext leaves the
// browser only for explicit model extraction or approved agent disclosures.
export const MAX_VAULT = 64 * 1024 * 1024;
export const MAX_FILE = 20 * 1024 * 1024;
type Sealed = { iv: string; data: string };
export type Envelope = {
  version: 1;
  id: string;
  kdf: "argon2id-64m-t3-p4";
  salt: string;
  password: Sealed;
  recovery: Sealed;
  catalog: Sealed;
  documents: Record<string, Sealed>;
};
export type Entry = {
  id: string;
  title: string;
  filename: string;
  tags: string;
  size: number;
  fields: Record<string, string>;
};
export type Session = {
  envelope: Envelope;
  key: CryptoKey;
  entries: Entry[];
  revision: string | null;
  vaultId?: string;
  vaultEpoch?: number;
};
const encoder = new TextEncoder();
const random = (n: number) => crypto.getRandomValues(new Uint8Array(n));
export const opaqueId = () =>
  Array.from(random(16), (b) => b.toString(16).padStart(2, "0")).join("");
export function base64(bytes: Uint8Array): string {
  let text = "";
  for (let i = 0; i < bytes.length; i += 8192)
    text += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(text);
}
export function unbase64(text: string): Uint8Array<ArrayBuffer> {
  return Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
}
const aes = (bytes: Uint8Array<ArrayBuffer>) =>
  crypto.subtle.importKey("raw", bytes, "AES-GCM", false, [
    "encrypt",
    "decrypt",
  ]);
function aad(envelope: Pick<Envelope, "id">, role: string) {
  return encoder.encode(`mace-vault:1:${envelope.id}:${role}`);
}
export async function seal(
  key: CryptoKey,
  envelope: Pick<Envelope, "id">,
  role: string,
  bytes: Uint8Array<ArrayBuffer>,
): Promise<Sealed> {
  const iv = random(12);
  const data = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv, additionalData: aad(envelope, role) },
    key,
    bytes,
  );
  return { iv: base64(iv), data: base64(new Uint8Array(data)) };
}
async function open(
  key: CryptoKey,
  envelope: Envelope,
  role: string,
  blob: Sealed,
) {
  return new Uint8Array(
    await crypto.subtle.decrypt(
      {
        name: "AES-GCM",
        iv: unbase64(blob.iv),
        additionalData: aad(envelope, role),
      },
      key,
      unbase64(blob.data),
    ),
  );
}
async function passwordKey(
  password: string,
  salt: string,
  signal: AbortSignal,
): Promise<CryptoKey> {
  const worker = new Worker(new URL("./vault-kdf.worker.ts", import.meta.url), {
    type: "module",
  });
  const bytes = await new Promise<Uint8Array<ArrayBuffer>>(
    (resolve, reject) => {
      const cancel = () => {
        worker.terminate();
        reject(new Error("Vault operation cancelled."));
      };
      if (signal.aborted) {
        cancel();
        return;
      }
      signal.addEventListener("abort", cancel, { once: true });
      worker.onmessage = (e) => {
        signal.removeEventListener("abort", cancel);
        worker.terminate();
        resolve(e.data);
      };
      worker.onerror = () => {
        signal.removeEventListener("abort", cancel);
        worker.terminate();
        reject(new Error("Could not derive the vault key."));
      };
      worker.postMessage({ password, salt: unbase64(salt) });
    },
  );
  try {
    return await aes(bytes);
  } finally {
    bytes.fill(0);
  }
}
export async function createVault(password: string, signal: AbortSignal) {
  if (password.length < 12)
    throw new Error("Use a vault passphrase of at least 12 characters.");
  const raw = random(32),
    recovery = random(32);
  const identity = { id: opaqueId() };
  const salt = base64(random(16));
  try {
    const key = await aes(raw);
    const wrapping = await passwordKey(password, salt, signal);
    const envelope: Envelope = {
      version: 1,
      ...identity,
      kdf: "argon2id-64m-t3-p4",
      salt,
      password: await seal(wrapping, identity, "password", raw),
      recovery: await seal(await aes(recovery), identity, "recovery", raw),
      catalog: await seal(key, identity, "catalog", encoder.encode("[]")),
      documents: {},
    };
    return {
      session: { envelope, key, entries: [], revision: null } as Session,
      recoveryKey: base64(recovery),
    };
  } finally {
    raw.fill(0);
    recovery.fill(0);
  }
}
export function validateEnvelope(value: unknown): asserts value is Envelope {
  const e = value as Envelope;
  if (
    !e ||
    e.version !== 1 ||
    !/^[a-f0-9]{32}$/.test(e.id) ||
    e.kdf !== "argon2id-64m-t3-p4" ||
    typeof e.salt !== "string" ||
    unbase64(e.salt).length !== 16 ||
    !e.documents ||
    typeof e.documents !== "object" ||
    Array.isArray(e.documents) ||
    Object.keys(e.documents).length > 200
  )
    throw new Error("Unsupported or invalid vault backup.");
  const expected = [
    "version",
    "id",
    "kdf",
    "salt",
    "password",
    "recovery",
    "catalog",
    "documents",
  ];
  if (Object.keys(e).sort().join() !== expected.sort().join())
    throw new Error("Invalid vault envelope.");
  for (const id of Object.keys(e.documents))
    if (!/^[a-f0-9]{32}$/.test(id))
      throw new Error("Invalid document identifier.");
  for (const blob of [
    e.password,
    e.recovery,
    e.catalog,
    ...Object.values(e.documents),
  ]) {
    if (
      !blob ||
      Object.keys(blob).sort().join() !== "data,iv" ||
      typeof blob.iv !== "string" ||
      typeof blob.data !== "string" ||
      unbase64(blob.iv).length !== 12 ||
      unbase64(blob.data).length < 16
    )
      throw new Error("Invalid encrypted payload.");
  }
  if (
    unbase64(e.password.data).length !== 48 ||
    unbase64(e.recovery.data).length !== 48
  )
    throw new Error("Invalid wrapped key.");
}
export async function unlockVault(
  envelope: Envelope,
  secret: string,
  recovery: boolean,
  signal: AbortSignal,
): Promise<Session> {
  validateEnvelope(envelope);
  let raw: Uint8Array<ArrayBuffer> | undefined;
  try {
    let wrapping: CryptoKey;
    if (recovery) {
      const bytes = unbase64(secret.trim());
      try {
        if (bytes.length !== 32) throw new Error();
        wrapping = await aes(bytes);
      } finally {
        bytes.fill(0);
      }
    } else wrapping = await passwordKey(secret, envelope.salt, signal);
    raw = await open(
      wrapping,
      envelope,
      recovery ? "recovery" : "password",
      recovery ? envelope.recovery : envelope.password,
    );
    const key = await aes(raw);
    const plain = await open(key, envelope, "catalog", envelope.catalog);
    let entries: Entry[];
    try {
      entries = JSON.parse(new TextDecoder().decode(plain));
    } finally {
      plain.fill(0);
    }
    if (
      !Array.isArray(entries) ||
      entries.length !== Object.keys(envelope.documents).length ||
      new Set(entries.map((e) => e.id)).size !== entries.length ||
      entries.some(
        (e) =>
          !e ||
          !Object.hasOwn(envelope.documents, e.id) ||
          typeof e.title !== "string" ||
          typeof e.filename !== "string" ||
          typeof e.tags !== "string" ||
          !Number.isSafeInteger(e.size) ||
          e.size < 0 ||
          e.size > MAX_FILE ||
          !e.fields ||
          Array.isArray(e.fields) ||
          typeof e.fields !== "object" ||
          Object.entries(e.fields).some(
            ([k, v]) => !k || k.length > 100 || typeof v !== "string",
          ),
      )
    )
      throw new Error();
    return { envelope, key, entries, revision: null };
  } catch {
    throw new Error(
      "Could not unlock: incorrect secret, unsupported backup, or damaged vault.",
    );
  } finally {
    raw?.fill(0);
  }
}
export async function readDocument(session: Session, id: string) {
  try {
    return await open(
      session.key,
      session.envelope,
      `document:${id}`,
      session.envelope.documents[id],
    );
  } catch {
    throw new Error(
      "Document authentication failed. The encrypted file may be damaged.",
    );
  }
}
export async function updateCatalog(
  session: Session,
  entries: Entry[],
  documents = session.envelope.documents,
): Promise<Session> {
  const plain = encoder.encode(JSON.stringify(entries));
  try {
    return {
      ...session,
      entries,
      envelope: {
        ...session.envelope,
        documents,
        catalog: await seal(session.key, session.envelope, "catalog", plain),
      },
    };
  } finally {
    plain.fill(0);
  }
}

export function parseFields(text: string): Record<string, string> {
  const fields = Object.fromEntries(
    text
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
  return fields;
}

export async function addDocument(
  session: Session,
  bytes: Uint8Array<ArrayBuffer>,
  filename: string,
  title: string,
  tags: string,
  fields: Record<string, string>,
  check: () => void,
) {
  if (bytes.length > MAX_FILE)
    throw new Error("Documents must be at most 20 MiB.");
  if (session.entries.length >= 200)
    throw new Error("A vault holds at most 200 documents.");
  const id = opaqueId();
  const encrypted = await seal(
    session.key,
    session.envelope,
    `document:${id}`,
    bytes,
  );
  check();
  return await updateCatalog(
    session,
    [
      ...session.entries,
      {
        id,
        title: title.trim() || filename,
        filename,
        tags,
        size: bytes.length,
        fields,
      },
    ],
    { ...session.envelope.documents, [id]: encrypted },
  );
}
export async function changePassphrase(
  session: Session,
  secret: string,
  recovery: boolean,
  next: string,
  signal: AbortSignal,
) {
  if (next.length < 12)
    throw new Error("Use at least 12 characters for the new passphrase.");
  const old = session.envelope;
  const bytes = recovery ? unbase64(secret.trim()) : undefined;
  let raw: Uint8Array<ArrayBuffer> | undefined;
  try {
    const wrapping = bytes
      ? await aes(bytes)
      : await passwordKey(secret, old.salt, signal);
    raw = await open(
      wrapping,
      old,
      recovery ? "recovery" : "password",
      recovery ? old.recovery : old.password,
    );
    const salt = base64(random(16));
    const key = await passwordKey(next, salt, signal);
    return {
      ...session,
      envelope: {
        ...old,
        salt,
        password: await seal(key, old, "password", raw),
      },
    };
  } finally {
    raw?.fill(0);
    bytes?.fill(0);
  }
}
