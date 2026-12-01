import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Panel } from "../Panel";

type Store = Map<string, unknown>;

function makeArea(store: Store): chrome.storage.StorageArea {
  return {
    async get(keys) {
      if (keys == null) return Object.fromEntries(store);
      const list = Array.isArray(keys) ? keys : [keys];
      const result: Record<string, unknown> = {};
      for (const key of list) if (store.has(key)) result[key] = store.get(key);
      return result;
    },
    async set(items) {
      for (const [key, value] of Object.entries(items)) store.set(key, value);
    },
    async remove(keys) {
      const list = Array.isArray(keys) ? keys : [keys];
      for (const key of list) store.delete(key);
    },
  };
}

interface FakeChrome {
  local: Store;
  session: Store;
  permissionRequests: string[];
  permissionRemovals: string[];
  grant: boolean;
}

function installChrome(): FakeChrome {
  const fake: FakeChrome = {
    local: new Map(),
    session: new Map(),
    permissionRequests: [],
    permissionRemovals: [],
    grant: true,
  };
  (globalThis as unknown as { chrome: unknown }).chrome = {
    storage: { local: makeArea(fake.local), session: makeArea(fake.session) },
    permissions: {
      request: async ({ origins }: { origins?: string[] }) => {
        fake.permissionRequests.push(...(origins ?? []));
        return fake.grant;
      },
      contains: async () => fake.grant,
      remove: async ({ origins }: { origins?: string[] }) => {
        fake.permissionRemovals.push(...(origins ?? []));
        return true;
      },
    },
    sidePanel: { setPanelBehavior: async () => undefined },
    action: { setTitle: async () => undefined },
  };
  return fake;
}

const ORIGIN = "https://forensics.example.com";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const RUNTIME = {
  status: "ok",
  auth_enabled: true,
  chat_reviews_enabled: true,
  pii_redaction_enabled: false,
  dry_run: true,
  pipeline_version: "0.1.0",
};

function textOf(element: HTMLElement | null): string {
  return element?.textContent ?? "";
}

function inputValue(element: HTMLElement): string {
  return (element as HTMLInputElement | HTMLTextAreaElement).value;
}

function stubFetch(
  handler: (url: string, init: RequestInit) => Response | Promise<Response>,
): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => handler(String(input), init ?? {})),
  );
}

let fake: FakeChrome;

beforeEach(() => {
  fake = installChrome();
});

afterEach(() => {
  vi.unstubAllGlobals();
  delete (globalThis as unknown as { chrome?: unknown }).chrome;
});

describe("Panel — local review", () => {
  it("warns that drafts are not saved", () => {
    render(<Panel />);
    expect(textOf(screen.getByRole("note"))).toContain("Closing it clears them");
  });

  it("checks the sample invoice with one pass and one failure", async () => {
    const user = userEvent.setup();
    render(<Panel />);

    await user.click(screen.getByRole("button", { name: "Load invoice example" }));

    expect(inputValue(screen.getByLabelText("Reply you received"))).toBe(
      '{"invoice_id": "INV-1042", "amount": 480.0, "currency": "USD"}',
    );
    await screen.findByText(/has no top-level key "total"/);
    expect(screen.getAllByText("Passes")).toHaveLength(1);
    expect(screen.getAllByText("Fails")).toHaveLength(1);
  });

  it("shows the matching line as evidence for a required literal", async () => {
    const user = userEvent.setup();
    render(<Panel />);

    await user.type(screen.getByLabelText("Reply you received"), "Total due: $480");
    await user.selectOptions(screen.getByLabelText("Rule 1 type"), "required_text");
    await user.type(screen.getByLabelText("Rule 1 value"), "Total due");

    expect(textOf(await screen.findByLabelText("Evidence"))).toContain("Total due: $480");
    expect(screen.getAllByText("Passes")).toHaveLength(1);
  });

  it("keeps a failing check explainable when the reply is not JSON", async () => {
    const user = userEvent.setup();
    render(<Panel />);

    await user.type(screen.getByLabelText("Reply you received"), "Sure! Here is your invoice.");

    await screen.findByText("Fails");
    expect(screen.getAllByText(/not valid JSON/).length).toBeGreaterThan(0);
  });

  it("compares a second reply against the same rules", async () => {
    const user = userEvent.setup();
    render(<Panel />);

    await user.click(screen.getByRole("button", { name: "Load invoice example" }));
    await user.click(screen.getByRole("button", { name: "Use the fixed invoice" }));
    await user.click(screen.getByRole("button", { name: "Check this reply" }));

    expect(await screen.findByText("Changed: has-total.")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Reply 2" })).toBeTruthy();
    expect(screen.getAllByText("Passes")).toHaveLength(3);
  });

  it("blocks saving until the review is complete", () => {
    render(<Panel />);

    expect(screen.getByText("Add the prompt you sent.")).toBeTruthy();
    expect(screen.getByText("Add the reply you received.")).toBeTruthy();
    expect(screen.getByText("Record whether you think the answer is mistaken.")).toBeTruthy();
  });
});

describe("Panel — workspace", () => {
  async function connect(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("button", { name: "Load invoice example" }));
    await user.type(screen.getByLabelText("Workspace address"), ORIGIN);
    await user.type(screen.getByLabelText("Workspace key"), "ffk_test_key");
    await user.click(screen.getByRole("button", { name: "Connect" }));
    await screen.findByText("Connected");
  }

  it("requests one origin, checks the capability, and keeps the key in session", async () => {
    const calls: Array<{ url: string; init: RequestInit }> = [];
    stubFetch((url, init) => {
      calls.push({ url, init });
      if (url.endsWith("/health")) return json({ status: "ok" });
      if (url.endsWith("/runtime")) return json(RUNTIME);
      return json({});
    });
    const user = userEvent.setup();
    render(<Panel />);

    await connect(user);

    expect(fake.permissionRequests).toEqual([`${ORIGIN}/*`]);
    expect(fake.session.get("workspace-credential")).toEqual({
      origin: ORIGIN,
      apiKey: "ffk_test_key",  // pragma: allowlist secret
    });
    expect(fake.local.get("workspace-origin")).toBe(ORIGIN);
    expect(fake.local.get("workspace-credential")).toBeUndefined();
    expect(calls[0].url).toBe(`${ORIGIN}/health`);
  });

  it("keeps local checking when Chrome denies access", async () => {
    fake.grant = false;
    stubFetch(() => json({ status: "ok" }));
    const user = userEvent.setup();
    render(<Panel />);

    await user.click(screen.getByRole("button", { name: "Load invoice example" }));
    await user.type(screen.getByLabelText("Workspace address"), ORIGIN);
    await user.type(screen.getByLabelText("Workspace key"), "ffk_test_key");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    expect(await screen.findByText(/Chrome did not grant access/)).toBeTruthy();
    expect(screen.getByText("Fails")).toBeTruthy();
    expect(fake.session.get("workspace-credential")).toBeUndefined();
  });

  it("refuses to save when the workspace has chat reviews disabled", async () => {
    stubFetch((url) =>
      url.endsWith("/runtime") ? json({ ...RUNTIME, chat_reviews_enabled: false }) : json({ status: "ok" }),
    );
    const user = userEvent.setup();
    render(<Panel />);

    await user.click(screen.getByRole("button", { name: "Load invoice example" }));
    await user.type(screen.getByLabelText("Workspace address"), ORIGIN);
    await user.type(screen.getByLabelText("Workspace key"), "ffk_test_key");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    expect(await screen.findByText(/chat reviews turned off/)).toBeTruthy();
    expect(screen.queryByText("Connected")).toBeNull();
  });

  it("sends nothing until the confirmation is accepted, then reuses one case ID", async () => {
    const puts: Array<{ url: string; body: unknown }> = [];
    stubFetch((url, init) => {
      if (url.endsWith("/health")) return json({ status: "ok" });
      if (url.endsWith("/runtime")) return json(RUNTIME);
      if (init.method === "PUT") {
        puts.push({ url, body: JSON.parse(String(init.body)) });
        return json({ case_id: url.split("/").pop() });
      }
      return json({});
    });
    const user = userEvent.setup();
    render(<Panel />);
    await connect(user);

    expect(puts).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "Review and save" }));
    expect(textOf(screen.getByRole("dialog", { name: "Confirm save" }))).toContain(
      `Send this case to ${ORIGIN}?`,
    );
    await user.click(screen.getByRole("button", { name: "Save to workspace" }));

    const link = await screen.findByRole("link", { name: "Open in workspace" });
    expect(puts).toHaveLength(1);
    const body = puts[0].body as { prompt: string; rules: unknown[]; disposition: string };
    expect(body.prompt).toContain("invoice");
    expect(body.rules).toHaveLength(2);
    expect(body.disposition).toBe("mistaken");
    expect(link.getAttribute("href")).toBe(
      `${ORIGIN}/#/chat/cases/${puts[0].url.split("/").pop()}`,
    );
    expect(link.getAttribute("href")).not.toContain("ffk_test_key");
  });

  it("removes the credential and the origin grant on disconnect", async () => {
    stubFetch((url) => (url.endsWith("/runtime") ? json(RUNTIME) : json({ status: "ok" })));
    const user = userEvent.setup();
    render(<Panel />);
    await connect(user);

    await user.click(screen.getByRole("button", { name: "Disconnect" }));

    await waitFor(() => expect(fake.session.get("workspace-credential")).toBeUndefined());
    expect(fake.permissionRemovals).toEqual([`${ORIGIN}/*`]);
    expect(screen.getByText(/Disconnected/)).toBeTruthy();
  });

  it("restores a stored origin and session key without asking again", async () => {
    fake.local.set("workspace-origin", ORIGIN);
    fake.session.set("workspace-credential", { origin: ORIGIN, apiKey: "ffk_restored" });  // pragma: allowlist secret
    stubFetch((url) => (url.endsWith("/runtime") ? json(RUNTIME) : json({ status: "ok" })));

    render(<Panel />);

    expect(await screen.findByText("Connected")).toBeTruthy();
    expect(screen.getByText(ORIGIN)).toBeTruthy();
  });

  it("does not reuse a key stored for a different origin", async () => {
    fake.local.set("workspace-origin", "https://other.example.com");
    fake.session.set("workspace-credential", { origin: ORIGIN, apiKey: "ffk_other" });  // pragma: allowlist secret
    const fetchMock = vi.fn(async () => json({ status: "ok" }));
    vi.stubGlobal("fetch", fetchMock);

    render(<Panel />);

    expect(inputValue(await screen.findByLabelText("Workspace address"))).toBe(
      "https://other.example.com",
    );
    expect(screen.getByRole("button", { name: "Connect" })).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
