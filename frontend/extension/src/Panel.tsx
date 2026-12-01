import React, { useCallback, useEffect, useMemo, useState } from "react";

import {
  CHAT_NOTE_MAX_CHARS,
  DISPOSITION_LABEL,
  SAMPLE_INVOICE_DRAFT,
  SAMPLE_INVOICE_FIXED_REPLY,
  SOURCE_LABEL,
  changedRuleIds,
  checkReply,
  emptyDraft,
  newChatId,
  summarizeFindings,
  validateCaseDraft,
  type ChatCaseDraft,
  type ChatDisposition,
  type ChatSource,
  type Finding,
} from "../../src/lib/chatReview";
import { FindingsList } from "../../src/components/FindingsList";
import { RulesEditor } from "./RulesEditor";
import { WorkspaceSection } from "./WorkspaceSection";
import { loadPreferences, savePreferences } from "./storage";

interface Attempt {
  attemptId: string;
  reply: string;
  findings: Finding[];
}

const SOURCES: ChatSource[] = ["chatgpt", "gemini", "other"];
const DISPOSITIONS: ChatDisposition[] = ["mistaken", "accepted", "uncertain"];

export function Panel() {
  const [draft, setDraft] = useState<ChatCaseDraft>(() => emptyDraft());
  const [attemptReply, setAttemptReply] = useState("");
  const [attempts, setAttempts] = useState<Attempt[]>([]);
  const [attemptNotice, setAttemptNotice] = useState<string | null>(null);
  const [preferencesLoaded, setPreferencesLoaded] = useState(false);

  useEffect(() => {
    let alive = true;
    loadPreferences()
      .then((preferences) => {
        if (!alive) return;
        setDraft((current) => ({ ...current, source: preferences.source }));
        setPreferencesLoaded(true);
      })
      .catch(() => setPreferencesLoaded(true));
    return () => {
      alive = false;
    };
  }, []);

  const errors = useMemo(() => validateCaseDraft(draft), [draft]);
  const findings = useMemo(
    () => (draft.reply.trim() ? checkReply(draft.reply, draft.rules) : []),
    [draft.reply, draft.rules],
  );
  const totals = summarizeFindings(findings);
  const canSave = errors.length === 0;

  const update = (patch: Partial<ChatCaseDraft>) => setDraft((current) => ({ ...current, ...patch }));

  const changeSource = (source: ChatSource) => {
    update({ source });
    if (preferencesLoaded) void savePreferences({ source, samePrompt: true });
  };

  const loadExample = () => {
    setDraft({ ...SAMPLE_INVOICE_DRAFT, caseId: newChatId("sample") });
    setAttempts([]);
    setAttemptNotice(null);
  };

  const resetDraft = () => {
    setDraft(emptyDraft());
    setAttemptReply("");
    setAttempts([]);
    setAttemptNotice(null);
  };

  const addAttempt = useCallback(() => {
    if (!draft.rules.length || !attemptReply.trim()) return;
    const nextFindings = checkReply(attemptReply, draft.rules);
    const previous = findings;
    const changed = changedRuleIds(previous, nextFindings);
    setAttempts((current) => [
      ...current,
      { attemptId: newChatId("attempt"), reply: attemptReply, findings: nextFindings },
    ]);
    setAttemptNotice(
      changed.length
        ? `Changed: ${changed.join(", ")}.`
        : "No rule result changed against the original reply.",
    );
    setAttemptReply("");
  }, [attemptReply, draft.rules, findings]);

  const startNewCase = () => {
    setDraft((current) => ({ ...current, caseId: newChatId() }));
  };

  const useFixedExample = () => {
    setAttemptReply(SAMPLE_INVOICE_FIXED_REPLY);
    setAttemptNotice(null);
  };

  return (
    <div className="panel">
      <header className="panel__header">
        <div>
          <h1>Reply check</h1>
          <p className="muted">
            Paste a prompt and the reply you got. Checks run here, in this panel.
          </p>
        </div>
      </header>

      <p className="draft-warning" role="note">
        Drafts live only in this panel. Closing it clears them — save a reviewed case to keep it.
      </p>

      <section className="section">
        <div className="section__row">
          <label className="field field--inline">
            <span>Reply from</span>
            <select
              value={draft.source}
              onChange={(event) => changeSource(event.target.value as ChatSource)}
            >
              {SOURCES.map((source) => (
                <option key={source} value={source}>
                  {SOURCE_LABEL[source]}
                </option>
              ))}
            </select>
          </label>
          <div className="section__actions">
            <button type="button" className="btn btn--sm" onClick={loadExample}>
              Load invoice example
            </button>
            <button type="button" className="btn btn--ghost btn--sm" onClick={resetDraft}>
              Clear
            </button>
          </div>
        </div>

        <label className="field">
          <span>Prompt you sent</span>
          <textarea
            rows={3}
            value={draft.prompt}
            onChange={(event) => update({ prompt: event.target.value })}
            placeholder="Ask the chatbot something, then copy the prompt here."
          />
        </label>

        <label className="field">
          <span>Reply you received</span>
          <textarea
            rows={7}
            value={draft.reply}
            onChange={(event) => update({ reply: event.target.value })}
            placeholder="Paste the answer exactly as the chatbot showed it."
          />
        </label>

        <details className="field field--details">
          <summary>Add a reference (optional)</summary>
          <p className="muted">
            A line from the source document, or what you expected. It supports your judgement and
            is stored with the case.
          </p>
          <textarea
            rows={3}
            value={draft.reference}
            onChange={(event) => update({ reference: event.target.value })}
          />
        </details>
      </section>

      <section className="section">
        <RulesEditor rules={draft.rules} onChange={(rules) => update({ rules })} />
      </section>

      <section className="section">
        <div className="section__row">
          <h3>Checks</h3>
          {findings.length ? (
            <span className="muted">
              {totals.pass} pass · {totals.fail} fail · {totals.unassessable} cannot check
            </span>
          ) : null}
        </div>
        <FindingsList findings={findings} rules={draft.rules} />
      </section>

      <section className="section">
        <h3>Your review</h3>
        <p className="muted">
          A passing check only means the reply met the rule you wrote. It does not make the answer
          correct.
        </p>
        <div className="choices" role="radiogroup" aria-label="Your judgement">
          {DISPOSITIONS.map((disposition) => (
            <label key={disposition} className="choice">
              <input
                type="radio"
                name="disposition"
                checked={draft.disposition === disposition}
                onChange={() => update({ disposition })}
              />
              <span>{DISPOSITION_LABEL[disposition]}</span>
            </label>
          ))}
        </div>
        <label className="field">
          <span>Note (optional)</span>
          <textarea
            rows={2}
            maxLength={CHAT_NOTE_MAX_CHARS}
            value={draft.note}
            onChange={(event) => update({ note: event.target.value })}
            placeholder="What is wrong, or why the answer is acceptable."
          />
        </label>
      </section>

      <section className="section">
        <h3>Try another reply</h3>
        <p className="muted">
          Keep the same rules and check a revised answer — from this chatbot or another one.
        </p>
        <label className="field">
          <span>Another reply</span>
          <textarea
            rows={5}
            value={attemptReply}
            onChange={(event) => setAttemptReply(event.target.value)}
            placeholder="Paste the next answer here."
          />
        </label>
        <div className="section__actions">
          <button
            type="button"
            className="btn btn--sm"
            disabled={!attemptReply.trim() || draft.rules.length === 0}
            onClick={addAttempt}
          >
            Check this reply
          </button>
          {draft.caseId.startsWith("sample") ? (
            <button type="button" className="btn btn--ghost btn--sm" onClick={useFixedExample}>
              Use the fixed invoice
            </button>
          ) : null}
        </div>
        {attemptNotice ? (
          <p className="notice" role="status">
            {attemptNotice}
          </p>
        ) : null}
        {attempts.length ? (
          <ul className="attempts">
            {attempts.map((attempt, index) => (
              <li key={attempt.attemptId} className="attempt">
                <div className="section__row">
                  <h4>Reply {index + 2}</h4>
                  <span className="muted">
                    {summarizeFindings(attempt.findings).pass}/{attempt.findings.length} pass
                  </span>
                </div>
                <pre className="evidence evidence--reply">{attempt.reply}</pre>
                <FindingsList findings={attempt.findings} rules={draft.rules} />
              </li>
            ))}
          </ul>
        ) : null}
      </section>

      {errors.length ? (
        <section className="section section--errors" aria-live="polite">
          <h3>Before you can save</h3>
          <ul>
            {errors.map((error) => (
              <li key={error}>{error}</li>
            ))}
          </ul>
        </section>
      ) : null}

      <WorkspaceSection
        draft={draft}
        canSave={canSave}
        attempts={attempts.length}
        onStartNewCase={startNewCase}
      />
    </div>
  );
}
