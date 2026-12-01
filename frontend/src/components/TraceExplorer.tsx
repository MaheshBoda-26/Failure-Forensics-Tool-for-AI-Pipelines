import React, { useMemo, useState } from "react";
import { GitBranch, RefreshCw, Search } from "lucide-react";
import type { Diagnosis, Trace } from "../api/types";
import { documentLabel, formatMs, isFailedTrace, relativeTime } from "../lib/trace";
import { TraceDetailView } from "./TraceDetailView";
import { Empty, StatusPill } from "./ui";

interface TraceExplorerProps {
  traces: Trace[];
  selectedTrace: Trace | null;
  selectedTraceId: string | null;
  onSelect: (traceId: string) => void;
  diagnosis: Diagnosis | null;
  onRefreshTrace: () => Promise<void>;
  isLoading: boolean;
  onRunDocument: () => void;
  runBusy: boolean;
  detailOpen: boolean;
  detailError?: string;
  onBack: () => void;
  onOpenGraph: () => void;
}

type StatusFilter = "all" | "failure" | "success";

export const TraceExplorer: React.FC<TraceExplorerProps> = ({
  traces,
  selectedTrace,
  selectedTraceId,
  onSelect,
  diagnosis,
  onRefreshTrace,
  isLoading,
  onRunDocument,
  runBusy,
  detailOpen,
  detailError,
  onBack,
  onOpenGraph,
}) => {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<StatusFilter>("all");

  const counts = useMemo(() => {
    const failures = traces.filter(isFailedTrace).length;
    return { all: traces.length, failures, passing: traces.length - failures };
  }, [traces]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return traces.filter((trace) => {
      const matchesQuery =
        needle.length === 0 ||
        trace.trace_id.toLowerCase().includes(needle) ||
        trace.document_id.toLowerCase().includes(needle) ||
        documentLabel(trace.document_id).toLowerCase().includes(needle);
      const failed = isFailedTrace(trace);
      const matchesFilter =
        filter === "all" || (filter === "failure" ? failed : !failed);
      return matchesQuery && matchesFilter;
    });
  }, [traces, query, filter]);

  return (
    <div className={`explorer${detailOpen ? " is-detail" : ""}`}>
      <div className="explorer__head">
        <div>
          <h1 className="page-title">Runs</h1>
        </div>
        <div className="page-actions">
          {!!selectedTrace?.spans?.length && (
            <button className="btn btn--sm trace-graph-button" onClick={onOpenGraph}>
              <GitBranch size={14} /> How it ran
            </button>
          )}
          <button
            className="icon-btn"
            onClick={onRefreshTrace}
            disabled={isLoading}
            aria-label="Refresh runs"
          >
            <RefreshCw size={15} className={isLoading ? "spin" : undefined} />
          </button>
        </div>
      </div>

      <div className="explorer__body">
        <div className="explorer__list">
          <div className="list-tools">
            <div className="search">
              <Search size={13} />
              <input
                className="input"
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search by document"
                aria-label="Search runs"
              />
            </div>

            <div className="tabs" role="group" aria-label="Filter runs">
              {(
                [
                  { id: "all", label: "All", count: counts.all },
                  { id: "failure", label: "Problems", count: counts.failures },
                  { id: "success", label: "No failures", count: counts.passing },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  className="tab"
                  onClick={() => setFilter(tab.id)}
                  aria-pressed={filter === tab.id}
                >
                  {tab.label}
                  <span className="tab__count">{tab.count}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="list-scroll">
            {filtered.length === 0 ? (
              <div className="panel__body">
                <Empty
                  action={
                    traces.length === 0 ? (
                      <button
                        className="btn btn--sm"
                        onClick={onRunDocument}
                        disabled={runBusy}
                      >
                        Check a document
                      </button>
                    ) : null
                  }
                >
                  {traces.length === 0
                    ? "Check a document to see it here."
                    : "No runs match your search or filters."}
                </Empty>
              </div>
            ) : (
              filtered.map((trace) => {
                const failed = isFailedTrace(trace);
                const degraded = trace.status === "degraded";
                return (
                  <button
                    className="trace-row"
                    key={trace.trace_id}
                    onClick={() => onSelect(trace.trace_id)}
                    aria-current={trace.trace_id === selectedTraceId ? "true" : undefined}
                  >
                    <span className="trace-row__top">
                      <span className="trace-row__doc">{documentLabel(trace.document_id)}</span>
                      <StatusPill tone={failed ? "fail" : degraded ? "warn" : "pass"}>
                        {failed ? "Problem found" : degraded ? "Needs attention" : "Passed"}
                      </StatusPill>
                    </span>
                    <span className="trace-row__meta">
                      <span className="trace-row__meta-left">
                        <span>{trace.spans?.length ?? 0} {trace.spans?.length === 1 ? "step" : "steps"}</span>
                        <span>{relativeTime(trace.created_at)}</span>
                      </span>
                      <span>{formatMs(trace.total_latency_ms)}</span>
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </div>

        <div className="explorer__detail">
          {selectedTrace ? (
            <TraceDetailView
              key={selectedTrace.trace_id}
              trace={selectedTrace}
              diagnosis={diagnosis}
              onRefreshTrace={onRefreshTrace}
              onBack={onBack}
            />
          ) : (
            <div className="detail">
              {detailOpen ? (
                <Empty action={<button className="btn btn--sm" onClick={onBack}>Back to runs</button>}>
                  {isLoading ? "Loading run…" : detailError ?? "Loading run…"}
                </Empty>
              ) : (
                <Empty>{isLoading ? "Loading runs…" : "Choose a run to see what happened."}</Empty>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
