import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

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
  const pairing = execFileSync(
    "../.venv/bin/mace",
    ["pair", "--data-dir", process.env.MACE_TEST_DATA!],
    { encoding: "utf8" },
  ).trim();
  await page.goto("/");
  await page.getByLabel("Pairing code").fill(pairing);
  await page.getByRole("button", { name: "Connect workspace" }).click();
  await page.getByRole("button", { name: "Vault", exact: true }).click();
  const sent: string[] = [];
  page.on("request", (r) => {
    if (r.url().endsWith("/api/vault") && r.method() === "PUT")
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
  await page.getByLabel("Document file", { exact: true }).setInputFiles({
    name: "oversized.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.alloc(20 * 1024 * 1024 + 1),
  });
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
  const snapshot = await (await page.request.get("/api/vault")).json();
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
  await page.route("**/api/vault", async (route) => {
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
  await page.unroute("**/api/vault");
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
  const beforeDamagedRestore = await (
    await page.request.get("/api/vault")
  ).json();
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
  expect((await (await page.request.get("/api/vault")).json()).revision).toBe(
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

  // Navigate away and back: neither pairing nor navigation remembers the key.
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
    join(process.env.MACE_TEST_DATA!, "vault/encrypted.json"),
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
  // Approval URLs work in a fresh browser and keep unlocking separate from consent.
  const focusedRequest = await call("request_vault_access", {
    purpose: "Complete an application",
    fields: ["number"],
  });
  const approvalUrl = focusedRequest.structuredContent.approval_url;
  expect(new URL(approvalUrl).origin).toBe(origin);
  expect(new URL(approvalUrl).searchParams.get("vault_request")).toBe(
    focusedRequest.structuredContent.request_id,
  );
  const approvalContext = await page
    .context()
    .browser()!
    .newContext({ viewport: { width: 390, height: 844 } });
  let approvalPage = await approvalContext.newPage();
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
    approvalPage.getByText("Pairing does not approve access.", {
      exact: false,
    }),
  ).toBeVisible();
  expect(
    (
      await approvalPage.request.get(
        `/api/vault/requests/${focusedRequest.structuredContent.request_id}`,
      )
    ).status(),
  ).toBe(401);
  const approvalPairing = execFileSync(
    "../.venv/bin/mace",
    ["pair", "--data-dir", process.env.MACE_TEST_DATA!],
    { encoding: "utf8" },
  ).trim();
  await approvalPage.getByLabel("Pairing code").fill(approvalPairing);
  await approvalPage.getByRole("button", { name: "Connect workspace" }).click();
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

  // Denial requires no decryption, and a remembered pairing never remembers keys.
  const denyRequest = await call("request_vault_access", {
    purpose: "Read a scan",
    mode: "document",
  });
  approvalPage = await approvalContext.newPage();
  await approvalPage.goto(denyRequest.structuredContent.approval_url);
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
  await approvalPage.goto(fileRequest.structuredContent.approval_url);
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
