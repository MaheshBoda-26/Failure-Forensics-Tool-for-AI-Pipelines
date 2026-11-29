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
- [ ] Update limitations.md (done for #4,#5,#7b,#9,#10,#11,#12,#16,#17,#18)
- [ ] New ADRs (done: 0017-queue-fairness.md)
- [ ] README.md: status, new env vars, new CLI commands, /runtime fields, "prices unset" note
- [ ] interview-talking-points.md: refresh test count and add two new answers
- [ ] PHASE-BF-SUMMARY.md: append "Phase G — remaining limitations" section
- [ ] Version bumps if behavior changed (Phase 3 does)
- [ ] Doc-consistency pass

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
