import React, { useEffect, useMemo, useState } from "react";
import {
  Activity,
  ArrowLeft,
  Check,
  ChevronDown,
  Download,
  Flag,
  X,
} from "lucide-react";
import { api } from "../api/client";
import type { Diagnosis, FailureCategory, StepScore, Trace } from "../api/types";
import { checkLabel, formatEvidence, issueLabel } from "../lib/presentation";
import {
  STEP_ORDER,
  documentLabel,
  findSpan,
  formatCost,
  formatMs,
  formatPct,
  relativeTime,
  stepLabel,
} from "../lib/trace";
import { TraceSpine } from "./TraceSpine";
import { Empty, StatusPill } from "./ui";

interface TraceDetailViewProps {
  trace: Trace;
  diagnosis: Diagnosis | null;
  onRefreshTrace: () => Promise<void>;
  onBack?: () => void;
}

const CATEGORIES: FailureCategory[] = [
  "extraction_hallucination",
  "misclassification",
  "propagation_error",
  "prompt_failure",
  "context_loss",
  "unknown",
];

/**
 * Parse a span payload for display without ever throwing during render.
 * `input_json`/`output_json` are model-controlled text, and a span from a
 * `prompt_schema` failure is not JSON at all.
 */
function parseSpanJson(raw: string | undefined): { ok: true; value: unknown } | { ok: false; raw: string } {
  const text = raw ?? "";
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch {
    return { ok: false, raw: text };
  }
}

function renderSpanJson(raw: string | undefined, fallback: unknown): string {
  if (!raw) {
    return JSON.stringify(fallback, null, 2);
  }
  const parsed = parseSpanJson(raw);
  return JSON.stringify(parsed.ok ? parsed.value : parsed.raw, null, 2);
}

function formatRawOrJson(raw: string | undefined): string | null {
  if (!raw) return null;
  const parsed = parseSpanJson(raw);
  return parsed.ok ? JSON.stringify(parsed.value, null, 2) : raw;
}

export const TraceDetailView: React.FC<TraceDetailViewProps> = ({
  trace,
  diagnosis,
  onRefreshTrace,
  onBack,
}) => {
  const [selectedStep, setSelectedStep] = useState<string>("intake");
  const [overrideStep, setOverrideStep] = useState<string>("intake");
  const [isConfirming, setIsConfirming] = useState(false);
  const [isDiagnosing, setIsDiagnosing] = useState(false);
  const [showOverrideMenu, setShowOverrideMenu] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [messageError, setMessageError] = useState(false);

  const steps = useMemo(() => {
    const names = new Set<string>(STEP_ORDER);
    (trace.spans ?? []).forEach((span) => names.add(span.step_name.toLowerCase()));
    return Array.from(names);
  }, [trace]);

  const effectiveRootStep = diagnosis?.override_step || diagnosis?.root_cause_step;

  useEffect(() => {
    const root = effectiveRootStep;
    if (root && root !== "none") {
      const normalized = root.toLowerCase();
      setSelectedStep(normalized);
      setOverrideStep(normalized);
      return;
    }
    const fallbackStep = (trace.spans?.[0]?.step_name ?? "intake").toLowerCase();
    setSelectedStep(fallbackStep);
    setOverrideStep(fallbackStep);
  }, [trace.trace_id, effectiveRootStep, trace.spans]);

  const notify = (text: string, error = false) => {
    setMessage(text);
    setMessageError(error);
    window.setTimeout(() => setMessage(null), 4500);
  };

  const allChecks: Array<{ check: string; passed: boolean }> = (
    diagnosis?.step_scores ?? []
  ).flatMap((score: StepScore) =>
    Object.entries(score.deterministic_checks).map(([check, passed]) => ({ check, passed })),
  );
  const passedChecks = allChecks.filter((item) => item.passed).length;

  const currentSpan = findSpan(trace, selectedStep);
  const isFailingStep =
    currentSpan?.status === "failure" ||
    (effectiveRootStep ?? "").toLowerCase() === selectedStep;

  const rootStep =
    effectiveRootStep && effectiveRootStep !== "none"
      ? effectiveRootStep
      : null;
  const hasRootCause = !!rootStep;
  const category = diagnosis?.override_category || diagnosis?.category;
  const statusTone = hasRootCause
    ? "fail"
    : diagnosis
      ? "pass"
      : trace.status === "failure"
        ? "fail"
        : "neutral";
  const statusLabel = hasRootCause
    ? "Problem found"
    : diagnosis
      ? "No issues found"
      : trace.status === "failure"
        ? "Run failed"
        : "Not checked";

  const handleConfirm = async () => {
    if (!diagnosis) return;
    try {
      setIsConfirming(true);
      await api.confirmDiagnosis(diagnosis.diagnosis_id, true);
      notify("Finding confirmed.");
      await onRefreshTrace();
    } catch {
      notify("Could not confirm this finding. Please try again.", true);
    } finally {
      setIsConfirming(false);
    }
  };

  const handleOverride = async (next: FailureCategory) => {
    if (!diagnosis) return;
    const targetStep = overrideStep || selectedStep;
    try {
      setIsConfirming(true);
      await api.confirmDiagnosis(
        diagnosis.diagnosis_id,
        true,
        next,
        "Manual override from the trace inspector",
        targetStep,
      );
      setShowOverrideMenu(false);
      notify(`Correction saved. ${issueLabel(next)} in “${stepLabel(targetStep)}”.`);
      await onRefreshTrace();
    } catch {
      notify("Could not save the correction. Please try again.", true);
    } finally {
      setIsConfirming(false);
    }
  };

  const handleDiagnose = async () => {
    try {
      setIsDiagnosing(true);
      await api.runDiagnosis(trace.trace_id);
      notify("Checks complete.");
      await onRefreshTrace();
    } catch {
      notify("Could not check this run. Please try again.", true);
    } finally {
      setIsDiagnosing(false);
    }
  };

  const handleFlag = async () => {
    try {
      await api.flagTrace(trace.trace_id, "Flagged for manual review");
      notify("Run marked for review.");
    } catch {
      notify("Could not mark this run for review. Please try again.", true);
    }
  };

  const handleExport = () => {
    const data =
      "data:text/json;charset=utf-8," + encodeURIComponent(JSON.stringify(trace, null, 2));
    const link = document.createElement("a");
    link.setAttribute("href", data);
    link.setAttribute("download", `trace-${trace.trace_id}.json`);
    link.click();
  };

  const messageNode = message ? (
    <span className={`notice${messageError ? " is-error" : ""}`} role="status">
      {message}
    </span>
  ) : null;

  return (
    <div className="detail">
      <div className="detail__head">
        <div>
          {onBack ? (
            <button className="btn btn--ghost btn--sm detail__back" onClick={onBack}>
              <ArrowLeft size={14} /> All runs
            </button>
          ) : null}
          <h2 className="detail__title">
            {documentLabel(trace.document_id)}
            <StatusPill tone={statusTone}>{statusLabel}</StatusPill>
          </h2>
        </div>

        <div className="detail__actions">
          <button className="btn btn--sm" onClick={handleFlag}>
            <Flag size={13} /> Mark for review
          </button>
          <button className="btn btn--sm" onClick={handleExport}>
            <Download size={13} /> Download report
          </button>
        </div>
      </div>

      <div className="telemetry">
        <div className="telemetry__cell">
          <div className="telemetry__label">Time taken</div>
          <div className="telemetry__value">{formatMs(trace.total_latency_ms)}</div>
        </div>
        <div className="telemetry__cell">
          <div className="telemetry__label">Steps recorded</div>
          <div className="telemetry__value">{trace.spans?.length ?? 0}</div>
        </div>
        <div className="telemetry__cell">
          <div className="telemetry__label">Estimated cost</div>
          <div className="telemetry__value">{formatCost(trace.total_cost_usd)}</div>
        </div>
        <div className="telemetry__cell">
          <div className="telemetry__label">Checks passed</div>
          <div className="telemetry__value">
            {allChecks.length > 0 ? `${passedChecks}/${allChecks.length}` : "—"}
          </div>
        </div>
        <div className="telemetry__cell">
          <div className="telemetry__label">Started</div>
          <div className="telemetry__value">{relativeTime(trace.created_at)}</div>
        </div>
      </div>

      <div className="detail__body">
        {trace.spans?.length === 0 ? (
          <Empty
            action={
              <button
                className="btn btn--primary btn--sm"
                onClick={onBack}
                disabled={!onBack}
              >
                <ArrowLeft size={13} />
                {onBack ? "Back to runs" : "Runs"}
              </button>
            }
          >
            No steps were recorded for this run.
          </Empty>
        ) : (
          <>
            <TraceSpine
              trace={trace}
              diagnosis={diagnosis}
              selectedStep={selectedStep}
              onSelectStep={setSelectedStep}
            />

            <div className="stack">
          <section className="panel">
            <div className="panel__head">
              <div>
                <h2 className="panel__title">Findings</h2>
              </div>
              {diagnosis ? (
                <StatusPill
                  tone={
                    diagnosis.overridden ? "warn" : diagnosis.confirmed ? "pass" : "neutral"
                  }
                >
                  {diagnosis.overridden
                    ? "Corrected"
                    : diagnosis.confirmed
                      ? "Confirmed"
                      : "Awaiting review"}
                </StatusPill>
              ) : null}
            </div>

            {diagnosis ? (
              <div className="panel__body">
                <div className="verdict">
                  <div>
                    <p className="verdict__label">
                      {hasRootCause ? "Where it went wrong" : "Result"}
                    </p>
                    <p className={`verdict__value${hasRootCause ? " is-fail" : ""}`}>
                      {hasRootCause
                        ? stepLabel(rootStep)
                        : "No issues found"}
                    </p>
                    {hasRootCause && category ? <p>{issueLabel(category)}</p> : null}
                  </div>
                  <dl className="verdict__facts">
                    <div>
                      <dt>Certainty</dt>
                      <dd>{formatPct(diagnosis.confidence, 1)}</dd>
                    </div>
                  </dl>
                </div>

                {diagnosis.degraded_reason ? (
                  <div className="notice is-warn" role="status" style={{ margin: "8px 0" }}>
                    Some information was hidden for privacy, so the app could not run every check.
                  </div>
                ) : null}

                {diagnosis.evidence_chain?.length ? (
                  <div className={`evidence${hasRootCause ? " is-fail" : ""}`}>
                    <p className="evidence__label">
                      What we found
                    </p>
                    {diagnosis.evidence_chain.map((item, index) => (
                      <p className="evidence__item" key={`${item}-${index}`}>
                        {formatEvidence(item)}
                      </p>
                    ))}
                  </div>
                ) : null}

                {diagnosis.step_scores?.length ? (
                  <details className="scores">
                    <summary>Step-by-step checks</summary>
                    <div className="table-wrap">
                      <table className="table table--scores">
                        <thead>
                          <tr>
                            <th scope="col">Step</th>
                            <th scope="col" className="num">
                              This step
                            </th>
                            <th scope="col" className="num">
                              Including earlier steps
                            </th>
                            <th scope="col">Checks</th>
                          </tr>
                        </thead>
                        <tbody>
                          {diagnosis.step_scores.map((score) => (
                            <tr key={score.step_name}>
                              <td>{stepLabel(score.step_name)}</td>
                              <td className="num">{formatPct(score.local_fidelity)}</td>
                              <td className="num">{formatPct(score.global_fidelity)}</td>
                              <td>
                                {Object.entries(score.deterministic_checks).length === 0 ? (
                                  <span className="faint">No checks recorded</span>
                                ) : (
                                  Object.entries(score.deterministic_checks).map(
                                    ([check, ok]) => (
                                      <span
                                        className={`check ${ok ? "is-pass" : "is-fail"}`}
                                        key={check}
                                      >
                                        {ok ? <Check size={11} aria-hidden="true" /> : <X size={11} aria-hidden="true" />}
                                        {ok ? "Passed" : "Failed"} · {checkLabel(check)}
                                      </span>
                                    ),
                                  )
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </details>
                ) : null}

                <div className="panel__actions">
                  <button
                    className="btn btn--primary btn--sm"
                    onClick={handleConfirm}
                    disabled={isConfirming}
                  >
                    <Check size={13} />
                    {isConfirming ? "Saving" : "Confirm finding"}
                  </button>

                  <div className="menu-anchor">
                    <button
                      className="btn btn--sm"
                      onClick={() => {
                        setOverrideStep(
                          effectiveRootStep && effectiveRootStep !== "none"
                            ? effectiveRootStep.toLowerCase()
                            : selectedStep,
                        );
                        setShowOverrideMenu((open) => !open);
                      }}
                      aria-haspopup="menu"
                      aria-expanded={showOverrideMenu}
                      disabled={isConfirming}
                    >
                      Correct finding <ChevronDown size={13} />
                    </button>

                    {showOverrideMenu ? (
                      <>
                        <div
                          className="popover-backdrop"
                          onClick={() => setShowOverrideMenu(false)}
                          aria-hidden="true"
                        />
                        <div className="popover popover--menu" role="menu" aria-label="Correct finding">
                          <div style={{ padding: "6px 10px", borderBottom: "1px solid var(--border, #e5e7eb)" }}>
                            <label
                              htmlFor="override-step-select"
                              style={{ display: "block", fontSize: 11, marginBottom: 4, opacity: 0.75 }}
                            >
                              Step with the problem
                            </label>
                            <select
                              id="override-step-select"
                              className="input"
                              style={{ width: "100%", fontSize: 12, padding: "4px 6px" }}
                              value={overrideStep}
                              onChange={(e) => setOverrideStep(e.target.value)}
                            >
                              {steps.map((st) => (
                                <option key={st} value={st}>
                                  {stepLabel(st)}
                                </option>
                              ))}
                            </select>
                          </div>
                          {CATEGORIES.map((option) => (
                            <button
                              className="menu-item"
                              key={option}
                              role="menuitem"
                              onClick={() => handleOverride(option)}
                            >
                              {issueLabel(option)}
                            </button>
                          ))}
                        </div>
                      </>
                    ) : null}
                  </div>

                  {messageNode}
                </div>
              </div>
            ) : (
              <div className="panel__body">
                <Empty
                  action={
                    <button
                      className="btn btn--primary btn--sm"
                      onClick={handleDiagnose}
                      disabled={isDiagnosing}
                    >
                      <Activity size={13} />
                      {isDiagnosing ? "Checking" : "Check this run"}
                    </button>
                  }
                >
                  This run has not been checked yet.
                </Empty>
                {messageNode ? <div className="panel__actions">{messageNode}</div> : null}
              </div>
            )}
          </section>

          <details className="panel payload-disclosure">
            <summary>Technical details · {stepLabel(selectedStep)}</summary>

            <div className="panel__body">
              {currentSpan ? (
                <div className="payload__grid">
                  <div>
                    <p className="payload__label">What this step received</p>
                    <pre className="code">
                      {currentSpan.prompt ||
                        renderSpanJson(currentSpan.input_json, {
                          document_id: trace.document_id,
                          step: selectedStep,
                        })}
                    </pre>
                  </div>
                  <div>
                    <p className={`payload__label${isFailingStep ? " is-fail" : ""}`}>What this step returned</p>
                    <pre className={`code${isFailingStep ? " is-fail" : ""}`}>
                      {formatRawOrJson(currentSpan.raw_response) ||
                        renderSpanJson(currentSpan.output_json, {
                          document_id: trace.document_id,
                          step: selectedStep,
                          status: "no output recorded",
                        })}
                    </pre>
                  </div>
                </div>
              ) : (
                <Empty>No details were recorded for this step.</Empty>
              )}
            </div>
          </details>
        </div>
      </>
    )}
    </div>
  </div>
  );
};
