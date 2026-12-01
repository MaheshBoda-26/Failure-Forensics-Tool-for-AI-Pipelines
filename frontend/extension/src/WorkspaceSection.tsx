import React, { useEffect, useState } from "react";

import {
  DISPOSITION_LABEL,
  buildCaseRequest,
  type ChatCaseDraft,
} from "../../src/lib/chatReview";
import {
  WorkspaceError,
  chatCaseLink,
  fetchRuntime,
  normalizeWorkspaceOrigin,
  probeWorkspace,
  putChatCase,
  type RuntimeCapabilities,
} from "../../src/lib/chatWorkspace";
import { SourceCheckSection } from "./SourceCheckSection";
import { hasOriginPermission, removeOriginPermission, requestOriginPermission } from "./permissions";
import {
  clearCredential,
  loadCredential,
  loadOrigin,
  saveCredential,
  saveOrigin,
} from "./storage";

interface Connection {
  origin: string;
  apiKey: string;
}

interface WorkspaceSectionProps {
  draft: ChatCaseDraft;
  canSave: boolean;
  attempts: number;
  onStartNewCase: () => void;
}

function describeError(error: unknown): string {
  if (error instanceof WorkspaceError) return error.message;
  if (error instanceof TypeError) {
    return "Could not reach that address. Check the URL, the server, and that Chrome allowed access.";
  }
  return error instanceof Error ? error.message : "Something went wrong.";
}

/**
 * Connect to a private workspace and save the reviewed case.
 *
 * Nothing leaves the panel until the user has seen the destination and the
 * fields being sent. Local checking keeps working when this section is
 * unavailable — permission denied, server down, feature off, or key rejected.
 */
export function WorkspaceSection({ draft, canSave, attempts, onStartNewCase }: WorkspaceSectionProps) {
  const [originInput, setOriginInput] = useState("");
  const [keyInput, setKeyInput] = useState("");
  const [connection, setConnection] = useState<Connection | null>(null);
  const [runtime, setRuntime] = useState<RuntimeCapabilities | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [savedLink, setSavedLink] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    (async () => {
      const storedOrigin = await loadOrigin();
      if (!alive || !storedOrigin) return;
      setOriginInput(storedOrigin);
      const storedKey = await loadCredential(storedOrigin);
      if (!alive || !storedKey) return;
      if (!(await hasOriginPermission(storedOrigin))) return;
      setConnection({ origin: storedOrigin, apiKey: storedKey });
      try {
        const capabilities = await fetchRuntime({ origin: storedOrigin, apiKey: storedKey });
        if (alive) setRuntime(capabilities);
      } catch {
        if (alive) setMessage("Reconnect to save: the stored session ended.");
      }
    })().catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  const connect = async () => {
    setError(null);
    setMessage(null);
    const normalized = normalizeWorkspaceOrigin(originInput);
    if (!normalized.ok) {
      setError(normalized.error);
      return;
    }
    const origin = normalized.origin;
    if (!keyInput.trim()) {
      setError("Enter the workspace key for this address.");
      return;
    }
    setBusy(true);
    try {
      const granted = await requestOriginPermission(origin);
      if (!granted) {
        setError("Chrome did not grant access to that address. Local checks still work.");
        return;
      }
      await probeWorkspace({ origin });
      const capabilities = await fetchRuntime({ origin, apiKey: keyInput.trim() });
      if (!capabilities.chat_reviews_enabled && !capabilities.source_checks_enabled) {
        setError(
          "That workspace has chat reviews turned off, and source checks are unavailable. Local checks still work.",
        );
        return;
      }
      await saveCredential(origin, keyInput.trim());
      await saveOrigin(origin);
      setConnection({ origin, apiKey: keyInput.trim() });
      setRuntime(capabilities);
      setKeyInput("");
      setSavedLink(null);
      setMessage("Connected. Saving sends only what the confirmation lists.");
    } catch (caught) {
      setError(describeError(caught));
    } finally {
      setBusy(false);
    }
  };

  const disconnect = async () => {
    const previous = connection?.origin;
    setConfirming(false);
    setSavedLink(null);
    setRuntime(null);
    setConnection(null);
    await clearCredential();
    if (previous) await removeOriginPermission(previous);
    setMessage("Disconnected. The key was removed from this browser session.");
  };

  const save = async () => {
    if (!connection) return;
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await putChatCase(
        { origin: connection.origin, apiKey: connection.apiKey },
        draft.caseId,
        buildCaseRequest(draft),
      );
      setSavedLink(chatCaseLink(connection.origin, draft.caseId));
      setConfirming(false);
      setMessage("Saved. The workspace now holds this case under your tenant.");
    } catch (caught) {
      setError(describeError(caught));
    } finally {
      setBusy(false);
    }
  };

  const startNewCase = () => {
    onStartNewCase();
    setSavedLink(null);
    setMessage("This draft now has a new case ID, so saving it creates a second case.");
  };

  return (
    <section className="section section--workspace">
      <div className="section__row">
        <h3>Workspace</h3>
        {connection ? (
          <span className="badge badge--pass">Connected</span>
        ) : (
          <span className="badge badge--unassessable">Local only</span>
        )}
      </div>
      <p className="muted">
        Optional. Local checks need no account. Connect a private Failure Forensics workspace to
        keep a reviewed case and reopen it in the web app.
      </p>

      {connection ? (
        <div className="workspace">
          <p className="workspace__origin">{connection.origin}</p>
          <p className="muted">
            {runtime?.pii_redaction_enabled
              ? "This workspace redacts sensitive values before storing them."
              : "This workspace stores the text as entered; its own policy still applies."}
          </p>

          {savedLink ? (
            <div className="workspace__saved">
              <p>Saved case:</p>
              <a href={savedLink} target="_blank" rel="noreferrer">
                Open in workspace
              </a>
              <button type="button" className="btn btn--ghost btn--sm" onClick={startNewCase}>
                Start a new case from this draft
              </button>
            </div>
          ) : null}

          {confirming ? (
            <div className="confirm" role="dialog" aria-label="Confirm save">
              <h4>Send this case to {connection.origin}?</h4>
              <ul>
                <li>Prompt and reply</li>
                {draft.reference.trim() ? <li>Reference excerpt</li> : null}
                <li>
                  {draft.rules.length} rule{draft.rules.length === 1 ? "" : "s"}
                </li>
                <li>Your judgement: {draft.disposition ? DISPOSITION_LABEL[draft.disposition] : "none"}</li>
                {draft.note.trim() ? <li>Note</li> : null}
                {attempts > 0 ? <li>{attempts} comparison(s) stay in this panel</li> : null}
              </ul>
              <p className="muted">
                The key stays in this browser session and is never written into a link.
              </p>
              <div className="section__actions">
                <button type="button" className="btn btn--sm" disabled={busy} onClick={save}>
                  Save to workspace
                </button>
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  onClick={() => setConfirming(false)}
                >
                  Cancel
                </button>
              </div>
            </div>
          ) : (
            <div className="section__actions">
              <button
                type="button"
                className="btn btn--sm"
                disabled={!canSave || busy || runtime?.chat_reviews_enabled !== true}
                onClick={() => setConfirming(true)}
              >
                Review and save
              </button>
              <button type="button" className="btn btn--ghost btn--sm" onClick={disconnect}>
                Disconnect
              </button>
            </div>
          )}
          {!canSave ? <p className="muted">Fix the items above before saving.</p> : null}
        </div>
      ) : (
        <div className="workspace">
          <label className="field">
            <span>Workspace address</span>
            <input
              type="url"
              value={originInput}
              placeholder="https://forensics.example.com"
              onChange={(event) => setOriginInput(event.target.value)}
            />
          </label>
          <label className="field">
            <span>Workspace key</span>
            <input
              type="password"
              value={keyInput}
              autoComplete="off"
              placeholder="ffk_…"
              onChange={(event) => setKeyInput(event.target.value)}
            />
          </label>
          <div className="section__actions">
            <button type="button" className="btn btn--sm" disabled={busy} onClick={connect}>
              {busy ? "Connecting…" : "Connect"}
            </button>
          </div>
          <p className="muted">
            Chrome asks for access to that one address. The key is kept for this browser session
            only.
          </p>
        </div>
      )}

      {message ? (
        <p className="notice" role="status">
          {message}
        </p>
      ) : null}
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      {connection && runtime?.source_checks_enabled ? (
        <SourceCheckSection
          key={JSON.stringify([connection.origin, draft.caseId, draft.prompt, draft.reply])}
          connection={connection}
          text={{ prompt: draft.prompt, reply: draft.reply }}
        />
      ) : null}
    </section>
  );
}
