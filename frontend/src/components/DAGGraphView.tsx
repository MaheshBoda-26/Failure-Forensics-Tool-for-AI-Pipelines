import React, { useEffect, useMemo, useState } from "react";
import { ChevronRight, Maximize2, ZoomIn, ZoomOut } from "lucide-react";
import type { Diagnosis, StepScore, Trace } from "../api/types";
import { STEP_BLURB, formatMs, stepIndex, stepLabel } from "../lib/trace";
import { Empty, StatusPill } from "./ui";

interface DAGGraphViewProps {
  trace: Trace;
  diagnosis: Diagnosis | null;
}

export const DAGGraphView: React.FC<DAGGraphViewProps> = ({ trace, diagnosis }) => {
  const [selectedNode, setSelectedNode] = useState<string>("intake");
  const [zoom, setZoom] = useState(1);

  const effectiveRootStep = (
    diagnosis?.override_step || diagnosis?.root_cause_step || trace.root_cause_step
  )?.toLowerCase();

  const nodes = useMemo(() => {
    if (!trace.spans || trace.spans.length === 0) return [];

    const scores = new Map<string, StepScore>();
    diagnosis?.step_scores?.forEach((score) => scores.set(score.step_name.toLowerCase(), score));

    return [...trace.spans]
      .sort((a, b) => stepIndex(a.step_name) - stepIndex(b.step_name))
      .map((span, index) => {
        const stepId = span.step_name.toLowerCase();
        const score = scores.get(stepId);
        const spanFailed = span.status === "failure";
        const isFailed = spanFailed || (score ? !score.local_pass : false);
        const isAffected = !isFailed && !!score && score.local_pass && !score.global_pass;
        const isRoot = effectiveRootStep === stepId;
        const totalChecks = score ? Object.keys(score.deterministic_checks).length : 0;
        const passedChecks = score
          ? Object.values(score.deterministic_checks).filter(Boolean).length
          : 0;
        const failedChecks = totalChecks - passedChecks;

        return {
          id: stepId,
          step: `Step ${index + 1}`,
          name: stepLabel(stepId),
          desc: STEP_BLURB[stepId],
          duration: formatMs(span.latency_ms),
          status: isFailed || isRoot ? "Failed" : isAffected ? "Affected" : "Finished",
          tone: isFailed || isRoot ? ("fail" as const) : isAffected ? ("warn" as const) : ("pass" as const),
          checks:
            totalChecks > 0
              ? isFailed
                ? `${failedChecks}/${totalChecks} checks failed`
                : `${passedChecks}/${totalChecks} checks passed`
              : spanFailed
                ? "Stopped with an error"
                : "No checks recorded",
          note:
            isRoot
              ? "The problem started at this step."
              : isAffected
                ? "An earlier problem may have affected this step."
                : null,
        };
      });
  }, [trace, diagnosis, effectiveRootStep]);

  useEffect(() => {
    const preferred = nodes.find((node) => node.id === effectiveRootStep)?.id ?? nodes[0]?.id;
    if (preferred) setSelectedNode(preferred);
  }, [trace.trace_id, effectiveRootStep, nodes]);

  const selected = nodes.find((node) => node.id === selectedNode);
  const failingIndex = nodes.findIndex((node) => node.id === effectiveRootStep);

  return (
    <section className="panel">
      <div className="panel__head">
        <div>
          <h2 className="panel__title">Steps in order</h2>
        </div>
        <div className="page-actions">
          <button
            className="icon-btn"
            onClick={() => setZoom((value) => Math.max(0.7, value - 0.1))}
            aria-label="Zoom out"
          >
            <ZoomOut size={14} />
          </button>
          <span className="faint num" style={{ fontSize: 12 }}>
            {Math.round(zoom * 100)}%
          </span>
          <button
            className="icon-btn"
            onClick={() => setZoom((value) => Math.min(1.4, value + 0.1))}
            aria-label="Zoom in"
          >
            <ZoomIn size={14} />
          </button>
          <button className="btn btn--sm" onClick={() => setZoom(1)}>
            <Maximize2 size={12} /> Reset size
          </button>
        </div>
      </div>

      <div className="dag-canvas">
        {nodes.length === 0 ? (
          <Empty>No steps were recorded for this run.</Empty>
        ) : (
          <div className="dag-nodes" style={{ transform: `scale(${zoom})` }}>
            {nodes.map((node, index) => {
              const isFailed = node.status === "Failed";
              const isAffected = node.status === "Affected";
              const isSelected = selectedNode === node.id;
              const linkFails = failingIndex !== -1 && index === failingIndex - 1;
              const linkDownstream = failingIndex !== -1 && index >= failingIndex;

              return (
                <React.Fragment key={node.id}>
                  <button
                    className={`dag-node${isSelected ? " is-selected" : ""}${
                      isFailed ? " is-fail" : ""
                    }${isAffected ? " is-tainted" : ""}`}
                    onClick={() => setSelectedNode(node.id)}
                    aria-pressed={isSelected}
                  >
                    <span className="dag-node__head">
                      <span className="dag-node__stage">{node.step}</span>
                      <StatusPill tone={node.tone}>{node.status}</StatusPill>
                    </span>
                    <span className="dag-node__name">{node.name}</span>
                    {node.desc ? <span className="dag-node__desc">{node.desc}</span> : null}
                    <span className="dag-node__meta">{node.duration}</span>
                  </button>

                  {index < nodes.length - 1 ? (
                    <span
                      className={`dag-link${linkFails ? " is-fail" : ""}${
                        linkDownstream ? " is-downstream" : ""
                      }`}
                      aria-hidden="true"
                    >
                      <span className="dag-link__line" />
                      <ChevronRight size={14} />
                    </span>
                  ) : null}
                </React.Fragment>
              );
            })}
          </div>
        )}
      </div>

      {selected ? (
        <div className="dag-inspect">
          <span className="dag-inspect__name">{selected.name}</span>
          <span className="dag-inspect__facts">{selected.checks}</span>
          {selected.note ? <span className="dag-inspect__note">{selected.note}</span> : null}
        </div>
      ) : null}
    </section>
  );
};
