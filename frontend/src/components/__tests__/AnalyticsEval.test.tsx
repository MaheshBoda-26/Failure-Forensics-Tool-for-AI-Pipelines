import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { EvalResult, EvalRun } from "../../api/types";
import { AnalyticsView } from "../AnalyticsView";

const run: EvalRun = {
  run_id: "run-1",
  pipeline_version: "test",
  prompt_versions: {},
  started_at: "2026-01-01T00:00:00Z",
  completed_at: "2026-01-01T00:00:01Z",
  total_cases: 3,
  passed_count: 1,
  failed_count: 1,
  errored_count: 1,
  status: "completed_with_errors",
};

function result(runId: string, caseId: string): EvalResult {
  return {
    result_id: `${runId}-${caseId}`,
    run_id: runId,
    case_id: caseId,
    step_name: "extraction",
    score: 0,
    fixed: false,
    details: { category: "extraction_hallucination" },
    evaluated_at: "2026-01-01T00:00:01Z",
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("shows unfinished checks separately from checks that still fail", async () => {
  vi.spyOn(api, "getFaultBenchmark").mockRejectedValue(new Error("No benchmark"));
  vi.spyOn(api, "getEvalResults").mockResolvedValue([
    result(run.run_id, "case-regression"),
    { ...result(run.run_id, "case-error"), details: { error_code: "case_execution_failed" } },
  ]);
  const start = vi.spyOn(api, "triggerEvalRun").mockResolvedValue({
    ...run, status: "partial", current_accuracy: 1 / 3,
  });
  const refresh = vi.fn().mockResolvedValue(undefined);
  render(<AnalyticsView analytics={null} evalRuns={[run]} onRefreshAnalytics={refresh} />);

  expect(screen.getByRole("heading", { name: "Results" })).toBeDefined();
  const regressions = screen.getByText("Checks still failing").parentElement!;
  expect(within(regressions).getByText("1")).toBeDefined();
  expect(screen.getByText("1 check could not finish.")).toBeDefined();
  await screen.findByText("Still failing", { exact: true });
  fireEvent.click(screen.getByRole("button", { name: "Run follow-up checks" }));
  expect(await screen.findByText("1 of 3 checks passed. 1 check could not finish.")).toBeDefined();
  expect(screen.getAllByText("Still failing")).toHaveLength(1);
  const errorRow = screen.getByRole("row", { name: /case-error/ });
  expect(within(errorRow).getByText("Could not finish")).toBeDefined();
  expect(within(errorRow).queryByText("0%")).toBeNull();
  expect(start).toHaveBeenCalledOnce();
  expect(refresh).toHaveBeenCalledOnce();
});

it("shows a failed submission and distinguishes an interrupted run from zero failing checks", async () => {
  vi.spyOn(api, "getFaultBenchmark").mockRejectedValue(new Error("No benchmark"));
  vi.spyOn(api, "getEvalResults").mockResolvedValue([]);
  vi.spyOn(api, "triggerEvalRun").mockResolvedValue({
    ...run, status: "failed", passed_count: 0, failed_count: 0, errored_count: 3, current_accuracy: 0,
  });
  const interrupted: EvalRun = { ...run, status: "interrupted", passed_count: 0, failed_count: 0 };
  render(<AnalyticsView analytics={null} evalRuns={[interrupted]} onRefreshAnalytics={vi.fn()} />);

  const regressions = screen.getByText("Checks still failing").parentElement!;
  expect(within(regressions).getByText("—")).toBeDefined();
  expect(screen.getByText("The last round of follow-up checks was interrupted.")).toBeDefined();
  fireEvent.click(screen.getAllByRole("button", { name: "Run follow-up checks" })[0]);
  expect(await screen.findByText("Follow-up checks failed to run. 3 checks could not finish.")).toBeDefined();
});

it("keeps the current run's rows when an older results request finishes late", async () => {
  vi.spyOn(api, "getFaultBenchmark").mockRejectedValue(new Error("No benchmark"));
  let resolveOlder!: (results: EvalResult[]) => void;
  const newer = { ...run, run_id: "run-2" };
  vi.spyOn(api, "getEvalResults").mockImplementation(id => id === run.run_id
    ? new Promise(resolve => { resolveOlder = resolve; })
    : Promise.resolve([result(newer.run_id, "new-result")]));
  const refresh = vi.fn();
  const { rerender } = render(<AnalyticsView analytics={null} evalRuns={[run]} onRefreshAnalytics={refresh} />);
  rerender(<AnalyticsView analytics={null} evalRuns={[newer]} onRefreshAnalytics={refresh} />);

  await screen.findByText("new-result");
  await act(async () => resolveOlder([result(run.run_id, "old-result")]));
  expect(screen.getByText("new-result")).toBeDefined();
  expect(screen.queryByText("old-result")).toBeNull();
});

it("names deliberate problems in plain language when checking known problems", async () => {
  vi.spyOn(api, "getFaultBenchmark").mockRejectedValue(new Error("No benchmark"));
  const check = vi.spyOn(api, "runFaultBenchmark").mockResolvedValue({
    baselines_scored: 1,
    baselines_skipped: 0,
    total_traces_checked: 1,
    baseline_traces: ["example-run"],
    total: 1,
    unscoreable: 0,
    step_accuracy: 1,
    category_accuracy: 1,
    results: [{
      fault: "hallucinated_entity",
      expected_step: "extraction",
      expected_category: "extraction_hallucination",
      traces: 1,
      unscoreable: 0,
      step_correct: 1,
      category_correct: 1,
    }],
  });
  await act(async () => {
    render(<AnalyticsView analytics={null} evalRuns={[]} onRefreshAnalytics={vi.fn()} />);
  });

  fireEvent.click(screen.getAllByRole("button", { name: "Check known problems" })[0]);
  expect(await screen.findByText("Detail added that wasn't in the document")).toBeDefined();
  expect(screen.queryByText("hallucinated_entity")).toBeNull();
  expect(check).toHaveBeenCalledOnce();
});
