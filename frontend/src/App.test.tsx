import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { setApiKey } from "./api/client";

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

it("opens a trace deep link and clears the workspace when the API key is removed", async () => {
  setApiKey("test-session");
  window.history.replaceState(null, "", "#/traces/second");
  const traces = ["first", "second"].map(trace_id => ({
    trace_id, document_id: `doc_${trace_id}`, spans: [], status: "success",
  }));
  const request = vi.fn(async (url: string, options: RequestInit) => {
    const authorized = new Headers(options.headers).has("Authorization");
    if (!authorized) return new Response(null, { status: 401 });
    return Response.json(url.startsWith("/traces?") ? traces : null);
  });
  vi.stubGlobal("fetch", request);
  render(<App />);
  const selected = await screen.findByRole("button", { name: /doc_second/ });
  expect(selected.getAttribute("aria-current")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Access key" }));
  fireEvent.click(screen.getByRole("button", { name: "Clear key" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: /doc_second/ })).toBeNull());
});
