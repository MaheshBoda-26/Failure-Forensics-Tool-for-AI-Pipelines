import React, { useCallback, useEffect, useMemo, useState } from "react";

import { api, HttpError } from "../api/client";
import type { ChatAttempt, ChatCaseDetail, ChatCaseSummary } from "../api/types";
import {
  SOURCE_LABEL,
  DISPOSITION_LABEL,
  applyRedactions,
  buildAttemptRequest,
  checkReply,
  newChatId,
  summarizeFindings,
  type ChatSource,
} from "../lib/chatReview";
import { FindingsList } from "./FindingsList";
import { relativeTime } from "../lib/trace";

interface ChatReviewsViewProps {
  enabled: boolean;
  requestedCaseId: string | null;
  onOpenCase: (caseId: string) => void;
  onBack: () => void;
}

function firstLine(text: string, length = 96): string {
  const line = text.trim().split("\n")[0] ?? "";
  return line.length > length ? `${line.slice(0, length - 1)}…` : line;
}

function describeError(error: unknown): string {
  if (error instanceof HttpError && error.status === 404) {
    return "This chat review is not available. It may have been deleted, or it belongs to another workspace.";
  }
  if (error instanceof HttpError && error.status === 403) {
    return "This workspace does not allow chat reviews.";
  }
  return "Could not load chat reviews. Refresh to try again.";
}

/**
 * Saved chatbot reviews: the list, the evidence, and comparisons.
 *
 * Findings are derived here from the *saved* representation using the same
 * rule engine the extension used, so a case looks the same in both places. A
 * field the workspace redacted makes its affected checks unassessable rather
 * than re-reporting a result the stored text can no longer support.
 */
export const ChatReviewsView: React.FC<ChatReviewsViewProps> = ({
  enabled,
  requestedCaseId,
  onOpenCase,
  onBack,
}) => {
  const [cases, setCases] = useState<ChatCaseSummary[]>([]);
  const [detail, setDetail] = useState<ChatCaseDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reply, setReply] = useState("");
  const [samePrompt, setSamePrompt] = useState(true);
  const [source, setSource] = useState<ChatSource>("other");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const loadList = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setCases(await api.getChatCases(100, 0));
    } catch (caught) {
      setError(describeError(caught));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!enabled || requestedCaseId) return;
    void loadList();
  }, [enabled, requestedCaseId, loadList]);

  useEffect(() => {
    if (!enabled || !requestedCaseId) {
      setDetail(null);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setNotice(null);
    api
      .getChatCase(requestedCaseId, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setDetail(value);
      })
      .catch((caught: unknown) => {
        if (controller.signal.aborted) return;
        setDetail(null);
        setError(describeError(caught));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [enabled, requestedCaseId]);

  const reloadDetail = async (caseId: string) => {
    setDetail(await api.getChatCase(caseId));
  };

  const addAttempt = async () => {
    if (!detail || !reply.trim()) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.addChatAttempt(
        detail.case_id,
        newChatId("attempt"),
        buildAttemptRequest(reply, { samePrompt, source }),
      );
      await reloadDetail(detail.case_id);
      setReply("");
      setNotice("Comparison saved.");
    } catch (caught) {
      setError(describeError(caught));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!detail) return;
    setBusy(true);
    try {
      await api.deleteChatCase(detail.case_id);
      setDetail(null);
      // The parent clears the deep link, which re-runs the list effect.
      onBack();
    } catch (caught) {
      setError(describeError(caught));
    } finally {
      setBusy(false);
    }
  };

  const caseFindings = useMemo(() => {
    if (!detail) return [];
    return applyRedactions(
      checkReply(detail.reply, detail.rules),
      detail.rules,
      detail.redactions,
    );
  }, [detail]);

  const attemptFindings = useMemo(() => {
    if (!detail) return new Map<string, ReturnType<typeof checkReply>>();
    return new Map(
      detail.attempts.map((attempt) => [
        attempt.attempt_id,
        applyRedactions(checkReply(attempt.reply, detail.rules), detail.rules, attempt.redactions),
      ]),
    );
  }, [detail]);

  if (!enabled) {
    return (
      <section className="empty">
        <h2>Chat reviews are off</h2>
        <p>
          This workspace does not serve the chat review API. Set{" "}
          <code>CHAT_REVIEWS_ENABLED=true</code> and <code>AUTH_ENABLED=true</code> on the server to
          open cases saved from the browser extension.
        </p>
        <p className="muted">
          Local checks in the extension keep working without a workspace: nothing is uploaded until
          a case is saved.
        </p>
      </section>
    );
  }

  if (requestedCaseId) {
    return (
      <section className="reviews">
        <div className="reviews__head">
          <button className="btn btn--ghost btn--sm" onClick={onBack}>
            ← All chat reviews
          </button>
          {detail ? (
            <button className="btn btn--sm" disabled={busy} onClick={remove}>
              Delete case
            </button>
          ) : null}
        </div>

        {error ? <p className="run-notice notice" role="alert">{error}</p> : null}
        {loading && !detail ? <p className="muted">Loading…</p> : null}

        {detail ? (
          <>
            <header className="reviews__title">
              <h2>{firstLine(detail.prompt, 80)}</h2>
              <p className="muted">
                {SOURCE_LABEL[detail.source]} · {DISPOSITION_LABEL[detail.disposition]} ·{" "}
                {relativeTime(detail.created_at)} · saved from the extension
              </p>
            </header>

            <div className="review-block">
              <h3>Prompt</h3>
              <pre className="review-text">{detail.prompt}</pre>
            </div>
            <div className="review-block">
              <h3>Reply</h3>
              <pre className="review-text">{detail.reply}</pre>
            </div>
            {detail.reference ? (
              <div className="review-block">
                <h3>Reference</h3>
                <pre className="review-text">{detail.reference}</pre>
              </div>
            ) : null}
            {detail.note ? (
              <div className="review-block">
                <h3>Reviewer note</h3>
                <pre className="review-text">{detail.note}</pre>
              </div>
            ) : null}

            {detail.redactions.length ? (
              <p className="notice" role="status">
                This workspace redacted{" "}
                {detail.redactions.map((item) => item.field).join(", ")} before saving. Checks that
                depended on redacted text are shown as unassessable.
              </p>
            ) : null}

            <div className="review-block">
              <h3>Checks on the saved reply</h3>
              <FindingsList findings={caseFindings} rules={detail.rules} />
            </div>

            <div className="review-block">
              <h3>Comparisons</h3>
              {detail.attempts.length === 0 ? (
                <p className="muted">
                  No comparisons yet. Paste a revised answer to check it against the same rules.
                </p>
              ) : (
                <ul className="attempts">
                  {detail.attempts.map((attempt: ChatAttempt, index: number) => {
                    const findings = attemptFindings.get(attempt.attempt_id) ?? [];
                    const totals = summarizeFindings(findings);
                    return (
                      <li key={attempt.attempt_id} className="attempt">
                        <div className="reviews__row">
                          <h4>Reply {index + 2}</h4>
                          <span className="muted">
                            {SOURCE_LABEL[attempt.source]} · {totals.pass}/{findings.length} pass ·{" "}
                            {relativeTime(attempt.created_at)}
                          </span>
                        </div>
                        <pre className="review-text">{attempt.reply}</pre>
                        <FindingsList findings={findings} rules={detail.rules} />
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>

            <div className="review-block">
              <h3>Check another reply</h3>
              <label className="field">
                <span>Reply</span>
                <textarea
                  className="textarea"
                  rows={5}
                  value={reply}
                  onChange={(event) => setReply(event.target.value)}
                />
              </label>
              <div className="reviews__row">
                <label className="check">
                  <input
                    type="checkbox"
                    checked={samePrompt}
                    onChange={(event) => setSamePrompt(event.target.checked)}
                  />
                  <span>Same prompt</span>
                </label>
                <label className="field field--inline">
                  <span>Reply from</span>
                  <select value={source} onChange={(event) => setSource(event.target.value as ChatSource)}>
                    <option value="chatgpt">ChatGPT</option>
                    <option value="gemini">Gemini</option>
                    <option value="other">Other</option>
                  </select>
                </label>
                <button
                  className="btn btn--primary btn--sm"
                  disabled={busy || !reply.trim()}
                  onClick={addAttempt}
                >
                  Add comparison
                </button>
              </div>
              {notice ? <p className="notice" role="status">{notice}</p> : null}
            </div>
          </>
        ) : null}
      </section>
    );
  }

  return (
    <section className="reviews">
      <div className="reviews__head">
        <div>
          <h2>Chat reviews</h2>
          <p className="muted">
            Cases saved from the browser extension. Checks describe the saved reply; they are not a
            pipeline trace and have no root-cause step.
          </p>
        </div>
        <button className="btn btn--sm" onClick={() => void loadList()} disabled={loading}>
          Refresh
        </button>
      </div>

      {error ? <p className="run-notice notice" role="alert">{error}</p> : null}
      {loading && cases.length === 0 ? <p className="muted">Loading…</p> : null}

      {!loading && cases.length === 0 && !error ? (
        <div className="empty">
          <h3>No saved chat reviews yet</h3>
          <p>
            Open the extension's side panel next to a chatbot, paste a prompt and reply, and save
            the reviewed case to this workspace.
          </p>
        </div>
      ) : null}

      {cases.length ? (
        <ul className="review-list">
          {cases.map((item) => (
            <li key={item.case_id}>
              <button className="review-row" onClick={() => onOpenCase(item.case_id)}>
                <span className="review-row__prompt">{item.prompt_excerpt}</span>
                <span className="review-row__meta">
                  {SOURCE_LABEL[item.source]} · {DISPOSITION_LABEL[item.disposition]} ·{" "}
                  {item.rule_count} rule{item.rule_count === 1 ? "" : "s"} ·{" "}
                  {relativeTime(item.created_at)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
};
