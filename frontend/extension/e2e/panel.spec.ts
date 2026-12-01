import { fileURLToPath } from "node:url";

import { chromium, expect, test, type BrowserContext, type Page } from "@playwright/test";

/**
 * Load the *packaged* extension into bundled Chromium and drive the real panel.
 *
 * What this proves that the jsdom tests cannot:
 * - the built manifest is accepted by Chromium at all;
 * - the side panel page renders from the packaged assets;
 * - the toolbar behavior registers in a real service worker;
 * - local checks make no network request;
 * - a reload starts from an empty draft (nothing was persisted).
 *
 * What it deliberately does not do: sign in to a chatbot. Reading a provider
 * page is outside this extension's design, and the copy/paste path is the same
 * for every site.
 */
const extensionPath = fileURLToPath(new URL("../../dist-extension", import.meta.url));

let context: BrowserContext;
let extensionId: string;

test.beforeAll(async () => {
  context = await chromium.launchPersistentContext("", {
    channel: "chromium",
    headless: true,
    args: [
      `--disable-extensions-except=${extensionPath}`,
      `--load-extension=${extensionPath}`,
    ],
  });
  const worker = context.serviceWorkers()[0] ?? (await context.waitForEvent("serviceworker"));
  extensionId = new URL(worker.url()).host;
});

test.afterAll(async () => {
  await context?.close();
});

async function openPanel(): Promise<Page> {
  const page = await context.newPage();
  await page.goto(`chrome-extension://${extensionId}/panel.html`);
  await expect(page.getByRole("heading", { name: "Reply check" })).toBeVisible();
  return page;
}

test("the packaged extension loads and registers the side panel", async () => {
  const page = await openPanel();
  const manifest = await page.evaluate(() =>
    fetch(chrome.runtime.getURL("manifest.json")).then((response) => response.json()),
  );

  expect(manifest.manifest_version).toBe(3);
  expect(manifest.side_panel.default_path).toBe("panel.html");
  expect(manifest.permissions.sort()).toEqual(["sidePanel", "storage"]);
  expect(manifest.content_scripts).toBeUndefined();
  expect(manifest.host_permissions).toBeUndefined();
  await page.close();
});

test("the sample invoice shows one pass and one failure, and a fixed reply passes both", async () => {
  const page = await openPanel();

  await page.getByRole("button", { name: "Load invoice example" }).click();
  await expect(page.getByText("Fails")).toHaveCount(1);
  await expect(page.getByText("Passes")).toHaveCount(1);
  await expect(page.getByText(/has no top-level key "total"/)).toBeVisible();

  await page.getByRole("button", { name: "Use the fixed invoice" }).click();
  await page.getByRole("button", { name: "Check this reply" }).click();
  await expect(page.getByText("Changed: has-total.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Reply 2" })).toBeVisible();
  await expect(page.getByText("Passes")).toHaveCount(3);

  await page.close();
});

test("local checks make no network request", async () => {
  const page = await openPanel();
  const external: string[] = [];
  page.on("request", (request) => {
    const url = request.url();
    if (!url.startsWith("chrome-extension://") && !url.startsWith("data:")) external.push(url);
  });

  await page.getByRole("button", { name: "Load invoice example" }).click();
  await page.getByRole("button", { name: "Use the fixed invoice" }).click();
  await page.getByRole("button", { name: "Check this reply" }).click();
  await expect(page.getByRole("heading", { name: "Reply 2" })).toBeVisible();

  expect(external).toEqual([]);
  await page.close();
});

test("reopening the panel starts from an empty draft", async () => {
  const page = await openPanel();
  await page.getByRole("button", { name: "Load invoice example" }).click();
  await expect(page.getByLabel("Reply you received")).not.toHaveValue("");

  await page.reload();

  await expect(page.getByLabel("Reply you received")).toHaveValue("");
  await expect(page.getByLabel("Prompt you sent")).toHaveValue("");
  await page.close();
});

test("packaged source check previews, links a contradiction, and keeps a prior check", async () => {
  const page = await openPanel();
  const origin = "http://127.0.0.1:8765";
  const reply = "Python 3.13.0 was released October 1, 2024.";
  const claim = { id: "claim-1", text: reply, start: 0, end: reply.length, kind: "python_release_date" };
  const sourceUrl = "https://www.python.org/downloads/release/python-3130/";
  const date = "2026-11-30T12:00:00Z";
  let checks = 0;
  const preview = {
    claims: [claim],
    relevance: {
      verdict: "partially_answered",
      requirements: [
        { text: "Release date for Python 3.13.0", answer_span: reply },
        { text: "Latest Python release in 3.13", answer_span: null },
      ],
    },
    omitted_segments: 0,
    original_citation_detected: false,
  };
  await page.route(`${origin}/**`, async (route) => {
    const path = new URL(route.request().url()).pathname;
    let json: unknown;
    if (path === "/health") json = { status: "ok" };
    if (path === "/runtime") json = { chat_reviews_enabled: true, source_checks_enabled: true };
    if (path === "/source-checks/preview") {
      expect(route.request().postDataJSON().reply).toEqual(reply);
      json = preview;
    }
    if (path === "/source-checks") {
      checks += 1;
      expect(route.request().postDataJSON().selected_claim_ids).toEqual(["claim-1"]);
      json = {
        ...preview,
        check_id: `check-${checks}`,
        checked_at: date,
        requested_as_of: date,
        claims: [{
          ...claim,
          verdict: checks === 1 ? "contradicted" : "insufficient_evidence",
          reason: checks === 1 ? "Publisher gives 2024-10-07." : "The publisher is unavailable.",
          evidence_ids: checks === 1 ? ["e1"] : [],
        }],
        evidence: [{
          id: "e1", url: sourceUrl, title: "Python 3.13.0", publisher: "Python Software Foundation",
          locator: "Release date", value: "2024-10-07", source_date: "2024-10-07", retrieved_at: date,
        }],
      };
    }
    await route.fulfill({ json });
  });

  // Substitute only the permission prompt. Packaged UI and HTTP calls run normally.
  await page.evaluate(() => { chrome.permissions.request = async () => true; });
  await page.getByLabel("Workspace address").fill(origin);
  await page.getByLabel("Workspace key").fill("ffk_fixture"); // pragma: allowlist secret
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await page.getByLabel("Prompt you sent").fill("When was Python 3.13.0 released, and what is its latest patch?");
  await page.getByLabel("Reply you received").fill(reply);
  await page.getByRole("button", { name: "Review what will be sent" }).click();
  expect(checks).toBe(0);
  await page.getByRole("button", { name: "Send to workspace and find claims" }).click();
  await page.getByRole("button", { name: "Check selected claims", exact: true }).click();

  await expect(page.getByText("Contradicted", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Python 3.13.0" })).toHaveAttribute("href", sourceUrl);
  await expect(page.getByText(/Latest Python release in 3.13 · No matching answer found/)).toBeVisible();

  await page.getByRole("button", { name: "Recheck selected claims" }).click();
  await expect(page.getByText("Insufficient evidence", { exact: true })).toBeVisible();
  await page.getByText(/Earlier check/).click();
  await expect(page.getByText("Contradicted", { exact: true })).toBeVisible();
  await page.close();
});
