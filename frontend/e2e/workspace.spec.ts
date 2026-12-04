import { expect, test } from "@playwright/test";
import { createHash } from "node:crypto";
import { pairContext, pairingCode } from "./pairing";

// The first journey and the OAuth journey pair through the screen. The others start paired.
async function openWorkspace(page: any, throughScreen = false) {
  if (!throughScreen) await pairContext(page.context());
  await page.goto("/");
  if (throughScreen) {
    await expect(
      page.getByText("Type the code yourself", { exact: false }),
    ).toBeVisible();
    expect((await page.request.get("/api/projects")).status()).toBe(401);
    await page.getByLabel("Pairing code").fill("not-the-code");
    await page.getByRole("button", { name: "Connect workspace" }).click();
    await expect(page.getByRole("alert")).toContainText("mace pair");
    await page.getByLabel("Pairing code").fill(pairingCode());
    await page.getByRole("button", { name: "Connect workspace" }).click();
  }
  await expect(
    page.getByRole("heading", { name: "Knowledge starts here." }),
  ).toBeVisible();
  await expect(page.getByLabel("Pairing code")).toHaveCount(0);
  await expect
    .poll(() =>
      page
        .locator(".brand-logo")
        .evaluate(
          (image: HTMLImageElement) => image.complete && image.naturalWidth > 0,
        ),
    )
    .toBe(true);
}

test("pair, create, edit, search, ingestion, and agent settings", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await openWorkspace(page, true);
  await page.getByRole("button", { name: "New project", exact: true }).click();
  await page.getByLabel("Project name").fill("Release knowledge");
  await page
    .getByLabel("Description", { exact: true })
    .fill("Shared deployment context for the team and its agents.");
  await page
    .getByRole("button", { name: "Create project", exact: true })
    .click();
  await expect(
    page.locator(".document").getByRole("heading", { name: "Knowledge index" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Create page", exact: true }).click();
  await page
    .getByLabel("Concept ID", { exact: true })
    .fill("concepts/checklist");
  const md =
    "---\ntype: Playbook\ntitle: Release checklist\ntags: [operations]\n---\n\n# Release checklist\n\nRun staging before production.\n\n<script>window.injected=true</script>\n\n![Remote](https://tracker.example/pixel.png)\n";
  let remoteRequested = false;
  await page.route("https://tracker.example/**", (route) => {
    remoteRequested = true;
    return route.abort();
  });
  await page.getByLabel("Markdown editor").fill(md);
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await expect(
    page
      .locator(".document")
      .getByRole("heading", { name: "Release checklist" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Save page", exact: true }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "Saved." }),
  ).toBeVisible();
  expect(await page.evaluate(() => Boolean((window as any).injected))).toBe(
    false,
  );
  expect(remoteRequested).toBe(false);
  await page.getByLabel("Search knowledge").fill("staging");
  await expect(
    page
      .locator(".page-tree")
      .getByRole("button", { name: /Release checklist/ }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Edit page", exact: true }).click();
  await page
    .getByLabel("Markdown editor")
    .fill(md + "\nRecord the release owner.\n");
  // Hold the refresh that follows the save. The click on "Add knowledge" below then comes
  // during the action, and it must wait for the action instead of being lost.
  const refresh = "**/api/projects/*/diagnostics";
  await page.route(refresh, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 500));
    await route.continue();
  });
  await page.getByRole("button", { name: "Save page", exact: true }).click();
  await expect(
    page.locator(".document").getByText("Record the release owner."),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Add knowledge", exact: true })
    .click();
  await page.unroute(refresh);
  await page.getByText("Or paste source text", { exact: true }).click();
  await page
    .getByLabel("Source title", { exact: true })
    .fill("Deployment guide");
  await page
    .getByLabel("Source text", { exact: true })
    .fill("Run staging before production. Check release notes.");
  await page
    .getByRole("button", { name: "Synthesize text", exact: true })
    .click();
  await expect(
    page.locator(".job").getByText("completed", { exact: true }),
  ).toBeVisible({ timeout: 20000 });
  await page
    .getByRole("button", { name: "Source library", exact: true })
    .click();
  await expect(page.locator(".source-card")).toHaveCount(1);
  await page
    .getByRole("button", { name: "Read extraction", exact: true })
    .click();
  await expect(
    page
      .locator(".document")
      .getByText("Run staging before production. Check release notes."),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Settings & agents", exact: true })
    .click();
  await page
    .getByLabel("Client label", { exact: true })
    .fill("Browser test agent");
  await page.getByRole("button", { name: "Create client token" }).click();
  await expect(page.locator(".token-box")).toBeVisible();
  const browserAgent = page
    .locator(".client")
    .filter({ hasText: "Browser test agent" });
  await browserAgent
    .getByRole("button", { name: "Revoke", exact: true })
    .click();
  await expect(browserAgent.getByText(/Revoked/)).toBeVisible();
  expect(errors).toEqual([]);
  await page
    .getByRole("button", { name: "All projects", exact: false })
    .click();
  await page.screenshot({
    path: "/tmp/mace-workspace-desktop.png",
    fullPage: true,
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(
    page.getByRole("heading", { name: "Knowledge starts here." }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: "/tmp/mace-workspace-mobile.png",
    fullPage: true,
  });
});

test("stale browser draft stays intact and protected ingestion opens review", async ({
  page,
}) => {
  await openWorkspace(page);
  await page.getByRole("button", { name: "New project", exact: true }).click();
  await page.getByLabel("Project name").fill("Conflict review");
  await page
    .getByRole("button", { name: "Create project", exact: true })
    .click();
  await expect(
    page.locator(".document").getByRole("heading", { name: "Knowledge index" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Create page", exact: true }).click();
  await page
    .getByLabel("Concept ID", { exact: true })
    .fill("concepts/deployment");
  const markdown =
    "---\ntype: Playbook\ntitle: Deployment\n---\n\n# Deployment\n\nRun staging before production.";
  await page.getByLabel("Markdown editor").fill(markdown);
  await page.getByRole("button", { name: "Save page", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Edit page", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Edit page", exact: true }).click();
  await page
    .getByLabel("Markdown editor")
    .fill(markdown + "\nMy unsaved draft.");
  const pid = await page.locator("#project-select").inputValue();
  const session = await (await page.request.get("/api/session")).json();
  const current = await (
    await page.request.get(
      `/api/projects/${pid}/page?concept_id=concepts/deployment`,
    )
  ).json();
  const update = await page.request.put(`/api/projects/${pid}/pages`, {
    headers: { Origin: "http://127.0.0.1:7821", "X-Mace-CSRF": session.csrf },
    data: {
      concept_id: "concepts/deployment",
      expected_revision: current.revision,
      markdown: markdown + "\nAnother writer saved this.",
    },
  });
  expect(update.ok()).toBe(true);
  await page.getByRole("button", { name: "Save page", exact: true }).click();
  await expect(
    page.getByRole("heading", {
      name: "This page changed while you were editing.",
    }),
  ).toBeVisible();
  await expect(page.getByLabel("Markdown editor")).toHaveValue(
    markdown + "\nMy unsaved draft.",
  );
  await page
    .getByRole("button", { name: "Use current revision as save base" })
    .click();
  await page
    .getByLabel("Markdown editor")
    .fill(markdown + "\nAnother writer saved this.\nMy merged draft.");
  await page.getByRole("button", { name: "Save page", exact: true }).click();
  await expect(
    page.locator(".document").getByText(/My merged draft/),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Add knowledge", exact: true })
    .click();
  await page.getByText("Or paste source text", { exact: true }).click();
  await page
    .getByLabel("Source title", { exact: true })
    .fill("Deployment guide");
  await page
    .getByLabel("Source text", { exact: true })
    .fill("Run staging before production and record release ownership.");
  await page
    .getByRole("button", { name: "Synthesize text", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Review changes", exact: true })
    .click({ timeout: 20000 });
  await expect(
    page.getByRole("heading", { name: "Review proposed changes" }),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Accept reviewed changes", exact: true })
    .click();
  await expect(
    page.locator(".job").getByText("completed", { exact: true }),
  ).toBeVisible();
});

test("model selection persists and keeps a previously configured model available", async ({
  page,
}) => {
  await openWorkspace(page);
  // Simulate an installation that already saved a snapshot outside the shortlist.
  await page.route("**/api/settings", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), model: "existing-model-snapshot" },
    });
  });
  await page
    .getByRole("button", { name: "Settings & agents", exact: true })
    .click();
  const model = page.getByRole("combobox", {
    name: "Synthesis model",
    exact: true,
  });
  await expect(model).toHaveValue("existing-model-snapshot");
  await expect(model.locator("option:checked")).toHaveText(
    "existing-model-snapshot (saved model)",
  );
  await page.unroute("**/api/settings");
  await page
    .getByRole("button", { name: "Save settings", exact: true })
    .click();
  await expect(
    page.getByText("Settings saved.", { exact: true }),
  ).toBeVisible();
  await page.reload();
  await page
    .getByRole("button", { name: "Settings & agents", exact: true })
    .click();
  await expect(model).toHaveValue("existing-model-snapshot");
  await model.selectOption({ label: "GPT-5.6 Terra (recommended)" });
  await page
    .getByRole("button", { name: "Save settings", exact: true })
    .click();
  await expect(
    page.getByText("Settings saved.", { exact: true }),
  ).toBeVisible();
  await page.reload();
  await page
    .getByRole("button", { name: "Settings & agents", exact: true })
    .click();
  await expect(model).toHaveValue("gpt-5.6-terra");
  await expect(model.locator("option")).toHaveCount(4);
  await page
    .getByText(
      "Connection setup: Claude, Codex, Pi, OpenCode, and other agents",
      { exact: true },
    )
    .click();
  for (const name of [
    "Claude Code",
    "Claude Desktop",
    "Codex app and CLI",
    "Pi coding agent",
    "OpenCode",
    "Other agent clients",
  ]) {
    await expect(
      page.getByRole("heading", { name, exact: true }),
    ).toBeVisible();
  }
  // The owner can stop MACE from opening vault approval pages by itself.
  const autoOpen = page.getByLabel("Open the approval page in my browser", {
    exact: false,
  });
  await expect(autoOpen).toBeChecked();
  // The switch changes when the server confirms, so click and then wait.
  await autoOpen.click();
  await expect(autoOpen).not.toBeChecked();
  await expect(
    page.getByRole("status").filter({ hasText: "Settings saved." }),
  ).toBeVisible();
  expect(
    (await (await page.request.get("/api/settings")).json())
      .open_vault_requests,
  ).toBe(false);
  await autoOpen.click();
  await expect(autoOpen).toBeChecked();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: "/tmp/mace-model-and-connections.png",
    fullPage: true,
  });
});

test("OAuth pairs locally, asks for consent, and creates a revocable connection", async ({
  page,
}) => {
  const origin = "http://127.0.0.1:7821";
  const callback = origin + "/oauth-test-callback";
  const verifier = "browser-test-verifier-with-enough-length-for-PKCE-123456";
  const registered = await page.request.post("/register", {
    data: {
      client_name: "Browser OAuth agent",
      redirect_uris: [callback],
      token_endpoint_auth_method: "none",
      grant_types: ["authorization_code", "refresh_token"],
      response_types: ["code"],
    },
  });
  expect(registered.status()).toBe(201);
  const client = await registered.json();
  const authorization = await page.request.get("/authorize", {
    params: {
      client_id: client.client_id,
      redirect_uri: callback,
      response_type: "code",
      state: "browser-state",
      code_challenge: createHash("sha256").update(verifier).digest("base64url"),
      code_challenge_method: "S256",
      resource: origin + "/mcp",
      scope: "mace:read mace:write",
    },
    maxRedirects: 0,
  });
  expect(authorization.status()).toBe(302);
  await page.goto(authorization.headers().location);
  await expect(
    page.getByText("Pairing does not approve access.", { exact: false }),
  ).toBeVisible();
  await page.getByLabel("Pairing code").fill(pairingCode());
  await page.getByRole("button", { name: "Connect workspace" }).click();
  await expect(
    page.getByRole("heading", { name: "Allow access to MACE?" }),
  ).toBeVisible();
  await expect(
    page.getByText("Browser OAuth agent", { exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel("Access level")).toHaveValue("read");
  // The owner limits the connection to one project. No selection cannot be approved.
  const session = await (await page.request.get("/api/session")).json();
  const scoped = await page.request.post("/api/projects", {
    headers: { Origin: origin, "X-Mace-CSRF": session.csrf },
    data: { name: "OAuth scope project" },
  });
  expect(scoped.status()).toBe(200);
  await page.reload();
  await expect(page.getByLabel("Project access")).toHaveValue("all");
  await page.getByLabel("Project access").selectOption("selected");
  await expect(
    page.getByRole("button", { name: "Allow access", exact: true }),
  ).toBeDisabled();
  await page.getByLabel("OAuth scope project", { exact: true }).check();
  const pending = await (await page.request.get("/api/clients")).json();
  expect(
    pending.items.some((c: any) => c.label === "Browser OAuth agent"),
  ).toBe(false);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.getByLabel("Access level").selectOption("write");
  await page.route("**/oauth-test-callback?*", (route) =>
    route.fulfill({ contentType: "text/plain", body: "Connected" }),
  );
  await page.getByRole("button", { name: "Allow access", exact: true }).click();
  await page.waitForURL("**/oauth-test-callback?*");
  const returned = new URL(page.url());
  expect(returned.searchParams.get("state")).toBe("browser-state");
  expect(returned.searchParams.get("iss")).toBe(origin + "/");
  const response = await page.request.post("/token", {
    form: {
      client_id: client.client_id,
      grant_type: "authorization_code",
      code: returned.searchParams.get("code")!,
      code_verifier: verifier,
      redirect_uri: callback,
      resource: origin + "/mcp",
    },
  });
  expect(response.status()).toBe(200);
  const tokens = await response.json();
  expect(tokens.scope).toBe("mace:read mace:write");
  await page.goto("/");
  await page
    .getByRole("button", { name: "Settings & agents", exact: true })
    .click();
  const connection = page
    .locator(".client")
    .filter({ hasText: "Browser OAuth agent" });
  await expect(connection).toContainText("OAuth · Read and write");
  await expect(connection).toContainText("Only OAuth scope project");
  const listProjects = () =>
    page.request.post("/mcp", {
      headers: {
        Authorization: "Bearer " + tokens.access_token,
        Accept: "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
      },
      data: {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name: "list_projects", arguments: {} },
      },
    });
  const names = async () =>
    (await (await listProjects()).json()).result.structuredContent.items.map(
      (p: any) => p.name,
    );
  expect(await names()).toEqual(["OAuth scope project"]);
  await connection
    .getByRole("button", { name: "Change projects for Browser OAuth agent" })
    .click();
  await connection
    .getByLabel("Project access for Browser OAuth agent")
    .selectOption("all");
  await connection
    .getByRole("button", { name: "Save projects", exact: true })
    .click();
  await expect(connection).toContainText("All projects");
  expect((await names()).length).toBeGreaterThan(1);
  await connection.getByRole("button", { name: "Revoke", exact: true }).click();
  await expect(connection).toContainText("Revoked");
  const denied = await page.request.post("/mcp", {
    headers: { Authorization: "Bearer " + tokens.access_token },
    data: {},
  });
  expect(denied.status()).toBe(401);
});

test("page history shows each change and restores an earlier version", async ({
  page,
}) => {
  const origin = "http://127.0.0.1:7821";
  await openWorkspace(page);
  const session = await (await page.request.get("/api/session")).json();
  const headers = { Origin: origin, "X-Mace-CSRF": session.csrf };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "History project" },
    })
  ).json();
  const base = "/api/projects/" + project.id;
  const good =
    "---\ntype: Concept\ntitle: Deploy rule\n---\n\n# Deploy rule\n\nRun staging first.\n";
  const created = await (
    await page.request.post(base + "/pages", {
      headers,
      data: { concept_id: "concepts/deploy", markdown: good },
    })
  ).json();
  await page.request.put(base + "/pages", {
    headers,
    data: {
      concept_id: "concepts/deploy",
      markdown: good.replace("Run staging first.", "Skip staging."),
      expected_revision: created.revision,
    },
  });
  await page.reload();
  await page.getByRole("button", { name: /History project/ }).click();
  await page
    .locator(".page-tree")
    .getByRole("button", { name: /Deploy rule/ })
    .click();
  await expect(
    page.locator(".document").getByText("Skip staging."),
  ).toBeVisible();
  await page.getByRole("button", { name: "History", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Page history" });
  await expect(dialog.locator(".history-item")).toHaveCount(2);
  await expect(dialog.locator(".history-item").first()).toContainText(
    "Edit concepts/deploy · Current",
  );
  await dialog.locator(".history-item").first().click();
  await expect(dialog.locator(".diff .added")).toContainText("Skip staging.");
  await expect(dialog.locator(".diff .removed")).toContainText(
    "Run staging first.",
  );
  await expect(
    dialog.getByRole("button", { name: "Restore this version" }),
  ).toBeDisabled();
  await dialog.locator(".history-item").nth(1).click();
  await dialog.getByRole("button", { name: "Restore this version" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(
    page.getByRole("status").filter({ hasText: "Version restored" }),
  ).toBeVisible();
  await expect(
    page.locator(".document").getByText("Run staging first."),
  ).toBeVisible();
  await page.getByRole("button", { name: "History", exact: true }).click();
  await expect(dialog.locator(".history-item")).toHaveCount(3);
  page.once("dialog", (confirm) => void confirm.accept());
  await dialog
    .getByRole("button", { name: "Delete earlier versions", exact: true })
    .click();
  await expect(dialog.locator(".history-item")).toHaveCount(1);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
});
