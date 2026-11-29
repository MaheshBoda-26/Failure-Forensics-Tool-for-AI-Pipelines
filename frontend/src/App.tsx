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
import { X } from "lucide-react";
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
  const [openSignal, setOpenSignal] = useState(0);
  const [shortcutHelpOpen, setShortcutHelpOpen] = useState(false);
  const keyBufferRef = useRef<string>("");
  const keyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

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
      if (segment === "traces") {
        setActiveTabState("explorer");
        if (id) {
          selectedIdRef.current = id;
          setSelectedTraceId(id);
          setOpenSignal((value) => value + 1);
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
    const next = `#/traces/${traceId}`;
    if (window.location.hash !== next) {
      window.history.replaceState(null, "", next);
    }
  };

  const handleInspect = (traceId: string) => {
    setOpenSignal((value) => value + 1);
    setActiveTabState("explorer");
    selectTrace(traceId);
  };

  const handleRunDemo = async () => {
    try {
      setIsRunningDemo(true);
      await api.runDemoPipeline();
      await loadData();
      setActiveTab("explorer");
    } catch (err: unknown) {
      alert(`Demo run error: ${(err as Error).message}`);
    } finally {
      setIsRunningDemo(false);
    }
  };

  const handleRunDocument = async (payload: PipelineRunRequest) => {
    try {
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
          alert(`Job ${res.job_id} was submitted. Refresh the trace list to check for the result.`);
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

  // Keyboard shortcuts:
  //   g o  → overview,  g t  → traces,  g a  → analytics
  //   /    → (no search component yet; opens help)
  //   ?    → help dialog
  //   Escape → close help dialog
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // Only handle shortcuts when not typing into an input.
      if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement) {
        return;
      }

      if (event.key === "Escape") {
        setShortcutHelpOpen(false);
        return;
      }

      if (event.key === "?") {
        event.preventDefault();
        setShortcutHelpOpen(true);
        return;
      }

      if (event.key === "/") {
        event.preventDefault();
        setShortcutHelpOpen(true);
        return;
      }

      if (event.key === "g") {
        keyBufferRef.current = "g";
        keyTimerRef.current = window.setTimeout(() => {
          keyBufferRef.current = "";
        }, 800);
        return;
      }

      if (keyBufferRef.current === "g") {
        window.clearTimeout(keyTimerRef.current ?? undefined);
        keyBufferRef.current = "";
        if (event.key === "o") {
          event.preventDefault();
          setActiveTab("home");
        } else if (event.key === "t") {
          event.preventDefault();
          setActiveTab("explorer");
        } else if (event.key === "a") {
          event.preventDefault();
          setActiveTab("analytics");
        }
      }
    };

    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setActiveTab]);

  return (
    <div className="app">
      <Header
        activeTab={activeTab}
        onTabChange={setActiveTab}
        backendOnline={backendOnline}
        runtime={runtime}
        onRunDemo={handleRunDemo}
        isRunningDemo={isRunningDemo}
        onRunDocument={handleRunDocument}
        isRunningDocument={isRunningDocument}
        onApiKeyChange={onApiKeyChange}
        lastUpdated={lastUpdated}
      />

      <main className="main">
        <div className="sheet">
          {activeTab === "home" ? (
            <Overview
              traces={traces}
              analytics={analytics}
              evalRuns={evalRuns}
              onInspect={handleInspect}
              onOpenExplorer={() => setActiveTab("explorer")}
              onRunDemo={handleRunDemo}
              isRunningDemo={isRunningDemo}
              isRefreshing={isRefreshing}
              lastUpdated={lastUpdated}
              onRefresh={loadData}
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
              onRunDemo={handleRunDemo}
              isRunningDemo={isRunningDemo}
              openSignal={openSignal}
            />
          ) : null}

          {activeTab === "dag" ? (
            <GraphPage
              trace={selectedTrace}
              diagnosis={selectedDiagnosis}
              onOpenExplorer={() => setActiveTab("explorer")}
            />
          ) : null}

          {activeTab === "analytics" ? (
            <AnalyticsView
              analytics={analytics}
              evalRuns={evalRuns}
              onRefreshAnalytics={loadData}
            />
          ) : null}
        </div>
      </main>

      {shortcutHelpOpen ? (
        <div
          className="menu-sheet"
          role="dialog"
          aria-modal="true"
          aria-label="Keyboard shortcuts"
          onClick={() => setShortcutHelpOpen(false)}
        >
          <div className="menu-sheet__head">
            <h2 className="panel__title">Keyboard shortcuts</h2>
            <button
              className="icon-btn"
              onClick={() => setShortcutHelpOpen(false)}
              aria-label="Close help"
            >
              <X size={18} />
            </button>
          </div>
          <div className="menu-sheet__foot">
            <table className="table table--scores">
              <thead>
                <tr>
                  <th scope="col">Key</th>
                  <th scope="col">Action</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td><code>g o</code></td>
                  <td>Go to overview</td>
                </tr>
                <tr>
                  <td><code>g t</code></td>
                  <td>Go to traces</td>
                </tr>
                <tr>
                  <td><code>g a</code></td>
                  <td>Go to analytics</td>
                </tr>
                <tr>
                  <td><code>/</code></td>
                  <td>Open help (search not yet implemented)</td>
                </tr>
                <tr>
                  <td><code>?</code></td>
                  <td>Open help dialog</td>
                </tr>
                <tr>
                  <td><code>Escape</code></td>
                  <td>Close dialogs / help</td>
                </tr>
              </tbody>
            </table>
            <p className="faint" style={{ marginTop: 12 }}>
              Shortcuts work app-wide when not typing into an input.
            </p>
          </div>
        </div>
      ) : null}

    </div>
  );
};
