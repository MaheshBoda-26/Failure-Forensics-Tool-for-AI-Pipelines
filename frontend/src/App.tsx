import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, API_KEY_STORAGE } from "./api/client";
import type {
  AnalyticsSnapshot,
  Diagnosis,
  EvalRun,
  PipelineRunRequest,
  RuntimeStatus,
  Trace,
} from "./api/types";
import { AnalyticsView } from "./components/AnalyticsView";
import { GraphPage } from "./components/GraphPage";
import { Header, NavTab } from "./components/Header";
import { Overview } from "./components/Overview";
import { TraceExplorer } from "./components/TraceExplorer";
import { isFailedTrace } from "./lib/trace";

const HASHES: Record<NavTab, string> = {
  home: "#/overview",
  explorer: "#/traces",
  dag: "#/graph",
  analytics: "#/analytics",
};

function tabFromHash(): NavTab {
  const [segment] = window.location.hash.replace(/^#\/?/, "").split("/");
  if (segment === "traces") return "explorer";
  if (segment === "graph") return "dag";
  if (segment === "analytics") return "analytics";
  return "home";
}

export const App: React.FC = () => {
  const [session, setSession] = useState(0);
  useEffect(() => {
    const changed = (event: StorageEvent) => {
      if (event.key === null || event.key === API_KEY_STORAGE) setSession(value => value + 1);
    };
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, []);
  return <Workspace key={session} onApiKeyChange={async () => setSession(value => value + 1)} />;
};

const Workspace: React.FC<{ onApiKeyChange: () => Promise<void> }> = ({ onApiKeyChange }) => {
  const refreshSequence = useRef(0);
  const [activeTab, setActiveTabState] = useState<NavTab>(() => tabFromHash());
  const [traces, setTraces] = useState<Trace[]>([]);
  const [selectedTraceId, setSelectedTraceId] = useState<string | null>(null);
  const selectedIdRef = useRef<string | null>(null);
  const [currentDiagnosis, setCurrentDiagnosis] = useState<Diagnosis | null>(null);
  const [analytics, setAnalytics] = useState<AnalyticsSnapshot | null>(null);
  const [evalRuns, setEvalRuns] = useState<EvalRun[]>([]);
  const [runtime, setRuntime] = useState<RuntimeStatus | null>(null);
  const [backendOnline, setBackendOnline] = useState<boolean>(true);
  const [isRunningDemo, setIsRunningDemo] = useState<boolean>(false);
  const [isRunningDocument, setIsRunningDocument] = useState<boolean>(false);
  const [isRefreshing, setIsRefreshing] = useState<boolean>(false);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [traceDetailOpen, setTraceDetailOpen] = useState(false);
  const [runRequest, setRunRequest] = useState(0);
  const [runNotice, setRunNotice] = useState<{ message: string; error?: boolean } | null>(null);
  const runBusy = isRunningDemo || isRunningDocument;
  const openRunner = () => setRunRequest((value) => value + 1);

  useEffect(() => {
    selectedIdRef.current = selectedTraceId;
  }, [selectedTraceId]);

  const loadData = useCallback(async () => {
    const sequence = ++refreshSequence.current;
    setIsRefreshing(true);
    try {
      const [traceResult, analyticsResult, evalResult, runtimeResult] = await Promise.allSettled([
        api.getTraces(100),
        api.getAnalytics(),
        api.getEvalRuns(),
        api.getRuntimeStatus(),
      ]);

      if (sequence !== refreshSequence.current) return;
      const nextSelected = selectedIdRef.current;

      if (traceResult.status === "fulfilled") {
        const list = traceResult.value;
        setTraces(list);
        setBackendOnline(true);
        if (list.length === 0) {
          setSelectedTraceId(null);
        } else {
          const withSpans = list.filter((trace) => (trace.spans?.length ?? 0) > 0);
          const preferred =
            withSpans.find((trace) => isFailedTrace(trace)) ??
            withSpans[0] ??
            list[0];
          if (!nextSelected || !list.some((trace) => trace.trace_id === nextSelected)) {
            setSelectedTraceId(preferred.trace_id);
          }
        }
        setLastUpdated(new Date());
      } else {
        setBackendOnline(false);
      }

      if (analyticsResult.status === "fulfilled") {
        setAnalytics(analyticsResult.value);
      }

      if (evalResult.status === "fulfilled") {
        setEvalRuns(evalResult.value);
      }

      if (runtimeResult.status === "fulfilled") {
        setRuntime(runtimeResult.value);
      }
    } catch {
      setBackendOnline(false);
    } finally {
      if (sequence === refreshSequence.current) setIsRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    const onHash = () => {
      const [segment, id] = window.location.hash.replace(/^#\/?/, "").split("/");
      setTraceDetailOpen(segment === "traces" && !!id);
      if (segment === "traces") {
        setActiveTabState("explorer");
        if (id) {
          selectedIdRef.current = id;
          setSelectedTraceId(id);
        }
      } else if (segment === "graph") {
        setActiveTabState("dag");
      } else if (segment === "analytics") {
        setActiveTabState("analytics");
      } else {
        setActiveTabState("home");
      }
    };
    onHash();
    window.addEventListener("hashchange", onHash);
    if (!window.location.hash) {
      window.history.replaceState(null, "", HASHES.home);
    }
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    if (!selectedTraceId) {
      setCurrentDiagnosis(null);
      return;
    }
    let alive = true;
    api
      .getDiagnosis(selectedTraceId)
      .then((diagnosis) => {
        if (alive) setCurrentDiagnosis(diagnosis);
      })
      .catch(() => {
        if (alive) setCurrentDiagnosis(null);
      });
    return () => {
      alive = false;
    };
  }, [selectedTraceId, traces]);

  const setActiveTab = (tab: NavTab) => {
    setActiveTabState(tab);
    setTraceDetailOpen(false);
    if (window.location.hash !== HASHES[tab]) {
      window.location.hash = HASHES[tab];
    }
  };

  const selectedTrace = useMemo(
    () => traces.find((trace) => trace.trace_id === selectedTraceId) ?? null,
    [traces, selectedTraceId],
  );

  const selectedDiagnosis = currentDiagnosis?.trace_id === selectedTraceId ? currentDiagnosis : null;

  const selectTrace = (traceId: string) => {
    selectedIdRef.current = traceId;
    setSelectedTraceId(traceId);
    setTraceDetailOpen(true);
    const next = `#/traces/${traceId}`;
    if (window.location.hash !== next) {
      window.location.hash = next;
    }
  };

  const handleInspect = (traceId: string) => {
    setActiveTabState("explorer");
    selectTrace(traceId);
  };

  const handleRunDemo = async () => {
    try {
      setRunNotice(null);
      setIsRunningDemo(true);
      await api.runDemoPipeline();
      await loadData();
      setActiveTab("explorer");
    } catch (err: unknown) {
      setRunNotice({ message: `Batch failed. ${(err as Error).message}`, error: true });
    } finally {
      setIsRunningDemo(false);
    }
  };

  const handleRunDocument = async (payload: PipelineRunRequest) => {
    try {
      setRunNotice(null);
      setIsRunningDocument(true);
      const res = await api.runPipeline(payload);
      let resolvedTraceId = res.trace_id ?? null;
      if (!resolvedTraceId && res.status === "queued" && res.job_id) {
        for (let attempt = 0; attempt < 20; attempt += 1) {
          await new Promise((resolve) => window.setTimeout(resolve, 500));
          const job = await api.getJob(res.job_id);
          if (job.status === "failed" || job.status === "dead") {
            throw new Error(job.error || `Job ${res.job_id} ${job.status}.`);
          }
          if (job.status === "completed") {
            resolvedTraceId = job.result?.trace_id ?? null;
            break;
          }
        }
        if (!resolvedTraceId) {
          setRunNotice({ message: "Document queued. Refresh Traces to check for the result." });
        }
      }
      if (resolvedTraceId) {
        selectedIdRef.current = resolvedTraceId;
        setSelectedTraceId(resolvedTraceId);
      }
      await loadData();
      if (resolvedTraceId) {
        handleInspect(resolvedTraceId);
      } else {
        setActiveTab("explorer");
      }
    } finally {
      setIsRunningDocument(false);
    }
  };

  return (
    <div className="app">
      <Header
        activeTab={activeTab}
        onTabChange={setActiveTab}
        backendOnline={backendOnline}
        runtime={runtime}
        onRunRequest={openRunner}
        runRequest={runRequest}
        runBusy={runBusy}
        onRunDocument={handleRunDocument}
        isRunningDocument={isRunningDocument}
        onApiKeyChange={onApiKeyChange}
      />

      <main className="main">
        <div className="sheet">
          {runNotice && (
            <div className="run-notice notice" role={runNotice.error ? "alert" : "status"}>
              {runNotice.message}
              <button className="btn btn--sm" onClick={() => setRunNotice(null)}>Dismiss</button>
            </div>
          )}
          {activeTab === "home" ? (
            <Overview
              traces={traces}
              onInspect={handleInspect}
              onOpenExplorer={() => setActiveTab("explorer")}
              onRunDocument={openRunner}
              runBusy={runBusy}
              isLoading={isRefreshing}
              lastUpdated={lastUpdated}
            />
          ) : null}

          {activeTab === "explorer" ? (
            <TraceExplorer
              traces={traces}
              selectedTrace={selectedTrace}
              selectedTraceId={selectedTraceId}
              onSelect={selectTrace}
              diagnosis={selectedDiagnosis}
              onRefreshTrace={loadData}
              isLoading={isRefreshing}
              onRunDocument={openRunner}
              runBusy={runBusy}
              detailOpen={traceDetailOpen}
              onBack={() => setActiveTab("explorer")}
              onOpenGraph={() => setActiveTab("dag")}
            />
          ) : null}

          {activeTab === "dag" ? (
            <GraphPage
              trace={selectedTrace}
              diagnosis={selectedDiagnosis}
              onOpenExplorer={() => selectedTrace ? handleInspect(selectedTrace.trace_id) : setActiveTab("explorer")}
            />
          ) : null}

          {activeTab === "analytics" ? (
            <AnalyticsView
              analytics={analytics}
              evalRuns={evalRuns}
              onRefreshAnalytics={loadData}
              onRunBatch={handleRunDemo}
              runBusy={runBusy}
              isRunningBatch={isRunningDemo}
              pricesConfigured={runtime?.prices_configured}
            />
          ) : null}
        </div>
      </main>

    </div>
  );
};
