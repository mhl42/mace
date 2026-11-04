import { defineConfig } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
process.env.MACE_TEST_DATA ||= mkdtempSync(join(tmpdir(), "mace-browser-"));
export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  timeout: 45000,
  use: {
    actionTimeout: 15000,
    baseURL: "http://127.0.0.1:7821",
    viewport: { width: 1440, height: 1000 },
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  webServer: {
    command: "../.venv/bin/python ../tests/browser_server.py",
    url: "http://127.0.0.1:7821/api/health",
    reuseExistingServer: false,
    timeout: 30000,
  },
});
