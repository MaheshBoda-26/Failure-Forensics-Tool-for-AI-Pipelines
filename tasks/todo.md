# Failure Forensics — Remaining Work Implementation

## Phase 0 — Baseline lock & harness (~1 h)
- [x] Record baseline into `docs/baseline-2026-10.md`
- [x] Add `tests/test_limitations_contract.py` (regression fence for resolved limitations)
- [x] Add `make baseline` target to Makefile

## Phase 1 — Configuration honesty (~3 h) — limitations #10 (prices), #4 (auth-off)
- [x] 1.1 Price awareness: `prices_configured`, startup warning, `/runtime` fields, `validate-config --strict-prices`, Header chip, `.env.example` banner
- [x] 1.2 Auth-off multi-tenant policy: `AUTH_OFF_MULTI_TENANT_POLICY`, startup warn/refuse, `/runtime` fields, docs, tests

## Phase 2 — Data lifecycle & redaction correctness (~5 h) — limitations #5, #7b
- [x] 2.1 Queue payload mode: `QUEUE_PAYLOAD_MODE`, reference mode enqueue/resolve, missing-doc guard, tests, docs
- [x] 2.2 Re-diagnosis under redaction: 409/stored/override contract, `degraded_reason`, UI banner, tests, docs

## Phase 3 — Evidence completeness (~6 h) — limitations #9, #12
- [x] 3.1 Prompt template archive: `prompts.py`, `PromptTemplate` model, storage + migration, API/CLI, tests
- [x] 3.2 Propagation quality: cascade rule, precondition skip, fixtures, docs

## Phase 4 — Queue fairness & worker health (~6 h) — limitation #17
- [x] Per-tenant inflight cap, `DEAD` status + dead letter, queue stats, CLI commands, tests, ADR 0017, docs

## Phase 5 — Verification & operations (~4 h + deploy) — limitations #16, #18
- [x] 5.1 Live-model CI (weekly schedule, spend caps, artifact, job summary, docs)
- [x] 5.2 PostgreSQL operational tests (pool sizing, reconnect, close idempotency, long txn)
- [x] 5.3 Hosted deploy and smoke passed on Render Free (see release review below).

## Phase 6 — Residual UI/UX gaps (~3 h)
- [x] Empty-trace state panel in TraceDetailView
- [x] Ground-truth diff fallback line in TokenDiffView
- [x] Analytics CSV export button + serializeAnalyticsCsv
- [x] Keyboard shortcuts (g o, g t, g a, /, ?) + help dialog in App.tsx
- [x] Frontend tests (empty state, CSV serializer)

## Phase 7 — Documentation reconciliation & release (~2 h)
- [x] Update limitations.md (done for #4,#5,#7b,#9,#10,#11,#12,#16,#17,#18)
- [x] New ADRs (done: 0017-queue-fairness.md, 0018–0020)
- [x] README.md: status, new env vars, new CLI commands, /runtime fields, "prices unset" note
- [x] interview-talking-points.md: refresh test count and add two new answers
- [x] PHASE-BF-SUMMARY.md: append "Phase G — remaining limitations" section
- [x] Version bumps if behavior changed (kept `0.1.0` — additive changes preserve fixture compatibility)
- [x] Doc-consistency pass

## Render demo release

- [x] Confirm the Render workspace, GitHub main revision, and Blueprint settings.
- [x] Create and apply a Render Free Blueprint in dry-run mode. Wait for the deploy to finish.
- [x] Run the hosted smoke script and verify the public URL, seeded traces, and eval-case creation.
- [x] Run one synthetic document against NVIDIA NIM with configured pricing and save the trace.
- [x] Record verification results and any remaining blockers.

### Release review — 2026-11-29

- [Public demo](https://failure-forensics-pxqi.onrender.com) is live on Render Free. The Blueprint reads `codex/render-free-demo` at `35cf363`, and the service built GitHub `main` at `72f0e33`. [Render deploy](https://dashboard.render.com/web/srv-dc65cp5g1s2s73f04vbg/deploys/dep-dc65cpdg1s2s73f04vug)
- The hosted smoke script passed. The service loaded five historical traces at startup. The demo endpoint then saved 15 new traces, and eval run `85e30fc6315d` replayed one case successfully. The local transcript is `data/cache/render-release/hosted-smoke.log`.
- Strict price validation passed before the separate NVIDIA NIM run of `invoice_001`. All four steps succeeded with 2,921 tokens and a $0.00136 application estimate. The local trace is `data/cache/live-nim-5Rxw3e/traces/858c7ec993b0.json`.
- The public service reseeds on startup. Storage is ephemeral, and the first request after idle can take longer.

## Codebase review

- [x] Review authorization, tenant isolation, pipeline persistence, workers, frontend and CI.
- [x] Correct confirmed defects and remove redundant paths.
- [x] Run regression checks and record results.

### Verification

- Ruff, strict mypy, and 616 non-live Python tests passed. The PostgreSQL suite passed all 19 tests on four consecutive runs against PostgreSQL 15.
- All 21 frontend tests and the production build passed. The integrated local smoke test confirmed a diagnosis and successfully replayed its eval case.
- Dependency audits reported zero known advisories in the updated Python and frontend locks. The live CI trace and pricing paths were exercised with a mocked NVIDIA transport.

## Demo navigation

- [x] Audit the preview with Unslop and define a trace-first demo flow.
- [x] Show navigation at every width and simplify the overview and runner.
- [x] Verify the built preview, sample selection, and trace navigation.

### Demo review

- The frontend production build and all 21 frontend tests passed.
- In the local preview, the recorded failure opened at the classification evidence, and its execution graph was reachable from Traces.
- An isolated offline run of the prefilled invoice opened its new four-stage trace automatically. The 15-document batch is available in Analytics.

## Workflow, exception, and security audit

- [x] Establish the local baseline and map existing tests to the API, CLI, worker, scheduler, storage, and frontend.
- [x] Add deterministic workflow and exception tests using isolated storage and synthetic documents.
- [x] Review authentication, tenant boundaries, data handling, deployment defaults, and dependency advisories.
- [x] Run lint, type checks, branch coverage, PostgreSQL integration, and frontend verification.
- [x] Record verified findings, fixes, and remaining coverage gaps.

### Audit review

- Added 62 test cases. All 684 non-live Python tests and 34 frontend tests passed. Ruff, strict mypy, and the production frontend build passed.
- Python coverage reached 88.1% of statements and 75.3% of branches. The isolated browser smoke and PostgreSQL queue migration test passed.
- The audit records verified fixes, open security and workflow findings, and live-service verification limits in [workflow-security-audit.md](workflow-security-audit.md).

## Audit follow-up implementation

- [x] Return public job status fields and sanitize errors. Bind new jobs and traces to immutable tenant-scoped document revisions, with compatibility for existing records.
- [x] Bound HTTP request bodies and apply pre-authentication rate limits. Reserve live model spend before dispatch and reconcile the ledger after each call.
- [x] Recover worker job completion and eval case failures. Resolve trace links by ID and retry transient polling errors.
- [x] Run targeted regressions, the full local suite with PostgreSQL integration, the frontend build, and the local HTTP smoke.
- [x] Record verification and remaining operational limits.
- [x] Verify the bounded live smoke with a NVIDIA credential and a supported endpoint.

### Follow-up review

- All 720 offline Python tests and 42 frontend tests passed. Branch-aware package coverage was 86%. Ruff, strict mypy, the production build, and `git diff --check` passed.
- The local HTTP smoke processed the 15-document dataset, confirmed a diagnosis, and replayed its eval case.
- The NVIDIA smoke requires the official NVIDIA destination and a NVIDIA-prefixed credential. See the free-endpoint smoke review below for the live result.
- Deployments with separate app and worker processes need a shared revision volume and a shared spend ledger with advisory locking. An interrupted provider request can retain a reservation until reconciliation. An eval process that is killed before writing its final status can leave the run marked running.

## NVIDIA free-endpoint smoke

- [x] Allow the verified free model with explicit opt-in and preserve priced-run preflight.
- [x] Bound requests and output tokens, then verify the safeguards offline.
- [x] Push and verify the live GitHub run and trace artifact.

### Free-endpoint smoke review

- `make check` passed with 697 tests passed and 25 PostgreSQL-dependent tests skipped locally. GitHub's Python, PostgreSQL, and frontend checks all passed.
- The [manual GitHub run](https://github.com/MaheshBoda-26/Failure-Forensics-Tool-for-AI-Pipelines/actions/runs/46602355944) passed the live test. The redacted trace recorded 2,919 tokens on `minimaxai/minimax-m3.1-flash`, estimated $0.00 cost, and a clean diagnosis for `invoice_001`.

## Plain-language web demo

- [x] Rewrite the home page, navigation, document form, run details, diagram, and results pages for a first-time audience.
- [x] Keep run actions and detailed evidence available and verify them with the frontend tests and build.
- [x] Refresh the local preview and check the demo path in the browser.

### Plain-language demo review

- All 44 frontend tests, the production build, and `git diff --check` passed.
- Browser checks covered Home, Runs, How it ran, Results, and the document form at 375, 768, and 1440 pixels. The form opened by keyboard, kept focus inside, and returned focus when dismissed. No browser page errors, failed preview requests, or page-width overflow were observed.

## Project onboarding

- [x] Inventory tracked project files, docs, and datasets.
- [x] Read the documentation and trace the backend, frontend, and test workflows.
- [x] Verify the project map against current code and record the review.

### Onboarding review

- Inventoried 347 tracked files, including project documentation, source, tests, configuration, synthetic fixtures, recorded traces, and a browser snapshot. Ignored local credentials, generated data, caches, and installed dependencies.
- Traced the document-to-diagnosis and confirmation-to-eval flows. The current entry points are FastAPI, the React explorer, and the Typer CLI. The original OpenRouter and Streamlit architecture descriptions are historical.
- Verified 15 default documents with five seeded failures, 150 larger-corpus documents with 42 seeded failures, and five recorded live traces. In isolated storage the offline demo localized all five seeded failures.
- Ruff, formatting, strict mypy, 697 offline Python tests, and 44 frontend tests passed. The Python run excluded live NVIDIA and PostgreSQL integration tests. Hosted deployment status was not rechecked.

## Chrome extension implementation plan

- [x] Verify browser APIs, provider workflows, and existing application contracts.
- [x] Write a phased extension plan with scope, data model, references, and tests.
- [x] Check the plan against the repository and document its assumptions.

### Extension plan review

- The [implementation plan](../plan/chrome-extension.md) covers a local review panel, authenticated case storage, web history, and Chrome Web Store verification.
- Reviewed Chrome and provider documentation, checked the current FastAPI and storage contracts, and validated the plan’s local source references. Desktop Chrome, manual paste, and local deterministic checks are the proposed v1 defaults.

## Chrome extension build (phases 1–5)

- [x] Build the Manifest V3 side panel and its separate Vite target.
- [x] Implement the shared deterministic rule engine and its table-driven tests.
- [x] Add tenant-scoped chat case storage, migrations, and the gated API.
- [x] Add the workspace connection and explicit save flow.
- [x] Add the Replies tab, case detail route, comparisons, and deletion.
- [x] Add the extension CI job and the packaged-extension E2E run.

### Build review

- `make lint typecheck`, 748 offline Python tests, 133 frontend tests, the web build, the extension build, and 4 packaged-extension E2E tests passed.
- A live authenticated FastAPI instance returned 200 for create and identical retry, 409 for changed content under one ID, 403 for a read-only write, 401 unauthenticated, and 404 with `CHAT_REVIEWS_ENABLED=false`.
- With `PII_REDACTION_ENABLED=true` the stored row held no original address; indicators were recorded per field and per rule, and a redacted retry compared equal to the first write.
- Remaining manual gates are listed in the [plan's build record](../plan/chrome-extension.md#build-record): the real toolbar gesture beside ChatGPT and Gemini, the cross-app save→reopen walkthrough, keyboard/viewport review, and store submission.

## Source-backed reply verification research

- [x] Research factuality evaluation, time-sensitive evidence, and source access.
- [x] Map the verification workflow, evaluation gates, and phased rollout to the current app.
- [x] Verify references and record the planning outcome.

### Research review

- Recorded the [source verification plan](../plan/source-backed-reply-verification.md), including source policies, six implementation phases, and release metrics.
- Checked the worked release-date example against the publisher, tested the two public data interfaces, and verified the local implementation references.

## Source-backed reply verification implementation

- [x] Freeze the pilot request, report, and publisher evidence contract.
- [x] Implement publisher connectors, claim selection, relevance, and verdicts.
- [x] Integrate authenticated checks, evidence cards, rechecks, and JSON export.
- [x] Run automated and packaged-extension checks and document release gates.
- [x] Add durable workspace report attachments and history with expiry and deletion.
- [ ] Pilot licensed web discovery and citation assessment before widening coverage.
- [ ] Run independent annotation, held-out evaluation, and the user trust study.

### Implementation review

- The pilot uses deterministic English claim and requirement patterns, direct publisher requests, UTF-16 spans, and explicit selection of up to five claims. It covers final CPython releases and preferred USGS magnitudes by event ID. Unsupported segments remain visible.
- Live authenticated checks confirmed that the final Python 3.13.0 release date contradicts October 1, 2024 and that the USGS event fixture reports magnitude 7.4. The release example also flags the omitted latest-patch question.
- Local checks stay offline. Source reports are transient, with earlier reports visible for the current draft and a JSON download. The licensed web beta, durable workspace history, and independent release evaluation remain open.
