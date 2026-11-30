import { describe, it, expect, afterEach, vi } from "vitest";
import { render, screen, cleanup, fireEvent, within } from "@testing-library/react";
import { TraceDetailView } from "../TraceDetailView";
import { api } from "../../api/client";
import type { Diagnosis, Trace, Span } from "../../api/types";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const span: Span = {
  span_id: "s1",
  trace_id: "trace_empty_001",
  step_name: "extraction",
  parent_span_id: null,
  input_json: "{}",
  output_json: "{}",
  status: "success",
  latency_ms: 100,
  prompt_tokens: 10,
  completion_tokens: 20,
  reasoning_tokens: 0,
  model_id: "test/model",
  provider: "test",
  prompt: "extract",
  raw_response: "{}",
  confidence: 3,
  error: null,
  cached: false,
  started_at: "2026-10-30T12:00:00Z",
  ended_at: "2026-10-30T12:00:01Z",
  pipeline_version: "0.1.0",
  prompt_version: "v1",
  schema_version: 1,
  tenant_id: "default",
  prompt_template: "extraction-v1",
};

const baseTrace: Trace = {
  trace_id: "trace_empty_001",
  document_id: "doc_001",
  status: "success",
  spans: [],
  final_output: null,
  final_score: null,
  pipeline_version: "0.1.0",
  prompt_version: "v1",
  schema_version: 1,
  created_at: "2026-10-30T12:00:00Z",
  completed_at: "2026-10-30T12:00:05Z",
  total_latency_ms: 5000,
  total_tokens: 0,
  total_cost_usd: 0,
  tenant_id: "default",
  root_cause_step: null,
  expected_type: null,
};

const diagnosis: Diagnosis = {
  diagnosis_id: "diagnosis-1",
  trace_id: baseTrace.trace_id,
  root_cause_step: "extraction",
  category: "extraction_hallucination",
  confidence: 0.9,
  evidence_chain: ["Unmatched entity"],
  step_scores: [],
  analyzer_version: "test",
  model_id: "test/model",
  provider: "test",
  created_at: baseTrace.created_at,
  confirmed: false,
  overridden: false,
  override_category: null,
  override_step: null,
  override_reason: null,
  judge_analysis: null,
  analyzer_fallback: false,
  degraded_reason: null,
};

describe("TraceDetailView empty state", () => {
  it("shows an explicit empty-trace panel when a trace has no spans", () => {
    render(
      <TraceDetailView
        trace={baseTrace}
        diagnosis={null}
        onRefreshTrace={async () => {}}
        onBack={() => {}}
      />,
    );

    screen.getByText("This trace has no recorded stages.");
    expect(screen.getByRole("button", { name: /Back to traces/ })).toBeDefined();
  });

  it("renders the stage payload panel when spans are present", () => {
    const traceWithSpans: Trace = { ...baseTrace, spans: [span] };
    expect(traceWithSpans.spans.length).toBe(1);

    render(
      <TraceDetailView
        trace={traceWithSpans}
        diagnosis={null}
        onRefreshTrace={async () => {}}
        onBack={() => {}}
      />,
    );

    // The non-empty path renders the TraceSpine and stage-payload panels.
    screen.getByText(/Stage payload/);
    expect(screen.queryByText(/This trace has no spans/)).toBeNull();
  });
});

it.each(["raw_response", "output_json"] as const)("shows malformed %s as text", (field) => {
  const malformed = { ...span, raw_response: "", [field]: "Incomplete model output: {" };
  render(<TraceDetailView trace={{ ...baseTrace, spans: [malformed] }} diagnosis={null} onRefreshTrace={vi.fn()} />);
  fireEvent.click(screen.getByText(/Stage payload/));
  expect(screen.getByText(/Incomplete model output/)).toBeDefined();
});

it("reports diagnosis errors before retrying and refreshes the successful result", async () => {
  const run = vi.spyOn(api, "runDiagnosis")
    .mockRejectedValueOnce(new Error("Analyzer unavailable"))
    .mockResolvedValueOnce(diagnosis);
  const refresh = vi.fn().mockResolvedValue(undefined);
  render(<TraceDetailView trace={{ ...baseTrace, spans: [span] }} diagnosis={null} onRefreshTrace={refresh} />);
  const button = screen.getByRole("button", { name: "Run diagnosis" });
  fireEvent.click(button);
  expect(await screen.findByText("Could not run diagnosis: Analyzer unavailable")).toBeDefined();
  expect(refresh).not.toHaveBeenCalled();
  fireEvent.click(button);
  expect(await screen.findByText("Diagnosis complete.")).toBeDefined();
  expect(run).toHaveBeenCalledWith(baseTrace.trace_id);
  expect(refresh).toHaveBeenCalledOnce();
});

it("preserves the selected override stage and category across a failed save", async () => {
  const save = vi.spyOn(api, "confirmDiagnosis")
    .mockRejectedValueOnce(new Error("Save unavailable"))
    .mockResolvedValueOnce(diagnosis);
  const refresh = vi.fn().mockResolvedValue(undefined);
  render(<TraceDetailView trace={{ ...baseTrace, spans: [span] }} diagnosis={diagnosis} onRefreshTrace={refresh} />);
  fireEvent.click(screen.getByRole("button", { name: "Override" }));
  const menu = within(screen.getByRole("menu", { name: "Override category" }));
  fireEvent.change(menu.getByRole("combobox", { name: "Failing stage" }), { target: { value: "classification" } });
  const category = menu.getByRole("menuitem", { name: "misclassification" });
  fireEvent.click(category);
  expect(await screen.findByText("Could not override: Save unavailable")).toBeDefined();
  expect(refresh).not.toHaveBeenCalled();
  fireEvent.click(category);
  expect(await screen.findByText("Override saved: misclassification at Classification.")).toBeDefined();
  expect(save).toHaveBeenLastCalledWith(
    diagnosis.diagnosis_id, true, "misclassification", "Manual override from the trace inspector", "classification",
  );
  expect(refresh).toHaveBeenCalledOnce();
  expect(screen.queryByRole("menu", { name: "Override category" })).toBeNull();
});
