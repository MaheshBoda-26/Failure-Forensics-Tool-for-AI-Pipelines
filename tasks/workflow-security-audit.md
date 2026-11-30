# Workflow and security audit

This report records the original audit. The [follow-up review](todo.md#follow-up-review) records later fixes for job responses, document revisions, ingress limits, spend accounting, recovery, and frontend navigation.

## Verified fixes

| Finding | Verification |
| --- | --- |
| Offline tests inherited deployment settings from a developer's dotenv file. The baseline had three failures tied to dry-run and startup-validation settings. | Offline pytest settings now ignore the local dotenv file. The dotenv-specific test opts into its own temporary file. |
| Direct FastAPI startup skipped the shared configuration checks. In an auth-off deployment, that bypassed the configured multi-tenant refusal policy. Invalid custom PII patterns could also go undetected. | FastAPI applies the existing checks before starting the scheduler. Startup tests cover invalid live configuration and refusal when tenant counting fails. The Render seed command already ran the shared checks before Uvicorn. |
| API and CLI queue producers ignored the configured retry count. Their priority input could exceed the range supported by PostgreSQL. | Both producers pass the configured retry count and constrain priority to a signed 32-bit integer. Tests verify queue metadata and validation errors. |
| A scheduler storage error for one tenant stopped later tenants. A zero regression threshold also alerted on unchanged accuracy. | Tests cover a failed lookup followed by a healthy tenant, an unchanged run, and an actual drop. |
| The Vite development proxy omitted the runtime route, so the frontend received HTML when it requested runtime settings. | A regression checks the proxy configuration. The production build also passes. |
| The CLI applied a five-second provider pacing delay to every document in the offline demo. | The dry-run batch test verifies all 15 traces and five seeded failures without provider pacing. |
| PostgreSQL indexed the queue claim expiry before adding it to existing queue tables that lacked the column. | An integration test creates the older table shape, preserves its pending job through schema initialization, and verifies the upgraded job can be claimed. |

## Open security findings from source review

| Priority | Finding and impact | Remediation |
| --- | --- | --- |
| High for sensitive deployments | Job list and detail responses serialize the internal `Job` model. During inline processing, a tenant's read-scoped API key can see raw in-flight document input even when trace PII redaction is enabled. Failure messages can include internal exception details. Tenant filtering applies to both endpoints. See `api.py:883` and `worker.py:196`. | Return an explicit public job status model and a sanitized error message. Keep source payloads and diagnostic exceptions internal. |
| Medium | The public dry-run deployment exposes write and compute endpoints. Application rate limiting skips anonymous requests and performs key verification before limiting valid keys. Invalid bearer keys can incur bcrypt work. The request model's size limit is applied after JSON parsing. See `render.yaml:22`, `api.py:152`, `api.py:359`, and `auth.py:195`. | Add ingress request-size limits and pre-authentication quotas. Bound anonymous batch work, queued work, and retention separately. |
| Medium for live deployments | Concurrent requests can pass the same global spend preflight because preflight reads the ledger without reserving credit. Ledger read and write failures can also leave accounting at zero or stale. See `llm.py:401`, `llm.py:440`, and `llm.py:471`. | Reserve spend atomically before calling the provider, reconcile after completion, and surface ledger errors. |
| Medium for shared deployments | The legacy Streamlit explorer blocks access when auth is enabled. In auth-off mode, it reads the data store directly without applying the FastAPI multi-tenant refusal policy. See `streamlit_app.py:120` and `streamlit_app.py:651`. | Apply the refusal policy before displaying traces and restrict shared deployments to the authenticated explorer. |
| Low | The direct OpenTelemetry export path redacts the prompt but can export raw span error text. Normal trace finalization already scrubs span errors before forwarding them. See `otel_export.py:73` and `otel_export.py:117`. | Apply the same redaction policy to error descriptions at the export boundary. |
| Defense in depth | The React app stores the bearer key in localStorage, where same-origin JavaScript can read it. Keys can have unlimited lifetime by default. See `frontend/src/api/client.ts:19` and `config.py:280`. | Reduce token lifetime and exposure. Consider exchanging browser keys for short-lived sessions if browser authentication is required. |
| Defense in depth | The Python lock passed the advisory audit. CI and Render currently install from dependency ranges in the project metadata, so future builds can resolve versions outside the audited lock. See `render.yaml:12` and `.github/workflows/ci.yml:28`. | Install from the lock in CI and production, and audit the same dependency set. |

## Open workflow and data integrity findings from source review

| Priority | Finding and impact | Remediation |
| --- | --- | --- |
| High | Reference-mode jobs resolve a mutable document ID when a worker claims the job. Reusing an ID can make an earlier job process the newer upload. Dataset IDs can also substitute fixture text for the submitted body. Re-diagnosis and eval replay check the current file before checking the trace's captured intake. See `api.py:824`, `documents.py:159`, `documents.py:196`, and `worker.py:175`. | Bind jobs and traces to immutable revisions. Keep dataset selection explicit and replay the evidence captured for the original run. |
| Medium | A failed queue completion write or heartbeat task can escape worker error handling after trace persistence. A reclaimed job may process the document again. See `worker.py:167` and `worker.py:212`. | Give job completion an idempotent recovery path and handle heartbeat errors independently of processing errors. |
| Medium | Prompt-template archives use a global `(name, version)` key while reads are tenant-scoped. A second tenant saving the same version can lose its archive entry after the first tenant stores it. See `storage_sqlite.py:238`, `storage_sqlite.py:669`, and `storage_postgres.py:366`. | Migrate the archive key and upserts to include the tenant ID. |
| Medium | An exception during evaluation can leave an incomplete run or partial results. The API has no explicit failed-run status, and one case exception can abort later cases. See `eval_simple.py:313` and `eval_simple.py:361`. | Record failed and interrupted states and isolate case execution where partial results can be safely retained. |
| Medium | A trace deep link outside the first 100 returned traces can silently select a different record. One transient status request error also stops polling an accepted queued run. See `frontend/src/App.tsx:74` and `frontend/src/App.tsx:222`. | Fetch deep links by ID and keep the job ID available for retry on recoverable errors. |
| Medium | When every tenant is inactive, the scheduler treats that state as an empty tenant table and can still run the default tenant's cases. See `scheduler.py:189`. | Use the default fallback only when tenant storage contains no rows. |
| Low | Analytics reads for two eval runs can complete out of order and show results for the previous selection. On an empty trace, flag feedback is set but the feedback element is only rendered by the populated view. See `frontend/src/components/AnalyticsView.tsx:152` and `frontend/src/components/TraceDetailView.tsx:272`. | Ignore stale result requests and render flag feedback in both trace states. |

## Verification and remaining coverage

- Added 49 Python cases and 13 frontend cases. The final run passed 684 non-live Python tests, including 24 with PostgreSQL 15, and 34 frontend tests.
- Python coverage was 88.1% of statements and 75.3% of branches. The combined coverage score was 85.4%. API and queue module scores were both 91%, and the scheduler scored 94%. CLI error branches and some storage, provider, and telemetry failure paths remain uncovered.
- Ruff lint and formatting, strict mypy, the frontend production build, and `git diff --check` passed.
- Local Chromium completed sample submission, trace navigation, the execution graph, and analytics using FastAPI, SQLite, and the dry-run pipeline. Streamlit app tests covered the empty state, trace filtering, and confirmation through eval-case creation.
- The locked Python and npm dependencies produced zero known advisories at audit time. The tracked-file secret scan identified zero new candidates relative to the repository baseline.
- The live NVIDIA NIM test was deselected. Hosted deployment, live model billing, and external telemetry delivery were outside the runtime checks. Open security findings use defensive source review.
