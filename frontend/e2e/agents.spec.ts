import { expect, test } from "@playwright/test";
import { pairContext } from "./pairing";

const origin = "http://127.0.0.1:7821";

async function choose(page: any, label: string, option: string | RegExp) {
  await page.getByRole("button", { name: label, exact: true }).click();
  await page
    .getByRole("listbox", { name: label })
    .getByRole("option", { name: option })
    .click();
}

test("an agent's page change waits in Reviews, and Settings shows its capabilities and use", async ({
  page,
}) => {
  test.setTimeout(90000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await pairContext(page.context());
  await page.goto("/");
  const session = await (await page.request.get("/api/session")).json();
  const headers = { Origin: origin, "X-Mace-CSRF": session.csrf };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Agent review project" },
    })
  ).json();

  // Settings: a token that can propose page changes and expires in 30 days.
  await page
    .getByRole("button", { name: "Settings & agents", exact: true })
    .click();
  await page.getByLabel("Client label", { exact: true }).fill("Page writer");
  await choose(page, "Expires after", "30 days");
  await expect(page.getByLabel("Publish page changes directly")).toHaveCount(0);
  await page.getByLabel("Propose page changes").check();
  await expect(
    page.getByLabel("Publish page changes directly"),
  ).not.toBeChecked();
  await page.getByRole("button", { name: "Create client token" }).click();
  const token = (await page.locator(".token-box > code").textContent())!.trim();
  const writer = page.locator(".client").filter({ hasText: "Page writer" });
  await expect(writer).toContainText("Token · Read, propose page changes");
  await expect(writer).toContainText("Never used");
  await expect(writer).toContainText("Expires");

  const call = async (name: string, args: Record<string, unknown>) => {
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
        params: { name, arguments: { project_id: project.id, ...args } },
      },
    });
    const result = (await response.json()).result;
    expect(result.isError).toBeFalsy();
    return result;
  };

  // The agent writes a page: it becomes a proposal, not a published page.
  const result = await call("create_page", {
    concept_id: "concepts/release-train",
    idempotency_key: "browser-1",
    markdown:
      "---\ntype: Concept\ntitle: Release train\nsources:\n- resource: https://example.com/release\n---\n\n# Release train\n\nShip every second Tuesday.\n",
  });
  expect(result.structuredContent.state).toBe("needs_review");

  // Settings shows the use and the activity of the connection.
  await page.reload();
  await expect(writer).toContainText("Last used");
  await writer.getByRole("button", { name: "Activity of Page writer" }).click();
  const activity = writer.getByRole("region", { name: "Activity" });
  await expect(activity).toContainText("create_page");
  await expect(activity).toContainText("concepts/release-train");
  // Capabilities change in place.
  await writer
    .getByRole("button", { name: "Change access for Page writer" })
    .click();
  await writer.getByLabel("Add sources").check();
  await writer.getByLabel("Request vault access").check();
  await writer.getByLabel("Message your other agents").check();
  await writer
    .getByRole("button", { name: "Save access", exact: true })
    .click();
  await expect(writer).toContainText(
    "Token · Read, add sources, propose page changes, request vault access, message your other agents",
  );

  // The activity names both chats of a message, but not its text.
  await call("open_inbox", { inbox: "research" });
  await call("open_inbox", { inbox: "reviewer" });
  await call("send_message", {
    inbox: "research",
    to: "reviewer",
    text: "Is the release train still right?",
  });
  await page.reload();
  await writer.getByRole("button", { name: "Activity of Page writer" }).click();
  await expect(activity).toContainText("reviewer · from research");
  await expect(activity).not.toContainText("still right");

  // The bell opens the agent's proposal; the owner accepts it and the page is published.
  const bell = page.getByRole("button", { name: "1 item waits for you" });
  await expect(bell).toBeVisible({ timeout: 20000 });
  await bell.click();
  await page
    .getByRole("dialog", { name: "Waiting for you" })
    .getByRole("button", { name: /Page change by Page writer/ })
    .click();
  const review = page.getByRole("dialog", { name: "Review proposed changes" });
  await expect(review).toContainText("Proposed by Page writer");
  await expect(review).toContainText("concepts/release-train");
  await expect(
    review.getByRole("button", { name: "Synthesize again" }),
  ).toHaveCount(0);
  await review
    .getByRole("button", { name: "Accept reviewed changes", exact: true })
    .click();
  await expect(
    page.getByRole("button", { name: "Nothing waits for you" }),
  ).toBeVisible({ timeout: 10000 });
  const pages = await (
    await page.request.get(`/api/projects/${project.id}/pages`)
  ).json();
  expect(pages.items.map((p: any) => p.concept_id)).toContain(
    "concepts/release-train",
  );
  expect(errors).toEqual([]);
});
