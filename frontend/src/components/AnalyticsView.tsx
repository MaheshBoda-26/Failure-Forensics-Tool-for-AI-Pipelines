import React, { useEffect, useMemo, useState } from "react";
import { Download, Play } from "lucide-react";
import { api } from "../api/client";
import type {
  AnalyticsSnapshot,
  EvalResult,
  EvalRun,
  FaultBenchmarkSummary,
} from "../api/types";
import { issueLabel } from "../lib/presentation";
import {
  STEP_LABEL,
  STEP_ORDER,
  formatCost,
  formatMs,
  formatPct,
  shortId,
  stepLabel,
} from "../lib/trace";
import { Empty, Metric, SectionHead, StatusPill } from "./ui";

interface AnalyticsViewProps {
  analytics: AnalyticsSnapshot | null;
  evalRuns: EvalRun[];
  onRefreshAnalytics: () => Promise<void>;
  onRunBatch?: () => Promise<void>;
  runBusy?: boolean;
  isRunningBatch?: boolean;
  pricesConfigured?: boolean;
}

const CATEGORIES = [
  "extraction_hallucination",
  "misclassification",
  "prompt_failure",
  "propagation_error",
  "context_loss",
  "unknown",
];

const KNOWN_PROBLEMS: Record<string, string> = {
  hallucinated_entity: "Detail added that wasn't in the document",
  malformed_date: "Date written in the wrong format",
  invalid_label: "Unsupported document type",
  wrong_label: "Wrong document type",
  schema_violation: "Answer in the wrong format",
  context_loss: "Important details left out",
  propagation_error: "Earlier mistake carried into the summary",
};

function unfinishedChecks(count: number): string {
  return count === 1 ? "1 check could not finish." : `${count} checks could not finish.`;
}

export function serializeAnalyticsCsv(analytics: AnalyticsSnapshot): string {
  const rows: string[] = [];
  const csvCell = (value: string | number): string => {
    if (typeof value === "number") return String(value);
    const safe = /^\s*[=+@-]|^[\t\r\n]/.test(value) ? "'" + value : value;
    return /[",\r\n]/.test(safe) ? '"' + safe.replace(/"/g, '""') + '"' : safe;
  };
  const section = (name: string, headers: string[], data: (string | number)[][]) => {
    rows.push(name, headers.map(csvCell).join(","));
    for (const row of data) rows.push(row.map(csvCell).join(","));
    rows.push("");
  };

  section("Overview", ["Metric", "Value"], [
    ["Total traces", analytics.total_traces],
    ["Failure rate", analytics.failure_rate],
    ["Total cost (USD)", analytics.total_cost_usd],
    ["Avg latency (ms)", analytics.avg_latency_ms],
  ]);
  section("Failures by category", ["Category", "Count"], Object.entries(analytics.failures_by_category));
  section("Failures by step", ["Step", "Count"], Object.entries(analytics.failures_by_step));
  section("Cost by model", ["Model", "Cost (USD)"], Object.entries(analytics.cost_by_model));
  section("Tokens by model", ["Model", "Tokens"], Object.entries(analytics.tokens_by_model));
  section("Latency by step", ["Step", "Latency (ms)"], Object.entries(analytics.latency_by_step));
  section(
    "Model performance",
    ["Model", "Span pass rate", "Avg latency (ms)", "Avg cost (USD)", "Total cost (USD)", "Tokens"],
    Object.entries(analytics.model_performance).map(([model, performance]) => [
      model, performance.span_pass_rate, performance.avg_latency_ms, performance.avg_cost_usd,
      analytics.cost_by_model[model] ?? 0, analytics.tokens_by_model[model] ?? 0,
    ]),
  );
  section(
    "Failure correlation", ["Step", "Category", "Count"],
    analytics.failure_correlation.map(item => [item.step, item.category, item.count]),
  );
  section("Cost trend", ["Date", "Cost (USD)"], analytics.cost_trend.map(point => [point.timestamp, point.cost_usd]));

  return rows.join("\n");
}

export const AnalyticsView: React.FC<AnalyticsViewProps> = ({
  analytics,
  evalRuns,
  onRefreshAnalytics,
  onRunBatch,
  runBusy,
  isRunningBatch,
  pricesConfigured,
}) => {
  const [isRunningEval, setIsRunningEval] = useState(false);
  const [evalNotice, setEvalNotice] = useState<string | null>(null);
  const [loadedEvalResults, setLoadedEvalResults] = useState<{ runId: string; rows: EvalResult[] } | null>(null);
  const [benchmark, setBenchmark] = useState<FaultBenchmarkSummary | null>(null);
  const [isRunningBenchmark, setIsRunningBenchmark] = useState(false);
  const latestRun = evalRuns[0];
  const evalResults = loadedEvalResults?.runId === latestRun?.run_id ? loadedEvalResults?.rows ?? [] : [];

  const handleRunEval = async () => {
    try {
      setIsRunningEval(true);
      setEvalNotice(null);
      const result = await api.triggerEvalRun();
      const errors = result.errored_count ?? 0;
      const count = `${result.passed_count} of ${result.total_cases} checks passed.`;
      if (result.status === "failed") {
        setEvalNotice(errors > 0 ? `Follow-up checks failed to run. ${unfinishedChecks(errors)}` : "Follow-up checks failed to run.");
      } else if (!result.run_id) {
        setEvalNotice("Confirm a finding on a run with a problem to save your first follow-up check.");
      } else if (result.status === "partial") {
        setEvalNotice(`${count} ${unfinishedChecks(errors)}`);
      } else {
        setEvalNotice(count);
      }
      await onRefreshAnalytics();
    } catch {
      setEvalNotice("Could not run follow-up checks. Try again.");
    } finally {
      setIsRunningEval(false);
    }
  };

  const handleRunBenchmark = async () => {
    try {
      setIsRunningBenchmark(true);
      const summary = await api.runFaultBenchmark();
      setBenchmark(summary);
    } catch {
      setEvalNotice("Could not check known problems. Try again.");
    } finally {
      setIsRunningBenchmark(false);
    }
  };

  const handleExportCsv = () => {
    if (!analytics) return;
    const csv = serializeAnalyticsCsv(analytics);
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.setAttribute("href", url);
    link.setAttribute("download", `forensics-analytics-${new Date().toISOString().slice(0, 10)}.csv`);
    link.style.visibility = "hidden";
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  useEffect(() => {
    if (!evalNotice) return;
    const timer = window.setTimeout(() => setEvalNotice(null), 6000);
    return () => window.clearTimeout(timer);
  }, [evalNotice]);

  useEffect(() => {
    if (!latestRun) return;
    let alive = true;
    const runId = latestRun.run_id;
    api.getEvalResults(runId)
      .then((rows) => {
        if (alive) setLoadedEvalResults({ runId, rows });
      })
      .catch(() => {
        if (alive) setLoadedEvalResults({ runId, rows: [] });
      });
    return () => { alive = false; };
  }, [latestRun]);

  useEffect(() => {
    let alive = true;
    api
      .getFaultBenchmark()
      .then((res) => {
        if (alive) setBenchmark(res);
      })
      .catch(() => {
        if (alive) setBenchmark(null);
      });
    return () => {
      alive = false;
    };
  }, [analytics?.total_traces]);

  const totalTraces = analytics?.total_traces ?? 0;
  const passRate = analytics && totalTraces > 0 ? 1 - analytics.failure_rate : null;

  const categoryCounts = analytics?.failures_by_category ?? {};
  const totalCategoryFailures = Object.values(categoryCounts).reduce((sum, n) => sum + n, 0);
  const topCategoryEntry = Object.entries(categoryCounts).sort((a, b) => b[1] - a[1])[0];
  const topCategory = topCategoryEntry?.[0] ?? null;
  const topCategoryShare =
    topCategoryEntry && totalCategoryFailures > 0
      ? topCategoryEntry[1] / totalCategoryFailures
      : null;

  const totalCost = analytics?.total_cost_usd ?? 0;
  const costByModel = analytics?.cost_by_model ?? {};
  const tokensByModel = analytics?.tokens_by_model ?? {};
  const latencyByStep = analytics?.latency_by_step ?? {};
  const modelPerformance = analytics?.model_performance ?? {};
  const failureCorrelation = analytics?.failure_correlation ?? [];
  const costTrend = analytics?.cost_trend ?? [];
  const avgLatencyMs = analytics?.avg_latency_ms ?? 0;

  const stageRows = useMemo(() => {
    const failuresByStep = analytics?.failures_by_step ?? {};
    const total = STEP_ORDER.reduce((sum, step) => sum + (failuresByStep[step] ?? 0), 0);
    const max = Math.max(...STEP_ORDER.map((step) => failuresByStep[step] ?? 0), 0);
    return STEP_ORDER.map((step) => ({
      step,
      count: failuresByStep[step] ?? 0,
      share: total > 0 ? (failuresByStep[step] ?? 0) / total : 0,
      max,
    }));
  }, [analytics]);

  const totalStageFailures = stageRows.reduce((sum, row) => sum + row.count, 0);
  const maxStageFailures = Math.max(...stageRows.map((row) => row.count), 0);

  const maxCorrelation = Math.max(...failureCorrelation.map((item) => item.count), 0);

  const evalRunStatus = latestRun?.status;
  const scoredRun = latestRun && (
    !evalRunStatus || evalRunStatus === "completed" || evalRunStatus === "completed_with_errors"
  );
  const regressions = scoredRun ? latestRun.failed_count : "—";
  const evalRunStatusMessage = {
    running: "Follow-up checks are running.",
    failed: "The last round of follow-up checks failed to run.",
    interrupted: "The last round of follow-up checks was interrupted.",
    completed_with_errors: unfinishedChecks(latestRun?.errored_count ?? 0),
    completed: undefined,
  }[evalRunStatus ?? "completed"];

  const trendMax = Math.max(...costTrend.map((point) => point.cost_usd), 0.0001);
  const trendWidth = 560;
  const trendHeight = 140;
  const trendPadX = 6;
  const trendPadY = 10;
  const trendY = (value: number) =>
    trendHeight - trendPadY - (value / trendMax) * (trendHeight - 2 * trendPadY);
  const trendPoints =
    costTrend.length === 1
      ? `${trendWidth * 0.1},${trendY(costTrend[0].cost_usd)} ${trendWidth * 0.9},${trendY(
          costTrend[0].cost_usd,
        )}`
      : costTrend
          .map((point, index) => {
            const x =
              trendPadX +
              (index / Math.max(costTrend.length - 1, 1)) * (trendWidth - 2 * trendPadX);
            return `${x},${trendY(point.cost_usd)}`;
          })
          .join(" ");

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">Results</h1>
          {pricesConfigured === false && <p className="page-sub">Some cost estimates may be unavailable.</p>}
        </div>
        <div className="page-actions">
          {onRunBatch && (
            <button className="btn" onClick={onRunBatch} disabled={runBusy}>
              {isRunningBatch ? "Running sample documents…" : "Run 15 sample documents"}
            </button>
          )}
          {evalNotice ? (
            <span className="notice" role="status">
              {evalNotice}
            </span>
          ) : null}
          <button
            className="btn"
            onClick={handleRunBenchmark}
            disabled={isRunningBenchmark}
          >
            <Play size={13} fill="currentColor" />
            {isRunningBenchmark ? "Checking known problems…" : "Check known problems"}
          </button>
          <button
            className="btn btn--primary"
            onClick={handleRunEval}
            disabled={isRunningEval}
          >
            <Play size={13} fill="currentColor" />
            {isRunningEval ? "Running follow-up checks…" : "Run follow-up checks"}
          </button>
          <button
            className="btn"
            onClick={handleExportCsv}
            disabled={!analytics}
          >
            <Download size={13} fill="currentColor" />
            Download results
          </button>
        </div>
      </div>

      <div className="metrics">
        <Metric
          label="Runs with no problem found"
          value={passRate == null ? "—" : formatPct(passRate)}
          hint={`${totalTraces} ${totalTraces === 1 ? "run" : "runs"} in total`}
        />
        <Metric
          label="Most common problem"
          value={topCategory ? issueLabel(topCategory) : "—"}
          hint={
            topCategoryShare == null
              ? "No identified problems"
              : `${formatPct(topCategoryShare)} of identified problems`
          }
          negative={!!topCategory}
        />
        <Metric
          label="Average time to the problem step"
          value={
            analytics?.avg_time_to_root_cause_seconds != null
              ? formatMs(analytics.avg_time_to_root_cause_seconds * 1000)
              : "—"
          }
        />
        <Metric
          label="Checks still failing"
          value={regressions}
          hint={latestRun ? "From the latest follow-up checks" : "No follow-up checks run yet"}
          negative={typeof regressions === "number" && regressions > 0}
        />
      </div>

      <section className="section">
        <SectionHead
          title="Where problems start"
        />
        <div className="panel">
          <div className="panel__body">
            {totalStageFailures === 0 ? (
              <Empty>No problems have been linked to a step yet.</Empty>
            ) : (
              <div className="bars">
                {stageRows.map((row) => (
                  <div className="bar" key={row.step}>
                    <span className="bar__label">{STEP_LABEL[row.step]}</span>
                    <span className="bar__track">
                      <span
                        className={`bar__fill${
                          row.count === maxStageFailures && row.count > 0 ? " is-hot" : ""
                        }`}
                        style={{
                          width: `${maxStageFailures > 0 ? (row.count / maxStageFailures) * 100 : 0}%`,
                        }}
                      />
                    </span>
                    <span className="bar__value">
                      <strong>{row.count}</strong> {formatPct(row.share)}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </section>

      <section className="section">
        <SectionHead
          title="Problems by step and type"
        />
        <div className="panel">
          <div className="panel__body matrix-wrap">
            <table className="matrix">
              <caption className="sr-only">Number of problems by step and type</caption>
              <thead>
                <tr>
                  <th scope="col">Step</th>
                  {CATEGORIES.map((category) => (
                    <th scope="col" key={category}>
                      {issueLabel(category)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {STEP_ORDER.map((step) => (
                  <tr key={step}>
                    <td>{STEP_LABEL[step]}</td>
                    {CATEGORIES.map((category) => {
                      const entry = failureCorrelation.find(
                        (item) => item.step === step && item.category === category,
                      );
                      const count = entry?.count ?? 0;
                      const intensity = maxCorrelation > 0 ? count / maxCorrelation : 0;
                      return (
                        <td
                          key={category}
                          className={count > 0 ? "is-hot" : undefined}
                          style={
                            count > 0
                              ? {
                                  backgroundColor: `color-mix(in srgb, var(--cinnabar) ${Math.round(
                                    10 + intensity * 45,
                                  )}%, var(--surface))`,
                                }
                              : undefined
                          }
                        >
                          {count}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <section className="section">
        <SectionHead
          title="Known-problem checks"
          hint={
            benchmark && benchmark.total > 0
              ? `Found the right step ${formatPct(benchmark.step_accuracy, 1)} of the time and named the right problem ${formatPct(benchmark.category_accuracy, 1)} of the time across ${benchmark.total} examples.`
              : "Try deliberate mistakes on successful runs to see which problems the tool can find."
          }
        />
        <div className="panel">
          {!benchmark || benchmark.results.length === 0 ? (
            <div className="panel__body">
              <Empty
                action={
                  <button
                    className="btn btn--sm"
                    onClick={handleRunBenchmark}
                    disabled={isRunningBenchmark}
                  >
                    {isRunningBenchmark ? "Checking known problems…" : "Check known problems"}
                  </button>
                }
              >
                Run the sample documents to add examples for these checks.
              </Empty>
            </div>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">Example problem</th>
                    <th scope="col">Expected step</th>
                    <th scope="col">Expected problem type</th>
                    <th scope="col" className="num">
                      Examples checked
                    </th>
                    <th scope="col" className="num">
                      Right step found
                    </th>
                    <th scope="col" className="num">
                      Right problem identified
                    </th>
                    <th scope="col">Status</th>
                  </tr>
                </thead>
                <tbody>
                  {benchmark.results.map((row) => {
                    const scoreable = row.traces > 0;
                    const stepRate = scoreable ? row.step_correct / row.traces : null;
                    const catRate = scoreable ? row.category_correct / row.traces : null;
                    const perfect = stepRate === 1 && catRate === 1;
                    return (
                      <tr key={row.fault}>
                        <td>{KNOWN_PROBLEMS[row.fault] ?? "Other problem"}</td>
                        <td>{stepLabel(row.expected_step)}</td>
                        <td>{issueLabel(row.expected_category)}</td>
                        <td className="num">{row.traces}</td>
                        <td className="num">
                          {stepRate == null ? "—" : formatPct(stepRate, 0)}
                        </td>
                        <td className="num">
                          {catRate == null ? "—" : formatPct(catRate, 0)}
                        </td>
                        <td>
                          <StatusPill
                            tone={!scoreable ? "neutral" : perfect ? "pass" : "fail"}
                          >
                            {!scoreable ? "Skipped" : perfect ? "Passed" : "Needs review"}
                          </StatusPill>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      <section className="section">
        <SectionHead
          title="Follow-up check results"
          hint={evalRunStatusMessage}
        />
        <div className="panel">
          {evalResults.length === 0 ? (
            <div className="panel__body">
              <Empty
                action={
                  <button
                    className="btn btn--sm"
                    onClick={handleRunEval}
                    disabled={isRunningEval}
                  >
                    {isRunningEval ? "Running follow-up checks…" : "Run follow-up checks"}
                  </button>
                }
              >
                {latestRun ? "No results for the latest checks." : "Confirm a finding on a run with a problem to save your first follow-up check."}
              </Empty>
            </div>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">Saved check</th>
                    <th scope="col">Problem type</th>
                    <th scope="col">Step</th>
                    <th scope="col" className="num">
                      Score
                    </th>
                    <th scope="col">Status</th>
                  </tr>
                </thead>
                <tbody>
                  {evalResults.map((result) => {
                    const errored = typeof result.details?.error_code === "string";
                    return (
                      <tr key={result.result_id}>
                        <td className="mono">{shortId(result.case_id, 14)}</td>
                        <td>{errored ? "—" : issueLabel(String(result.details?.category ?? "unknown"))}</td>
                        <td>{stepLabel(result.step_name)}</td>
                        <td className="num">{errored ? "—" : formatPct(result.score)}</td>
                        <td>
                          <StatusPill tone={errored ? "warn" : result.fixed ? "pass" : "fail"}>
                            {errored ? "Could not finish" : result.fixed ? "Fixed" : "Still failing"}
                          </StatusPill>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      <section className="section">
        <SectionHead
          title="AI tools used"
          hint={analytics && totalTraces > 0 ? `Average time per step: ${formatMs(avgLatencyMs)}.` : undefined}
        />
        <div className="panel">
          {Object.keys(modelPerformance).length === 0 ? (
            <div className="panel__body">
              <Empty>No AI activity recorded yet.</Empty>
            </div>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">AI tool</th>
                    <th scope="col" className="num">
                      Steps without a linked problem
                    </th>
                    <th scope="col" className="num">
                      Average time per step
                    </th>
                    <th scope="col" className="num">
                      Average cost per step
                    </th>
                    <th scope="col" className="num">
                      Total cost
                    </th>
                    <th scope="col" className="num" title="Measured in tokens, small pieces of text the AI reads or writes">
                      Text processed
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(modelPerformance)
                    .sort((a, b) => b[1].span_pass_rate - a[1].span_pass_rate)
                    .map(([model, performance]) => (
                      <tr key={model}>
                        <td className="mono">{model}</td>
                        <td className="num">{formatPct(performance.span_pass_rate, 1)}</td>
                        <td className="num">{formatMs(performance.avg_latency_ms)}</td>
                        <td className="num">{formatCost(performance.avg_cost_usd)}</td>
                        <td className="num">{formatCost(costByModel[model])}</td>
                        <td className="num">
                          {(tokensByModel[model] ?? 0).toLocaleString()}
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      <section className="section">
        <SectionHead
          title="Cost and timing"
          hint={`Estimated total cost: ${formatCost(totalCost)} across all recorded runs.`}
        />
        <div className="panel">
          <div className="panel__body">
            <div className="analytics-grid">
              <div>
                <p className="scores__label">Cost by AI tool</p>
                {Object.keys(costByModel).length === 0 ? (
                  <Empty>No costs recorded yet.</Empty>
                ) : (
                  <div className="bars">
                    {Object.entries(costByModel)
                      .sort((a, b) => b[1] - a[1])
                      .map(([model, cost]) => {
                        const max = Math.max(...Object.values(costByModel), 0.0001);
                        return (
                          <div className="bar" key={model}>
                            <span className="bar__label mono">{model}</span>
                            <span className="bar__track">
                              <span
                                className="bar__fill"
                                style={{ width: `${(cost / max) * 100}%` }}
                              />
                            </span>
                            <span className="bar__value">{formatCost(cost)}</span>
                          </div>
                        );
                      })}
                  </div>
                )}
              </div>

              <div>
                <p className="scores__label">Time by step</p>
                {Object.keys(latencyByStep).length === 0 ? (
                  <Empty>No step timings recorded yet.</Empty>
                ) : (
                  <div className="bars">
                    {STEP_ORDER.filter((step) => latencyByStep[step] != null).map((step) => {
                      const latency = latencyByStep[step] ?? 0;
                      const max = Math.max(...Object.values(latencyByStep), 1);
                      return (
                        <div className="bar" key={step}>
                          <span className="bar__label">{STEP_LABEL[step]}</span>
                          <span className="bar__track">
                            <span
                              className={`bar__fill${latency > 3000 ? " is-hot" : ""}`}
                              style={{ width: `${(latency / max) * 100}%` }}
                            />
                          </span>
                          <span className="bar__value">{formatMs(latency)}</span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>

            {costTrend.length > 0 ? (
              <div style={{ marginTop: 20 }}>
                <p className="scores__label">Daily cost</p>
                <div className="spark-wrap">
                  <div className="spark-scale">
                    <span>{formatCost(trendMax)}</span>
                    <span>$0</span>
                  </div>
                  <svg
                    className="spark"
                    viewBox={`0 0 ${trendWidth} ${trendHeight}`}
                    preserveAspectRatio="none"
                    role="img"
                    aria-label="Costs over time"
                  >
                    {[0.25, 0.5, 0.75].map((fraction) => (
                      <line
                        key={fraction}
                        x1={trendPadX}
                        x2={trendWidth - trendPadX}
                        y1={trendPadY + fraction * (trendHeight - 2 * trendPadY)}
                        y2={trendPadY + fraction * (trendHeight - 2 * trendPadY)}
                        stroke="var(--grid)"
                        strokeWidth="1"
                      />
                    ))}
                    <polyline
                      points={trendPoints}
                      fill="none"
                      stroke="var(--copper)"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                </div>
                <div className="spark-axis">
                  <span />
                  <span className="spark-axis__labels">
                    <span>
                      {new Date(
                        costTrend[0].timestamp.includes("T")
                          ? costTrend[0].timestamp
                          : `${costTrend[0].timestamp}T00:00:00`,
                      ).toLocaleDateString(undefined, {
                        month: "short",
                        day: "numeric",
                      })}
                    </span>
                    <span>
                      {new Date(
                        costTrend[costTrend.length - 1].timestamp.includes("T")
                          ? costTrend[costTrend.length - 1].timestamp
                          : `${costTrend[costTrend.length - 1].timestamp}T00:00:00`,
                      ).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
                    </span>
                  </span>
                </div>
              </div>
            ) : null}
          </div>
        </div>
      </section>
    </div>
  );
};
