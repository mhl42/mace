import { argon2id } from "@noble/hashes/argon2.js";

self.onmessage = (
  event: MessageEvent<{ password: string; salt: Uint8Array }>,
) => {
  const password = new TextEncoder().encode(event.data.password);
  try {
    const key = argon2id(password, event.data.salt, {
      m: 65536,
      t: 3,
      p: 4,
      dkLen: 32,
      version: 0x13,
    });
    self.postMessage(key, { transfer: [key.buffer] });
  } finally {
    password.fill(0);
    self.close();
  }
};
