# Failure Forensics for chatbot replies

## Phase 0 — Documentation discovery and product decision

**Decision.** Build a Manifest V3 Chrome side panel for investigating a visible chatbot reply. A user brings a prompt and reply into the panel, states what they expected, sees the evidence for each check, and can save a reviewed case to their Failure Forensics workspace. When they try a revised prompt or get another answer, they can check the new reply against the original expectation. The first usable release should work locally without an account or model key.

**Example.** A developer asks a chatbot to return invoice JSON with a `total` key. The reply is valid JSON, but the amount appears under `amount`. The panel shows that parsing passed and the required top-level key `total` is missing. The developer confirms the issue, copies a revised answer into the same case, and sees whether the original checks now pass. The same case can compare a reply from Gemini with one from ChatGPT if the developer supplies both.

**Evidence boundary.** A copied reply gives us text and user-supplied context. Internal tool calls, system prompts, model routing, token counts, cost, timing, and the provider’s failing stage are unknown. Findings describe what is observable in the reply. Only executions instrumented by the existing app qualify for its four-stage trace and root-cause analysis. [Span model](../src/forensics/models.py#L177) · [Document analyzer](../src/forensics/analyzer_simple.py#L930) · [Evaluation replay](../src/forensics/eval_simple.py#L245)

### Supported interfaces and examples to read before implementation

| Area | Verified interface or pattern | Design consequence |
| --- | --- | --- |
| Panel | Manifest V3, `side_panel.default_path`, `permissions: ["sidePanel"]`, `chrome.sidePanel.setPanelBehavior({openPanelOnActionClick: true})`. Copy the Chrome documentation’s global panel and toolbar examples. [Side Panel API](https://developer.chrome.com/docs/extensions/reference/api/sidePanel) | Package an extension-owned page and register the toolbar action in a small local service worker. Use desktop Chrome 116+ as the proposed minimum and test that floor or raise it explicitly. |
| Input | Normal browser paste into an editable plain-text field. OpenAI’s consumer terms restrict programmatic extraction. Gemini documents user-initiated exports with account-specific availability. [Clipboard paste behavior](https://www.w3.org/TR/clipboard-apis/#clipboard-event-paste) · [OpenAI terms](https://openai.com/policies/terms-of-use/) · [Gemini export instructions](https://support.google.com/gemini/answer/14184041?hl=en) | Use the user’s normal Copy command or provider copy button, then paste into the panel. ChatGPT, Gemini, and Other use the same path. Provider is an optional user-selected label. Compatibility requires copyable text and permission to use it. |
| Backend connection | `chrome.permissions.request({origins: [pattern]})` from a settings click, `chrome.permissions.contains` and `remove`, followed by extension-page `fetch` to permitted routes. Copy the runtime-permissions guide, steps 2–3. [Permissions](https://developer.chrome.com/docs/extensions/reference/api/permissions) · [Host matching](https://developer.chrome.com/docs/extensions/develop/concepts/match-patterns) · [Cross-origin requests](https://developer.chrome.com/docs/extensions/develop/concepts/network-requests) | Local checks have no host access. Add optional backend origins only with sync. Bind requests and credentials to the exact configured origin, including port. |
| Extension state | `chrome.storage.session.get/set/remove` for short-lived credentials and `chrome.storage.local` for nonsecret preferences. Session storage is restricted to trusted extension contexts by default. [Storage](https://developer.chrome.com/docs/extensions/reference/api/storage) · [Worker lifecycle](https://developer.chrome.com/docs/extensions/develop/concepts/service-workers/lifecycle) | Keep drafts in panel memory. Store at most the configured origin locally. A worker restart must preserve the credential boundary. |
| Existing app | `GET /health`, authenticated `GET /runtime`, `get_current_tenant(authorization, *, scope=...)`, scoped reads, and the existing deep-link lookup pattern. [Runtime and auth](../src/forensics/api.py#L248) · [Runtime fields](../src/forensics/api.py#L431) · [Trace lookup](../src/forensics/api.py#L539) · [Web routing](../frontend/src/App.tsx#L128) | Reuse workspace authentication and navigation patterns. The current `POST /pipeline/run` runs a new document pipeline, and `#/traces/{id}` opens its trace. Chat reviews need their own schema and route. [Run contract](../src/forensics/api.py#L351) |
| Distribution and testing | The Chrome Web Store covers user-generated content, data handling, disclosures, and permission scope. Playwright documents a persistent-context fixture that loads an unpacked extension in bundled Chromium. [User data FAQ](https://developer.chrome.com/docs/webstore/program-policies/user-data-faq) · [Limited Use](https://developer.chrome.com/docs/webstore/program-policies/limited-use) · [Playwright fixture](https://playwright.dev/docs/chrome-extensions) | Design for observable zero-network local use, permission-on-connect, synthetic release examples, and separate testing of the real toolbar gesture. |

**Completion gate.** Discovery covered the checked-in backend, React app, tests, deployment blueprint, and primary documentation. The private workspace identity, store publisher identity, and policy URL depend on the release owner. The checked-in Render demo uses ephemeral storage with authentication disabled. It can demonstrate the existing document workflow. Private chat sync requires a deployment with tenant isolation and durable storage. [Render blueprint](../render.yaml) · [Tenant scope](../src/forensics/api.py#L312)

## Release scope and implementation sequence

| Milestone | Outcome the user can demonstrate | Completion point |
| --- | --- | --- |
| Local prototype | Open the panel next to a chatbot, paste a pair, check it, and compare a second reply immediately | Phases 1–2 |
| Connected beta | Save an explicitly reviewed case, open it in the web app, and revisit it from another session | Phases 3–5 |
| Distributable release | Install a reproducible package with verified permissions, reproducible tests, and an accurate listing | Phase 6 |

Start with one exchange per case and one or more manually supplied comparison replies. The initial target is plain text, including code blocks the user copies as text. Whole-account import, attachments, browser-wide capture, semantic judging, and automatic provider replay are outside this release. Any future provider-specific integration needs a documented supported interface and an independent product benefit.

For a fresh implementation session, read Phase 0, the contract below, and the phase you are taking on. Use the previous phase’s verified build and fixtures as the starting point. Record the commands, results, and outstanding gaps in the task log before handing off.

### Proposed contract for connected mode

All identifiers and endpoints in this section are **new**. Freeze these names and example payloads in Phase 3. The existing document API remains the contract for actual pipeline traces.

| Record | Fields and ownership |
| --- | --- |
| Case | Client-generated UUID, schema and rule-engine versions, user-selected source, original prompt and reply, optional reference excerpt, ordered rules, human disposition and optional note. The server assigns tenant and creation time. |
| Rule | Stable ID and one of three types for v1. `required_text` checks for a case-sensitive literal, `valid_json` checks the entire trimmed reply, and `required_json_key` checks for a named own property on the parsed top-level object. Required literals and key names must be nonempty. |
| Finding | Derived at display time by the versioned shared TypeScript checker. Contains rule ID, pass/fail/unassessable, a short explanation, and optional evidence excerpt or line. A missing phrase has no matching excerpt. With invalid JSON, a dependent key check is unassessable. |
| Comparison | Client-generated attempt UUID, parent case ID, reply, optional revised prompt and source, server creation time. Inherits the original rules and their version. Same prompt is assumed only if the user selects “same prompt.” |
| Human review | The user can record a mistaken answer, accept an answer, or mark it uncertain. A reference excerpt and note can support a judgment that deterministic checks cannot decide. Preserve that judgment separately from machine findings. |

**Storage boundary.** Local review evaluates exactly what was pasted. For a saved case, the server validates fields and applies the workspace’s redaction policy to all user text, including rules, references, and notes. The workspace displays its policy before upload and the server returns the saved representation. The web app derives findings from that representation. If redaction changes the evidence or the rule, show that limitation and keep any affected check unassessable, using a redaction indicator per affected field or rule. Store only indicators and sanitized values for redacted fields. Original matches returned by the redactor can contain sensitive text. [Redaction implementation](../src/forensics/pii.py#L177)

## Phase 1 — Standalone review panel

**Deliverable.** Add a small extension target under `frontend/extension/`, using the existing frontend package, Node version, React, TypeScript, and Vite. Add a proposed `npm run build:extension` command and a separate `dist-extension/` output. Bundle the manifest, service worker, panel HTML, icons, styles, and scripts locally. Keep the normal web build entry and static output independent. Copy the official toolbar/global-panel pattern from Phase 0 and the repository’s build/test conventions. [Chrome side panel examples](https://developer.chrome.com/docs/extensions/reference/api/sidePanel) · [Frontend scripts](../frontend/package.json) · [Vite config](../frontend/vite.config.ts) · [Test config](../frontend/vitest.config.ts)

**Interaction.** The toolbar opens one panel containing Prompt, Reply, optional Reference, and a source selector. Users can edit or clear any text. Include a synthetic invoice example so the feature can be tried before opening a chatbot. Keep drafts in memory while the panel is mounted. Clearly signal draft loss on close. Render pasted Markdown, HTML, and code as inert text.

**Verify before handoff.**

- [ ] Load the unpacked build, open it from the toolbar on two different sites, and paste multiline text using the keyboard. Confirm normal tab switching never reads either page. *(manual: needs a real Chrome session next to two providers; the packaged build is loaded and driven automatically, but the toolbar gesture itself is not)*
- [x] Confirm local use makes zero network requests after panel assets load. Closing the panel and opening a fresh session reveals no saved chat text. *(asserted in `extension/e2e/panel.spec.ts` against the packaged build)*
- [x] Inspect the built manifest and archive. Only the panel permission is required at this point. Exclude content scripts, provider host access, clipboard permissions, remote scripts, and frontend development-server dependencies. *(`storage` is added with Phase 4; CI inspects the packaged manifest and greps for forbidden capabilities)*

## Phase 2 — Evidence checks and local comparison

**Deliverable.** Implement a single pure checker in `frontend/src/lib/chatReview.ts` and import it from the panel. Follow the existing pattern of keeping presentation helpers separate from React views. Define versioned shared types, fixed input limits, and fixtures before wiring up the controls. Proposed limits are 64 KiB UTF-8 per pasted field, 256 KiB per request, and ten rules per case. Enforce boundaries with visible errors and preserve the draft for editing. [Frontend helper pattern](../frontend/src/lib/trace.ts) · [Component test pattern](../frontend/src/components/__tests__/TraceDetailView.test.tsx) · [Current request-limit tests](../tests/test_api_boundaries.py#L122)

**Interaction.** Let the user add a literal, JSON, or top-level-key rule and immediately see the checks and their evidence. If there are zero rules, offer manual review. A passing result only applies to the stated rule. Invalid JSON and a missing key are distinct results. “Try another reply” keeps the rules fixed and displays which checks changed. Reference text supports human review. Unreferenced claims and factual correctness stay unassessed.

**Verify before handoff.**

- [x] Table-driven tests cover valid JSON, arrays versus objects, falsy yet present keys, case sensitivity, missing text, Unicode, blank rules, fenced JSON, and oversized bytes. Define whole-reply JSON literally, so surrounding prose or a Markdown fence gives an explainable parsing failure. *(`frontend/src/lib/__tests__/chatReview.test.ts`, 46 tests)*
- [x] The synthetic invoice has one passing rule and one failing rule. A second answer with the required key passes both. Repeating checks on identical input yields identical findings.
- [ ] Check a ChatGPT reply, a Gemini reply, and an arbitrary plain-text answer using the same interaction. Record any manual provider checks that require an available account. No model call, fabricated provider telemetry, or semantic accuracy score belongs in this phase. *(manual: the same interaction is exercised with synthetic replies; provider accounts are the release owner's)*

## Phase 3 — Private workspace case API

**Deliverable.** Add typed chat case and attempt models, tenant-scoped storage operations, and additive migrations for SQLite and PostgreSQL. Follow the existing storage abstraction, upgrade patterns, role checks, and cross-tenant missing-record response. Register API routes before the frontend catch-all. Introduce a runtime capability such as `chat_reviews_enabled`, effective only when explicitly enabled on an authenticated deployment. Check this on every chat route, including reads after a settings change. [Storage interface](../src/forensics/storage_base.py#L24) · [SQLite](../src/forensics/storage_sqlite.py) · [PostgreSQL](../src/forensics/storage_postgres.py) · [Migrations](../src/forensics/migrations.py) · [API scope](../src/forensics/api.py#L248) · [Route ordering](../src/forensics/api.py#L1313)

| Proposed HTTP interface | Behavior |
| --- | --- |
| `PUT /chat/cases/{case_id}` | Write scope. Create an immutable reviewed case. Identical retries return the existing record. Changed content under the same ID returns 409. |
| `GET /chat/cases`, `GET /chat/cases/{case_id}` | Read scope. Paginate summaries by stable cursor. Return case evidence and comparisons only for the owning tenant. |
| `PUT /chat/cases/{case_id}/attempts/{attempt_id}` | Write scope. Add a comparison under the same tenant with the same retry guarantees. |
| `DELETE /chat/cases/{case_id}` | Write scope. Remove the case and its comparisons together. Document the deployment’s backup retention separately. |

Store source material only after the user chooses Save. The API validates the rule schema and stores evidence, rules, and human disposition. Machine findings are computed by the shared checker in the clients. Keep stable rule semantics for existing versions. Use tenant-scoped unique keys and a transaction for each write. Define retry equality on the canonical saved representation, including redaction indicators. Repeated DELETE can return the same missing response as an unknown or foreign ID. Preserve the existing ingress and quota checks. Prevent request bodies, error payloads, credentials, and redaction originals from leaking into logs.

**Verify before handoff.**

- [x] Contract tests cover create/read/list/compare/delete, duplicate and concurrent writes, changed-content conflict, old schema upgrade, oversize input, invalid enum/version, auth-off rejection, read-only keys, and cross-tenant ownership of both resources. *(`tests/test_chat_reviews.py`, 26 tests)*
- [x] Inspect actual stored rows with a synthetic sensitive value in each field. Validate the saved representation and redaction indicators. Confirm integration with the existing ingress cap, including chunked requests. *(stored-row scan in the test, plus a live server run with `PII_REDACTION_ENABLED=true`: no original address reached disk)*
- [x] Run schema-parity tests and both database suites. Existing trace counts, document analytics, eval cases, and existing API behavior remain independent of chat case creation. *(parity runs in `make check`; the PostgreSQL suite needs a live server and is covered by the CI `postgres` job)* [Parity tests](../tests/test_schema_parity.py#L74) · [API boundary examples](../tests/test_api_boundaries.py#L31)

## Phase 4 — Connect the extension and save a case

**Deliverable.** Add a connection screen and an explicit “Save to workspace” flow. Add the `storage` permission with this feature. Allow a private HTTPS workspace or loopback HTTP for development. Declare optional host patterns for the supported deployment model. If arbitrary self-hosted HTTPS is supported, declare the HTTPS wildcard as optional and request only the selected host at connection time. Never request provider browsing access. Copy Chrome’s permission-request examples and the app’s bearer/error handling pattern. [Optional hosts](https://developer.chrome.com/docs/extensions/reference/api/permissions) · [Chrome network guide](https://developer.chrome.com/docs/extensions/develop/concepts/network-requests) · [Existing web client](../frontend/src/api/client.ts#L36)

1. Normalize and show the exact origin. Reject credentials in URLs, query strings, fragments, unexpected paths, and remote HTTP. Request the host permission from the Connect click. Probe the fixed health route without credentials. The user supplies a workspace key for that origin. Check authenticated runtime capabilities before enabling Save.
2. Keep the key in trusted `chrome.storage.session` and nonsecret preferences in `storage.local`. On disconnect or origin change, remove the credential, clear pending operation state, and revoke the old optional grant where applicable. Build fixed API paths from the selected origin and reject redirects. Chrome host permissions can span ports, so enforce the exact port in application code.
3. Before sending chat content, show the destination, fields, redaction setting, and what will be stored. Save on explicit confirmation. Use one UUID per logical save, retain it through retries while the draft is open, and show a link to the saved case. A closed panel can recover a completed save from workspace history. Do not persist an unsent transcript merely to retry it.
4. Keep local checking usable on permission denial, unavailable backend, missing feature, expired key, read-only key, 429, timeout, and server errors. Respect Retry-After where supplied. A retry must reuse the same ID. Avoid automatic resubmission of private text.

**Optional shortcut for teams using the current document pipeline.** An explicitly labeled “Run this text as a document” action could ship independently of chat case sync. Show the destination, selected text, live or dry-run mode, and possible model transfer before submission. Copy the existing document request and queue polling examples: send a fresh document ID and selected text to `POST /pipeline/run`, open `#/traces/{trace_id}` after inline completion, or follow `GET /jobs/{job_id}` after HTTP 202. The resulting trace belongs to Failure Forensics’ own execution. Verify inline, queued, and failed jobs if this action is selected for release. [API contract](../src/forensics/api.py#L351) · [Job lookup](../src/forensics/api.py#L933) · [Frontend workflow tests](../frontend/src/App.workflow.test.tsx#L113)

**Verify before handoff.**

- [x] With two test origins and two keys, confirm each origin can receive only its own credential. Verify literal host/port handling, redirect rejection, permission removal, denied permission, browser restart, and an unsupported public demo. *(credential binding, port handling, `redirect: "error"`, removal and denial are covered; `storage.session` clearing on browser restart is Chrome's own behavior)*
- [x] Intercept network calls in tests. Only Save transfers draft content. A lost response followed by retry creates one record. No provider requests, raw transcripts in telemetry, broad CORS change, or bearer tokens in links.
- [x] Test the packaged extension against an authenticated local FastAPI instance with synthetic input. A read-only key can browse its workspace but cannot save. *(the API loop ran against a live authenticated server; the panel's save path ran against an intercepted fetch. Driving both in one browser session remains a manual smoke step)* [Runtime](../src/forensics/api.py#L431) · [Chrome session storage](https://developer.chrome.com/docs/extensions/reference/api/storage)

## Phase 5 — Reopen and compare cases in the web app

**Deliverable.** Add a Chat reviews list and `#/chat/cases/{id}` detail route, visible when the capability is enabled. Copy the current abortable deep-link lookup, loading/error/empty states, and focus behavior. Reuse the Phase 2 rule engine and render saved evidence as plain text. The case page shows the original prompt and answer, rules, reviewer judgment, comparisons, and deletion. A user can paste a new answer into the web app or continue locally in the extension. [Deep-link pattern](../frontend/src/App.tsx#L128) · [Client calls](../frontend/src/api/client.ts) · [Workflow tests](../frontend/src/App.workflow.test.tsx)

**Integration details.** Opening a case uses the web app’s own authentication. If that browser lacks a workspace key, preserve the deep link through sign-in/key entry. Keep the extension credential out of the URL and browser history. Compare successive replies under the original rule version. If a rule version is unknown or redaction affects the evidence, display the limitation beside the corresponding result. A reviewed chatbot case appears in its own history. The existing document eval runner continues to require an instrumented document trace.

**Verify before handoff.**

- [ ] Save a case in the extension, open the exact case in the web app, add an improved answer, refresh, and see the original and comparison results. For unaffected evidence, panel and web results match the same fixture. *(manual: the panel and the web app share one rule engine, so the fixture match is structural; the cross-app walkthrough needs a browser)*
- [x] Test signed-out deep links, foreign/deleted IDs, pagination, read-only users, stale requests while switching cases, unsupported rule versions, redaction indicators, and deletion of child attempts. Test keyboard navigation and a narrow panel viewport. *(IDs, deletion, read-only, abort-on-switch and redaction indicators are covered; keyboard and viewport checks remain manual)*
- [x] A fresh visit can find a saved case without retaining the panel draft. Existing Home, Runs, Results, and document evaluation tests still pass.

## Phase 6 — Verification and distribution

**Deliverable.** Produce a reproducible unpacked build and store-ready ZIP. Add an extension CI job alongside the existing frontend checks. Use bundled Chromium and a temporary persistent browser profile for automation. Use a real Chrome session for the toolbar gesture and native side-panel behavior. Copy the store’s package, privacy, and testing checklists. [Existing CI](../.github/workflows/ci.yml) · [Playwright extension fixture](https://playwright.dev/docs/chrome-extensions) · [Store publishing guide](https://developer.chrome.com/docs/webstore/publish) · [Disclosure requirements](https://developer.chrome.com/docs/webstore/program-policies/disclosure-requirements)

**Release gates.**

- [ ] Run `make check`, `make test-postgres` on a disposable database, the existing frontend tests and build, and the extension unit tests, and `npm run build:extension`. Add a proposed `npm run test:extension:e2e` command for the packaged build and run it in CI.
- [ ] Exercise local-only, authenticated save, post-timeout retry, permission revocation, compare, delete, and document-run regression paths. Smoke-test manual copy/paste on ChatGPT and Gemini using synthetic conversations. Record Chrome version, provider, steps, and observed results. Verify “Other” on a third site with selectable text.
- [ ] Inspect the final manifest, package, and network traffic. Search extension sources and output for content scripts, `clipboardRead`, `activeTab`, `scripting`, `<all_urls>`, `externally_connectable`, remote executable code, dev URLs, and embedded keys. Investigate every match. Check that optional HTTPS access is requested for one workspace only.
- [ ] Verify local use without host permissions, server-side tenant isolation, correct disclosure of on-device use and optional transfers, deletion behavior, and policy-consistent handling of backups. Use screenshots and reviewer instructions with synthetic examples and a private test workspace.
- [ ] Ship an unpacked internal beta first. Record its results and issues before submitting a store listing. Release owner supplies the publisher account, public privacy-policy URL, and supported workspace for connected-mode review. Store approval and its timing are external.

**Effort assumption.** For one developer familiar with this repo, budget about 3–5 engineering days for the local prototype, another 5–8 for authenticated storage, sync, and web history, and 2–4 for cross-browser-version checks, packaging, and release preparation. These estimates exclude store review. The local prototype is the earliest point to test whether users find explicit reply checks and comparisons worthwhile.

**Beyond v1.** If the goal expands to diagnosing provider-side execution, instrument a chatbot whose backend the user controls and ingest its real spans through a separately designed integration. For richer consumer-chat checks, first define a labeled benchmark and accuracy target. Any proposed model-assisted reviewer should disclose exactly which material is sent, its destination and cost, and how uncertain findings are represented.

---

## Build record

Implementation of phases 1–5 plus the automatable part of phase 6.

**Commands and results**

| Command | Result |
| --- | --- |
| `make lint typecheck` | clean (ruff, formatting, mypy strict) |
| `pytest -m "not live"` | 748 passed / skipped as expected |
| `npm test` (frontend) | 133 passed |
| `npm run build` (web app) | built |
| `npm run build:extension` | built `frontend/dist-extension` |
| `npm run test:extension:e2e` | 4 passed against the packaged extension in Chromium |
| live FastAPI run (`AUTH_ENABLED=true`, `CHAT_REVIEWS_ENABLED=true`) | create 200, identical retry 200, changed content 409, attempt 200, read-only write 403, delete 200 then 404, unauthenticated 401 |
| same server with `PII_REDACTION_ENABLED=true` | stored row contained no original address; indicators recorded per field and per rule |
| same server with `CHAT_REVIEWS_ENABLED=false` | `404` |

**What the implementation adds**

- `frontend/src/lib/chatReview.ts` — one pure rule engine (three rule types, byte bounds, redaction limitation, request builders), shared by the panel and the web app.
- `frontend/src/lib/chatWorkspace.ts` — origin normalization, optional-permission patterns, and a fixed-path client with `redirect: "error"`.
- `frontend/extension/` — Manifest V3 panel (`sidePanel` + `storage` only), service worker, React panel, workspace connect/save flow, icons, Playwright E2E.
- `src/forensics/models.py`, `chat_reviews.py`, `storage_sqlite.py`, `storage_postgres.py`, `api.py`, `config.py` — tenant-scoped case storage, redaction at the storage boundary, idempotent `PUT` with a 409 on changed content, and a capability gated on `AUTH_ENABLED`.
- `frontend/src/components/ChatReviewsView.tsx` — **Replies** tab and `#/chat/cases/{id}` detail with findings, comparisons, redaction limitation, and delete.
- `.github/workflows/ci.yml` — extension job: unit tests, build, packaged-manifest inspection, and the E2E run.

**Deviations from this plan**

- **Pagination is `limit`/`offset`, not a cursor.** Every other collection in this API already pages that way, and a second scheme for one resource would be a new bug surface for no user-visible gain. The ordering is stable (`created_at DESC, case_id DESC`), so offset paging is deterministic.
- **`GET /chat/cases` returns summaries.** This follows the plan's "summaries" wording: the list carries a prompt excerpt and counts, and only the detail route returns the full prompt, reply, reference and note.
- **Rule IDs are client-chosen `[A-Za-z0-9_-]{1,64}`.** The plan said "stable ID"; the constraint is enforced by the model so a rule ID can never become a path fragment.

**Deliberately not built**

- The optional "Run this text as a document" shortcut. It was marked optional; local reply checking is the product decision this release tests.
- Any provider integration. Reading a chatbot page needs a documented interface the providers do not offer; copy/paste is the supported path.

**Remaining manual gates** are the unchecked items above: the real toolbar gesture beside ChatGPT and Gemini, the cross-app save→reopen walkthrough in one browser, keyboard/viewport review, the reviewer-facing disclosure page, and store submission.
