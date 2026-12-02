import type { BrowserContext } from "@playwright/test";
import { execFileSync } from "node:child_process";

const origin = "http://127.0.0.1:7821";

// Each call replaces the service's current one-time code, as `mace pair` does for the owner.
export function pairingCode() {
  return execFileSync(
    "../.venv/bin/mace",
    ["pair", "--data-dir", process.env.MACE_TEST_DATA!],
    { encoding: "utf8" },
  ).trim();
}

// Gives a browser context an owner session without the pairing screen.
export async function pairContext(context: BrowserContext) {
  const response = await context.request.post(origin + "/api/pair", {
    headers: { Origin: origin },
    data: { code: pairingCode() },
  });
  if (!response.ok()) throw new Error("Pairing failed: " + response.status());
}
