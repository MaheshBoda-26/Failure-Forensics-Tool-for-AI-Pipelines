import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import type { Trace } from "./api/types";

function trace(id: string, overrides: Partial<Trace> = {}): Trace {
  return {
    trace_id: id,
    document_id: `document_${id}`,
    status: "success",
    spans: [],
    final_output: null,
    final_score: null,
    pipeline_version: "test",
    prompt_version: "test",
    schema_version: 1,
    created_at: "2026-01-01T00:00:00Z",
    completed_at: null,
    total_latency_ms: 10,
    total_tokens: 0,
    total_cost_usd: 0,
    tenant_id: "test",
    ...overrides,
  };
}

function mockApi(handlers: Record<string, () => Response | Promise<Response>>) {
  const request = vi.fn(async (url: string, _options?: RequestInit) => {
    const path = url.split("?")[0];
    if (handlers[path]) return handlers[path]();
    if (path === "/traces" || path === "/eval/runs") return Response.json([]);
    if (path === "/runtime") return Response.json({ dry_run: true, prices_configured: true });
    return new Response(null, { status: 404 });
  });
  vi.stubGlobal("fetch", request);
  return request;
}

async function openDocumentRunner() {
  render(<App />);
  await screen.findByText("Using saved examples");
  fireEvent.click(within(screen.getByRole("banner")).getByRole("button", { name: "Check a document" }));
  return within(screen.getByRole("dialog", { name: "Check a document" }));
}

function submitDocument(runner: ReturnType<typeof within>) {
  fireEvent.click(runner.getByRole("button", { name: "Check this document" }));
}

async function tick(milliseconds: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(milliseconds);
  });
}

const dialogPrototype = HTMLDialogElement.prototype;
const dialogMethods = {
  showModal(this: HTMLDialogElement) { this.open = true; },
  close(this: HTMLDialogElement) { this.open = false; },
};
const stubbedDialogMethods: string[] = [];

beforeEach(() => {
  // jsdom omits dialog methods. A browser smoke test covers the native modal.
  for (const [name, method] of Object.entries(dialogMethods)) {
    if (name in dialogPrototype) continue;
    Object.defineProperty(dialogPrototype, name, { configurable: true, value: method });
    stubbedDialogMethods.push(name);
  }
});

afterEach(() => {
  cleanup();
  for (const name of stubbedDialogMethods.splice(0)) Reflect.deleteProperty(dialogPrototype, name);
  vi.useRealTimers();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

it("validates custom text, normalizes the submitted ID, and opens the finished trace", async () => {
  let traces: Trace[] = [];
  const request = mockApi({
    "/traces": () => Response.json(traces),
    "/pipeline/run": () => {
      traces = [trace("finished")];
      return Response.json({ status: "completed", trace_id: "finished" });
    },
  });
  const runner = await openDocumentRunner();
  fireEvent.change(runner.getByRole("combobox", { name: "Document" }), { target: { value: "" } });
  fireEvent.change(runner.getByRole("textbox", { name: "Text" }), { target: { value: "   " } });
  submitDocument(runner);
  expect(runner.getByRole("alert").textContent).toBe("Add some text to check.");
  expect(request.mock.calls.some(([path]) => path === "/pipeline/run")).toBe(false);

  fireEvent.click(runner.getByText("Optional settings"));
  fireEvent.change(runner.getByRole("textbox", { name: "Document label" }), { target: { value: " Invoice 12 " } });
  fireEvent.change(runner.getByRole("textbox", { name: "Text" }), { target: { value: " Invoice total: $12. " } });
  submitDocument(runner);

  const selected = await screen.findByRole("button", { name: /document_finished/ });
  expect(selected.getAttribute("aria-current")).toBe("true");
  expect(window.location.hash).toBe("#/traces/finished");
  expect(screen.queryByRole("dialog", { name: "Check a document" })).toBeNull();
  const [, options] = request.mock.calls.find(([path]) => path === "/pipeline/run")!;
  expect(JSON.parse(options?.body as string)).toEqual({
    doc_id: "Invoice_12",
    doc_text: "Invoice total: $12.",
    expected_type: null,
  });
});

it("polls queued and running jobs until the result is ready", async () => {
  let traces: Trace[] = [];
  const poll = vi.fn()
    .mockImplementationOnce(() => Response.json({ status: "pending" }))
    .mockImplementationOnce(() => Response.json({ status: "running" }))
    .mockImplementationOnce(() => {
      traces = [trace("worker_result")];
      return Response.json({ status: "completed", result: { trace_id: "worker_result" } });
    });
  mockApi({
    "/traces": () => Response.json(traces),
    "/pipeline/run": () => Response.json({ status: "queued", job_id: "job-1" }, { status: 202 }),
    "/jobs/job-1": poll,
  });
  const runner = await openDocumentRunner();
  vi.useFakeTimers();
  submitDocument(runner);
  await tick(1000);
  expect(poll).toHaveBeenCalledTimes(2);
  expect((runner.getByRole("button", { name: "Close document form" }) as HTMLButtonElement).disabled).toBe(true);
  await tick(500);
  expect(poll).toHaveBeenCalledTimes(3);
  expect(screen.getByRole("button", { name: /document_worker_result/ }).getAttribute("aria-current")).toBe("true");
  expect(window.location.hash).toBe("#/traces/worker_result");
  expect(screen.queryByRole("dialog", { name: "Check a document" })).toBeNull();
});

it("continues polling through network and service failures without resubmitting the document", async () => {
  let traces: Trace[] = [];
  const poll = vi.fn()
    .mockRejectedValueOnce(new TypeError("Failed to fetch"))
    .mockImplementationOnce(() => new Response(null, { status: 503 }))
    .mockImplementationOnce(() => {
      traces = [trace("recovered_job")];
      return Response.json({ status: "completed", result: { trace_id: "recovered_job" } });
    });
  const submit = vi.fn(() => Response.json({ status: "queued", job_id: "job-1" }, { status: 202 }));
  mockApi({ "/traces": () => Response.json(traces), "/pipeline/run": submit, "/jobs/job-1": poll });
  const runner = await openDocumentRunner();
  vi.useFakeTimers();
  submitDocument(runner);
  await tick(1000);
  expect(runner.queryByRole("alert")).toBeNull();
  expect(poll).toHaveBeenCalledTimes(2);
  await tick(500);
  expect(submit).toHaveBeenCalledOnce();
  expect(window.location.hash).toBe("#/traces/recovered_job");
  expect(screen.queryByRole("dialog", { name: "Check a document" })).toBeNull();
});

it("stops polling immediately when the job is no longer available", async () => {
  const poll = vi.fn(() => new Response("Job not found", { status: 404 }));
  mockApi({
    "/pipeline/run": () => Response.json({ status: "queued", job_id: "job-1" }, { status: 202 }),
    "/jobs/job-1": poll,
  });
  const runner = await openDocumentRunner();
  vi.useFakeTimers();
  submitDocument(runner);
  await tick(1500);
  expect(runner.getByRole("alert").textContent).toBe("This check is no longer available. Start it again.");
  expect(poll).toHaveBeenCalledOnce();
});

it.each([
  { status: "failed", error: "Worker could not process the document" },
  { status: "dead", error: null },
])("shows a clear message when a check stops as $status and allows resubmission", async ({ status, error }) => {
  const poll = vi.fn(() => Response.json({ status, error }));
  mockApi({
    "/pipeline/run": () => Response.json({ status: "queued", job_id: "job-1" }, { status: 202 }),
    "/jobs/job-1": poll,
  });
  const runner = await openDocumentRunner();
  vi.useFakeTimers();
  submitDocument(runner);
  await tick(500);
  expect(runner.getByRole("alert").textContent).toBe("We couldn’t check the document. Please try again.");
  expect((runner.getByRole("button", { name: "Check this document" }) as HTMLButtonElement).disabled).toBe(false);
  await tick(1000);
  expect(poll).toHaveBeenCalledTimes(1);
});

it("stops polling after the wait limit and shows where to refresh", async () => {
  const poll = vi.fn(() => Response.json({ status: "running" }));
  mockApi({
    "/pipeline/run": () => Response.json({ status: "queued", job_id: "job-1" }, { status: 202 }),
    "/jobs/job-1": poll,
  });
  const runner = await openDocumentRunner();
  vi.useFakeTimers();
  submitDocument(runner);
  await tick(10_000);
  expect(poll).toHaveBeenCalledTimes(20);
  expect(screen.getByText("Your document is still being checked. Refresh Runs to see the result.")).toBeDefined();
  expect(screen.getByRole("button", { name: "Refresh runs" })).toBeDefined();
  expect(window.location.hash).toBe("#/traces");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByText("Your document is still being checked. Refresh Runs to see the result.")).toBeNull();
});

it("keeps the document runner open after an API rejection and can retry successfully", async () => {
  const run = vi.fn()
    .mockImplementationOnce(() => new Response("Provider unavailable", { status: 503 }))
    .mockImplementationOnce(() => Response.json({ status: "completed", trace_id: "recovered" }));
  mockApi({ "/pipeline/run": run, "/traces": () => Response.json([trace("recovered")]) });
  const runner = await openDocumentRunner();
  submitDocument(runner);
  expect((await runner.findByRole("alert")).textContent).toBe("We couldn’t check the document. Please try again.");
  submitDocument(runner);
  await screen.findByRole("button", { name: /document_recovered/ });
  expect(screen.queryByRole("dialog", { name: "Check a document" })).toBeNull();
  expect(run).toHaveBeenCalledTimes(2);
});

it("recovers the trace list after an outage and combines search with failure filters", async () => {
  window.history.replaceState(null, "", "#/traces");
  const list = vi.fn()
    .mockImplementationOnce(() => Promise.reject(new TypeError("offline")))
    .mockImplementationOnce(() => Response.json([
      trace("classified", { root_cause_step: "classification" }),
      trace("clean"),
      trace("failed", { status: "failure" }),
    ]));
  mockApi({ "/traces": list });
  render(<App />);
  await screen.findByText("Can’t load saved runs");
  fireEvent.click(screen.getByRole("button", { name: "Refresh runs" }));
  await screen.findByRole("button", { name: /document_clean/ });
  expect(screen.queryByText("Can’t load saved runs")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Problems/ }));
  expect(screen.getByRole("button", { name: /document_classified/ })).toBeDefined();
  expect(screen.getByRole("button", { name: /document_failed/ })).toBeDefined();
  expect(screen.queryByRole("button", { name: /document_clean/ })).toBeNull();
  fireEvent.change(screen.getByRole("searchbox", { name: "Search runs" }), { target: { value: "  CLASSIFIED  " } });
  expect(screen.getByRole("button", { name: /document_classified/ })).toBeDefined();
  expect(screen.queryByRole("button", { name: /document_failed/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /No failures/ }));
  expect(screen.getByText("No runs match your search or filters.")).toBeDefined();
});

it("opens an older trace directly when it is outside the recent list", async () => {
  window.history.replaceState(null, "", "#/traces/older");
  const lookup = vi.fn(() => Response.json(trace("older")));
  mockApi({ "/traces": () => Response.json([trace("recent")]), "/traces/older": lookup });
  render(<App />);

  await screen.findByText("document_older");
  expect(lookup).toHaveBeenCalledOnce();
  expect(window.location.hash).toBe("#/traces/older");
  expect(screen.getByRole("button", { name: /document_recent/ }).hasAttribute("aria-current")).toBe(false);
});

it("shows a missing linked trace and lets the user return to the recent list", async () => {
  window.history.replaceState(null, "", "#/traces/missing");
  mockApi({ "/traces": () => Response.json([trace("recent")]) });
  render(<App />);

  await screen.findByText("Run not found.");
  expect(screen.getByRole("button", { name: /document_recent/ }).hasAttribute("aria-current")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Back to runs" }));
  const recent = screen.getByRole("button", { name: /document_recent/ });
  expect(recent.getAttribute("aria-current")).toBe("true");
  expect(window.location.hash).toBe("#/traces");
});

it("ignores a late deep-link response after the user selects a different trace", async () => {
  window.history.replaceState(null, "", "#/traces/older");
  let resolveOlder!: (response: Response) => void;
  const lookup = vi.fn(() => new Promise<Response>(resolve => { resolveOlder = resolve; }));
  mockApi({ "/traces": () => Response.json([trace("recent")]), "/traces/older": lookup });
  render(<App />);

  await waitFor(() => expect(lookup).toHaveBeenCalledOnce());
  const recent = screen.getByRole("button", { name: /document_recent/ });
  fireEvent.click(recent);
  await act(async () => resolveOlder(Response.json(trace("older"))));
  expect(recent.getAttribute("aria-current")).toBe("true");
  expect(screen.queryByText("document_older")).toBeNull();
  expect(window.location.hash).toBe("#/traces/recent");
});

it("shows batch errors and navigates to the refreshed trace list after retry", async () => {
  window.history.replaceState(null, "", "#/analytics");
  const batch = vi.fn()
    .mockImplementationOnce(() => new Response(null, { status: 500, statusText: "Server Error" }))
    .mockImplementationOnce(() => Response.json({ status: "ok", traces_saved: 1 }));
  mockApi({ "/pipeline/run-demo": batch, "/traces": () => Response.json([trace("batch_result")]) });
  render(<App />);
  const batchButton = screen.getByRole("button", { name: "Run 15 sample documents" });
  fireEvent.click(batchButton);
  expect(await screen.findByText("Could not check the sample documents. Please try again.")).toBeDefined();
  fireEvent.click(batchButton);
  await screen.findByRole("button", { name: /document_batch_result/ });
  await waitFor(() => expect(window.location.hash).toBe("#/traces"));
  expect(screen.queryByRole("alert")).toBeNull();
});
