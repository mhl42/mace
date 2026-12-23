import { expect, test } from "@playwright/test";
import { pairContext } from "./pairing";

async function choose(page: any, label: string, option: string | RegExp) {
  await page.getByRole("button", { name: label, exact: true }).click();
  await page
    .getByRole("listbox", { name: label })
    .getByRole("option", { name: option })
    .click();
}

const md = (title: string, body: string, tags = "[]") =>
  `---\ntype: Concept\ntitle: ${title}\ntags: ${tags}\n---\n\n# ${title}\n\n${body}\n`;

test("the graph view draws pages, switches 2D and 3D, and opens a page", async ({
  page,
}) => {
  // The first draw waits for the lazily loaded graph libraries.
  test.setTimeout(120000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await pairContext(page.context());
  await page.goto("/");
  const session = await (await page.request.get("/api/session")).json();
  const headers = {
    Origin: "http://127.0.0.1:7821",
    "X-Mace-CSRF": session.csrf,
  };
  const project = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Graph project" },
    })
  ).json();
  const pages: [string, string][] = [
    [
      "concepts/ops/alpha",
      md(
        "Alpha",
        "See [Beta](beta.md) and [Gamma](/concepts/gamma.md).",
        "[ops]",
      ),
    ],
    ["concepts/ops/beta", md("Beta", "Back to [Alpha](alpha.md).")],
    ["concepts/gamma", md("Gamma", "Alone, mostly.")],
    ["concepts/delta", md("Delta", "Nothing links here.")],
  ];
  for (const [concept_id, markdown] of pages)
    expect(
      (
        await page.request.post(`/api/projects/${project.id}/pages`, {
          headers,
          data: { concept_id, markdown },
        })
      ).ok(),
    ).toBe(true);
  // A fresh load of the graph route; the drawing libraries load on demand, which takes
  // a while on slow runners.
  await page.goto("about:blank");
  await page.goto(`/#/projects/${project.id}/graph`);
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Graph", exact: true }),
  ).toBeVisible({ timeout: 30000 });
  await expect(page.locator(".graph-caption")).toHaveText(
    "Graph project · 4 pages · 3 links",
  );
  const modes = page.getByRole("group", { name: "Graph view" });
  await expect(modes.getByRole("button")).toHaveText(["2D", "3D"]);
  await expect(
    modes.getByRole("button", { name: "2D", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  const stage = page.locator(".graph-canvas[data-mode]");
  await expect(stage).toHaveAttribute("data-ready", "true", { timeout: 45000 });
  await expect(stage.locator("canvas").first()).toBeVisible();

  await page.getByRole("button", { name: "3D", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "3D", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  const webgl = await page.evaluate(() => {
    const c = document.createElement("canvas");
    return !!(c.getContext("webgl2") || c.getContext("webgl"));
  });
  if (webgl) {
    await expect(stage).toHaveAttribute("data-mode", "3d");
    await expect(stage).toHaveAttribute("data-ready", "true", {
      timeout: 20000,
    });
    await expect(stage.locator("canvas").first()).toBeVisible();
  } else {
    await expect(page.getByText("3D needs WebGL.")).toBeVisible();
  }
  await page.getByRole("button", { name: "2D", exact: true }).click();
  await expect(stage).toHaveAttribute("data-mode", "2d");
  await expect(stage).toHaveAttribute("data-ready", "true");

  // Colour by evidence: the legend names how well sources back the pages.
  const colour = page.getByRole("group", { name: "Colour by" });
  await colour.getByRole("button", { name: "Evidence" }).click();
  await expect(
    colour.getByRole("button", { name: "Evidence" }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".graph-legend")).toContainText("Not checked");
  await colour.getByRole("button", { name: "Folder" }).click();
  await expect(page.locator(".graph-legend")).toContainText("Ops");
  await page.getByRole("button", { name: "Zoom in" }).click();
  await page.getByRole("button", { name: "Fit to view" }).click();

  // Esc lets go of a selected page.
  await choose(page, "Find a page", "Beta");
  const panel = page.getByRole("region", { name: "About Beta" });
  await expect(panel).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  await choose(page, "Find a page", "Beta");
  await expect(panel).toBeVisible();
  await expect(
    panel.getByRole("button", { name: "Alpha" }).first(),
  ).toBeVisible();
  // Unlinked pages can be left out.
  await page.getByRole("checkbox", { name: "Unlinked (1)" }).uncheck();
  await page.getByRole("button", { name: "List view" }).click();
  const table = page.getByRole("table");
  await expect(table.getByRole("rowheader")).toHaveText([
    "Alpha",
    "Beta",
    "Gamma",
  ]);
  await expect(
    table
      .getByRole("row")
      .filter({ has: page.getByRole("rowheader", { name: "Gamma" }) }),
  ).toContainText("Alpha");
  await panel.getByRole("button", { name: "Open page" }).click();
  await expect(page).toHaveURL(/#\/projects\/.*\/wiki\/concepts\/ops\/beta$/);
  await expect(
    page.locator(".document").getByRole("heading", { name: "Beta" }),
  ).toBeVisible();

  // A project with pages and no links says how to get some.
  const lonely = await (
    await page.request.post("/api/projects", {
      headers,
      data: { name: "Unlinked project" },
    })
  ).json();
  await page.request.post(`/api/projects/${lonely.id}/pages`, {
    headers,
    data: {
      concept_id: "concepts/solo",
      markdown: md("Solo", "Nothing links."),
    },
  });
  await page.goto("about:blank");
  await page.goto(`/#/projects/${lonely.id}/graph`);
  await expect(
    page.getByRole("heading", { name: "No links between pages yet" }),
  ).toBeVisible();
  expect(errors).toEqual([]);
});
