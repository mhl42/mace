import { expect, test } from "@playwright/test";
import { createHash } from "node:crypto";
import { pairContext, pairingCode } from "./pairing";

// The first journey and the OAuth journey pair through the screen. The others start paired.
// Custom dropdowns: the trigger button carries the chosen value in data-value.
async function choose(page: any, label: string, option: string | RegExp) {
  await page.getByRole("button", { name: label, exact: true }).click();
  await page
    .getByRole("listbox", { name: label })
    .getByRole("option", { name: option })
    .click();
}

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
        .locator(".brand-logo:visible")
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
  await page
    .locator("strong:not(.connection-guide *)", {
      hasText: /^Or paste source text$/,
    })
    .click();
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
  // The ingested text shows first; the snapshot of the page it revised sits behind a filter.
  const filter = page.getByRole("group", { name: "Show sources" });
  await expect(
    filter.getByRole("button", { name: /Captured sources/ }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByText("Page snapshot", { exact: true })).toHaveCount(0);
  await filter.getByRole("button", { name: /Page snapshots/ }).click();
  await expect(
    page.locator(".source-card").getByText("Page snapshot", { exact: true }),
  ).not.toHaveCount(0);
  await filter.getByRole("button", { name: /Captured sources/ }).click();
  const ingested = page.locator(".source-card");
  await expect(ingested).toHaveCount(1);
  await ingested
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
  const pid = await page
    .getByRole("button", { name: "Active project", exact: true })
    .getAttribute("data-value");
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
  await page
    .locator("strong:not(.connection-guide *)", {
      hasText: /^Or paste source text$/,
    })
    .click();
  await page
    .getByLabel("Source title", { exact: true })
    .fill("Deployment guide");
  await page
    .getByLabel("Source text", { exact: true })
    .fill("Run staging before production and record release ownership.");
  await page
    .getByRole("button", { name: "Synthesize text", exact: true })
    .click();
  // Proposals are reviewed on the Reviews screen, not in Add knowledge.
  await page
    .getByRole("button", { name: "Open in Reviews" })
    .click({ timeout: 20000 });
  await expect(page).toHaveURL(/\/reviews$/);
  await expect(
    page.getByRole("button", { name: /^Reviews/ }).locator(".nav-count"),
  ).toHaveText("1");
  const reviewButton = page.getByRole("button", {
    name: "Review changes",
    exact: true,
  });
  await expect(reviewButton).toBeVisible({ timeout: 20000 });

  // The page changes after the model wrote its proposal: accepting would undo that change.
  const latest = await (
    await page.request.get(
      `/api/projects/${pid}/page?concept_id=concepts/deployment`,
    )
  ).json();
  const later = await page.request.put(`/api/projects/${pid}/pages`, {
    headers: { Origin: "http://127.0.0.1:7821", "X-Mace-CSRF": session.csrf },
    data: {
      concept_id: "concepts/deployment",
      expected_revision: latest.revision,
      markdown: latest.markdown + "\nA change after the proposal.",
    },
  });
  expect(later.ok()).toBe(true);
  await reviewButton.click();
  await expect(page.getByRole("alert")).toContainText(
    "based on an older version of concepts/deployment",
  );
  const acceptButton = page.getByRole("button", {
    name: "Accept reviewed changes",
    exact: true,
  });
  await expect(acceptButton).toBeDisabled();
  const again = page.waitForResponse((r) => r.url().endsWith("/retry"));
  await page.getByRole("button", { name: "Synthesize again" }).click();
  expect((await again).ok()).toBe(true);
  // The new proposal is written in the background: wait for it before opening it.
  await expect
    .poll(
      async () =>
        (
          await (await page.request.get(`/api/projects/${pid}/jobs`)).json()
        ).items.some((j: any) => j.state === "needs_review"),
      { timeout: 30000 },
    )
    .toBe(true);
  await page.reload();

  await reviewButton.click({ timeout: 20000 });
  await expect(
    page.getByRole("heading", { name: "Review proposed changes" }),
  ).toBeVisible();
  // The proposal is shown as a diff per page, decided page by page.
  const file = page.getByRole("article", { name: "concepts/deployment" });
  await expect(file.getByRole("table", { name: "Changes" })).toBeVisible();
  await page.getByRole("button", { name: "Split", exact: true }).click();
  await expect(
    file.getByRole("table", { name: "Changes side by side" }),
  ).toBeVisible();
  const gap = file.getByRole("button", { name: /^Show \d+ unchanged line/ });
  if (await gap.count()) await gap.first().click();
  await expect(
    file.getByText("A change after the proposal.").first(),
  ).toBeVisible();
  await page.getByRole("tab", { name: /Notes and sources/ }).click();
  await expect(
    page.getByRole("heading", { name: "What the model noted" }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Request changes", exact: true }),
  ).toBeDisabled();
  await page.getByRole("tab", { name: /Pages changed/ }).click();
  await file.getByRole("button", { name: "Accept", exact: true }).click();
  // Decided: the proposal leaves Reviews, and Add knowledge shows it completed.
  await expect(page.getByText("Nothing waits for you.")).toBeVisible();
  await page
    .getByRole("button", { name: "Add knowledge", exact: true })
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
  const model = page.getByRole("button", {
    name: "Synthesis model",
    exact: true,
  });
  await expect(model).toHaveAttribute("data-value", "existing-model-snapshot");
  await model.click();
  await expect(
    page.getByRole("option", { name: /existing-model-snapshot.*Saved model/ }),
  ).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Escape");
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
  await expect(model).toHaveAttribute("data-value", "existing-model-snapshot");
  await choose(page, "Synthesis model", "GPT-5.6 Terra (recommended)");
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
  await expect(model).toHaveAttribute("data-value", "gpt-5.6-terra");
  await model.click();
  await expect(
    page.getByRole("listbox", { name: "Synthesis model" }).getByRole("option"),
  ).toHaveCount(3);
  await page.keyboard.press("Escape");
  // Each provider keeps its own model list; switching clears the other provider's model.
  const provider = page.getByRole("button", {
    name: "Provider",
    exact: true,
  });
  await choose(page, "Provider", "Anthropic (Claude)");
  await expect(
    page.getByText("Switched to Anthropic (Claude).", { exact: false }),
  ).toBeVisible();
  await expect(model).toHaveAttribute("data-value", "");
  await choose(page, "Synthesis model", "Claude Opus 5.6 (recommended)");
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
  await expect(provider).toHaveAttribute("data-value", "anthropic");
  await expect(model).toHaveAttribute("data-value", "claude-opus-5-6");
  // Budgets follow the model: Claude Opus 5.6 has a 1M-token window.
  await expect(
    page.getByText("Input 931,904 bytes · output 64,000 tokens.", {
      exact: true,
    }),
  ).toBeVisible();
  await page.getByLabel("Set budgets from the model").uncheck();
  await expect(
    page.getByLabel("Input budget (bytes)", { exact: true }),
  ).toHaveAttribute("max", "931904");
  await page.getByLabel("Set budgets from the model").check();
  await choose(page, "Provider", "Local server (LM Studio, Ollama, llama.cpp)");
  await expect(page.getByLabel("Server URL", { exact: true })).toHaveValue(
    "http://127.0.0.1:1234/v1",
  );
  await choose(page, "Provider", "OpenAI");
  await expect(provider).toHaveAttribute("data-value", "openai");
  await page
    .getByText(
      "Connection setup: Claude, Codex, Pi, OpenCode, and other agents",
      { exact: true },
    )
    .click();
  for (const name of [
    "Claude Code",
    "Claude Desktop",
    "Codex",
    "Other agents",
    "Hosted chats: claude.ai and ChatGPT",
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
  // Reading only, until the owner ticks more; the client asked for no vault access.
  await expect(page.getByLabel("Add sources")).not.toBeChecked();
  await expect(page.getByLabel("Propose page changes")).not.toBeChecked();
  await expect(page.getByLabel("Message your other agents")).not.toBeChecked();
  await expect(page.getByLabel("Request vault access")).toHaveCount(0);
  await expect(
    page.getByText("Client name supplied by the agent — unverified", {
      exact: false,
    }),
  ).toBeVisible();
  // The owner limits the connection to one project. No selection cannot be approved.
  const session = await (await page.request.get("/api/session")).json();
  const scoped = await page.request.post("/api/projects", {
    headers: { Origin: origin, "X-Mace-CSRF": session.csrf },
    data: { name: "OAuth scope project" },
  });
  expect(scoped.status()).toBe(200);
  await page.reload();
  await expect(
    page.getByRole("button", { name: "Project access", exact: true }),
  ).toHaveAttribute("data-value", "all");
  await choose(page, "Project access", "Selected projects only");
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
  // Deny and Allow access hold their labels in the middle, the same way.
  const offsets = await page.evaluate(() =>
    [...document.querySelectorAll(".consent-actions button")].map((b) => {
      const box = b.getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(b);
      const text = range.getBoundingClientRect();
      return Math.abs(text.left + text.width / 2 - (box.left + box.width / 2));
    }),
  );
  expect(offsets).toHaveLength(2);
  for (const offset of offsets) expect(offset).toBeLessThan(2);
  await page.getByLabel("Add sources").check();
  await page.getByLabel("Propose page changes").check();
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
  await expect(connection).toContainText(
    "OAuth · Read, add sources, propose page changes",
  );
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
    .getByRole("button", { name: "Change access for Browser OAuth agent" })
    .click();
  await choose(
    connection,
    "Project access for Browser OAuth agent",
    "All projects, including new ones",
  );
  await connection
    .getByRole("button", { name: "Save access", exact: true })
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

test("the address keeps the project and page across reloads and back navigation", async ({
  page,
}) => {
  await openWorkspace(page);
  const session = await (await page.request.get("/api/session")).json();
  const headers = {
    Origin: "http://127.0.0.1:7821",
    "X-Mace-CSRF": session.csrf,
  };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Navigation project" },
    })
  ).json();
  await page.request.post("/api/projects/" + project.id + "/pages", {
    headers,
    data: {
      concept_id: "concepts/ops/runbook",
      markdown:
        "---\ntype: Concept\ntitle: Runbook\n---\n\n# Runbook\n\nRestart the worker.\n",
    },
  });
  await page.reload();
  await choose(page, "Active project", "Navigation project");
  await page.getByRole("button", { name: /Runbook/ }).click();
  const runbook = page
    .locator(".document")
    .getByRole("heading", { name: "Runbook" });
  await expect(runbook).toBeVisible();
  await expect(page).toHaveURL(
    new RegExp("#/projects/" + project.id + "/wiki/concepts/ops/runbook$"),
  );

  // A reload reopens the same project and page.
  await page.reload();
  await expect(runbook).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Active project", exact: true }),
  ).toHaveAttribute("data-value", project.id);

  // So does a reload on another screen of the project.
  await page.getByRole("button", { name: "Add knowledge" }).click();
  await expect(
    page.getByRole("heading", { name: "Add knowledge", level: 1 }),
  ).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Add knowledge", level: 1 }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Active project", exact: true }),
  ).toHaveAttribute("data-value", project.id);

  // The breadcrumb returns to the project list, and Back returns to the project.
  await page
    .locator(".breadcrumb")
    .getByRole("button", { name: "Workspace" })
    .click();
  await expect(
    page.getByRole("heading", { name: "Knowledge starts here." }),
  ).toBeVisible();
  await page.goBack();
  await expect(
    page.getByRole("heading", { name: "Add knowledge", level: 1 }),
  ).toBeVisible();
  await page.goBack();
  await expect(runbook).toBeVisible();

  // An address for a project that no longer exists opens the project list with a notice.
  await page.goto("/#/projects/missing-project/wiki");
  await expect(
    page.getByRole("heading", { name: "Knowledge starts here." }),
  ).toBeVisible();
  await expect(
    page.getByText("That project is no longer available."),
  ).toBeVisible();
});

test("following an address writes only where it leads, even while the app is busy", async ({
  page,
}) => {
  // Every address the app writes, in order.
  await page.addInitScript(() => {
    const w = window as any;
    w.__written = [];
    for (const name of ["pushState", "replaceState"] as const) {
      const original = history[name].bind(history);
      history[name] = (
        data: any,
        unused: string,
        url?: string | URL | null,
      ) => {
        if (url) w.__written.push(String(url));
        return original(data, unused, url);
      };
    }
  });
  await openWorkspace(page);
  const session = await (await page.request.get("/api/session")).json();
  const headers = {
    Origin: "http://127.0.0.1:7821",
    "X-Mace-CSRF": session.csrf,
  };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Address project" },
    })
  ).json();
  for (const [id, title] of [
    ["concepts/one", "One"],
    ["concepts/two", "Two"],
  ])
    await page.request.post("/api/projects/" + project.id + "/pages", {
      headers,
      data: {
        concept_id: id,
        markdown: `---\ntype: Concept\ntitle: ${title}\n---\n\n# ${title}\n\nSee [One](/concepts/one.md).\n`,
      },
    });
  await expect(
    page.getByRole("heading", { name: "Knowledge starts here." }),
  ).toBeVisible();

  // A link to another project's graph, followed from the project list: the address goes
  // straight there, never through the project's wiki on the way.
  const graph = "#/projects/" + project.id + "/graph";
  await page.evaluate(() => ((window as any).__written = []));
  await page.evaluate((h) => (location.hash = h), graph);
  await expect(
    page.getByRole("heading", { name: "Graph", exact: true }),
  ).toBeVisible();
  await expect(page).toHaveURL(new RegExp(graph + "$"));
  const written: string[] = await page.evaluate(
    () => (window as any).__written,
  );
  expect(written.filter((u) => !u.endsWith(graph))).toEqual([]);

  // A reload right after following a link to a page lands on that page.
  const two = "#/projects/" + project.id + "/wiki/concepts/two";
  await page.evaluate((h) => (location.hash = h), two);
  await page.reload();
  await expect(
    page.locator(".document").getByRole("heading", { name: "Two" }),
  ).toBeVisible();
  await expect(page).toHaveURL(new RegExp(two + "$"));

  // An address changed while the app is still opening the last one is opened next, not lost.
  const add = "#/projects/" + project.id + "/add";
  await page.evaluate(
    ([a, b]) => {
      location.hash = a;
      location.hash = b;
    },
    [graph, add],
  );
  await expect(
    page.getByRole("heading", { name: "Add knowledge", level: 1 }),
  ).toBeVisible();
  await expect(page).toHaveURL(new RegExp(add + "$"));
});

test("pages are grouped by topic folder and search explains its results", async ({
  page,
}) => {
  await openWorkspace(page);
  const session = await (await page.request.get("/api/session")).json();
  const headers = {
    Origin: "http://127.0.0.1:7821",
    "X-Mace-CSRF": session.csrf,
  };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Folders project" },
    })
  ).json();
  const write = (concept_id: string, title: string, body: string, extra = "") =>
    page.request.post("/api/projects/" + project.id + "/pages", {
      headers,
      data: {
        concept_id,
        markdown: `---\ntype: Concept\ntitle: ${title}\n${extra}---\n\n# ${title}\n\n${body}\n`,
      },
    });
  await write("concepts/ops/runbook", "Runbook", "Restart the staging worker.");
  await write("concepts/ops/alerts", "Alerts", "Page the on-call person.");
  await write(
    "concepts/billing/invoices",
    "Invoices",
    "Invoices go out monthly.",
  );
  await write(
    "concepts/ops/old-runbook",
    "Old runbook",
    "Restart the staging worker by hand.",
    "status: deprecated\n",
  );
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/wiki");
  await page.reload();
  const pages = page.getByRole("navigation", { name: "Pages" });

  // Each topic folder is a group with a count of its pages; its generated index is not one of them.
  const ops = pages.getByRole("button", { name: /^Ops/ });
  await expect(ops).toHaveAttribute("aria-expanded", "true");
  await expect(ops).toContainText("3");
  await expect(pages.getByRole("link", { name: /^Ops$/ })).toHaveCount(0);
  await expect(pages.getByRole("button", { name: /Invoices/ })).toBeVisible();
  await expect(pages.locator(".page-link.inactive")).toContainText(
    "Old runbook",
  );
  // Sources and the log are not wiki pages: they live in the Source library.
  await expect(
    pages.getByRole("button", { name: /Sources & log/ }),
  ).toHaveCount(0);
  // Folding a group is remembered across reloads.
  await ops.click();
  await expect(pages.getByRole("button", { name: /Alerts/ })).toHaveCount(0);
  await page.reload();
  await expect(
    page
      .getByRole("navigation", { name: "Pages" })
      .getByRole("button", { name: /^Ops/ }),
  ).toHaveAttribute("aria-expanded", "false");

  // "/" focuses search; results show a highlighted excerpt, type and folder.
  await page.locator("body").click();
  await page.keyboard.press("/");
  await expect(page.getByLabel("Search knowledge")).toBeFocused();
  await page.keyboard.type("staging");
  const results = page.getByRole("navigation", { name: "Search results" });
  const first = results.locator(".page-link").first();
  await expect(first).toContainText("Runbook");
  await expect(first.locator("mark").first()).toHaveText("staging");
  await expect(first).toContainText("Concept · Ops");
  // Deprecated pages are left out of search by default.
  await expect(results.locator(".page-link")).toHaveCount(1);
  // Enter opens the top result.
  await page.keyboard.press("Enter");
  await expect(
    page.locator(".document").getByRole("heading", { name: "Runbook" }),
  ).toBeVisible();
});

test("tags are picked with counts, filter as chips, and merge when duplicated", async ({
  page,
}) => {
  await openWorkspace(page);
  const session = await (await page.request.get("/api/session")).json();
  const headers = {
    Origin: "http://127.0.0.1:7821",
    "X-Mace-CSRF": session.csrf,
  };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Tags project" },
    })
  ).json();
  const write = (concept_id: string, title: string, tags: string) =>
    page.request.post("/api/projects/" + project.id + "/pages", {
      headers,
      data: {
        concept_id,
        markdown: `---\ntype: Concept\ntitle: ${title}\ntags: ${tags}\n---\n\n# ${title}\n\nText.\n`,
      },
    });
  await write("concepts/ops/runbook", "Runbook", "[ops, release]");
  await write("concepts/ops/alerts", "Alerts", "[ops]");
  await write("concepts/ops/deploys", "Deploys", "[Releases]");
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/wiki/concepts/ops/runbook");
  await page.reload();
  const list = page.getByRole("navigation", { name: "Pages" });

  // The tag picker lists tags with page counts; picking one adds a chip.
  await page
    .getByRole("button", { name: "Filter by tag", exact: true })
    .click();
  const tagList = page.getByRole("listbox", { name: "Filter by tag" });
  await expect(tagList.getByRole("option", { name: /#ops/ })).toContainText(
    "2",
  );
  // Tags written by hand are stored normalized: "Releases" became "releases".
  await expect(
    tagList.getByRole("option", { name: /#releases/ }),
  ).toBeVisible();
  await tagList.getByRole("option", { name: /#ops/ }).click();
  await expect(list.getByRole("button", { name: /Deploys/ })).toHaveCount(0);
  await expect(list.getByRole("button", { name: /Alerts/ })).toBeVisible();

  // A tag on the page adds a second filter; both must match.
  await page
    .locator(".document")
    .getByRole("button", { name: "#release", exact: true })
    .click();
  await expect(list.getByRole("button", { name: /Alerts/ })).toHaveCount(0);
  await expect(list.getByRole("button", { name: /Runbook/ })).toBeVisible();
  await page.getByRole("button", { name: "Remove tag filter ops" }).click();
  await page.getByRole("button", { name: "Remove tag filter release" }).click();
  await expect(list.getByRole("button", { name: /Deploys/ })).toBeVisible();

  // The Tags dialog suggests merging "release" and "releases".
  await page.getByRole("button", { name: "Tags", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Tags" });
  await expect(dialog).toContainText("singular and plural");
  await dialog.getByRole("button", { name: /^Merge into #/ }).click();
  await expect(dialog.getByText("Possible duplicates")).toHaveCount(0);
  await dialog.getByRole("button", { name: "Close tags" }).click();
  await page
    .getByRole("button", { name: "Filter by tag", exact: true })
    .click();
  await expect(
    page.getByRole("listbox", { name: "Filter by tag" }).getByRole("option"),
  ).toHaveCount(2);
  await page.keyboard.press("Escape");

  // The editor has a tag field; typed tags are normalized before saving.
  await page.getByRole("button", { name: "Edit page", exact: true }).click();
  const field = page.getByLabel("Tags", { exact: true });
  await field.fill("On Call");
  await field.press("Enter");
  await expect(page.getByLabel("Markdown editor")).toHaveValue(/"on-call"/);
  await page.getByRole("button", { name: "Remove tag ops" }).click();
  await page.getByRole("button", { name: "Save page", exact: true }).click();
  await expect(
    page.locator(".document").getByRole("button", { name: "#on-call" }),
  ).toBeVisible();
  await expect(
    page.locator(".document").getByRole("button", { name: "#ops" }),
  ).toHaveCount(0);
});

test("the header shows MACE's work and the bell opens what waits for review", async ({
  page,
}) => {
  await openWorkspace(page);
  const session = await (await page.request.get("/api/session")).json();
  const headers = {
    Origin: "http://127.0.0.1:7821",
    "X-Mace-CSRF": session.csrf,
  };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Bell project" },
    })
  ).json();
  // A page the owner wrote is protected, so the model's change to it waits for review.
  await page.request.post("/api/projects/" + project.id + "/pages", {
    headers,
    data: {
      concept_id: "concepts/deployment",
      markdown:
        "---\ntype: Concept\ntitle: Deployment\n---\n\n# Deployment\n\nShip on Fridays.\n",
    },
  });
  await page.reload();
  await expect(page.getByText("Idle", { exact: true })).toBeVisible();
  // Earlier tests can leave connections waiting; count from what waits already.
  const before = (await (await page.request.get("/api/waiting")).json())
    .total as number;
  const items = (n: number) =>
    n === 0
      ? "Nothing waits for you"
      : n + (n === 1 ? " item waits" : " items wait") + " for you";
  await expect(
    page.getByRole("button", { name: items(before), exact: true }),
  ).toBeVisible();

  await page.request.post("/api/projects/" + project.id + "/ingest/text", {
    headers,
    data: {
      title: "Deployment guide",
      text: "Run staging before production and record release ownership.",
    },
  });
  // The bell counts the review, the tab title too, and a toast says what arrived.
  const bell = page.getByRole("button", {
    name: items(before + 1),
    exact: true,
  });
  await expect(bell).toBeVisible({ timeout: 20000 });
  await expect(page).toHaveTitle(`(${before + 1}) MACE`);
  await expect(page.locator(".alert-toast")).toContainText(
    "A review is waiting: Deployment guide",
  );
  await expect(page.getByRole("button", { name: /1 in review/ })).toBeVisible();

  // The bell lists it with its project, and opens the review there.
  await bell.click();
  const panel = page.getByRole("dialog", { name: "Waiting for you" });
  await expect(panel).toContainText("Bell project");
  await panel.getByRole("button", { name: /Deployment guide/ }).click();
  await expect(
    page.getByRole("dialog", { name: "Review proposed changes" }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Active project", exact: true }),
  ).toHaveAttribute("data-value", project.id);
  await page
    .getByRole("button", { name: "Accept reviewed changes", exact: true })
    .click();
  await expect(
    page.getByRole("button", { name: items(before), exact: true }),
  ).toBeVisible({ timeout: 10000 });
  await expect(page).toHaveTitle(before ? `(${before}) MACE` : "MACE");
});

test("the owner verifies a page, edits make it stale, and the list filters by status", async ({
  page,
}) => {
  await openWorkspace(page);
  const session = await (await page.request.get("/api/session")).json();
  const headers = {
    Origin: "http://127.0.0.1:7821",
    "X-Mace-CSRF": session.csrf,
  };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Verify project" },
    })
  ).json();
  const write = (concept_id: string, title: string) =>
    page.request.post("/api/projects/" + project.id + "/pages", {
      headers,
      data: {
        concept_id,
        markdown: `---\ntype: Concept\ntitle: ${title}\n---\n\n# ${title}\n\nText.\n`,
      },
    });
  await write("concepts/ops/runbook", "Runbook");
  await write("concepts/ops/alerts", "Alerts");
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/wiki/concepts/ops/runbook");
  await page.reload();
  const doc = page.locator(".document");
  await expect(doc.locator(".verify-badge")).toHaveText("Unverified");

  await page.getByRole("button", { name: "Mark as verified" }).click();
  await expect(doc.locator(".verify-badge")).toHaveText("Verified");
  await expect(
    page.getByRole("button", { name: "Mark as verified" }),
  ).toHaveCount(0);

  // Filtering by status keeps only the verified page.
  const list = page.getByRole("navigation", { name: "Pages" });
  await choose(page, "Filter by verification", /^Verified$/);
  await expect(list.getByRole("button", { name: /Alerts/ })).toHaveCount(0);
  await expect(list.getByRole("button", { name: /Runbook/ })).toBeVisible();
  await page
    .getByRole("button", { name: "Remove verification filter Verified" })
    .click();

  // Any change after verification makes the page stale until it is verified again.
  await page.getByRole("button", { name: "Edit page", exact: true }).click();
  await page
    .getByLabel("Markdown editor")
    .fill(
      "---\ntype: Concept\ntitle: Runbook\n---\n\n# Runbook\n\nNew text.\n",
    );
  await page.getByRole("button", { name: "Save page", exact: true }).click();
  await expect(doc.locator(".verify-badge")).toHaveText(
    "Changed since verified",
  );
  await page.getByRole("button", { name: "Mark as verified" }).click();
  await expect(doc.locator(".verify-badge")).toHaveText("Verified");
});

test("a short list is chosen from by keyboard, and Tab closes it", async ({
  page,
}) => {
  await openWorkspace(page);
  await page
    .getByRole("button", { name: "Settings & agents", exact: true })
    .click();
  const trigger = page.getByRole("button", { name: "Appearance", exact: true });
  await trigger.focus();
  await page.keyboard.press("Enter");
  const list = page.getByRole("listbox", { name: "Appearance" });
  await expect(list).toBeVisible();
  // No search box: the trigger keeps focus and points at the highlighted row.
  await expect(trigger).toBeFocused();
  await page.keyboard.press("ArrowDown");
  const active = await trigger.getAttribute("aria-activedescendant");
  expect(active).toBeTruthy();
  await expect(page.locator(`[id="${active}"]`)).toHaveText("Light");
  await page.keyboard.press("Enter");
  await expect(list).toHaveCount(0);
  await expect(trigger).toHaveAttribute("data-value", "light");

  // Space picks too.
  await page.keyboard.press("ArrowDown");
  await expect(list).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press(" ");
  await expect(list).toHaveCount(0);
  await expect(trigger).toHaveAttribute("data-value", "dark");

  // Tab moves on and closes the list without choosing.
  await page.keyboard.press("ArrowDown");
  await expect(list).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(list).toHaveCount(0);
  await expect(trigger).toHaveAttribute("data-value", "dark");
  await trigger.focus();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Home");
  await page.keyboard.press("Enter");
  await expect(trigger).toHaveAttribute("data-value", "system");
});

test("waiting jobs show in the header with the reason they wait", async ({
  page,
}) => {
  await page.route("**/api/jobs/active", (route) =>
    route.fulfill({
      json: {
        items: [
          {
            project_id: "p1",
            project_name: "Waiting project",
            job_id: "j1",
            title: "Release notes",
            kind: "source",
            state: "waiting",
            stage: "waiting",
            started_at: null,
            stage_started_at: null,
            model: null,
            pages: [],
            retired: [],
            cancel_requested: false,
            waiting_reason: "Waits for “Runbook” to be reviewed.",
          },
        ],
        counts: { running: 0, queued: 0, waiting: 1, needs_review: 0 },
        version: "waiting-1",
      },
    }),
  );
  await openWorkspace(page);
  await expect(page.getByText("Idle", { exact: true })).toHaveCount(0);
  const status = page.getByRole("button", { name: "1 waiting" });
  await expect(status).toBeVisible();
  await status.click();
  const panel = page.getByRole("dialog", { name: "MACE activity" });
  await expect(panel).toContainText("Release notes");
  await expect(panel).toContainText("Waiting project · Waiting");
  await expect(panel).toContainText("Waits for “Runbook” to be reviewed.");
  // No stray zero from an empty page list.
  await expect(panel.locator(".popover-meta")).toHaveCount(0);
});

test("accepting a page in review can mark it verified", async ({ page }) => {
  await openWorkspace(page);
  const session = await (await page.request.get("/api/session")).json();
  const headers = {
    Origin: "http://127.0.0.1:7821",
    "X-Mace-CSRF": session.csrf,
  };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Verify in review" },
    })
  ).json();
  await page.request.post("/api/projects/" + project.id + "/pages", {
    headers,
    data: {
      concept_id: "concepts/deployment",
      markdown:
        "---\ntype: Concept\ntitle: Deployment\n---\n\n# Deployment\n\nShip on Fridays.\n",
    },
  });
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/add");
  await page.reload();
  await page.request.post("/api/projects/" + project.id + "/ingest/text", {
    headers,
    data: {
      title: "Deployment guide",
      text: "Run staging before production and record release ownership.",
    },
  });
  await page
    .getByRole("button", { name: "Open in Reviews" })
    .click({ timeout: 20000 });
  await page
    .getByRole("button", { name: "Review changes", exact: true })
    .click({ timeout: 20000 });
  const review = page.getByRole("dialog", { name: "Review proposed changes" });
  await expect(review).toBeVisible();
  // MACE's own frontmatter bookkeeping is hidden, and a replaced line reads old, then new.
  await expect(review.getByText(/lines? of MACE bookkeeping/)).toBeVisible();
  const rows = review.locator(
    ".diff-table tr.diff-del, .diff-table tr.diff-add",
  );
  await expect(rows.first()).toHaveClass(/diff-del/);
  // Tabs move with the arrow keys.
  await review.getByRole("tab", { name: /Pages changed/ }).focus();
  await page.keyboard.press("ArrowLeft");
  await expect(
    review.getByRole("tab", { name: /Notes and sources/ }),
  ).toBeFocused();
  await expect(
    review.getByRole("tab", { name: /Notes and sources/ }),
  ).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("ArrowRight");

  await review.getByLabel("Also mark accepted pages as verified").check();
  const decided = page.waitForRequest((r) => r.url().endsWith("/review/pages"));
  await review
    .getByRole("article", { name: "concepts/deployment" })
    .getByRole("button", { name: /^Accept/ })
    .click();
  const body = (await decided).postDataJSON();
  expect(body.decisions[0]).toMatchObject({
    concept_id: "concepts/deployment",
    decision: "accept",
    mark_verified: true,
  });
  await expect(review).toHaveCount(0, { timeout: 10000 });
  const saved = await (
    await page.request.get(
      "/api/projects/" + project.id + "/page?concept_id=concepts/deployment",
    )
  ).json();
  expect(saved.verification).toBe("verified");
});

// A project made through the API, opened on one of its screens.
test("a page marked out of date shows why, links its replacement, and can be undone", async ({
  page,
}) => {
  const { project, headers } = await apiProject(page, "Outdated project");
  const write = (concept_id: string, title: string) =>
    page.request.post("/api/projects/" + project.id + "/pages", {
      headers,
      data: {
        concept_id,
        markdown: `---\ntype: Concept\ntitle: ${title}\n---\n\n# ${title}\n\nText.\n`,
      },
    });
  await write("concepts/pricing-2025", "Pricing 2025");
  await write("concepts/pricing-2027", "Pricing 2027");
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/wiki/concepts/pricing-2025");
  await page.reload();
  const doc = page.locator(".document");
  await expect(
    doc.getByRole("heading", { name: "Pricing 2025" }),
  ).toBeVisible();

  await page.getByRole("button", { name: "More page actions" }).click();
  await page.getByRole("menuitem", { name: /Mark as out of date/ }).click();
  const dialog = page.getByRole("dialog", { name: "Mark as out of date" });
  await dialog.getByLabel("Why (optional)").fill("Prices changed in 2027.");
  await choose(page, "Replaced by", /Pricing 2027/);
  await dialog.getByRole("button", { name: "Mark as out of date" }).click();
  await expect(dialog).toHaveCount(0);

  const banner = doc.locator(".outdated-banner");
  await expect(banner).toContainText("This page is out of date.");
  await expect(banner).toContainText("Prices changed in 2027.");
  // The page leaves the menu's choices once it is out of date.
  await page.getByRole("button", { name: "More page actions" }).click();
  await expect(
    page.getByRole("menuitem", { name: /Mark as out of date/ }),
  ).toHaveCount(0);
  await page.keyboard.press("Escape");

  await banner.getByRole("button", { name: "Pricing 2027" }).click();
  await expect(
    doc.getByRole("heading", { name: "Pricing 2027" }),
  ).toBeVisible();
  await page.goBack();
  await banner.getByRole("button", { name: "Mark as current again" }).click();
  await expect(doc.locator(".outdated-banner")).toHaveCount(0);
});

async function apiProject(page: any, name: string) {
  await openWorkspace(page);
  const session = await (await page.request.get("/api/session")).json();
  const headers = {
    Origin: "http://127.0.0.1:7821",
    "X-Mace-CSRF": session.csrf,
  };
  const project = await (
    await page.request.post("/api/projects", { headers, data: { name } })
  ).json();
  return { project, headers };
}

// The state of a project's latest run, once it is no longer running (polled through the API).
async function finishedRun(page: any, id: string) {
  let run: any;
  await expect
    .poll(
      async () => {
        run = (
          await (
            await page.request.get("/api/projects/" + id + "/batches")
          ).json()
        ).items[0];
        return run?.state;
      },
      { timeout: 20000 },
    )
    .not.toBe("running");
  return run;
}

async function ingestText(page: any, id: string, headers: any, title: string) {
  await page.request.post("/api/projects/" + id + "/ingest/text", {
    headers,
    data: {
      title,
      text: "Run staging before production. Check release notes.",
      idempotency_key: crypto.randomUUID(),
    },
  });
  await expect
    .poll(
      async () =>
        (
          await (await page.request.get("/api/projects/" + id + "/jobs")).json()
        ).items.map((j: any) => j.state),
      { timeout: 20000 },
    )
    .toEqual(["completed"]);
}

test("the intake panels read as a pair and project upkeep lives in Wiki health", async ({
  page,
}) => {
  const { project, headers } = await apiProject(page, "Improve project");
  await ingestText(page, project.id, headers, "Deployment guide");
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/add");
  await page.reload();

  // The two intake panels share their layout: primary buttons on one line.
  await expect(
    page.getByRole("heading", { name: "Drop in your documents" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Capture public URLs" }),
  ).toBeVisible();
  await expect(page.getByLabel("URLs, one per line")).toBeVisible();
  const files = await page
    .getByRole("button", { name: "Choose files" })
    .boundingBox();
  const urls = await page
    .getByRole("button", { name: /Add URLs/ })
    .boundingBox();
  expect(Math.abs(files!.y - urls!.y)).toBeLessThan(2);
  const [left, right] = await page
    .locator(".intake-grid > .panel")
    .evaluateAll((els: Element[]) =>
      els.map((e) => e.getBoundingClientRect().height),
    );
  expect(Math.abs(left - right)).toBeLessThan(2);

  // Add knowledge is only for adding: project upkeep lives in Wiki health.
  await expect(page.getByText("Assisted synthesis")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Improve/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Refresh wiki" })).toHaveCount(
    0,
  );

  await page.getByRole("button", { name: "Wiki health", exact: true }).click();
  await expect(page).toHaveURL(/\/health$/);
  await expect(
    page.getByRole("heading", { name: "Wiki health", level: 1 }),
  ).toBeVisible();
  // One model choice serves every action, and defaults to the model in Settings.
  await expect(page.getByRole("button", { name: "Model" })).toContainText(
    "Model in Settings",
  );
  await expect(page.getByRole("heading", { name: "Evidence" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Check for duplicates" }),
  ).toBeVisible();

  // Rebuilding shows its cost first, then runs as one batch shown at the top.
  await page.getByText("Rebuild from all sources").click();
  await page.getByRole("button", { name: "Estimate rebuild" }).click();
  const estimate = page.getByRole("status", { name: "Estimate" });
  await expect(estimate).toContainText("1 source");
  await expect(estimate).toContainText("model call");
  await estimate.getByRole("button", { name: "Start", exact: true }).click();
  await expect(estimate).toHaveCount(0);
  // The run shows while it works and leaves the strip once it is done.
  const rebuild = await finishedRun(page, project.id);
  await expect(page.getByRole("list", { name: "Project runs" })).toHaveCount(0);
  expect(rebuild.scope).toBe("all");
  expect(rebuild.state).toBe("finished");

  // The tab survives a reload.
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Wiki health", level: 1 }),
  ).toBeVisible();
});

test("the wiki lists knowledge pages, not sources or the log", async ({
  page,
}) => {
  const { project, headers } = await apiProject(page, "Evidence apart");
  await ingestText(page, project.id, headers, "Deployment guide");
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/sources");
  await page.reload();
  await expect(
    page.locator(".source-card").getByRole("heading", {
      name: "Deployment guide",
    }),
  ).toBeVisible();

  await page
    .getByRole("button", { name: "Knowledge wiki", exact: true })
    .click();
  const nav = page.getByRole("navigation", { name: "Pages" });
  await expect(nav.locator(".page-link").first()).toBeVisible();
  for (const cid of await nav.locator(".page-link small").allTextContents()) {
    expect(cid).not.toMatch(/^references\//);
    expect(["index", "log"]).not.toContain(cid);
  }
  await expect(nav.getByText("Deployment guide", { exact: true })).toHaveCount(
    0,
  );
  // Search leaves sources out too.
  await page.getByLabel("Search knowledge").fill("release notes");
  const results = page.getByRole("navigation", { name: "Search results" });
  await expect(results).toBeVisible();
  for (const cid of await results
    .locator(".page-link")
    .evaluateAll((els: Element[]) => els.map((e) => e.textContent || "")))
    expect(cid).not.toContain("references/");

  // The log stays reachable from Manage project.
  await page.getByLabel("Search knowledge").fill("");
  await page.getByRole("button", { name: "Manage project" }).first().click();
  await page.getByRole("button", { name: "Activity log" }).click();
  await expect(page).toHaveURL(/\/wiki\/log$/);
});

// needs feat/improve-backend: pages report their evidence (support, uncited).
test("pages without supporting evidence are flagged, filtered and explained", async ({
  page,
}) => {
  const { project, headers } = await apiProject(page, "Evidence flags");
  await ingestText(page, project.id, headers, "Deployment guide");
  await page.request.post("/api/projects/" + project.id + "/pages", {
    headers,
    data: {
      concept_id: "concepts/ops/hunch",
      markdown:
        "---\ntype: Concept\ntitle: Hunch\n---\n\n# Hunch\n\nThe moon is made of cheese.\n\nNobody wrote this down anywhere.\n",
    },
  });
  const items = (
    await (
      await page.request.get("/api/projects/" + project.id + "/pages")
    ).json()
  ).items;
  const flagged = items.find(
    (p: any) =>
      !p.concept_id.startsWith("references/") &&
      (p.support === "unsupported" || p.support === "partial"),
  );
  test.skip(!flagged, "needs feat/improve-backend");
  const label =
    flagged.support === "partial" ? "Partly supported" : "No evidence";

  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/wiki");
  await page.reload();
  const nav = page.getByRole("navigation", { name: "Pages" });
  const row = nav.locator(".page-link", { hasText: flagged.title });
  await expect(row.locator(".evidence-badge")).toHaveText(label);
  await expect(row.locator(".evidence-badge")).toHaveAttribute(
    "title",
    /no supporting source/,
  );

  // The Evidence filter keeps only pages with that support.
  await choose(page, "Filter by evidence", label);
  await expect(nav.locator(".page-link")).not.toHaveCount(0);
  for (const badge of await nav
    .locator(".page-link")
    .evaluateAll((els: Element[]) =>
      els.map((e) => e.querySelector(".evidence-badge")?.textContent || ""),
    ))
    expect(badge).toBe(label);
  await page
    .getByRole("button", { name: "Remove evidence filter " + label })
    .click();

  await row.click();
  const read = await (
    await page.request.get(
      "/api/projects/" +
        project.id +
        "/page?concept_id=" +
        encodeURIComponent(flagged.concept_id),
    )
  ).json();
  if (read.uncited?.length) {
    const banner = page.locator(".uncited-banner");
    await expect(banner).toContainText("no supporting evidence");
    await banner.getByRole("button", { name: "Show" }).click();
    await expect(banner.locator(".uncited-list li")).toHaveCount(
      read.uncited.length,
    );
    await expect(page.locator(".prose .uncited-block").first()).toBeVisible();
    // Find evidence for this page shows its cost first, in the banner.
    await banner.getByRole("button", { name: "Find evidence" }).click();
    await expect(
      banner.getByRole("status", { name: "Estimate" }),
    ).toContainText("without a citation");
    await banner.getByRole("button", { name: "Cancel" }).click();
    await banner.getByRole("button", { name: /Open Wiki health/ }).click();
    await expect(
      page.getByRole("heading", { name: "Wiki health", level: 1 }),
    ).toBeVisible();
    const focused = page.locator(".health-folders > li.focused");
    await expect(focused).toBeVisible();
    await expect(
      focused.getByRole("button", {
        name: flagged.title || flagged.concept_id,
        exact: true,
      }),
    ).toBeVisible();
  }
});

test("restructuring estimates each folder before it starts", async ({
  page,
}) => {
  const { project, headers } = await apiProject(page, "Restructure");
  await page.request.post("/api/projects/" + project.id + "/pages", {
    headers,
    data: {
      concept_id: "concepts/ops/runbook",
      markdown:
        "---\ntype: Concept\ntitle: Runbook\n---\n\n# Runbook\n\nRestart the worker.\n",
    },
  });
  const probe = await page.request.post(
    "/api/projects/" + project.id + "/improve",
    { headers, data: { scope: "all", confirm: false } },
  );
  test.skip(probe.status() === 404, "needs feat/improve-backend");
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/health");
  await page.reload();
  const row = page.locator(".health-structure > li").filter({ hasText: "Ops" });
  await expect(row).toContainText(/\d+ pages?/);
  await row.getByRole("button", { name: "Reorganise…" }).click();
  const estimate = row.getByRole("status", { name: "Estimate" });
  await expect(estimate).toContainText("model call");
  await estimate.getByRole("button", { name: "Start", exact: true }).click();
  // The run finishes (the test model proposes no change) and leaves the strip.
  const run = await finishedRun(page, project.id);
  await expect(page.getByRole("list", { name: "Project runs" })).toHaveCount(0);
  expect([run.scope, run.folders, run.state]).toEqual([
    "improve",
    ["concepts/ops"],
    "finished",
  ]);
});

test("a folder reorganised in parts ends as one review", async ({ page }) => {
  const { project, headers } = await apiProject(page, "Parts");
  // The browser-test service improves at most two pages per call: three pages make two parts.
  for (const name of ["alpha", "beta", "gamma"])
    await page.request.post("/api/projects/" + project.id + "/pages", {
      headers,
      data: {
        concept_id: "concepts/big/" + name,
        markdown: `---\ntype: Concept\ntitle: ${name}\n---\n\n# ${name}\n\nA fact about ${name}.\n`,
      },
    });
  const estimate = await (
    await page.request.post("/api/projects/" + project.id + "/improve", {
      headers,
      data: { scope: "all", confirm: false },
    })
  ).json();
  expect(estimate.folders.map((f: any) => f.part)).toEqual([1, 2]);
  const batch = await (
    await page.request.post("/api/projects/" + project.id + "/improve", {
      headers,
      data: { scope: "all", confirm: true },
    })
  ).json();
  expect(batch.job_ids).toHaveLength(1);

  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/health");
  await page.reload();
  // Once both parts ran, the run is done: its proposal waits in Reviews, not in the strip.
  expect((await finishedRun(page, project.id)).progress.in_review).toBe(1);
  await expect(page.getByRole("list", { name: "Project runs" })).toHaveCount(0);
  await page.getByRole("button", { name: /^Reviews/ }).click();
  const list = page.getByRole("list", { name: "Proposals waiting for review" });
  await expect(list.getByRole("listitem")).toHaveCount(1);
  await expect(list).toContainText("Reorganise concepts/big · 2 parts");
  await expect(list).toContainText("2 pages");
});

test("a page folded into another shows in the review as deleted", async ({
  page,
}) => {
  const { project, headers } = await apiProject(page, "Folding");
  // Three pages make two parts; "duplicate" is folded into "alpha" in the first.
  for (const name of ["alpha", "duplicate", "zeta"])
    await page.request.post("/api/projects/" + project.id + "/pages", {
      headers,
      data: {
        concept_id: "concepts/fold/" + name,
        markdown: `---\ntype: Concept\ntitle: ${name}\n---\n\n# ${name}\n\nOnly ${name} says this.\n`,
      },
    });
  await page.request.post("/api/projects/" + project.id + "/improve", {
    headers,
    data: { scope: "all", confirm: true },
  });
  expect((await finishedRun(page, project.id)).progress.in_review).toBe(1);
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/reviews");
  await page.reload();
  await page.getByRole("button", { name: "Review changes" }).click();
  await page.getByRole("tab", { name: /Pages changed/ }).click();
  const file = page.getByRole("article", { name: "concepts/fold/alpha" });
  await expect(file).toContainText("Folds in 1 page");
  const gone = file.getByRole("region", {
    name: "Deleted: concepts/fold/duplicate",
  });
  await expect(gone).toContainText("Only duplicate says this.");
  await expect(gone.locator(".removed").first()).toContainText("−");

  // The open review is in the address: a reload reopens it, and Back closes it.
  await expect(page).toHaveURL(/\/reviews\/[0-9a-f-]+$/);
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Review proposed changes" }),
  ).toBeVisible();
  await page.goBack();
  await expect(
    page.getByRole("heading", { name: "Review proposed changes" }),
  ).toHaveCount(0);
  await expect(page).toHaveURL(/\/reviews$/);
});

test("finding evidence proposes citations for review and lists what nothing backs", async ({
  page,
}) => {
  const { project, headers } = await apiProject(page, "Find evidence");
  await ingestText(page, project.id, headers, "Deployment guide");
  await page.request.post("/api/projects/" + project.id + "/pages", {
    headers,
    data: {
      concept_id: "concepts/ops/runbook",
      markdown:
        "---\ntype: Concept\ntitle: Runbook\n---\n\n# Runbook\n\nRun staging before production every time.\n\nThe moon is made of cheese.\n",
    },
  });
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/health");
  await page.reload();
  const row = page.locator(".health-folders > li").filter({ hasText: "Ops" });
  await expect(row).toContainText("1 page · 1 lacking evidence");
  await row.getByRole("button", { name: "Find evidence…" }).click();
  const estimate = row.getByRole("status", { name: "Estimate" });
  await expect(estimate).toContainText("2 paragraphs without a citation");
  await expect(estimate).toContainText("1 model call");
  await estimate.getByRole("button", { name: "Start", exact: true }).click();
  // Once done, the run leaves the runs list: its citations wait in Reviews.
  expect((await finishedRun(page, project.id)).progress.in_review).toBe(1);
  await expect(page.getByRole("list", { name: "Project runs" })).toHaveCount(0);

  // The paragraph no source backs is listed under its page, with what to do about it.
  await row.getByRole("button", { name: "Ops" }).click();
  const checked = row.getByRole("list", {
    name: "Checked paragraphs of Runbook",
  });
  await expect(checked).toContainText("No evidence found", { timeout: 10000 });
  await expect(checked).toContainText("The moon is made of cheese.");
  await expect(checked).not.toContainText("Run staging");
  await expect(
    row.getByRole("button", { name: "Mark as verified" }),
  ).toBeVisible();
  await expect(row.getByRole("button", { name: "Add a source" })).toBeVisible();

  // The citation waits for review, as a diff that only adds the footnote.
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/reviews");
  await page.reload();
  const item = page
    .getByRole("list", { name: "Proposals waiting for review" })
    .locator("li")
    .filter({ hasText: "Find evidence · concepts/ops" });
  await expect(item).toContainText("Find evidence");
  await item.getByRole("button", { name: "Review changes" }).click();
  const review = page.getByRole("dialog", { name: "Review proposed changes" });
  await expect(review).toBeVisible();
  const added = review.locator(".diff-table tr.diff-add");
  await expect(
    added.filter({
      hasText: "Run staging before production every time.[^src-",
    }),
  ).not.toHaveCount(0);
  await expect(
    review.locator(".diff-table tr.diff-del").filter({ hasText: "moon" }),
  ).toHaveCount(0);
});

test("scheduled upkeep is set up in Settings and runs from there", async ({
  page,
}) => {
  const { project, headers } = await apiProject(page, "Weekly upkeep");
  await page.request.post("/api/projects/" + project.id + "/pages", {
    headers,
    data: {
      concept_id: "concepts/ops/backups",
      markdown:
        "---\ntype: Concept\ntitle: Backups\n---\n\n# Backups\n\nCheck the nightly backup.\n",
    },
  });
  // A hash-only change from a loaded page can be lost while the app is busy.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/health");
  await page.reload();
  const pointer = page.locator(".schedule-pointer");
  await expect(pointer).toContainText("Not scheduled");
  await pointer.getByRole("button", { name: "Set up in Settings" }).click();
  await expect(
    page.getByRole("heading", { name: "Settings & agents", level: 1 }),
  ).toBeVisible();

  const panel = page.getByRole("form", { name: "Scheduled upkeep" });
  await expect(panel).toContainText("Off");
  await panel.getByRole("switch", { name: /Run on a schedule/ }).check();
  await choose(panel, "Frequency", "Weekly");
  await choose(panel, "Day of the week", "Wednesday");
  await panel.getByLabel(/^Time/).fill("04:30");
  await choose(panel, "Projects", "Selected projects only");
  await panel.getByLabel("Weekly upkeep", { exact: true }).check();
  await expect(panel.getByLabel("Reorganise all folders")).toBeChecked();
  await expect(panel.getByLabel("Also check for duplicates")).not.toBeChecked();
  await panel.getByRole("button", { name: "Save schedule" }).click();
  await expect(page.getByRole("status").first()).toContainText(
    "Schedule saved: weekly on Wednesdays at 04:30.",
  );

  await page.reload();
  await expect(
    panel.getByRole("switch", { name: /Run on a schedule/ }),
  ).toBeChecked();
  await expect(
    panel.getByRole("button", { name: "Frequency", exact: true }),
  ).toHaveAttribute("data-value", "weekly");
  await expect(
    panel.getByRole("button", { name: "Day of the week", exact: true }),
  ).toHaveAttribute("data-value", "2");
  await expect(panel.getByLabel(/^Time/)).toHaveValue("04:30");
  await expect(
    panel.getByRole("button", { name: "Projects", exact: true }),
  ).toHaveAttribute("data-value", "selected");
  await expect(
    panel.getByLabel("Weekly upkeep", { exact: true }),
  ).toBeChecked();
  await expect(panel.locator(".schedule-status")).toContainText(/Wed/);

  await panel.getByRole("button", { name: "Run now" }).click();
  await expect(panel.locator(".schedule-status")).toContainText(
    "1 project reorganised",
  );

  // A fresh load: the address opens the project's Wiki health directly.
  await page.goto("about:blank");
  await page.goto("/#/projects/" + project.id + "/health");
  await expect(pointer).toContainText(
    "Scheduled: weekly on Wednesdays at 04:30",
  );
  // The scheduled run finishes and leaves the strip.
  const scheduled = await finishedRun(page, project.id);
  await expect(page.getByRole("list", { name: "Project runs" })).toHaveCount(0);
  expect([scheduled.trigger, scheduled.scope, scheduled.state]).toEqual([
    "schedule",
    "improve",
    "finished",
  ]);

  // Turn it off again, so no later run of the suite finds it on.
  await page.request.put("/api/settings/schedule", {
    headers,
    data: { enabled: false, projects: null },
  });
});
