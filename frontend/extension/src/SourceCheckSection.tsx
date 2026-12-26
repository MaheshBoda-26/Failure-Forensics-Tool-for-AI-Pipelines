import React, { useEffect, useRef, useState } from "react";

import {
  deleteSourceCheck,
  previewSourceCheck,
  runSourceCheck,
  saveSourceCheck,
  type SourcePreview,
  type SourceReport,
  type SourceText,
  type WorkspaceRequest,
} from "../../src/lib/chatWorkspace";

const LABELS: Record<string, string> = {
  supported: "Supported",
  contradicted: "Contradicted",
  outdated: "Outdated",
  sources_disagree: "Sources disagree",
  insufficient_evidence: "Insufficient evidence",
  not_checkable: "Not checkable",
  not_checked: "Not checked",
  answered: "Answered",
  partially_answered: "Partially answered",
  off_topic: "Off-topic",
  unclear: "Unclear",
};
const PRIORITY = ["contradicted", "outdated", "sources_disagree", "insufficient_evidence",
  "not_checked", "supported", "not_checkable"];

function publisherLink(value: string): string | undefined {
  try {
    const url = new URL(value);
    if (["https://www.python.org", "https://earthquake.usgs.gov"].includes(url.origin)) {
      return url.href;
    }
  } catch {
    return undefined;
  }
}

function time(value: string): string {
  return new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "long" });
}

function localTimestamp(value: string): string | undefined {
  if (!value) return undefined;
  const offset = -new Date(value).getTimezoneOffset();
  const absolute = Math.abs(offset);
  const hours = String(Math.floor(absolute / 60)).padStart(2, "0");
  const minutes = String(absolute % 60).padStart(2, "0");
  return `${value}${offset < 0 ? "-" : "+"}${hours}:${minutes}`;
}

function saveReport(report: SourceReport) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], {
    type: "application/json",
  }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `source-check-${report.check_id}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function Report({
  report,
  savedExpiry,
  busy,
  onSave,
  onDelete,
}: {
  report: SourceReport;
  savedExpiry?: string | null;
  busy: boolean;
  onSave: (report: SourceReport) => void;
  onDelete: (checkId: string) => void;
}) {
  const byId = new Map(report.evidence.map((item) => [item.id, item]));
  const order = [...report.claims].sort(
    (a, b) => PRIORITY.indexOf(a.verdict) - PRIORITY.indexOf(b.verdict),
  );
  return (
    <div className="source-report">
      <p><strong>Question coverage · {LABELS[report.relevance.verdict]}</strong></p>
      <ul>
        {report.relevance.requirements.map((requirement, index) => (
          <li key={index}>
            {requirement.text} · {requirement.answer_span ? "Addressed" : "No matching answer found"}
          </li>
        ))}
      </ul>
      <p className="muted">Checked {time(report.checked_at)}. As of {time(report.requested_as_of)}.</p>
      <p className="muted">
        {PRIORITY.map((verdict) => {
          const count = order.filter((claim) => claim.verdict === verdict).length;
          return count ? `${count} ${LABELS[verdict].toLowerCase()}` : "";
        }).filter(Boolean).join(" · ")}
      </p>
      {report.omitted_segments ? (
        <p>{report.omitted_segments} additional reply segments were outside the processing limit.</p>
      ) : null}
      {report.original_citation_detected ? (
        <p className="muted">Original reply links require separate citation review.</p>
      ) : null}
      {order.map((claim) => (
        <article className="attempt" key={claim.id}>
          <strong>{LABELS[claim.verdict] ?? claim.verdict}</strong>
          <p className="source-claim">{claim.text}</p>
          <p className="muted">{claim.reason}</p>
          {claim.evidence_ids.map((id) => {
            const source = byId.get(id);
            if (!source) return null;
            const href = publisherLink(source.url);
            return (
              <div className="source-evidence" key={id}>
                {href ? <a href={href} target="_blank" rel="noopener noreferrer">{source.title}</a> : source.title}
                <p>{source.publisher} · {source.locator}</p>
                <p><strong>{source.value}</strong>{source.measurement_type ? ` · ${source.measurement_type}` : ""}</p>
                <p className="muted">
                  {source.source_date ? `Released ${source.source_date}. ` : ""}
                  {source.effective_at ? `Event ${time(source.effective_at)}. ` : ""}
                  {source.published_at ? `Updated ${time(source.published_at)}. ` : ""}
                  Retrieved {time(source.retrieved_at)}.
                </p>
              </div>
            );
          })}
        </article>
      ))}
      <div className="row">
        <button type="button" className="btn btn--ghost btn--sm" onClick={() => saveReport(report)}>
          Download report
        </button>
        {savedExpiry === undefined ? (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            disabled={busy}
            onClick={() => onSave(report)}
          >
            Save to workspace
          </button>
        ) : (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            disabled={busy}
            onClick={() => onDelete(report.check_id)}
          >
            Delete saved report
          </button>
        )}
      </div>
      {savedExpiry !== undefined ? (
        <p className="muted">
          {savedExpiry ? `Saved in workspace until ${time(savedExpiry)}.` : "Saved in workspace."}
        </p>
      ) : null}
    </div>
  );
}

export function SourceCheckSection({ connection, text }: { connection: WorkspaceRequest; text: SourceText }) {
  const [preview, setPreview] = useState<SourcePreview | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [asOf, setAsOf] = useState("");
  const [original, setOriginal] = useState("");
  const [reports, setReports] = useState<SourceReport[]>([]);
  const [savedReports, setSavedReports] = useState<Record<string, string | null>>({});
  const [busyLabel, setBusyLabel] = useState("");
  const busy = Boolean(busyLabel);
  const [error, setError] = useState("");
  const [review, setReview] = useState(false);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  async function request<T>(
    label: string,
    send: (options: WorkspaceRequest) => Promise<T>,
    receive: (result: T) => void,
  ) {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    setBusyLabel(label);
    setError("");
    try {
      const result = await send({ ...connection, signal: controller.signal });
      if (!controller.signal.aborted) receive(result);
    } catch (caught) {
      if (!controller.signal.aborted) {
        setError(caught instanceof TypeError ? "The workspace could not be reached." :
          caught instanceof Error ? caught.message : "Source check failed.");
      }
    } finally {
      if (!controller.signal.aborted) setBusyLabel("");
    }
  }

  const supported = preview?.claims.filter((claim) => !["unsupported", "not_checkable"].includes(claim.kind)) ?? [];
  const isReady = Boolean(text.prompt.trim() && text.reply.trim());
  return (
    <section className="section">
      <h3>Check against sources</h3>
      <p className="muted">Pilot coverage includes Python releases and USGS earthquake magnitudes by event ID.</p>
      {!review ? (
        <button type="button" className="btn btn--sm" disabled={!isReady} onClick={() => setReview(true)}>
          Review what will be sent
        </button>
      ) : (
        <div className="workspace">
          <p>
            Your pasted prompt and reply go to <strong>{connection.origin}</strong>. The workspace
            parses the text and sends only release or event lookups to official publishers.
          </p>
          <details>
            <summary>See the prompt and reply being sent</summary>
            <pre className="evidence source-claim">{text.prompt}</pre>
            <pre className="evidence source-claim">{text.reply}</pre>
          </details>
          {preview ? (
            <>
              {supported.length ? <fieldset className="source-claims">
                <legend>Select up to five claims</legend>
                {supported.map((claim) => (
                  <label className="choice source-claim" key={claim.id}>
                    <input type="checkbox" checked={selected.includes(claim.id)}
                      disabled={busy || (selected.length >= 5 && !selected.includes(claim.id))}
                      onChange={(event) => setSelected(event.target.checked
                        ? [...selected, claim.id] : selected.filter((id) => id !== claim.id))} />
                    <span>{claim.text}</span>
                  </label>
                ))}
              </fieldset> : <p role="status">No claims matched the pilot. You can edit the pasted reply and preview it again.</p>}
              {preview.claims.length > supported.length || preview.omitted_segments ? (
                <p className="muted">
                  {preview.claims.length - supported.length + preview.omitted_segments} reply segments are outside pilot coverage or the processing limit.
                </p>
              ) : null}
              {supported.length ? <>
                <p className="muted">Times use your device’s time zone. Python release records give calendar dates. Leave the check time blank to check now.</p>
                <label className="field">
                  <span>Check as of (optional)</span>
                  <input type="datetime-local" value={asOf} onChange={(event) => setAsOf(event.target.value)} />
                </label>
                <label className="field">
                  <span>Original answer time (optional)</span>
                  <input type="datetime-local" value={original} onChange={(event) => setOriginal(event.target.value)} />
                </label>
                <button type="button" className="btn btn--sm" disabled={busy || !selected.length}
                  onClick={() => void request("Checking…", (options) => runSourceCheck(options, {
                    ...text,
                    requested_as_of: localTimestamp(asOf),
                    original_answer_at: localTimestamp(original),
                    selected_claim_ids: selected,
                  }), (report) => setReports((earlier) => [report, ...earlier].slice(0, 5)))}>
                  {reports.length ? "Recheck selected claims" : "Check selected claims"}
                </button>
              </> : (
                <button type="button" className="btn btn--sm" disabled={busy}
                  onClick={() => void request("Checking…", (options) => runSourceCheck(options, {
                    ...text, selected_claim_ids: [],
                  }), (report) => setReports([report]))}>
                  Show coverage report
                </button>
              )}
            </>
          ) : (
            <button type="button" className="btn btn--sm" disabled={busy} onClick={() => void request(
              "Finding claims…",
              (options) => previewSourceCheck(options, text),
              (result) => {
                setPreview(result);
                setSelected(result.claims.filter((claim) =>
                  !["unsupported", "not_checkable"].includes(claim.kind)).slice(0, 5).map((claim) => claim.id));
              },
            )}>Send to workspace and find claims</button>
          )}
        </div>
      )}
      {busy ? <p role="status">{busyLabel}</p> : null}
      {error ? <p className="notice notice--error" role="alert">{error}</p> : null}
      {reports.map((report, index) => {
        const savedExpiry = Object.prototype.hasOwnProperty.call(savedReports, report.check_id)
          ? savedReports[report.check_id]
          : undefined;
        const view = (
          <Report
            report={report}
            savedExpiry={savedExpiry}
            busy={busy}
            onSave={(target) => void request(
              "Saving report…",
              (options) => saveSourceCheck(options, target),
              (record) => setSavedReports((prev) => ({
                ...prev,
                [record.check_id]: record.expires_at,
              })),
            )}
            onDelete={(checkId) => void request(
              "Deleting report…",
              (options) => deleteSourceCheck(options, checkId),
              () => setSavedReports((prev) => {
                const next = { ...prev };
                delete next[checkId];
                return next;
              }),
            )}
          />
        );
        return index === 0 ? <React.Fragment key={report.check_id}>{view}</React.Fragment> : (
          <details key={report.check_id}>
            <summary>Earlier check · {time(report.checked_at)}</summary>
            {view}
          </details>
        );
      })}
    </section>
  );
}
