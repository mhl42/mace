import { expect, test } from "@playwright/test";
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pairContext } from "./pairing";

test("vault encrypts locally, recovers backups, and discloses only approved information", async ({
  page,
}) => {
  test.setTimeout(150000);
  const origin = "http://127.0.0.1:7821";
  const password = "unique vault test passphrase";
  const number = "TOP-SECRET-PASSPORT-73921";
  const document = "CONFIDENTIAL-PASSPORT-SCAN-CONTENTS";
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await pairContext(page.context());
  await page.goto("/");
  await page.getByRole("button", { name: "Vault", exact: true }).click();
  await page.getByRole("button", { name: "New vault", exact: true }).click();
  await page.getByLabel("Vault name", { exact: true }).fill("Personal");
  const sent: string[] = [];
  page.on("request", (r) => {
    if (r.url().includes("/api/vaults") && ["PUT", "POST"].includes(r.method()))
      sent.push(r.postData() || "");
  });
  await page.getByLabel("Vault passphrase", { exact: true }).fill(password);
  await page
    .getByLabel("Confirm vault passphrase", { exact: true })
    .fill(password);
  await page.getByRole("button", { name: "Create vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Save your recovery key" }),
  ).toBeVisible({ timeout: 30000 });
  const recovery = (await page.locator(".vault-secret").textContent())!;
  expect(Buffer.from(recovery, "base64").length).toBe(32);
  await page.getByRole("button", { name: "I saved the recovery key" }).click();
  const vaultId = await page.getByLabel("Vault", { exact: true }).inputValue();
  const vaultPath = "/api/vaults/" + vaultId;
  await page
    .getByLabel("Extract fields with the configured model", { exact: true })
    .uncheck();
  // The 20 MiB buffer goes to the browser through the automation protocol.
  // A slow runner needs more than the default action timeout for that.
  await page.getByLabel("Document file", { exact: true }).setInputFiles(
    {
      name: "oversized.pdf",
      mimeType: "application/pdf",
      buffer: Buffer.alloc(20 * 1024 * 1024 + 1),
    },
    { timeout: 60000 },
  );
  await expect(page.getByRole("alert")).toContainText("20 MiB storage limit");
  await expect(
    page.getByRole("button", { name: "Encrypt and save document" }),
  ).toBeDisabled();
  await page.getByLabel("Document file", { exact: true }).setInputFiles({
    name: "private-passport.txt",
    mimeType: "text/plain",
    buffer: Buffer.from(document),
  });
  await expect(page.getByText(/This file exceeds/)).toHaveCount(0);
  await page
    .getByLabel("Document title", { exact: true })
    .fill("Private passport");
  await page.getByLabel("Tags", { exact: true }).fill("identity");
  await page
    .getByLabel("Confidential fields", { exact: true })
    .fill(`number=${number}\nname=Jane Doe`);
  await page.getByRole("button", { name: "Encrypt and save document" }).click();
  await expect(
    page.getByRole("heading", { name: "Private passport", exact: true }),
  ).toBeVisible();
  const snapshot = await (await page.request.get(vaultPath)).json();
  for (const raw of [...sent, JSON.stringify(snapshot)]) {
    for (const secret of [
      password,
      recovery,
      number,
      document,
      "private-passport.txt",
      "Private passport",
      "identity",
    ])
      expect(raw).not.toContain(secret);
  }
  // No plaintext in browser storage or any durable runtime file, including SQLite/WAL.
  expect(
    await page.evaluate(() => JSON.stringify([localStorage, sessionStorage])),
  ).not.toContain(number);
  function inspect(dir: string) {
    for (const item of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, item.name);
      if (item.isDirectory()) inspect(path);
      else if (item.isFile()) {
        const bytes = readFileSync(path);
        expect(bytes.includes(Buffer.from(number))).toBe(false);
        expect(bytes.includes(Buffer.from(document))).toBe(false);
      }
    }
  }
  inspect(process.env.MACE_TEST_DATA!);
  const downloaded = page.waitForEvent("download");
  await page
    .getByRole("button", { name: "Download document", exact: true })
    .click();
  const download = await downloaded;
  expect(readFileSync((await download.path())!, "utf8")).toBe(document);

  await page.getByRole("button", { name: "Lock vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Unlock your vault" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Private passport", exact: true }),
  ).toHaveCount(0);
  await page
    .getByLabel("Vault passphrase", { exact: true })
    .fill("wrong vault passphrase");
  await page.getByRole("button", { name: "Unlock vault", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("Could not unlock", {
    timeout: 30000,
  });
  await page.getByLabel("Use recovery key", { exact: true }).check();
  await page.getByLabel("Recovery key", { exact: true }).fill(recovery);
  await page.getByRole("button", { name: "Unlock vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Private passport", exact: true }),
  ).toBeVisible();

  const session = await (await page.request.get("/api/session")).json();
  const headers = { Origin: origin, "X-Mace-CSRF": session.csrf };
  const agent = await (
    await page.request.post("/api/clients", {
      headers,
      data: { label: "Visa assistant" },
    })
  ).json();
  const other = await (
    await page.request.post("/api/clients", {
      headers,
      data: { label: "Other assistant" },
    })
  ).json();
  async function call(name: string, args: unknown, token = agent.token) {
    const response = await page.request.post("/mcp", {
      headers: {
        Authorization: "Bearer " + token,
        Accept: "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
      },
      data: {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name, arguments: args },
      },
    });
    expect(response.ok()).toBe(true);
    return (await response.json()).result;
  }
  const unusual = await call("request_vault_access", {
    purpose: "Untrusted field-name test",
    fields: ["__proto__"],
  });
  await expect(page.getByLabel("Document to share")).toBeVisible();
  await page
    .getByLabel("Document to share")
    .selectOption({ label: "Private passport" });
  await expect(
    page.getByText("Field unavailable", { exact: true }),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Share requested fields once" })
    .click();
  await expect(page.getByRole("alert")).toContainText(
    "does not contain every requested field",
  );
  const missingFields = await call("collect_vault_response", {
    request_id: unusual.structuredContent.request_id,
  });
  expect(missingFields.isError).toBe(true);
  expect(missingFields.structuredContent.error.code).toBe("FIELDS_UNAVAILABLE");
  const requested = await call("request_vault_access", {
    purpose: "Fill visa application",
    fields: ["number"],
  });
  const requestId = requested.structuredContent.request_id;
  await expect(
    page.getByRole("heading", { name: "Visa assistant", exact: true }),
  ).toBeVisible();
  expect(
    (await call("collect_vault_response", { request_id: requestId }))
      .structuredContent.status,
  ).toBe("pending");
  expect(
    (
      await call(
        "collect_vault_response",
        { request_id: requestId },
        other.token,
      )
    ).isError,
  ).toBe(true);
  await page
    .getByLabel("Document to share")
    .selectOption({ label: "Private passport" });
  await page
    .getByRole("button", { name: "Share requested fields once" })
    .click();
  await expect(page.getByRole("status")).toContainText("Shared once");
  const response = await call("collect_vault_response", {
    request_id: requestId,
  });
  expect(response.structuredContent.payload).toEqual({ fields: { number } });
  expect(JSON.stringify(response)).not.toContain(document);
  expect(
    (await call("collect_vault_response", { request_id: requestId })).isError,
  ).toBe(true);
  inspect(process.env.MACE_TEST_DATA!);

  const full = await call("request_vault_access", {
    purpose: "Attach passport scan",
    mode: "document",
  });
  await expect(page.getByLabel("Document to share")).toBeVisible();
  await page
    .getByLabel("Document to share")
    .selectOption({ label: "Private passport" });
  await page
    .getByRole("button", { name: "Share entire document once" })
    .click();
  await expect(page.getByRole("status")).toContainText("Shared once");
  const fullResponse = await call("collect_vault_response", {
    request_id: full.structuredContent.request_id,
  });
  expect(
    Buffer.from(
      fullResponse.structuredContent.payload.data_base64,
      "base64",
    ).toString(),
  ).toBe(document);

  // Multi-megabyte uploads and complete agent retrieval cross both old size caps.
  await page.getByLabel("Document file", { exact: true }).setInputFiles({
    name: "large-scan.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.alloc(2 * 1024 * 1024, 42),
  });
  await page.getByLabel("Document title", { exact: true }).fill("Large scan");
  await page.getByRole("button", { name: "Encrypt and save document" }).click();
  await expect(
    page.getByRole("heading", { name: "Large scan", exact: true }),
  ).toBeVisible();
  const largeRequest = await call("request_vault_access", {
    purpose: "Attach large scan",
    mode: "document",
  });
  expect(largeRequest.structuredContent.limits.max_document_bytes).toBe(
    20 * 1024 * 1024,
  );
  await expect(page.getByLabel("Document to share")).toBeVisible();
  await page
    .getByLabel("Document to share")
    .selectOption({ label: "Large scan" });
  await page
    .getByRole("button", { name: "Share entire document once" })
    .click();
  await expect(page.getByRole("status")).toContainText("Shared once");
  const largeResult = await call("collect_vault_response", {
    request_id: largeRequest.structuredContent.request_id,
  });
  expect(largeResult.isError).not.toBe(true);
  const largeBytes = Buffer.from(
    largeResult.structuredContent.payload.data_base64,
    "base64",
  );
  expect(largeBytes.equals(Buffer.alloc(2 * 1024 * 1024, 42))).toBe(true);
  const largeEntry = page.locator(".vault-entry").filter({
    has: page.getByRole("heading", { name: "Large scan", exact: true }),
  });
  await largeEntry
    .getByRole("button", { name: "Delete document", exact: true })
    .click();
  await largeEntry
    .getByRole("button", { name: "Confirm deletion", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Large scan", exact: true }),
  ).toHaveCount(0);

  // Decryption failures in the browser become explicit MCP tool errors.
  const damagedForRead = structuredClone(snapshot.envelope);
  const damagedId = Object.keys(damagedForRead.documents)[0];
  const ciphertext = damagedForRead.documents[damagedId].data;
  damagedForRead.documents[damagedId].data =
    (ciphertext[0] === "A" ? "B" : "A") + ciphertext.slice(1);
  await page.getByRole("button", { name: "Lock vault", exact: true }).click();
  await page.route("**" + vaultPath, async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), envelope: damagedForRead },
    });
  });
  await page.getByLabel("Recovery key", { exact: true }).fill(recovery);
  await page.getByRole("button", { name: "Unlock vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Private passport", exact: true }),
  ).toBeVisible();
  await page.unroute("**" + vaultPath);
  const damagedRequest = await call("request_vault_access", {
    purpose: "Read damaged scan",
    mode: "document",
  });
  await expect(page.getByLabel("Document to share")).toBeVisible();
  await page
    .getByLabel("Document to share")
    .selectOption({ label: "Private passport" });
  await page
    .getByRole("button", { name: "Share entire document once" })
    .click();
  await expect(page.getByRole("alert")).toContainText(
    "Document authentication failed",
  );
  const damagedResult = await call("collect_vault_response", {
    request_id: damagedRequest.structuredContent.request_id,
  });
  expect(damagedResult.isError).toBe(true);
  expect(damagedResult.structuredContent.error.code).toBe("DECRYPTION_FAILED");
  await page.getByRole("button", { name: "Lock vault", exact: true }).click();
  await page.getByLabel("Recovery key", { exact: true }).fill(recovery);
  await page.getByRole("button", { name: "Unlock vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Private passport", exact: true }),
  ).toBeVisible();

  // Changes to authenticated ciphertext must fail before replacing the current vault.
  const beforeDamagedRestore = await (await page.request.get(vaultPath)).json();
  await page.getByText("Encrypted backup and restore", { exact: true }).click();
  const damaged = structuredClone(snapshot.envelope);
  const docId = Object.keys(damaged.documents)[0];
  damaged.documents[docId].data =
    (damaged.documents[docId].data[0] === "A" ? "B" : "A") +
    damaged.documents[docId].data.slice(1);
  await page
    .getByLabel("Encrypted vault backup", { exact: true })
    .setInputFiles({
      name: "damaged.json",
      mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify(damaged)),
    });
  await page.getByLabel("Restore using recovery key", { exact: true }).check();
  await page
    .getByLabel("Backup passphrase or recovery key", { exact: true })
    .fill(recovery);
  await page.getByLabel("Replace my current vault with this backup").check();
  await page.getByRole("button", { name: "Verify and restore backup" }).click();
  await expect(page.getByRole("alert")).toContainText(
    "Document authentication failed",
  );
  expect((await (await page.request.get(vaultPath)).json()).revision).toBe(
    beforeDamagedRestore.revision,
  );
  await page
    .getByRole("button", { name: "Delete document", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Confirm deletion", exact: true })
    .click();
  await expect(
    page.getByText("No confidential documents yet.", { exact: true }),
  ).toBeVisible();
  await page
    .getByLabel("Encrypted vault backup", { exact: true })
    .setInputFiles({
      name: "backup.json",
      mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify(snapshot.envelope)),
    });
  await page
    .getByLabel("Backup passphrase or recovery key", { exact: true })
    .fill(recovery);
  await page.getByRole("button", { name: "Verify and restore backup" }).click();
  await expect(page.getByRole("status")).toContainText("verified and restored");
  await expect(
    page.getByRole("heading", { name: "Private passport", exact: true }),
  ).toBeVisible();

  // Navigate away and back: navigation never remembers the key.
  await page
    .getByRole("button", { name: "All projects", exact: false })
    .click();
  await page.getByRole("button", { name: "Vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Unlock your vault" }),
  ).toBeVisible();
  await page.getByLabel("Vault passphrase", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Unlock vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Private passport", exact: true }),
  ).toBeVisible({ timeout: 30000 });
  await page.getByText("Change vault passphrase", { exact: true }).click();
  await page.getByLabel("Current passphrase", { exact: true }).fill(password);
  await page
    .getByLabel("New passphrase", { exact: true })
    .fill("a different strong test passphrase");
  await page
    .getByLabel("Confirm new passphrase", { exact: true })
    .fill("a different strong test passphrase");
  await page
    .getByRole("button", { name: "Change passphrase", exact: true })
    .click();
  await expect(page.getByRole("status")).toContainText("Passphrase updated", {
    timeout: 60000,
  });
  await page.getByRole("button", { name: "Lock vault", exact: true }).click();
  await page
    .getByLabel("Vault passphrase", { exact: true })
    .fill("a different strong test passphrase");
  await page.getByRole("button", { name: "Unlock vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Private passport", exact: true }),
  ).toBeVisible({ timeout: 30000 });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({ path: "/tmp/mace-vault-mobile.png", fullPage: true });
  await page.clock.install();
  await page.clock.fastForward(6 * 60 * 1000);
  await expect(
    page.getByRole("heading", { name: "Unlock your vault" }),
  ).toBeVisible();
  // A malformed outer snapshot still permits restoring a verified backup.
  writeFileSync(
    join(process.env.MACE_TEST_DATA!, `vault/${vaultId}.json`),
    "damaged snapshot",
  );
  await page.reload();
  await page.getByRole("button", { name: "Vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Restore a damaged vault" }),
  ).toBeVisible();
  await page.getByText("Encrypted backup and restore", { exact: true }).click();
  await page
    .getByLabel("Encrypted vault backup", { exact: true })
    .setInputFiles({
      name: "backup.json",
      mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify(snapshot.envelope)),
    });
  await page.getByLabel("Restore using recovery key", { exact: true }).check();
  await page
    .getByLabel("Backup passphrase or recovery key", { exact: true })
    .fill(recovery);
  await page.getByLabel("Replace my current vault with this backup").check();
  await page.getByRole("button", { name: "Verify and restore backup" }).click();
  await expect(
    page.getByRole("heading", { name: "Private passport", exact: true }),
  ).toBeVisible();
  // The agent gets no link. The owner finds the request in the workspace, and the
  // dedicated page keeps unlocking separate from consent.
  const focusedRequest = await call("request_vault_access", {
    purpose: "Complete an application",
    fields: ["number"],
  });
  expect(JSON.stringify(focusedRequest)).not.toContain("vault_request");
  expect(JSON.stringify(focusedRequest)).not.toContain(origin);
  expect(focusedRequest.structuredContent.owner_action).toContain("Vault");
  await expect(page.getByLabel("1 pending vault requests")).toBeVisible();
  const approvalUrl =
    "/?vault_request=" + focusedRequest.structuredContent.request_id;
  const approvalContext = await page
    .context()
    .browser()!
    .newContext({ viewport: { width: 390, height: 844 } });
  let approvalPage = await approvalContext.newPage();
  // An unpaired browser sees the pairing screen and no request details.
  await approvalPage.goto(approvalUrl);
  await expect(
    approvalPage.getByText("Pairing does not approve access.", {
      exact: false,
    }),
  ).toBeVisible();
  await expect(approvalPage.getByText("Complete an application")).toHaveCount(
    0,
  );
  await pairContext(approvalContext);
  const approvalBodies: string[] = [];
  approvalContext.on("request", (request) => {
    if (request.method() === "POST")
      approvalBodies.push(request.postData() || "");
  });
  approvalContext.on("page", (p) =>
    p.on("pageerror", (e) => errors.push(e.message)),
  );
  approvalPage.on("pageerror", (e) => errors.push(e.message));
  await approvalPage.goto(approvalUrl);
  await expect(
    approvalPage.getByRole("heading", { name: "Approve vault access?" }),
  ).toBeVisible();
  await expect(
    approvalPage.getByText("Visa assistant", { exact: true }),
  ).toBeVisible();
  await expect(
    approvalPage.getByRole("heading", { name: "Add a confidential document" }),
  ).toHaveCount(0);
  expect(
    (
      await call("collect_vault_response", {
        request_id: focusedRequest.structuredContent.request_id,
      })
    ).structuredContent.status,
  ).toBe("pending");
  await approvalPage
    .getByLabel("Vault passphrase", { exact: true })
    .fill("incorrect approval passphrase");
  await approvalPage
    .getByRole("button", { name: "Unlock vault", exact: true })
    .click();
  await expect(approvalPage.getByRole("alert")).toContainText(
    "Could not unlock",
    { timeout: 30000 },
  );
  expect(
    (
      await call("collect_vault_response", {
        request_id: focusedRequest.structuredContent.request_id,
      })
    ).structuredContent.status,
  ).toBe("pending");
  await approvalPage
    .getByLabel("Vault passphrase", { exact: true })
    .fill(password);
  await approvalPage
    .getByRole("button", { name: "Unlock vault", exact: true })
    .click();
  await expect(approvalPage.getByLabel("Document to share")).toBeVisible({
    timeout: 30000,
  });
  expect(
    (
      await call("collect_vault_response", {
        request_id: focusedRequest.structuredContent.request_id,
      })
    ).structuredContent.status,
  ).toBe("pending");
  await approvalPage
    .getByLabel("Document to share")
    .selectOption({ label: "Private passport" });
  await expect(approvalPage.getByText(number, { exact: true })).toBeVisible();
  await expect(approvalPage.getByText("Jane Doe", { exact: true })).toHaveCount(
    0,
  );
  expect(
    await approvalPage.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await approvalPage.screenshot({
    path: "/tmp/mace-vault-approval-mobile.png",
    fullPage: true,
  });
  await approvalPage
    .getByRole("button", { name: "Share requested fields once" })
    .click();
  await expect(
    approvalPage.getByRole("heading", { name: "Vault access approved" }),
  ).toBeVisible();
  await expect(approvalPage.getByRole("status")).toContainText(
    "The vault is locked",
  );
  await expect(approvalPage.getByText(number, { exact: true })).toHaveCount(0);
  await expect(approvalPage.getByLabel("Document to share")).toHaveCount(0);
  // Closing the approval tab must preserve the one-time result for the agent.
  await approvalPage.close();
  const focusedResponse = await call("collect_vault_response", {
    request_id: focusedRequest.structuredContent.request_id,
  });
  expect(focusedResponse.structuredContent.payload).toEqual({
    fields: { number },
  });
  expect(
    (
      await call("collect_vault_response", {
        request_id: focusedRequest.structuredContent.request_id,
      })
    ).isError,
  ).toBe(true);

  // Denial requires no decryption, and a local browser session never remembers keys.
  const denyRequest = await call("request_vault_access", {
    purpose: "Read a scan",
    mode: "document",
  });
  approvalPage = await approvalContext.newPage();
  await approvalPage.goto(
    "/?vault_request=" + denyRequest.structuredContent.request_id,
  );
  await expect(
    approvalPage.getByRole("heading", { name: "Approve vault access?" }),
  ).toBeVisible();
  await expect(
    approvalPage.getByLabel("Vault passphrase", { exact: true }),
  ).toHaveValue("");
  await approvalPage.getByRole("button", { name: "Deny request" }).click();
  await expect(
    approvalPage.getByRole("heading", { name: "Vault request denied" }),
  ).toBeVisible();
  expect(
    (
      await call("collect_vault_response", {
        request_id: denyRequest.structuredContent.request_id,
      })
    ).structuredContent.status,
  ).toBe("denied");

  // The dedicated page also supports complete file approval with recovery unlocking.
  const fileRequest = await call("request_vault_access", {
    purpose: "Attach a passport",
    mode: "document",
  });
  await approvalPage.goto(
    "/?vault_request=" + fileRequest.structuredContent.request_id,
  );
  await approvalPage.getByLabel("Use recovery key", { exact: true }).check();
  await approvalPage.getByLabel("Recovery key", { exact: true }).fill(recovery);
  await approvalPage
    .getByRole("button", { name: "Unlock vault", exact: true })
    .click();
  await expect(approvalPage.getByLabel("Document to share")).toBeVisible();
  await approvalPage
    .getByLabel("Document to share")
    .selectOption({ label: "Private passport" });
  await approvalPage
    .getByRole("button", { name: "Share entire document once" })
    .click();
  await expect(
    approvalPage.getByRole("heading", { name: "Vault access approved" }),
  ).toBeVisible();
  await approvalPage.goto("/?vault_request=" + "f".repeat(48));
  await expect(
    approvalPage.getByRole("heading", { name: "Approval unavailable" }),
  ).toBeVisible();
  await expect(
    approvalPage.getByRole("button", { name: "Unlock vault", exact: true }),
  ).toHaveCount(0);
  const approvedFile = await call("collect_vault_response", {
    request_id: fileRequest.structuredContent.request_id,
  });
  expect(
    Buffer.from(
      approvedFile.structuredContent.payload.data_base64,
      "base64",
    ).toString(),
  ).toBe(document);
  await approvalContext.close();
  for (const body of approvalBodies) {
    expect(body).not.toContain(password);
    expect(body).not.toContain("incorrect approval passphrase");
    expect(body).not.toContain(recovery);
  }
  expect(errors).toEqual([]);
  await page.request.delete("/api/clients/" + agent.id, { headers });
  await page.request.delete("/api/clients/" + other.id, { headers });
});

test("named vaults isolate passphrases, review model fields, and accept agent imports", async ({
  page,
}) => {
  test.setTimeout(150000);
  const origin = "http://127.0.0.1:7821";
  const travelPassword = "separate travel vault passphrase";
  const workPassword = "separate certificates passphrase";
  const failures: string[] = [];
  page.on("pageerror", (e) => failures.push(e.message));
  await pairContext(page.context());
  await page.goto("/");
  await expect(page.getByLabel("Pairing code")).toHaveCount(0);
  await page.getByRole("button", { name: "Vault", exact: true }).click();
  async function create(name: string, password: string) {
    await page.getByRole("button", { name: "New vault", exact: true }).click();
    await page.getByLabel("Vault name", { exact: true }).fill(name);
    await page.getByLabel("Vault passphrase", { exact: true }).fill(password);
    await page
      .getByLabel("Confirm vault passphrase", { exact: true })
      .fill(password);
    await page
      .getByRole("button", { name: "Create vault", exact: true })
      .click();
    await expect(
      page.getByRole("heading", { name: "Save your recovery key" }),
    ).toBeVisible({ timeout: 30000 });
    await page
      .getByRole("button", { name: "I saved the recovery key" })
      .click();
    return await page.getByLabel("Vault", { exact: true }).inputValue();
  }
  const travel = await create("Travel", travelPassword);
  await page.getByLabel("Document file", { exact: true }).setInputFiles({
    name: "passport.txt",
    mimeType: "text/plain",
    buffer: Buffer.from(
      "Passport number UI-PASSPORT-0042. Full name Jane Example.",
    ),
  });
  await page
    .getByLabel("Document title", { exact: true })
    .fill("Travel passport");
  await page
    .getByRole("button", { name: "Extract fields and review", exact: true })
    .click();
  await expect(
    page.getByLabel("Confidential fields", { exact: true }),
  ).toHaveValue(/passport_number=UI-PASSPORT-0042/, { timeout: 30000 });
  await expect(
    page.getByText("Review the recognized identifier.", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Travel passport", exact: true }),
  ).toHaveCount(0);
  await page
    .getByLabel("Confidential fields", { exact: true })
    .fill("passport_number=UI-PASSPORT-0043\nfull_name=Jane Example");
  await page
    .getByRole("button", { name: "Encrypt and save document", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Travel passport", exact: true }),
  ).toBeVisible();
  const certificates = await create("Certificates", workPassword);
  await page.getByLabel("Vault", { exact: true }).selectOption(travel);
  await expect(
    page.getByRole("heading", { name: "Travel passport", exact: true }),
  ).toHaveCount(0);
  await page.getByLabel("Vault passphrase", { exact: true }).fill(workPassword);
  await page.getByRole("button", { name: "Unlock vault", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("Could not unlock", {
    timeout: 30000,
  });
  await page
    .getByLabel("Vault passphrase", { exact: true })
    .fill(travelPassword);
  await page.getByRole("button", { name: "Unlock vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Travel passport", exact: true }),
  ).toBeVisible({ timeout: 30000 });
  // A failed model request leaves the document available for a manual import.
  await page.getByLabel("Document file", { exact: true }).setInputFiles({
    name: "manual.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("EXTRACTION_FAILURE_FIXTURE confidential document"),
  });
  await page
    .getByRole("button", { name: "Extract fields and review", exact: true })
    .click();
  await expect(page.getByRole("alert")).toContainText("Model unavailable", {
    timeout: 30000,
  });
  await page
    .getByLabel("Extract fields with the configured model", { exact: true })
    .uncheck();
  await page
    .getByRole("button", { name: "Encrypt and save document", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "manual.txt", exact: true }),
  ).toBeVisible();
  await page.getByLabel("Vault", { exact: true }).selectOption(certificates);
  const csrf = (await (await page.request.get("/api/session")).json()).csrf;
  const headers = { Origin: origin, "X-Mace-CSRF": csrf };
  const agent = await (
    await page.request.post("/api/clients", {
      headers,
      data: { label: "Vault importer", writable: true },
    })
  ).json();
  async function call(name: string, args: unknown) {
    const response = await page.request.post("/mcp", {
      headers: {
        Authorization: "Bearer " + agent.token,
        Accept: "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
      },
      data: {
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name, arguments: args },
      },
    });
    expect(response.ok()).toBe(true);
    const result = (await response.json()).result;
    expect(result.isError).not.toBe(true);
    return result.structuredContent;
  }
  const requested = await call("request_vault_import", {
    purpose: "Save professional certificate",
    filename: "certificate.pdf",
    title: "Professional certificate",
    data_base64: Buffer.from("PRIVATE-AGENT-CERTIFICATE-DOCUMENT").toString(
      "base64",
    ),
    fields: { certificate_number: "CERT-UNREVIEWED-08" },
    vault_name: "Certificates",
  });
  const context = await page
    .context()
    .browser()!
    .newContext({ viewport: { width: 390, height: 844 } });
  await pairContext(context);
  const approval = await context.newPage();
  approval.on("pageerror", (e) => failures.push(e.message));
  const sent: string[] = [];
  context.on("request", (r) => {
    if (r.method() === "POST") sent.push(r.postData() || "");
  });
  expect(requested.approval_url).toBeUndefined();
  await approval.goto("/?vault_request=" + requested.request_id);
  await expect(
    approval.getByRole("heading", { name: "Approve document import?" }),
  ).toBeVisible();
  await expect(approval.getByLabel("Vault", { exact: true })).toHaveValue(
    certificates,
  );
  await expect(approval.getByLabel("Vault", { exact: true })).toBeDisabled();
  await approval
    .getByLabel("Vault passphrase", { exact: true })
    .fill(workPassword);
  await approval
    .getByRole("button", { name: "Unlock vault", exact: true })
    .click();
  await expect(
    approval.getByLabel("Suggested confidential fields", { exact: true }),
  ).toHaveValue("certificate_number=CERT-UNREVIEWED-08", { timeout: 30000 });
  expect(
    (await call("collect_vault_response", { request_id: requested.request_id }))
      .status,
  ).toBe("pending");
  await approval
    .getByLabel("Suggested confidential fields", { exact: true })
    .fill("certificate_number=CERT-CORRECTED-09");
  expect(
    await approval.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await approval.screenshot({
    path: "/tmp/mace-named-vault-import-mobile.png",
    fullPage: true,
  });
  await approval
    .getByRole("button", { name: "Encrypt and save to vault", exact: true })
    .click();
  await expect(approval.getByRole("status")).toContainText(
    "encrypted and saved",
  );
  expect(
    (await call("collect_vault_response", { request_id: requested.request_id }))
      .payload,
  ).toEqual({ imported: true, vault_name: "Certificates" });
  // Retrieve the owner-corrected field from the same named vault.
  const access = await call("request_vault_access", {
    purpose: "Verify qualification",
    fields: ["certificate_number"],
    vault_name: "Certificates",
  });
  await approval.goto("/?vault_request=" + access.request_id);
  await approval
    .getByLabel("Vault passphrase", { exact: true })
    .fill(workPassword);
  await approval
    .getByRole("button", { name: "Unlock vault", exact: true })
    .click();
  await approval
    .getByLabel("Document to share", { exact: true })
    .selectOption({ label: "Professional certificate" });
  await expect(
    approval.getByText("CERT-CORRECTED-09", { exact: true }),
  ).toBeVisible();
  await approval
    .getByRole("button", { name: "Share requested fields once" })
    .click();
  await expect(
    approval.getByRole("heading", { name: "Vault access approved" }),
  ).toBeVisible();
  expect(
    (await call("collect_vault_response", { request_id: access.request_id }))
      .payload,
  ).toEqual({ fields: { certificate_number: "CERT-CORRECTED-09" } });
  // An unknown vault name looks the same to the agent. Only the owner sees the mismatch.
  const unknown = await call("request_vault_access", {
    purpose: "Probe a vault name",
    fields: ["certificate_number"],
    vault_name: "No such vault",
  });
  expect({ ...unknown, request_id: "" }).toEqual({
    ...access,
    request_id: "",
  });
  await page.getByRole("button", { name: /All projects/ }).click();
  await expect(
    page.getByText("An agent waits for your decision on a vault request."),
  ).toBeVisible();
  await page.getByRole("button", { name: "Open Vault", exact: true }).click();
  await expect(page.getByRole("note")).toContainText("No such vault");
  await approval.goto("/?vault_request=" + unknown.request_id);
  await expect(approval.getByRole("note")).toContainText("No such vault");
  await approval.getByRole("button", { name: "Deny request" }).click();
  await expect(
    approval.getByRole("heading", { name: "Vault request denied" }),
  ).toBeVisible();
  expect(
    (await call("collect_vault_response", { request_id: unknown.request_id }))
      .status,
  ).toBe("denied");
  await context.close();
  for (const body of sent) {
    expect(body).not.toContain(workPassword);
    expect(body).not.toContain(travelPassword);
  }
  const list = await (await page.request.get("/api/vaults")).json();
  expect(list.items.some((v: any) => v.name === "Travel")).toBe(true);
  expect(list.items.some((v: any) => v.name === "Certificates")).toBe(true);
  function inspect(dir: string) {
    for (const item of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, item.name);
      if (item.isDirectory()) inspect(path);
      else if (item.isFile()) {
        const bytes = readFileSync(path);
        for (const secret of [
          travelPassword,
          workPassword,
          "UI-PASSPORT-0043",
          "CERT-CORRECTED-09",
          "PRIVATE-AGENT-CERTIFICATE-DOCUMENT",
        ])
          expect(bytes.includes(Buffer.from(secret))).toBe(false);
      }
    }
  }
  inspect(process.env.MACE_TEST_DATA!);
  await page.request.delete("/api/clients/" + agent.id, { headers });
  expect(failures).toEqual([]);
});

test("empty results and extraction errors stay visible beside the import controls", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await pairContext(page.context());
  await page.goto("/");
  await page.getByRole("button", { name: "Vault", exact: true }).click();
  await page.getByRole("button", { name: "New vault", exact: true }).click();
  await page
    .getByLabel("Vault name", { exact: true })
    .fill("Extraction feedback");
  await page
    .getByLabel("Vault passphrase", { exact: true })
    .fill("synthetic extraction test passphrase");
  await page
    .getByLabel("Confirm vault passphrase", { exact: true })
    .fill("synthetic extraction test passphrase");
  await page.getByRole("button", { name: "Create vault", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Save your recovery key" }),
  ).toBeVisible({ timeout: 30000 });
  await page.getByRole("button", { name: "I saved the recovery key" }).click();
  const panel = page.locator(".panel").filter({
    has: page.getByRole("heading", {
      name: "Add a confidential document",
      exact: true,
    }),
  });
  await page.getByLabel("Document file", { exact: true }).setInputFiles({
    name: "scan.png",
    mimeType: "image/png",
    buffer: Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWQAAAABJRU5ErkJggg==",
      "base64",
    ),
  });
  await page.route("**/api/vault/extract-fields", (route) =>
    route.fulfill({
      status: 400,
      json: {
        error: {
          code: "EXTRACTION_UNAVAILABLE",
          message:
            "OCR requires Tesseract with English data. On macOS run 'brew install tesseract'.",
        },
      },
    }),
  );
  await panel
    .getByRole("button", { name: "Extract fields and review", exact: true })
    .click();
  await expect(panel.getByRole("alert")).toContainText(
    "OCR requires Tesseract",
  );
  await expect(panel.getByRole("alert")).toBeInViewport();
  await expect(
    panel.getByRole("button", {
      name: "Extract fields and review",
      exact: true,
    }),
  ).toBeEnabled();
  await page.unroute("**/api/vault/extract-fields");
  await page.route("**/api/vault/extract-fields", (route) =>
    route.fulfill({ json: { fields: {}, warnings: [], usage: {} } }),
  );
  await panel
    .getByRole("button", { name: "Extract fields and review", exact: true })
    .click();
  await expect(panel.getByRole("alert")).toContainText("No fields");
  await expect(panel.getByRole("alert")).toBeInViewport();
  await expect(
    panel.getByRole("button", {
      name: "Encrypt and save document",
      exact: true,
    }),
  ).toHaveCount(0);
  await page
    .getByLabel("Confidential fields", { exact: true })
    .fill("passport_number=SYNTHETIC-123");
  await page
    .getByLabel("Extract fields with the configured model", { exact: true })
    .uncheck();
  await panel
    .getByRole("button", { name: "Encrypt and save document", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "scan.png", exact: true }),
  ).toBeVisible();
});
