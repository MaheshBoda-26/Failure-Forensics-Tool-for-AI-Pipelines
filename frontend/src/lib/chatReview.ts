/**
 * Deterministic checks for a chatbot reply the user brought in themselves.
 *
 * This module is the single rule engine. The Chrome side panel and the web app
 * both import it, so a case saved from the panel and the same case reopened in
 * the browser produce identical findings — the server stores evidence, not
 * verdicts.
 *
 * What it can say is bounded by the evidence: a copied reply has no system
 * prompt, no tool calls, no model routing and no timing. Every finding here
 * describes the visible text against a rule the user declared. Factual accuracy
 * and unreferenced claims stay unassessed, and nothing in this file calls a
 * model.
 */

/** Version of the stored case shape, mirrored by the API. */
export const CHAT_REVIEW_SCHEMA_VERSION = 1;
/** Version of the rule semantics below. */
export const CHAT_RULE_ENGINE_VERSION = 1;
/** 64 KiB of UTF-8 per pasted field. */
export const CHAT_FIELD_MAX_BYTES = 64 * 1024;
/** Ten rules per case. */
export const CHAT_MAX_RULES = 10;
/** Total UTF-8 payload for one case or attempt. */
export const CHAT_REQUEST_MAX_BYTES = 256 * 1024;
/** Free-text reviewer note. */
export const CHAT_NOTE_MAX_CHARS = 2000;

export type ChatRuleType = "required_text" | "valid_json" | "required_json_key";
export type ChatSource = "chatgpt" | "gemini" | "other";
export type ChatDisposition = "mistaken" | "accepted" | "uncertain";
export type FindingStatus = "pass" | "fail" | "unassessable";

export interface ChatRule {
  rule_id: string;
  type: ChatRuleType;
  value: string;
}

export interface ChatRedaction {
  field: string;
  entity_types: string[];
}

export interface Finding {
  ruleId: string;
  type: ChatRuleType;
  status: FindingStatus;
  /** One sentence a reviewer can act on. */
  explanation: string;
  /** The matching line or value, when there is one to show. */
  evidence?: string;
  /** 1-based line in the reply, when the evidence has a position. */
  line?: number;
}

export interface ChatCaseDraft {
  caseId: string;
  source: ChatSource;
  prompt: string;
  reply: string;
  reference: string;
  rules: ChatRule[];
  disposition: ChatDisposition | null;
  note: string;
}

export interface ChatCaseRequest {
  schema_version: number;
  rule_engine_version: number;
  source: ChatSource;
  prompt: string;
  reply: string;
  reference: string | null;
  rules: ChatRule[];
  disposition: ChatDisposition;
  note: string | null;
}

export interface ChatAttemptRequest {
  reply: string;
  prompt: string | null;
  same_prompt: boolean;
  source: ChatSource;
}

export const RULE_LABEL: Record<ChatRuleType, string> = {
  required_text: "Contains text",
  valid_json: "Is valid JSON",
  required_json_key: "Has top-level key",
};

export const SOURCE_LABEL: Record<ChatSource, string> = {
  chatgpt: "ChatGPT",
  gemini: "Gemini",
  other: "Other",
};

export const DISPOSITION_LABEL: Record<ChatDisposition, string> = {
  mistaken: "Mistaken answer",
  accepted: "Acceptable answer",
  uncertain: "Uncertain",
};

/** UTF-8 byte length, which is what the server stores and bounds. */
export function utf8Bytes(text: string): number {
  return new TextEncoder().encode(text).length;
}

function lineAt(text: string, index: number): number {
  return text.slice(0, Math.max(0, index)).split("\n").length;
}

function excerpt(text: string, index: number, length: number): string {
  const line = lineAt(text, index);
  const raw = text.split("\n")[line - 1] ?? "";
  const trimmed = raw.trim();
  return trimmed.length > 120 ? `${trimmed.slice(0, 117)}…` : trimmed;
}

type JsonParseResult =
  | { ok: true; value: unknown }
  | { ok: false; message: string; line?: number };

/**
 * Parse the whole trimmed reply as JSON.
 *
 * "Whole reply" is deliberate: surrounding prose or a Markdown fence is a
 * parse failure with a readable explanation, not something the checker silently
 * strips. A user who pastes a fenced block sees why, and can paste the object.
 */
export function parseReplyJson(reply: string): JsonParseResult {
  const text = reply.trim();
  try {
    return { ok: true, value: JSON.parse(text) as unknown };
  } catch (error) {
    const message = error instanceof Error ? error.message : "Not valid JSON";
    const position = /position (\d+)/.exec(message);
    return {
      ok: false,
      message,
      line: position ? lineAt(text, Number(position[1])) : undefined,
    };
  }
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function describeJson(value: unknown): string {
  if (Array.isArray(value)) {
    return `Valid JSON: an array of ${value.length} item${value.length === 1 ? "" : "s"}.`;
  }
  if (isPlainObject(value)) {
    const keys = Object.keys(value);
    const shown = keys.slice(0, 5).join(", ");
    return `Valid JSON: an object with ${keys.length} key${keys.length === 1 ? "" : "s"}${
      shown ? ` (${shown}${keys.length > 5 ? ", …" : ""})` : ""
    }.`;
  }
  return `Valid JSON: a ${value === null ? "null" : typeof value} value.`;
}

function checkRequiredText(reply: string, rule: ChatRule): Finding {
  const literal = rule.value;
  const index = reply.indexOf(literal);
  if (index < 0) {
    return {
      ruleId: rule.rule_id,
      type: rule.type,
      status: "fail",
      explanation: `The reply does not contain "${literal}" (matching is case-sensitive).`,
    };
  }
  return {
    ruleId: rule.rule_id,
    type: rule.type,
    status: "pass",
    explanation: `The reply contains "${literal}".`,
    evidence: excerpt(reply, index, literal.length),
    line: lineAt(reply, index),
  };
}

function checkValidJson(reply: string, rule: ChatRule): Finding {
  const parsed = parseReplyJson(reply);
  if (!parsed.ok) {
    return {
      ruleId: rule.rule_id,
      type: rule.type,
      status: "fail",
      explanation: "The whole reply is not valid JSON. Surrounding prose or a Markdown fence counts as invalid.",
      evidence: parsed.message,
      line: parsed.line,
    };
  }
  return {
    ruleId: rule.rule_id,
    type: rule.type,
    status: "pass",
    explanation: describeJson(parsed.value),
  };
}

function checkRequiredJsonKey(reply: string, rule: ChatRule): Finding {
  const parsed = parseReplyJson(reply);
  if (!parsed.ok) {
    // Distinct from a missing key: the reply cannot be read as JSON at all, so
    // this rule is unassessable rather than failed.
    return {
      ruleId: rule.rule_id,
      type: rule.type,
      status: "unassessable",
      explanation: `Cannot check for "${rule.value}" because the reply is not valid JSON.`,
      evidence: parsed.message,
      line: parsed.line,
    };
  }
  if (!isPlainObject(parsed.value)) {
    return {
      ruleId: rule.rule_id,
      type: rule.type,
      status: "fail",
      explanation: `The top level is ${Array.isArray(parsed.value) ? "a JSON array" : "not a JSON object"}, so it has no top-level key "${rule.value}".`,
    };
  }
  if (!Object.prototype.hasOwnProperty.call(parsed.value, rule.value)) {
    const keys = Object.keys(parsed.value);
    return {
      ruleId: rule.rule_id,
      type: rule.type,
      status: "fail",
      explanation: `The reply has no top-level key "${rule.value}"${keys.length ? ` (it has: ${keys.slice(0, 5).join(", ")})` : ""}.`,
    };
  }
  const value = parsed.value[rule.value];
  return {
    ruleId: rule.rule_id,
    type: rule.type,
    status: "pass",
    explanation: `The reply has a top-level key "${rule.value}".`,
    evidence: `${rule.value}: ${JSON.stringify(value)?.slice(0, 80) ?? "undefined"}`,
  };
}

/** Evaluate one rule against a reply. Pure: same input, same finding. */
export function checkRule(reply: string, rule: ChatRule): Finding {
  switch (rule.type) {
    case "required_text":
      return checkRequiredText(reply, rule);
    case "valid_json":
      return checkValidJson(reply, rule);
    case "required_json_key":
      return checkRequiredJsonKey(reply, rule);
  }
}

/** Evaluate every rule, in the order the user declared them. */
export function checkReply(reply: string, rules: ChatRule[]): Finding[] {
  return rules.map((rule) => checkRule(reply, rule));
}

export function summarizeFindings(findings: Finding[]): {
  pass: number;
  fail: number;
  unassessable: number;
} {
  return findings.reduce(
    (totals, finding) => {
      totals[finding.status] += 1;
      return totals;
    },
    { pass: 0, fail: 0, unassessable: 0 },
  );
}

/**
 * Keep checks the saved evidence can no longer support unassessable.
 *
 * Redaction rewrites the stored reply, so re-deriving findings from it would
 * report a failure the original text never had. A redacted reply makes every
 * check unassessable; a redacted rule value affects only that rule.
 */
export function applyRedactions(
  findings: Finding[],
  rules: ChatRule[],
  redactions: ChatRedaction[],
): Finding[] {
  const fields = new Set(redactions.map((item) => item.field));
  const replyRedacted = fields.has("reply");
  return findings.map((finding, index) => {
    const rule = rules[index];
    const ruleRedacted = rule ? fields.has(`rules[${index}].value`) : false;
    if (!replyRedacted && !ruleRedacted) return finding;
    return {
      ...finding,
      status: "unassessable",
      explanation: replyRedacted
        ? "The saved reply was redacted, so this check cannot be evaluated from the saved evidence."
        : "This rule's value was redacted, so it cannot be evaluated from the saved evidence.",
      evidence: undefined,
      line: undefined,
    };
  });
}

/** Rule IDs whose status changed between two runs of the same rules. */
export function changedRuleIds(previous: Finding[], next: Finding[]): string[] {
  const before = new Map(previous.map((finding) => [finding.ruleId, finding.status]));
  return next
    .filter((finding) => before.get(finding.ruleId) !== finding.status)
    .map((finding) => finding.ruleId);
}

/**
 * Validate a draft before it is checked or saved.
 *
 * Returns every problem at once so the panel can show them together and keep
 * the draft editable. The same bounds are enforced by the API, so a draft that
 * passes here is never rejected by the server for size or shape.
 */
export function validateCaseDraft(draft: ChatCaseDraft): string[] {
  const errors: string[] = [];
  if (!draft.prompt.trim()) errors.push("Add the prompt you sent.");
  if (!draft.reply.trim()) errors.push("Add the reply you received.");
  if (utf8Bytes(draft.prompt) > CHAT_FIELD_MAX_BYTES) {
    errors.push(`The prompt is larger than ${CHAT_FIELD_MAX_BYTES / 1024} KiB.`);
  }
  if (utf8Bytes(draft.reply) > CHAT_FIELD_MAX_BYTES) {
    errors.push(`The reply is larger than ${CHAT_FIELD_MAX_BYTES / 1024} KiB.`);
  }
  if (utf8Bytes(draft.reference) > CHAT_FIELD_MAX_BYTES) {
    errors.push(`The reference is larger than ${CHAT_FIELD_MAX_BYTES / 1024} KiB.`);
  }
  if (draft.note.length > CHAT_NOTE_MAX_CHARS) {
    errors.push(`The note is longer than ${CHAT_NOTE_MAX_CHARS} characters.`);
  }
  if (!draft.disposition) errors.push("Record whether you think the answer is mistaken.");
  if (draft.rules.length > CHAT_MAX_RULES) {
    errors.push(`A case can hold at most ${CHAT_MAX_RULES} rules.`);
  }
  const seen = new Set<string>();
  for (const rule of draft.rules) {
    if (!rule.rule_id.trim()) {
      errors.push("Each rule needs an ID.");
    } else if (seen.has(rule.rule_id)) {
      errors.push(`Two rules share the ID "${rule.rule_id}".`);
    }
    seen.add(rule.rule_id);
    if (rule.type === "valid_json") {
      if (rule.value.trim()) errors.push("A JSON rule takes no value.");
    } else if (!rule.value.trim()) {
      errors.push(`The "${RULE_LABEL[rule.type]}" rule needs a value.`);
    }
  }
  const total =
    utf8Bytes(draft.prompt) +
    utf8Bytes(draft.reply) +
    utf8Bytes(draft.reference) +
    utf8Bytes(draft.note) +
    draft.rules.reduce((sum, rule) => sum + utf8Bytes(rule.value), 0);
  if (total > CHAT_REQUEST_MAX_BYTES) {
    errors.push(`The case is larger than ${CHAT_REQUEST_MAX_BYTES / 1024} KiB in total.`);
  }
  return errors;
}

/** The exact body `PUT /chat/cases/{id}` expects. */
export function buildCaseRequest(draft: ChatCaseDraft): ChatCaseRequest {
  if (!draft.disposition) throw new Error("A disposition is required");
  return {
    schema_version: CHAT_REVIEW_SCHEMA_VERSION,
    rule_engine_version: CHAT_RULE_ENGINE_VERSION,
    source: draft.source,
    prompt: draft.prompt,
    reply: draft.reply,
    reference: draft.reference.trim() ? draft.reference : null,
    rules: draft.rules.map((rule) => ({ ...rule })),
    disposition: draft.disposition,
    note: draft.note.trim() ? draft.note : null,
  };
}

/** The exact body `PUT /chat/cases/{id}/attempts/{id}` expects. */
export function buildAttemptRequest(
  reply: string,
  options: { prompt?: string; samePrompt: boolean; source: ChatSource },
): ChatAttemptRequest {
  return {
    reply,
    prompt: options.samePrompt ? null : options.prompt?.trim() ? options.prompt.trim() : null,
    same_prompt: options.samePrompt,
    source: options.source,
  };
}

/** A fresh, URL-safe identifier for a case or attempt. */
export function newChatId(prefix = "chat"): string {
  const random =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID().replace(/-/g, "")
      : `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
  return `${prefix}-${random.slice(0, 32)}`;
}

/**
 * Synthetic invoice example: one rule passes (valid JSON), one fails (the
 * amount is under `amount`, not `total`). Copying the fixed reply into the same
 * case makes both pass, which is the whole point of the panel.
 */
export const SAMPLE_INVOICE_DRAFT: ChatCaseDraft = {
  caseId: "sample-invoice",
  source: "chatgpt",
  prompt: "Return the invoice as JSON with keys total and currency.",
  reply: '{"invoice_id": "INV-1042", "amount": 480.0, "currency": "USD"}',
  reference: "Total due: $480.00",
  rules: [
    { rule_id: "valid-json", type: "valid_json", value: "" },
    { rule_id: "has-total", type: "required_json_key", value: "total" },
  ],
  disposition: "mistaken",
  note: "The amount is under `amount`, not `total`.",
};

/** A reply that satisfies both sample rules. */
export const SAMPLE_INVOICE_FIXED_REPLY = '{"total": 480.0, "currency": "USD"}';

/** An empty draft for a real chatbot exchange. */
export function emptyDraft(caseId = newChatId()): ChatCaseDraft {
  return {
    caseId,
    source: "chatgpt",
    prompt: "",
    reply: "",
    reference: "",
    rules: [{ rule_id: "valid-json", type: "valid_json", value: "" }],
    disposition: null,
    note: "",
  };
}
