import type { ChatDisposition, ChatRedaction, ChatRule, ChatRuleType, ChatSource } from "../lib/chatReview";

export type { ChatDisposition, ChatRedaction, ChatRule, ChatRuleType, ChatSource };

export type TraceStatus = "success" | "failure" | "degraded";

export type DocumentType =
  | "contract"
  | "invoice"
  | "report"
  | "correspondence"
  | "mixed";

export type FailureCategory =
  | "extraction_hallucination"
  | "misclassification"
  | "propagation_error"
  | "prompt_failure"
  | "context_loss"
  | "unknown";

export interface Span {
  span_id: string;
  trace_id: string;
  step_name: "intake" | "extraction" | "classification" | "summarization" | string;
  parent_span_id: string | null;
  input_json: string;
  output_json: string;
  status: "success" | "failure" | "degraded";
  latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  reasoning_tokens: number;
  model_id: string;
  provider: string;
  prompt: string;
  raw_response: string;
  confidence: number;
  error: string | null;
  cached: boolean;
  started_at: string;
  ended_at: string | null;
  pipeline_version: string;
  prompt_version: string;
  schema_version: number;
  tenant_id: string;
  /** Prompt template name that produced this span's prompt (e.g. extraction-v1). */
  prompt_template: string;
}

export interface Trace {
  trace_id: string;
  document_id: string;
  status: TraceStatus;
  spans: Span[];
  final_output: Record<string, unknown> | null;
  final_score: number | null;
  pipeline_version: string;
  prompt_version: string;
  /** Backend `Trace.schema_version` is an `int`, not a string. */
  schema_version: number;
  created_at: string;
  completed_at: string | null;
  total_latency_ms: number;
  total_tokens: number;
  total_cost_usd: number;
  tenant_id: string;
  /**
   * Root cause of the latest diagnosis, when one exists. `null` means "not
   * diagnosed"; `"none"` means "diagnosed clean". The run `status` alone cannot
   * express a semantic failure: the pipeline completes successfully while the
   * output is wrong.
   */
  root_cause_step?: string | null;
  /** Labelled or user-supplied ground-truth document type when known. */
  expected_type?: DocumentType | null;
}

export interface StepScore {
  step_name: string;
  local_fidelity: number;
  global_fidelity: number;
  local_pass: boolean;
  global_pass: boolean;
  evidence: string[];
  deterministic_checks: Record<string, boolean>;
}

export interface JudgeStepScore {
  step_name: string;
  local_fidelity: number;
  global_fidelity: number;
  evidence: string[];
  semantic_issues: string[];
}

/** The judge LLM's stored verdict plus the provenance of the call. */
export interface JudgeAnalysis {
  step_scores: JudgeStepScore[];
  root_cause_step: string;
  category: FailureCategory;
  confidence: number;
  cost_usd: number;
  model_id: string;
  provider: string;
  created_at: string;
}

export interface Diagnosis {
  diagnosis_id: string;
  trace_id: string;
  root_cause_step: string;
  category: FailureCategory;
  confidence: number;
  evidence_chain: string[];
  step_scores: StepScore[];
  analyzer_version: string;
  model_id: string;
  provider: string;
  created_at: string;
  confirmed: boolean;
  overridden: boolean;
  override_category: FailureCategory | null;
  /** Human-supplied failing step, when the analyzer missed the failure. */
  override_step: string | null;
  override_reason: string | null;
  /** Present only when the judge LLM ran. */
  judge_analysis: JudgeAnalysis | null;
  /** True when the judge overrode the deterministic verdict. */
  analyzer_fallback: boolean;
  /** Present when a diagnosis was recomputed against redacted spans. */
  degraded_reason: string | null;
}

/** Per-model rollup produced by `get_analytics`. */
export interface ModelPerformance {
  /** Share of this model's spans that were not the diagnosed root-cause step. */
  span_pass_rate: number;
  avg_latency_ms: number;
  avg_cost_usd: number;
}

/** One cell of the step × failure-category co-occurrence matrix. */
export interface FailureCorrelationEntry {
  step: string;
  category: string;
  count: number;
}

/** One point of the daily spend trend. */
export interface CostTrendPoint {
  timestamp: string;
  cost_usd: number;
}

export interface AnalyticsSnapshot {
  total_traces: number;
  failure_rate: number;
  failures_by_category: Record<string, number>;
  failures_by_step: Record<string, number>;
  failure_rate_over_time: Array<{ timestamp: string; failure_rate: number }>;
  avg_time_to_root_cause_seconds: number | null;
  generated_at?: string;

  // Enhanced metrics (cost, tokens, latency, model comparison).
  total_cost_usd: number;
  cost_by_model: Record<string, number>;
  cost_by_step: Record<string, number>;
  tokens_by_model: Record<string, number>;
  tokens_by_step: Record<string, number>;
  avg_latency_ms: number;
  latency_by_model: Record<string, number>;
  latency_by_step: Record<string, number>;
  model_performance: Record<string, ModelPerformance>;
  failure_correlation: FailureCorrelationEntry[];
  cost_trend: CostTrendPoint[];
}

export interface EvalRun {
  run_id: string;
  pipeline_version: string;
  prompt_versions: Record<string, string>;
  started_at: string;
  completed_at: string | null;
  total_cases: number;
  passed_count: number;
  failed_count: number;
  errored_count?: number;
  error_code?: "eval_failed" | "interrupted" | null;
  status?: "running" | "completed" | "completed_with_errors" | "failed" | "interrupted";
}

/**
 * Body of `POST /eval/run`. It is a summary of the run that was just executed,
 * not an `EvalRun`: the endpoint returns counts directly, and `run_id` is null
 * when the suite is empty and no run was created.
 */
export interface EvalRunSummary {
  status: "ok" | "partial" | "failed" | "empty";
  run_id: string | null;
  total_cases: number;
  passed_count: number;
  failed_count: number;
  errored_count?: number;
  error_code?: EvalRun["error_code"];
  current_accuracy: number;
}

export interface Flag {
  flag_id: string;
  trace_id: string;
  user_id: string;
  note: string | null;
  created_at: string;
}

export interface EvalResult {
  result_id: string;
  run_id: string;
  case_id: string;
  step_name: string;
  score: number;
  fixed: boolean;
  details: Record<string, unknown>;
  evaluated_at: string;
}

export interface PipelineRunRequest {
  doc_id: string;
  doc_text: string;
  expected_type?: DocumentType | null;
  priority?: number;
}

export interface PipelineRunResponse {
  status: "completed" | "queued" | string;
  trace_id?: string | null;
  diagnosis_id?: string | null;
  root_cause_step?: string | null;
  job_id?: string | null;
}

export interface FaultBenchmarkRow {
  fault: string;
  expected_step: string;
  expected_category: string;
  traces: number;
  unscoreable: number;
  step_correct: number;
  category_correct: number;
}

export interface FaultBenchmarkSummary {
  baselines_scored: number;
  baselines_skipped: number;
  total_traces_checked: number;
  baseline_traces: string[];
  total: number;
  unscoreable: number;
  step_accuracy: number;
  category_accuracy: number;
  results: FaultBenchmarkRow[];
}

export interface JobStatusResponse {
  job_id: string;
  tenant_id: string;
  status: "pending" | "running" | "completed" | "failed" | "dead" | string;
  result?: {
    trace_id?: string;
    diagnosis_id?: string;
    root_cause_step?: string;
    status?: string;
  } | null;
  error?: string | null;
}

export interface RuntimeStatus {
  status: string;
  dry_run: boolean;
  pipeline_model: string;
  pipeline_provider: string;
  judge_model: string;
  judge_provider: string;
  judge_enabled: boolean;
  pii_redaction_enabled: boolean;
  rate_limit_enabled: boolean;
  queue_enabled: boolean;
  auth_enabled: boolean;
  tenant_isolation: "enforced" | "disabled";
  prices_configured: boolean;
  spend_caps_usd: { per_run: number; global: number };
  check_plugins_count: number;
  chat_reviews_enabled: boolean;
  pipeline_version: string;
}

/** A reviewed chatbot exchange, as stored by the workspace. */
export interface ChatCase {
  case_id: string;
  tenant_id: string;
  schema_version: number;
  rule_engine_version: number;
  source: ChatSource;
  prompt: string;
  reply: string;
  reference: string | null;
  rules: ChatRule[];
  disposition: ChatDisposition;
  note: string | null;
  redactions: ChatRedaction[];
  created_at: string;
}

/** A later reply compared against an existing case's rules. */
export interface ChatAttempt {
  attempt_id: string;
  case_id: string;
  tenant_id: string;
  reply: string;
  prompt: string | null;
  same_prompt: boolean;
  source: ChatSource;
  redactions: ChatRedaction[];
  created_at: string;
}

export interface ChatCaseDetail extends ChatCase {
  attempts: ChatAttempt[];
}

/** List-row view: enough to render one line, without the full transcript. */
export interface ChatCaseSummary {
  case_id: string;
  tenant_id: string;
  source: ChatSource;
  disposition: ChatDisposition;
  prompt_excerpt: string;
  rule_count: number;
  redaction_count: number;
  created_at: string;
}
