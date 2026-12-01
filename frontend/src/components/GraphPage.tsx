import React from "react";
import { ArrowLeft } from "lucide-react";
import type { Diagnosis, Trace } from "../api/types";
import { documentLabel } from "../lib/trace";
import { DAGGraphView } from "./DAGGraphView";
import { TokenDiffView } from "./TokenDiffView";
import { Empty } from "./ui";

interface GraphPageProps {
  trace: Trace | null;
  diagnosis: Diagnosis | null;
  onOpenExplorer: () => void;
}

export const GraphPage: React.FC<GraphPageProps> = ({ trace, diagnosis, onOpenExplorer }) => (
  <div className="page">
    <div className="page-head">
      <div>
        <h1 className="page-title">How it ran</h1>
        {trace ? <p className="page-sub">{documentLabel(trace.document_id)}</p> : null}
      </div>
      {trace ? (
        <div className="page-actions">
          <button className="btn" onClick={onOpenExplorer}>
            <ArrowLeft size={14} /> Back to run
          </button>
        </div>
      ) : null}
    </div>

    {trace ? (
      <div className="stack">
        <DAGGraphView trace={trace} diagnosis={diagnosis} />
        <TokenDiffView trace={trace} diagnosis={diagnosis} />
      </div>
    ) : (
      <Empty
        action={
          <button className="btn btn--sm" onClick={onOpenExplorer}>
            Open runs
          </button>
        }
      >
        Choose a run to see what happened at each step.
      </Empty>
    )}
  </div>
);
