/**
 * Connection and API helpers for a private Failure Forensics workspace.
 *
 * The browser extension cannot rely on the web app's relative URLs or its
 * `localStorage` key, so it needs its own client. Two rules keep it safe:
 *
 * 1. The origin is normalized once, shown to the user, and then used verbatim.
 *    Every request path is a fixed string appended to that origin, so a
 *    malicious or mistyped origin cannot redirect a request elsewhere.
 * 2. Requests are sent with `redirect: "error"`. Chrome's host permission can
 *    span ports, so application code — not the browser — decides which exact
 *    origin receives a credential.
 */

/** A workspace request that failed, with the HTTP status when there was one. */
export class WorkspaceError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "WorkspaceError";
  }
}

export type OriginResult =
  | { ok: true; origin: string }
  | { ok: false; error: string };

function isLoopback(hostname: string): boolean {
  return hostname === "localhost" || hostname === "127.0.0.1" || hostname === "[::1]";
}

/**
 * Normalize what the user typed into an exact origin, or explain why not.
 *
 * Credentials, query strings, fragments and paths are rejected rather than
 * stripped: silently dropping part of a URL is how a user ends up sending a key
 * to a host they did not intend.
 */
export function normalizeWorkspaceOrigin(input: string): OriginResult {
  const trimmed = input.trim();
  if (!trimmed) return { ok: false, error: "Enter the workspace URL." };

  let url: URL;
  try {
    url = new URL(trimmed);
  } catch {
    return {
      ok: false,
      error: "Enter a full URL, for example https://forensics.example.com.",
    };
  }

  if (url.username || url.password) {
    return { ok: false, error: "Remove the credentials from the URL; the workspace key is entered separately." };
  }
  if (url.search || url.hash) {
    return { ok: false, error: "Remove the query string and fragment from the URL." };
  }
  const path = url.pathname.replace(/\/+$/, "");
  if (path) {
    return { ok: false, error: "Use the workspace root, with no path." };
  }
  if (url.protocol !== "https:" && !(url.protocol === "http:" && isLoopback(url.hostname))) {
    return {
      ok: false,
      error: "Use https://, or http:// on localhost while developing.",
    };
  }
  return { ok: true, origin: url.origin };
}

/** The optional host pattern requested for one origin, e.g. `https://host:8443/*`. */
export function workspaceHostPattern(origin: string): string {
  return `${origin}/*`;
}

export interface RuntimeCapabilities {
  status: string;
  auth_enabled: boolean;
  chat_reviews_enabled: boolean;
  source_checks_enabled?: boolean;
  pii_redaction_enabled: boolean;
  dry_run: boolean;
  pipeline_version: string;
}

export interface WorkspaceRequest {
  origin: string;
  apiKey?: string | null;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
}

async function requestJson<T>(options: WorkspaceRequest, path: string, init: RequestInit = {}): Promise<T> {
  const doFetch = options.fetchImpl ?? fetch;
  const headers = new Headers(init.headers);
  if (options.apiKey) headers.set("Authorization", `Bearer ${options.apiKey}`);
  if (init.body) headers.set("Content-Type", "application/json");

  const response = await doFetch(`${options.origin}${path}`, {
    ...init,
    headers,
    // A redirect to another host would carry the bearer token with it.
    redirect: "error",
    cache: "no-store",
    signal: options.signal,
  });

  if (response.status === 401) {
    throw new WorkspaceError(401, "The workspace rejected this key. Check it, or mint a new one.");
  }
  if (response.status === 403) {
    throw new WorkspaceError(403, await readDetail(response, "This key is not allowed to do that."));
  }
  if (response.status === 404) {
    throw new WorkspaceError(404, await readDetail(response, "Not found on this workspace."));
  }
  if (response.status === 409) {
    throw new WorkspaceError(
      409,
      "A case with this ID already holds different content. Start a new case instead of overwriting it.",
    );
  }
  if (!response.ok) {
    throw new WorkspaceError(response.status, await readDetail(response, `Workspace error ${response.status}.`));
  }
  return (await response.json()) as T;
}

async function readDetail(response: Response, fallback: string): Promise<string> {
  try {
    const text = await response.text();
    const parsed = JSON.parse(text) as { detail?: unknown };
    return typeof parsed.detail === "string" ? parsed.detail : fallback;
  } catch {
    return fallback;
  }
}

/** Probe the fixed health route. Sent without credentials by design. */
export async function probeWorkspace(options: WorkspaceRequest): Promise<void> {
  const payload = await requestJson<{ status?: string }>({ ...options, apiKey: null }, "/health");
  if (payload.status !== "ok") {
    throw new WorkspaceError(0, "That address answered, but it is not a Failure Forensics workspace.");
  }
}

/** Read the authenticated capabilities the panel needs before offering Save. */
export function fetchRuntime(options: WorkspaceRequest): Promise<RuntimeCapabilities> {
  return requestJson<RuntimeCapabilities>(options, "/runtime");
}

export function listChatCases(
  options: WorkspaceRequest,
  params: { limit?: number; offset?: number } = {},
): Promise<unknown[]> {
  const search = new URLSearchParams();
  search.set("limit", String(params.limit ?? 50));
  search.set("offset", String(params.offset ?? 0));
  return requestJson<unknown[]>(options, `/chat/cases?${search.toString()}`);
}

export function getChatCase(options: WorkspaceRequest, caseId: string): Promise<unknown> {
  return requestJson<unknown>(options, `/chat/cases/${encodeURIComponent(caseId)}`);
}

export function putChatCase(
  options: WorkspaceRequest,
  caseId: string,
  body: unknown,
): Promise<unknown> {
  return requestJson<unknown>(options, `/chat/cases/${encodeURIComponent(caseId)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function putChatAttempt(
  options: WorkspaceRequest,
  caseId: string,
  attemptId: string,
  body: unknown,
): Promise<unknown> {
  return requestJson<unknown>(
    options,
    `/chat/cases/${encodeURIComponent(caseId)}/attempts/${encodeURIComponent(attemptId)}`,
    { method: "PUT", body: JSON.stringify(body) },
  );
}

export function deleteChatCase(options: WorkspaceRequest, caseId: string): Promise<unknown> {
  return requestJson<unknown>(options, `/chat/cases/${encodeURIComponent(caseId)}`, {
    method: "DELETE",
  });
}

/** The deep link the web app serves for a saved case. */
export function chatCaseLink(origin: string, caseId: string): string {
  return `${origin}/#/chat/cases/${encodeURIComponent(caseId)}`;
}

export interface SourceClaim {
  id: string;
  text: string;
  start: number;
  end: number;
  kind: string;
}

export interface SourcePreview {
  claims: SourceClaim[];
  relevance: {
    verdict: string;
    requirements: { text: string; answer_span: string | null }[];
  };
  omitted_segments: number;
  original_citation_detected: boolean;
}

export interface SourceReport extends Omit<SourcePreview, "claims"> {
  check_id: string;
  policy_version: string;
  checked_at: string;
  requested_as_of: string;
  original_answer_at: string | null;
  claims: (SourceClaim & { verdict: string; reason: string; evidence_ids: string[] })[];
  evidence: {
    id: string;
    url: string;
    title: string;
    publisher: string;
    locator: string;
    value: string;
    source_date: string | null;
    published_at: string | null;
    effective_at: string | null;
    retrieved_at: string;
    revision: string | null;
    measurement_type: string | null;
  }[];
}

export interface SourceText {
  prompt: string;
  reply: string;
}

export function previewSourceCheck(options: WorkspaceRequest, body: SourceText) {
  return requestJson<SourcePreview>(options, "/source-checks/preview", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function runSourceCheck(
  options: WorkspaceRequest,
  body: SourceText & {
    requested_as_of?: string;
    original_answer_at?: string;
    selected_claim_ids: string[];
  },
) {
  return requestJson<SourceReport>(options, "/source-checks", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export interface SourceCheckRecord {
  check_id: string;
  tenant_id: string;
  case_id: string | null;
  policy_version: string;
  checked_at: string;
  requested_as_of: string;
  expires_at: string | null;
  report_json: SourceReport;
  redactions: { field: string; entity_types: string[] }[];
  created_at: string;
}

export interface SourceCheckSummary {
  check_id: string;
  tenant_id: string;
  case_id: string | null;
  policy_version: string;
  checked_at: string;
  requested_as_of: string;
  expires_at: string | null;
  relevance_verdict: string;
  claim_counts: Record<string, number>;
  redaction_count: number;
  created_at: string;
}

export function saveSourceCheck(
  options: WorkspaceRequest,
  report: SourceReport,
  caseId?: string,
) {
  return requestJson<SourceCheckRecord>(
    options,
    `/source-checks/${encodeURIComponent(report.check_id)}`,
    {
      method: "PUT",
      body: JSON.stringify({ case_id: caseId ?? null, report }),
    },
  );
}

export function listSourceChecks(
  options: WorkspaceRequest,
  params?: { caseId?: string; limit?: number; offset?: number },
) {
  const query = new URLSearchParams();
  if (params?.caseId) query.set("case_id", params.caseId);
  if (params?.limit !== undefined) query.set("limit", String(params.limit));
  if (params?.offset !== undefined) query.set("offset", String(params.offset));
  const suffix = query.toString() ? `?${query.toString()}` : "";
  return requestJson<SourceCheckSummary[]>(options, `/source-checks${suffix}`);
}

export function getSourceCheck(options: WorkspaceRequest, checkId: string) {
  return requestJson<SourceCheckRecord>(
    options,
    `/source-checks/${encodeURIComponent(checkId)}`,
  );
}

export function deleteSourceCheck(options: WorkspaceRequest, checkId: string) {
  return requestJson<{ deleted: boolean }>(
    options,
    `/source-checks/${encodeURIComponent(checkId)}`,
    { method: "DELETE" },
  );
}
