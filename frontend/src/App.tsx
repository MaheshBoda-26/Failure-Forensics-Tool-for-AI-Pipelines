import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, API_KEY_STORAGE, HttpError } from "./api/client";
import type {
  AnalyticsSnapshot,
  Diagnosis,
  EvalRun,
  PipelineRunRequest,
  RuntimeStatus,
  Trace,
} from "./api/types";
import { AnalyticsView } from "./components/AnalyticsView";
import { ChatReviewsView } from "./components/ChatReviewsView";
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
  chat: "#/chat",
};

function tabFromHash(): NavTab {
  const [segment] = window.location.hash.replace(/^#\/?/, "").split("/");
  if (segment === "traces") return "explorer";
  if (segment === "graph") return "dag";
  if (segment === "analytics") return "analytics";
  if (segment === "chat") return "chat";
  return "home";
}

function decodeTraceId(id: string): string {
  try {
    return decodeURIComponent(id);
  } catch {
    return id;
  }
}

function isTransientPollError(error: unknown): boolean {
  return error instanceof TypeError || (
    error instanceof HttpError && (error.status === 408 || error.status === 429 || error.status >= 500)
  );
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
  const [requestedTraceId, setRequestedTraceId] = useState<string | null>(null);
  const [requestedChatCaseId, setRequestedChatCaseId] = useState<string | null>(null);
  const [directTrace, setDirectTrace] = useState<{
    id: string;
    trace: Trace | null;
    error?: string;
  } | null>(null);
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
      if (traceResult.status === "fulfilled") {
        setTraces(traceResult.value);
        setBackendOnline(true);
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
        setRequestedTraceId(id ? decodeTraceId(id) : null);
      } else if (segment === "graph") {
        setActiveTabState("dag");
      } else if (segment === "analytics") {
        setActiveTabState("analytics");
      } else if (segment === "chat") {
        setActiveTabState("chat");
        setRequestedChatCaseId(id ? decodeTraceId(id) : null);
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

  const listedTrace = useMemo(() => {
    if (requestedTraceId) return traces.find((trace) => trace.trace_id === requestedTraceId) ?? null;
    const withSpans = traces.filter((trace) => (trace.spans?.length ?? 0) > 0);
    return withSpans.find(isFailedTrace) ?? withSpans[0] ?? traces[0] ?? null;
  }, [requestedTraceId, traces]);

  useEffect(() => {
    if (!requestedTraceId || listedTrace || isRefreshing) return;
    const controller = new AbortController();
    api.getTrace(requestedTraceId, controller.signal)
      .then((trace) => {
        if (!controller.signal.aborted) setDirectTrace({ id: requestedTraceId, trace });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setDirectTrace({
          id: requestedTraceId,
          trace: null,
          error: error instanceof HttpError && error.status === 404
            ? "Run not found."
            : "Could not open this run. Refresh to try again.",
        });
      });
    return () => controller.abort();
  }, [requestedTraceId, listedTrace, isRefreshing]);

  const matchingLookup = directTrace?.id === requestedTraceId ? directTrace : null;
  const selectedTrace = listedTrace ?? matchingLookup?.trace ?? null;
  const selectedTraceId = selectedTrace?.trace_id ?? null;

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
    if (tab === "explorer") setRequestedTraceId(null);
    if (tab === "chat") setRequestedChatCaseId(null);
    if (window.location.hash !== HASHES[tab]) {
      window.location.hash = HASHES[tab];
    }
  };

  const selectedDiagnosis = currentDiagnosis?.trace_id === selectedTraceId ? currentDiagnosis : null;

  const selectTrace = (traceId: string) => {
    setRequestedTraceId(traceId);
    setTraceDetailOpen(true);
    const next = `#/traces/${encodeURIComponent(traceId)}`;
    if (window.location.hash !== next) {
      window.location.hash = next;
    }
  };

  const openChatCase = (caseId: string) => {
    setRequestedChatCaseId(caseId);
    setActiveTabState("chat");
    const next = `#/chat/cases/${encodeURIComponent(caseId)}`;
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
    } catch {
      setRunNotice({ message: "Could not check the sample documents. Please try again.", error: true });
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
          const job = await api.getJob(res.job_id).catch((error: unknown) => {
            if (isTransientPollError(error)) return null;
            throw error;
          });
          if (!job) continue;
          if (job.status === "failed" || job.status === "dead") {
            throw new Error("Document check failed");
          }
          if (job.status === "completed") {
            resolvedTraceId = job.result?.trace_id ?? null;
            break;
          }
        }
        if (!resolvedTraceId) {
          setRunNotice({ message: "Your document is still being checked. Refresh Runs to see the result." });
        }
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
              detailError={matchingLookup?.error}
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

          {activeTab === "chat" ? (
            <ChatReviewsView
              enabled={!!runtime?.chat_reviews_enabled}
              requestedCaseId={requestedChatCaseId}
              onOpenCase={openChatCase}
              onBack={() => setActiveTab("chat")}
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
