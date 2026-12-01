import React, { useEffect, useId, useRef, useState } from "react";
import {
  FilePlus2,
  KeyRound,
  Play,
  RefreshCw,
  Upload,
  X,
} from "lucide-react";
import { clearApiKey, HttpError, setApiKey } from "../api/client";
import type { DocumentType, PipelineRunRequest, RuntimeStatus } from "../api/types";
import { documentTypeLabel } from "../lib/presentation";
import { SpineMark } from "./ui";

export type NavTab = "home" | "explorer" | "dag" | "analytics" | "chat";

interface HeaderProps {
  activeTab: NavTab;
  onTabChange: (tab: NavTab) => void;
  backendOnline: boolean;
  runtime?: RuntimeStatus | null;
  onRunRequest: () => void;
  runRequest: number;
  runBusy: boolean;
  onRunDocument: (payload: PipelineRunRequest) => Promise<void>;
  isRunningDocument: boolean;
  /** Re-fetch after the key changes, so a 401 state clears without a reload. */
  onApiKeyChange: () => Promise<void>;
}

const TABS: Array<{ id: NavTab; label: string; requiresChatReviews?: boolean }> = [
  { id: "home", label: "Home" },
  { id: "explorer", label: "Runs" },
  { id: "analytics", label: "Results" },
  { id: "chat", label: "Replies", requiresChatReviews: true },
];

const SAMPLE_PRESETS: Array<{
  label: string;
  doc_id: string;
  expected_type: DocumentType;
  doc_text: string;
}> = [
  {
    label: "Invoice 2",
    doc_id: "invoice_002",
    expected_type: "invoice",
    doc_text:
      "INVOICE #INV-2026-0412\nDate: 2026-10-15\nVendor: Northwind Cloud Systems LLC\nBill To: Apex Manufacturing Corp\n\nLine Items:\n1. Enterprise Pipeline Audit License — $4,200.00\n2. Dedicated Worker Node Support — $800.00\n\nSubtotal: $5,000.00\nTax (8%): $400.00\nTotal Due: $5,400.00\nPayment Terms: Net 30 days.",
  },
  {
    label: "Invoice 1",
    doc_id: "invoice_001",
    expected_type: "invoice",
    doc_text:
      "INVOICE #INV-2026-0889\nDate: 2026-10-18\nFrom: Meridian Data Services\nTo: Horizon Logistics Ltd\n\nDescription: Quarterly data ingestion & archival tier\nSubtotal: $2,500.00\nTax: $200.00\nTotal Due: $2,700.00\nDue Date: 2026-11-18",
  },
  {
    label: "Contract",
    doc_id: "contract_001",
    expected_type: "contract",
    doc_text:
      "MASTER SERVICES AGREEMENT\nEffective Date: 2026-10-01\nBetween: Sterling Legal Partners LLP (\"Provider\") and Vanguard Biotech Inc. (\"Client\").\n\n1. Scope of Services: Provider shall deliver regulatory compliance advisory services.\n2. Term and Termination: This Agreement remains in force until 2027-10-01 unless terminated with 30 days written notice.\n3. Indemnification: Each party agrees to indemnify and hold harmless the other party from third-party claims.",
  },
  {
    label: "Report",
    doc_id: "report_001",
    expected_type: "report",
    doc_text:
      "Q3 INCIDENT & RELIABILITY REPORT\nDate: 2026-10-20\nPrepared by: Site Reliability Engineering, Helios AI\n\nExecutive Summary & Findings:\nAcross 42,000 production pipeline runs in Q3, mean latency dropped by 18% to 640ms while schema validation catches improved to 99.4%.\n\nMethodology:\nEvery span was evaluated by seven deterministic checks before release.\n\nRecommendations:\n1. Pin cross-family judge models.\n2. Enforce per-tenant token bucket limits.",
  },
];

function documentErrorMessage(error: unknown): string {
  if (error instanceof HttpError) {
    if (error.status === 401 || error.status === 403) {
      return "Check your access key and try again.";
    }
    if (error.status === 404) return "This check is no longer available. Start it again.";
    if (error.status === 413) return "This document is too large. Try a shorter one.";
    if (error.status === 429) return "Too many checks at once. Wait a moment and try again.";
  }
  return "We couldn’t check the document. Please try again.";
}

const ApiKeyForm: React.FC<{
  onSaved: () => Promise<void>;
  autoFocus?: boolean;
}> = ({ onSaved, autoFocus }) => {
  const inputId = useId();
  const hintId = useId();
  const [draft, setDraft] = useState("");
  const [saved, setSaved] = useState(false);

  return (
    <form
      className="key-form"
      onSubmit={(event) => {
        event.preventDefault();
        const trimmed = draft.trim();
        // An empty submit clears the stored key, so a wrong key can always be removed.
        if (trimmed) {
          setApiKey(trimmed);
        } else {
          clearApiKey();
        }
        setDraft("");
        setSaved(true);
        window.setTimeout(() => setSaved(false), 2000);
        void onSaved();
      }}
    >
      <label htmlFor={inputId}>Access key</label>
      <input
        id={inputId}
        className="input"
        type="password"
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        placeholder="ffk_…"
        aria-describedby={hintId}
        autoComplete="off"
        spellCheck={false}
        autoFocus={autoFocus}
      />
      <p className="hint" id={hintId}>
        Leave blank to clear the key.
      </p>
      <button className="btn btn--sm" type="submit">
        {saved ? "Saved" : draft.trim() ? "Save key" : "Clear key"}
      </button>
    </form>
  );
};

export const Header: React.FC<HeaderProps> = ({
  activeTab,
  onTabChange,
  backendOnline,
  runtime,
  onRunRequest,
  runRequest,
  runBusy,
  onRunDocument,
  isRunningDocument,
  onApiKeyChange,
}) => {
  const [keyOpen, setKeyOpen] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const seenRequest = useRef(runRequest);
  const [sample, setSample] = useState(SAMPLE_PRESETS[0].doc_id);
  const [docId, setDocId] = useState(SAMPLE_PRESETS[0].doc_id);
  const [expectedType, setExpectedType] = useState<DocumentType | "">("invoice");
  const [docText, setDocText] = useState(SAMPLE_PRESETS[0].doc_text);
  const [runError, setRunError] = useState<string | null>(null);

  const docIdInputId = useId();
  const expectedTypeInputId = useId();
  const docTextInputId = useId();
  const fileInputId = useId();

  useEffect(() => {
    if (!keyOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setKeyOpen(false);
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [keyOpen]);

  useEffect(() => {
    if (seenRequest.current === runRequest) return;
    seenRequest.current = runRequest;
    setKeyOpen(false);
    setRunError(null);
    dialog.current?.showModal();
  }, [runRequest]);

  const handleFileUpload = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setSample("");
    setExpectedType("");
    setRunError(null);
    const safeStem = file.name
      .replace(/\.[^.]+$/, "")
      .replace(/[^A-Za-z0-9_-]/g, "_")
      .slice(0, 64);
    if (safeStem) {
      setDocId(safeStem);
    }
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        setDocText(reader.result);
      }
    };
    reader.onerror = () => setRunError("Could not read the file. Try pasting the document text.");
    reader.readAsText(file);
    event.target.value = "";
  };

  const handleSubmitDocument = async (event: React.FormEvent) => {
    event.preventDefault();
    if (runBusy) return;
    setRunError(null);
    const cleanedId = (docId.trim() || "custom_doc").replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 64);
    const cleanedText = docText.trim();
    if (!cleanedId) {
      setRunError("Enter a document label using letters or numbers.");
      return;
    }
    if (!cleanedText) {
      setRunError("Add some text to check.");
      return;
    }
    try {
      await onRunDocument({
        doc_id: cleanedId,
        doc_text: cleanedText,
        expected_type: expectedType || null,
      });
      dialog.current?.close();
    } catch (err: unknown) {
      setRunError(documentErrorMessage(err));
    }
  };

  return (
    <>
      <header className="topbar">
        <button className="brand" onClick={() => onTabChange("home")} aria-label="Failure Forensics, home">
          <span className="brand__mark"><SpineMark /></span>
          <span className="brand__name">Failure Forensics</span>
        </button>
        <nav className="nav" aria-label="Main">
          {TABS.filter((tab) => !tab.requiresChatReviews || runtime?.chat_reviews_enabled).map((tab) => (
            <button
              key={tab.id}
              className="nav-item"
              onClick={() => onTabChange(tab.id)}
              aria-current={activeTab === tab.id || (activeTab === "dag" && tab.id === "explorer") ? "page" : undefined}
            >
              {tab.label}
            </button>
          ))}
        </nav>

        <div className="topbar__right">
          <span className="run-mode" role="status">
            {!backendOnline ? "Can’t load saved runs" : runtime ? runtime.dry_run ? "Using saved examples" : "Live AI" : null}
          </span>
          <button
            className="btn btn--primary btn--sm"
            onClick={onRunRequest}
            disabled={runBusy}
          >
            <FilePlus2 size={14} />
            {isRunningDocument ? "Checking…" : "Check a document"}
          </button>
          <button
            className="icon-btn"
            onClick={() => setKeyOpen((open) => !open)}
            aria-expanded={keyOpen}
            aria-label="Access key"
            title="Access key"
          >
            <KeyRound size={16} />
          </button>
          {keyOpen && (
            <>
              <div className="popover-backdrop" onClick={() => setKeyOpen(false)} aria-hidden="true" />
              <div className="popover" role="dialog" aria-label="Access key">
                <ApiKeyForm onSaved={onApiKeyChange} autoFocus />
              </div>
            </>
          )}
        </div>
      </header>

      <dialog
        ref={dialog}
        className="run-dialog"
        aria-labelledby="run-doc-title"
        onCancel={(event) => { if (isRunningDocument) event.preventDefault(); }}
      >
        <div className="panel__head">
          <div>
            <h2 className="panel__title" id="run-doc-title">
              Check a document
            </h2>
            <p className="page-sub">{runtime?.dry_run ? "Choose a sample. This demo uses saved AI replies." : "Choose a sample, paste text, or upload a text file."}</p>
          </div>
          <button
            className="icon-btn"
            onClick={() => dialog.current?.close()}
            disabled={isRunningDocument}
            aria-label="Close document form"
          >
            <X size={16} />
          </button>
        </div>

        <form className="panel__body" onSubmit={handleSubmitDocument}>
          <fieldset className="run-fields stack" disabled={isRunningDocument}>
            <div className="run-source">
              <label className="key-form">
                Document
                <select
                  className="input"
                  value={sample}
                  onChange={(event) => {
                    const preset = SAMPLE_PRESETS.find((item) => item.doc_id === event.target.value);
                    setSample(preset?.doc_id ?? "");
                    setDocId(preset?.doc_id ?? "custom_doc");
                    setExpectedType(preset?.expected_type ?? "");
                    setDocText(preset?.doc_text ?? "");
                    setRunError(null);
                  }}
                >
                  {SAMPLE_PRESETS.map((preset) => (
                    <option key={preset.doc_id} value={preset.doc_id}>{preset.label}</option>
                  ))}
                  <option value="">Custom text</option>
                </select>
              </label>
              <button
                className="btn"
                type="button"
                onClick={() => document.getElementById(fileInputId)?.click()}
              >
                <Upload size={14} /> Upload text file
              </button>
              <input
                id={fileInputId}
                type="file"
                accept=".txt,text/plain"
                hidden
                onChange={handleFileUpload}
              />
            </div>

            {sample ? (
              <button
                className="btn btn--sm run-edit"
                type="button"
                onClick={() => setSample("")}
              >
                Edit sample text
              </button>
            ) : (
              <div className="key-form">
                <label htmlFor={docTextInputId}>Text</label>
                <textarea
                  id={docTextInputId}
                  className="input textarea mono"
                  rows={6}
                  value={docText}
                  onChange={(event) => setDocText(event.target.value)}
                  placeholder="Paste document text"
                  required
                />
              </div>
            )}

            <details>
              <summary>Optional settings</summary>
              <div className="payload__grid">
                <div className="key-form">
                  <label htmlFor={docIdInputId}>Document label</label>
                  <input
                    id={docIdInputId}
                    className="input mono"
                    type="text"
                    value={docId}
                    onChange={(event) => setDocId(event.target.value)}
                    placeholder="custom_doc"
                  />
                </div>

                <div className="key-form">
                  <label htmlFor={expectedTypeInputId}>What kind of document is it?</label>
                  <select
                    id={expectedTypeInputId}
                    className="input"
                    value={expectedType}
                    onChange={(event) =>
                      setExpectedType(event.target.value as DocumentType | "")
                    }
                  >
                    <option value="">Not sure</option>
                    {(["contract", "invoice", "report", "correspondence", "mixed"] as const).map((type) => (
                      <option key={type} value={type}>{documentTypeLabel(type)}</option>
                    ))}
                  </select>
                </div>
              </div>
            </details>
          </fieldset>

          {runError ? (
            <p className="notice is-error" role="alert">
              {runError}
            </p>
          ) : null}

          <div className="panel__actions">
            <button
              type="submit"
              className="btn btn--primary"
              disabled={runBusy}
            >
              {isRunningDocument ? (
                <RefreshCw size={14} className="spin" />
              ) : (
                <Play size={13} fill="currentColor" />
              )}
              <span>{isRunningDocument ? "Checking document…" : "Check this document"}</span>
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => dialog.current?.close()}
              disabled={isRunningDocument}
            >
              Cancel
            </button>
          </div>
        </form>
      </dialog>
    </>
  );
};
