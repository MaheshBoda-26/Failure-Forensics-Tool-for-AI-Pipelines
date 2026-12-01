import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  WorkspaceError,
  chatCaseLink,
  deleteChatCase,
  fetchRuntime,
  getChatCase,
  listChatCases,
  normalizeWorkspaceOrigin,
  probeWorkspace,
  putChatAttempt,
  putChatCase,
  workspaceHostPattern,
} from "../chatWorkspace";

type Call = { url: string; init: RequestInit };

function fakeFetch(
  responder: (call: Call) => Response | Promise<Response>,
): { fetchImpl: typeof fetch; calls: Call[] } {
  const calls: Call[] = [];
  const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const call = { url: String(input), init: init ?? {} };
    calls.push(call);
    return responder(call);
  }) as unknown as typeof fetch;
  return { fetchImpl, calls };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("normalizeWorkspaceOrigin", () => {
  it.each([
    ["https://forensics.example.com", "https://forensics.example.com"],
    ["  https://forensics.example.com/  ", "https://forensics.example.com"],
    ["https://forensics.example.com:8443", "https://forensics.example.com:8443"],
    ["http://localhost:8000", "http://localhost:8000"],
    ["http://127.0.0.1:8000/", "http://127.0.0.1:8000"],
  ])("accepts %s", (input, origin) => {
    expect(normalizeWorkspaceOrigin(input)).toEqual({ ok: true, origin });
  });

  it.each([
    ["", "Enter the workspace URL."],
    ["not a url", "Enter a full URL"],
    ["ftp://example.com", "Use https://"],
    ["http://example.com", "Use https://"],
    ["https://user:pass@example.com", "Remove the credentials"],  // pragma: allowlist secret
    ["https://example.com/?token=1", "Remove the query string"],
    ["https://example.com/#/chat", "Remove the query string"],
    ["https://example.com/workspace", "Use the workspace root"],
  ])("rejects %s", (input, message) => {
    const result = normalizeWorkspaceOrigin(input);
    expect(result.ok).toBe(false);
    if (!result.ok) expect(result.error).toContain(message);
  });

  it("builds the optional host pattern for one origin", () => {
    expect(workspaceHostPattern("https://forensics.example.com:8443")).toBe(
      "https://forensics.example.com:8443/*",
    );
  });
});

describe("workspace requests", () => {
  const origin = "https://forensics.example.com";

  it("probes the fixed health route without a credential", async () => {
    const { fetchImpl, calls } = fakeFetch(() => json({ status: "ok" }));

    await probeWorkspace({ origin, apiKey: "ffk_secret", fetchImpl });  // pragma: allowlist secret

    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(`${origin}/health`);
    const headers = new Headers(calls[0].init.headers);
    expect(headers.get("Authorization")).toBeNull();
    expect(calls[0].init.redirect).toBe("error");
  });

  it("rejects an address that answers but is not a workspace", async () => {
    const { fetchImpl } = fakeFetch(() => json({ hello: "world" }));

    await expect(probeWorkspace({ origin, fetchImpl })).rejects.toBeInstanceOf(WorkspaceError);
  });

  it("sends the bearer token only to the configured origin", async () => {
    const { fetchImpl, calls } = fakeFetch(() =>
      json({ status: "ok", auth_enabled: true, chat_reviews_enabled: true }),
    );

    await fetchRuntime({ origin, apiKey: "ffk_secret", fetchImpl });  // pragma: allowlist secret

    expect(calls[0].url).toBe(`${origin}/runtime`);
    expect(new Headers(calls[0].init.headers).get("Authorization")).toBe("Bearer ffk_secret");  // pragma: allowlist secret
    expect(calls[0].init.redirect).toBe("error");
  });

  it("uses one fixed path per chat operation", async () => {
    const { fetchImpl, calls } = fakeFetch(() => json({}));

    await putChatCase({ origin, apiKey: "k", fetchImpl }, "case-1", { reply: "r" });
    await putChatAttempt({ origin, apiKey: "k", fetchImpl }, "case-1", "attempt-1", { reply: "r" });
    await getChatCase({ origin, apiKey: "k", fetchImpl }, "case-1");
    await listChatCases({ origin, apiKey: "k", fetchImpl }, { limit: 10, offset: 20 });
    await deleteChatCase({ origin, apiKey: "k", fetchImpl }, "case-1");

    expect(calls.map((call) => `${call.init.method ?? "GET"} ${call.url.replace(origin, "")}`)).toEqual([
      "PUT /chat/cases/case-1",
      "PUT /chat/cases/case-1/attempts/attempt-1",
      "GET /chat/cases/case-1",
      "GET /chat/cases?limit=10&offset=20",
      "DELETE /chat/cases/case-1",
    ]);
  });

  it("encodes identifiers instead of pasting them into the path", async () => {
    const { fetchImpl, calls } = fakeFetch(() => json({}));

    await getChatCase({ origin, apiKey: "k", fetchImpl }, "a/b?c");

    expect(calls[0].url).toBe(`${origin}/chat/cases/a%2Fb%3Fc`);
  });

  it("explains a rejected key", async () => {
    const { fetchImpl } = fakeFetch(() => json({ detail: "nope" }, 401));

    await expect(getChatCase({ origin, apiKey: "bad", fetchImpl }, "case-1")).rejects.toThrow(  // pragma: allowlist secret
      "rejected this key",
    );
  });

  it("explains a conflict without overwriting", async () => {
    const { fetchImpl } = fakeFetch(() => json({ detail: "conflict" }, 409));

    await expect(
      putChatCase({ origin, apiKey: "k", fetchImpl }, "case-1", {}),
    ).rejects.toThrow("different content");
  });

  it("surfaces a server detail message", async () => {
    const { fetchImpl } = fakeFetch(() => json({ detail: "Chat reviews are not enabled" }, 404));

    await expect(getChatCase({ origin, apiKey: "k", fetchImpl }, "case-1")).rejects.toThrow(
      "Chat reviews are not enabled",
    );
  });

  it("builds the web-app deep link", () => {
    expect(chatCaseLink(origin, "case-1")).toBe(`${origin}/#/chat/cases/case-1`);
  });
});
