import React, { useEffect, useState } from "react";
import { ArrowRight, FileText, Timer } from "lucide-react";
import { api } from "../api/client";
import type { Diagnosis, Trace } from "../api/types";
import {
  STEP_ORDER, findSpan, formatMs, humanize, isFailedTrace, relativeTime, stepIndex, stepLabel,
} from "../lib/trace";
import { Empty, SectionHead, StatusPill } from "./ui";

interface OverviewProps {
  traces: Trace[];
  onInspect: (traceId: string) => void;
  onOpenExplorer: () => void;
  onRunDocument: () => void;
  runBusy: boolean;
  isLoading: boolean;
  lastUpdated: Date | null;
}

export const Overview: React.FC<OverviewProps> = ({
  traces, onInspect, onOpenExplorer, onRunDocument, runBusy, isLoading, lastUpdated,
}) => {
  const inspectable = traces.filter((trace) => trace.spans?.length);
  const example = inspectable.find(isFailedTrace) ?? inspectable[0] ?? traces[0];
  const exampleId = example?.trace_id;
  const [diagnosis, setDiagnosis] = useState<Diagnosis | null>(null);

  useEffect(() => {
    if (!exampleId) return;
    let active = true;
    api.getDiagnosis(exampleId)
      .then((data) => { if (active) setDiagnosis(data); })
      .catch(() => { if (active) setDiagnosis(null); });
    return () => { active = false; };
  }, [exampleId, lastUpdated]);

  const result = diagnosis?.trace_id === exampleId ? diagnosis : null;
  const root = result?.override_step ?? result?.root_cause_step ?? example?.root_cause_step;
  const rootIndex = stepIndex(root);
  const category = result?.override_category ?? result?.category;
  const evidence = result?.evidence_chain?.slice(-1)[0];
  const failed = !!example && isFailedTrace(example);

  const stages = STEP_ORDER.map((step) => example ? findSpan(example, step) : undefined);
  const durations = stages.map((span) => Math.max(0, span?.latency_ms ?? 0));
  const durationTotal = durations.reduce((sum, ms) => sum + ms, 0);

  return (
    <div className="page overview-page">
      <div className="page-head overview-intro">
        <div>
          <h1 className="page-title">Overview</h1>
        </div>
      </div>

      <section className="section trace-feature" aria-labelledby="example-title">
        <div className="section__head">
          <div>
            <p className="feature-context">{failed ? "Recorded failure" : "Recent trace"}</p>
            <h2 className="section__title" id="example-title">{example?.document_id ?? "No runs yet"}</h2>
            {example && <p className="feature-meta"><Timer size={14} /> {formatMs(example.total_latency_ms)} <span>·</span> {relativeTime(example.created_at)}</p>}
          </div>
          {example && (
            <button className="btn" onClick={() => onInspect(example.trace_id)}>
              {failed ? "Inspect failure" : "Inspect trace"} <ArrowRight size={14} />
            </button>
          )}
        </div>

        <div className="panel">
          {example ? (
            <>
              <div className="timing-chart" aria-label="Pipeline stages">
                {STEP_ORDER.map((step, index) => {
                  const span = stages[index];
                  const start = durations.slice(0, index).reduce((sum, ms) => sum + ms, 0);
                  const isRoot = index === rootIndex;
                  const stageFailed = isRoot || span?.status === "failure";
                  const downstream = rootIndex >= 0 && index > rootIndex && !!span && !stageFailed;
                  const label = isRoot ? "First failure" : stageFailed ? "Failed" : !span ? "No data"
                    : downstream ? "Affected" : span.status === "degraded" ? "Degraded" : "Passed";
                  return (
                    <div className={`timing-row${stageFailed ? " is-fail" : downstream ? " is-tainted" : !span ? " is-empty" : ""}`} key={step}>
                      <span className="timing-label">{stepLabel(step)}</span>
                      <span className="timing-track" aria-hidden="true">
                        {span && <i style={{
                          left: durationTotal ? `${100 * start / durationTotal}%` : "0%",
                          width: durationTotal ? `${100 * durations[index] / durationTotal}%` : "0%",
                        }} />}
                      </span>
                      <span className="timing-value">{span ? formatMs(span.latency_ms) : "—"}</span>
                      <span className="timing-state">{label}</span>
                    </div>
                  );
                })}
              </div>
              {rootIndex >= 0 && (
                <div className="verdict-strip">
                  <p className="verdict-strip__value is-fail">
                    {category ? `${humanize(category)} · ` : ""}{stepLabel(root)}
                  </p>
                  {evidence && <p className="verdict-strip__finding">{evidence}</p>}
                </div>
              )}
            </>
          ) : (
            <div className="panel__body">
              <Empty action={!isLoading && (
                <button className="btn" disabled={runBusy} onClick={onRunDocument}>Run a sample</button>
              )}>
                {isLoading ? "Loading traces…" : "No traces yet."}
              </Empty>
            </div>
          )}
        </div>
      </section>

      {traces.length > 1 && (
        <section className="section">
          <SectionHead title="Recent traces" action={
            <button className="btn btn--ghost btn--sm" onClick={onOpenExplorer}>All traces <ArrowRight size={14} /></button>
          } />
          <div className="panel recent">
            {traces.filter((trace) => trace.trace_id !== exampleId).slice(0, 4).map((trace) => {
              const status = isFailedTrace(trace) ? "fail" : trace.status === "degraded" ? "warn" : "pass";
              return (
                <button className="recent-row" key={trace.trace_id} onClick={() => onInspect(trace.trace_id)}>
                  <span className="recent-file"><FileText size={16} /><span className="recent-row__doc">{trace.document_id}</span></span>
                  <span className="recent-row__right">
                    <StatusPill tone={status}>{status === "fail" ? "Failure" : status === "warn" ? "Degraded" : "Passed"}</StatusPill>
                    <span className="recent-row__ms">{formatMs(trace.total_latency_ms)}</span>
                  </span>
                </button>
              );
            })}
          </div>
        </section>
      )}
    </div>
  );
};
