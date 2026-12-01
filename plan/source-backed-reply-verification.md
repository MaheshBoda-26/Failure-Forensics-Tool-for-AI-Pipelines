# Verify chatbot replies against current sources

## Product decision

Add **Check against sources** to the existing Reply Check panel. A user pastes the question and answer from any chatbot, selects the relevant date if necessary, and sees which specific statements the evidence supports, contradicts, or leaves unresolved. Show separately whether the reply answered the question. The distinctive feature is that the user can open the exact evidence and see when it applied.

Start with English text and two narrow domains: software releases from project owners, and published earthquake event records from the US Geological Survey. The first exercises version, release channel, and historical-date reasoning. The second exercises rapidly revised measurements. Other topics can be pasted from day one and explicitly marked outside coverage. Expand to broader web claims only after measuring how often the system gives false reassurance. These domains and thresholds are proposed engineering choices.

### What a useful result looks like

Suppose someone asks “When was Python 3.13.0 released, and what is the latest patch in that series?” The chatbot answers “Python 3.13.0 was released October 1, 2024.” The result should show:

- **Contradicted.** The official release record gives October 7, 2024. Link to the date field. This correction applies specifically to the final 3.13.0 release. [Python release record](https://www.python.org/downloads/release/python-3130/)
- **Partially answers the question.** The answer attempted the release-date part and omitted the latest-patch part. No search is necessary to identify that omission. A current patch number would require a separate up-to-date lookup against the project's series-specific record. [Python 3.13 release schedule](https://peps.python.org/pep-0719/)
- **Checked at [time].** For a later check, display the new result alongside the earlier observation. An old answer about “latest” may have been correct when written.

## What the research changes about the design

| Evidence | Engineering consequence |
| --- | --- |
| FActScore evaluates individual factual statements in long-form answers. Its original setting and reference corpus differ from a changing web. [FActScore](https://aclanthology.org/2023.emnlp-main.741/) | Preserve each claim’s exact span and qualifiers. Count omitted material claims during evaluation. Otherwise the extractor can make the verifier look accurate by checking only easy statements. |
| AVeriTeC evaluates a verdict together with the adequacy of retrieved evidence and considers which evidence existed at claim time. [AVeriTeC shared task](https://aclanthology.org/2024.fever-1.1/) | Evaluate retrieval and verdicts separately and jointly. Split contemporary checks from historical checks. Include conflicting and insufficient evidence in the test set. |
| ALCE distinguishes citation quality from answer quality. Even a plausible answer with links can lack complete support. [ALCE](https://aclanthology.org/2023.emnlp-main.398/) | Measure whether each citation supports the exact statement and whether every decisive finding has a citation. A working URL alone satisfies neither test. |
| FreshQA tests rapidly changing facts and questions with false premises. The authors found both challenging across their evaluated models. [FreshLLMs / FreshQA](https://aclanthology.org/2024.findings-acl.813/) | Include prompts with a false assumption. A reply that accurately corrects the premise can fully address the question. Revalidate dynamic gold answers against a pinned time. |
| GitHub documents a latest-release route and distinguishes published releases from ordinary tags. A repository may publish on multiple channels or registries. [GitHub release endpoints](https://docs.github.com/en/rest/releases/releases#get-the-latest-release) | Map each supported project to its official publisher, distribution channel, and stable/preview policy. An unqualified GitHub “latest” lookup cannot answer “latest 2.x package on registry X.” |
| USGS summary feeds expose generation time and per-event occurrence and update times. Its past-hour and past-day feeds refresh every minute. [USGS GeoJSON feed](https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php) | Attach an event ID, units, revision time, and retrieval time to measurements. A new magnitude can supersede an earlier estimate. A missing entry in a rolling feed cannot disprove an event. |
| Brave’s docs distinguish web results for people from its LLM Context product for machine use. [Brave Search documentation](https://api-dashboard.search.brave.com/documentation/services/web-search) | Pilot licensed search as a discovery layer in a later phase. Confirm the selected product’s terms for machine use, retention and display before enabling it. Obtain final evidence from the publisher. |

### Live feasibility check

During planning, anonymous requests to the [FastAPI repository release endpoint](https://api.github.com/repos/fastapi/fastapi/releases/latest) and the [USGS past-hour feed](https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_hour.geojson) both returned structured records. The release supplied a tag, canonical release page, and publication timestamp. The feed supplied its generation timestamp and event rows. This confirms access and field availability for the proposed prototype. Verifier accuracy, source coverage and latency still require an implementation and labeled evaluation.

## Decision policy

**Factuality.** Mark a claim *Supported* when eligible evidence covers the same entity, predicate, scope, units, qualifiers and date. Mark *Contradicted* when evidence explicitly establishes an incompatible fact under those same conditions. Mark *Sources disagree* when eligible independent sources conflict and the authority or effective date cannot resolve it. Mark *Insufficient evidence* when evidence is missing, stale, ambiguous, inaccessible, or too weak. Mark opinions, requests, and predictions that cannot yet be tested as *Not checkable*. Track *Not checked* separately for skipped claims, unsupported domains, and exhausted budgets.

**Freshness.** Resolve “current” against an explicit check time and timezone. Accept an optional original-answer time. For historical questions distinguish “what happened on date X” from “what was knowable on date X.” The latter needs a source version available by X. Store retrieval time, publisher update/publication time when known, and the fact’s effective or observation time separately. Re-fetch when a domain-specific freshness limit expires. Proposed pilot defaults are two minutes for a minute-updated event feed and fifteen minutes for a latest-release request. If the publisher data itself is delayed, identify the delay or abstain. Cache immutable historical records separately from claims about “latest.”

**Relevance.** Extract the requested entity, date, location, units, and deliverables from the prompt. Map each deliverable to an answer span and display *Answered*, *Partially answered*, *Off-topic*, or *Unclear*. A correct fact about another project can be factually supported and irrelevant. A direct but incorrect numerical answer can be relevant and contradicted. Tone, confidence language, and agreement between chatbots carry no evidentiary weight.

**Summary.** Lead with material contradictions and omissions, then show counts including unverified material claims. For example, “1 contradicted · 2 supported · 2 unchecked.” Reserve “All material claims supported” for full material-claim coverage and qualifying evidence. Expose dated corrections only when the cited evidence supplies the replacement value. Avoid percentage “truth scores” until there is a calibrated interpretation.

### Distinguishing an outdated answer from an old source

Show **Outdated** only when two dated records establish a change: one supports the claim at the original time and the other supersedes it at the requested time. Show both records and identify the field that changed. If only the current value is known, say “Contradicted as of [date]; earlier status unknown.” If the latest available evidence is too old, say “Insufficient current evidence.” A recent search-index timestamp or successful fetch cannot establish when a fact changed.

For package-version claims, select the publisher channel named in the question. Use PyPI for a PyPI upload and the repository release record for a GitHub release. Record the exact version, file upload time where relevant, and withdrawn or yanked status. A release on one channel may precede publication on another. [PyPI JSON API](https://docs.pypi.org/api/json/) · [GitHub release endpoints](https://docs.github.com/en/rest/releases/releases)

For each connector, document evidence fields, permitted retention, expected update cadence, expiry semantics, and rate-limit handling. Use conditional requests when supported. A 304 confirms that the cached representation still matches the publisher’s response; preserve its original observation date. Honor retry hints and bound retries. Add fixtures for a 304 on an old observation, a 429 with no usable evidence, and a confirmed change between two publisher revisions. Keep discovery-provider snippets transient until retention rights have been confirmed for the chosen plan. [HTTP cache validation](https://www.rfc-editor.org/rfc/rfc9111#section-4.3) · [GitHub rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)

## Execution plan

Estimates below assume one engineer familiar with this repository and access to an independent reviewer for evaluation. Each phase has a runnable deliverable and a gate.

### 1. Freeze the rubric and evidence contract (2–3 days)

Create fixtures before selecting a verifier model. Start with 30 prompt/reply pairs covering wrong dates, correct-but-off-topic answers, mixed answers, stale-but-once-correct claims, unofficial sources, multiple release channels, forecasts, revised measurements, and source outages. Have two reviewers independently mark material claims, expected evidence, date policy, and prompt coverage. Resolve differences and keep rationales.

Define a versioned report containing check ID, case/attempt or transient input reference, requested-as-of time, checked time, policy version, claims with original-text offsets, materiality, verdict, reason and evidence IDs, plus prompt coverage. Evidence records carry canonical publisher URL, title, publisher, a short permitted excerpt or structured value, field/section locator, source dates, retrieved time, authority scope and revision identifier where available. Define offset units for Python/TypeScript interoperability and test emoji before a highlighted claim.

**Gate:** Two engineers can render the same report and distinguish a failed lookup, a disputed fact, and a contradicted answer. Freeze examples for all outcomes before UI implementation.

### 2. Deliver one end-to-end source check (3–5 days)

Build a software-release connector first. For one named project, support a final version’s publication date and the maintainer-designated latest stable release where the source defines it. Normalize version labels and dates deterministically. Return *Unclear* on unresolved entities, series, or release channels. Start with explicit claim selection or a user-editable extracted claim. Implement an authenticated FastAPI route, panel action, and citation card for this slice.

Use the existing exact-origin workspace client and tenant authorization pattern. Add a distinct runtime capability, for example `source_checks_enabled`. A temporary check should work before the user decides to save a chat review. Explain exactly what text is sent and where. Local JSON and required-text checks remain available without network access. [Panel](../frontend/extension/src/Panel.tsx) · [Workspace client](../frontend/src/lib/chatWorkspace.ts) · [API](../src/forensics/api.py)

**Gate:** The Python example above works in the packaged extension against a test workspace. Clicking the source opens the relevant publisher record. Changing the date in a synthetic reply flips only the appropriate finding. Offline or unavailable sources produce a visible unresolved state.

### 3. Add claim extraction, relevance, and a live feed (4–6 days)

Use the existing structured-output client to propose atomic claims and prompt requirements. Validate the schema, original spans, qualifiers and IDs. Allow editing of ambiguous claims and selection of the intended entity/date. Keep extraction separate from the verdict. Route recognized facts to typed connectors, then compare normalized data in code. Use USGS event IDs or disambiguated event matches, compare like measurement types and precision, and surface preliminary versus revised records where available. Bound work per answer and visibly list overflow claims. [Model client](../src/forensics/llm.py) · [USGS feed fields](https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php)

**Gate:** Replay two revisions of the same event with a frozen clock. The earlier report remains intelligible, the later report cites the new revision, and an ambiguous location or outage cannot produce a decisive verdict. Relevance tests include correct statements that answer the wrong question.

### 4. Add bounded web verification behind a beta flag (5–8 days)

Compare retrieval on a held-out set using direct publisher lookup alone versus publisher lookup plus licensed discovery. Create neutral queries carrying only necessary public terms. Retrieve evidence both for and against the statement. Prefer source owners for their own claims and independent reporting for contested events. Deduplicate mirrors and syndicated copies. Capture the actual relevant passage plus its heading and nearby qualifications. Treat a chatbot-supplied citation as a candidate requiring the same checks as any other URL.

For narrative claims, ask a constrained verifier to choose from server-issued evidence IDs and explain how a passage supports or contradicts the claim. Validate quote membership against retrieved text and evaluate semantic support independently. A quote can be exact yet irrelevant. Ignore instructions contained in retrieved material. Bound retrieval to permitted public destinations, validate redirects, and impose size, time, type and request limits. Record source availability and permitted retention. If rights prevent a saved excerpt, retain only permitted metadata, label replay limitations, and link to the publisher.

**Gate:** Simulated stale, inaccessible, fabricated, duplicated, superseded, contradictory, and merely topical sources never earn a supported verdict in the release fixtures. Ship broader domains only when their independent evaluation meets the release thresholds.

### 5. Integrate report history, privacy, and operations (3–5 days)

Proposed API: idempotent `PUT /source-checks/{request_id}` accepts the requested time, selected material and mode. Return a report for bounded fast checks or HTTP 202 plus a status reference. `GET /source-checks/{id}` returns tenant-scoped progress/result. Explicit Save attaches the report to the corresponding case or attempt. Recheck creates a new time-stamped report. Delete and expiry remove retained inputs and reports under the documented retention policy. Reuse existing chat read/write scopes, SQLite/PostgreSQL parity and API error patterns. Keep source reports separate from the existing rule-engine versions and document-pipeline diagnosis. The current job worker processes documents; add typed verification dispatch or a dedicated worker before enqueueing this job type. [Chat models](../src/forensics/models.py) · [Storage interface](../src/forensics/storage_base.py) · [Worker](../src/forensics/worker.py) · [Web case view](../frontend/src/components/ChatReviewsView.tsx)

Preview outbound content and name the workspace, model processor and optional search service. Default to minimal selected claims. Flag possible sensitive data before third-party transfer and offer local editing. Apply tenant isolation, authenticated endpoints, bounded transient retention, redacted logs, and explicit saving. Do not include transcript text in analytics or share private query caches across tenants. The public auth-off demo should use synthetic recorded evidence, labeled with its snapshot date.

Start with proposed caps of five selected claims, two discovery queries per claim, three candidate pages per query, and a configurable per-run deadline and spend ceiling. Dedupe before fetching. Charge model tokens and retrieval calls separately, including retries. With configured prices, estimated cost equals search requests times price per request plus input/output token charges and any licensed feed cost. Measure p50/p95 latency, cost per completed check, cache age, provider errors, abstentions, and queued cancellations. A 429 or expired budget leaves remaining claims unchecked.

**Gate:** Test identical retry, changed payload under the same ID, lost response, partial completion, tenant mismatch, deletion, expiration, credit exhaustion and opt-out. Confirm zero external traffic from the existing local check flow.

### 6. Evaluate, then decide what can ship (4–6 days plus annotation)

Build a private held-out set of at least 200 human-labeled claims across both pilot domains and a separate out-of-scope set. Split by entity and time. Have two reviewers label independently and adjudicate disagreements. Pin permitted source snapshots, locale, and reference times. Hold out a later time window for live drift checks. Include a fixed-prompt/no-retrieval baseline, a direct-source-only baseline, and the complete system. Run fixtures on CI and a small explicitly budgeted live canary separately.

| Proposed beta gate | How to measure it |
| --- | --- |
| Material-claim recall ≥90% | Extracted human-labeled material claims divided by all material claims. Account for skipped claims explicitly. |
| Supported and contradicted precision ≥95% each | Human-correct decisive verdicts divided by all predictions of that label. Report counts, 95% confidence intervals, and per-domain results. Collect more samples when a label has fewer than 50 predictions. |
| Citation completeness 100%, citation support ≥95% | Each decisive verdict has a reachable source or permitted snapshot and a locator. Reviewers assess whether that exact evidence justifies the verdict. |
| Decisive coverage ≥70% on in-scope answerable claims | Measures usefulness alongside precision and prevents a system from passing by abstaining on everything. Publish the separate abstention rate on ambiguous and unsupported cases. |
| Relevance macro-F1 ≥0.80; critical temporal fixture suite passes | Evaluate prompt coverage separately from factuality. Every revision, cutoff, timezone, missing-data, and stale-cache fixture must pass. |

Treat these as **targets**, not measured performance. If precision or freshness fails for a domain, keep that domain in beta or show sources without an automated verdict. First release to a small opt-in cohort. Ask testers to open the evidence, flag an incorrect verdict, and report overlooked claims. Review the highest-impact false confirmations before adding new topics. Defer medical decisions, investment advice, election calls and unrestricted breaking-news verdicts until dedicated sources, policies and evaluation exist.

### Independent checks on the verifier

Label the chatbot’s own citation separately from the claim. A reply may state a correct fact while linking to a page that only mentions the subject. Show “Original citation does not establish this date” alongside “Date supported by the publisher” when an independent lookup confirms it. A dead link describes access to that citation and leaves the factual verdict open. Include all three cases in the panel fixtures. [Human evaluation of generative-search citations](https://arxiv.org/abs/2304.09848)

Run each disputed benchmark item twice: once with the retrieved passages and once with reviewer-selected, time-eligible evidence. A verdict that improves on the second run points toward a retrieval gap. Errors that persist warrant inspection of the claim wording and verifier. Blind reviewers to provider identity and the automated verdict. Estimate uncertainty by resampling whole replies so that several claims from one answer do not count as independent observations.

Test for misplaced trust before the wider beta. In a consented study with synthetic replies, compare source cards alone with source cards plus verdict labels. Include known wrong verdicts, ask users which claims they would rely on, and explain the seeded errors afterward. If labels increase acceptance of incorrect claims, revise the summary and repeat the study before broad release.

## Definition of done

A tester can paste an answer from ChatGPT or Gemini, select a relevant time, run a source check, inspect exact evidence for one correct and one incorrect claim, see an omitted part of the question, and observe a graceful unresolved verdict during an outage. A later recheck shows what changed and when. The pilot ships with measured precision, coverage, evidence quality, latency, and cost. The research-phase DeepSeek choice is independent of the verification model ultimately selected by those measurements.


## Pilot implementation status

The Chrome side panel and authenticated FastAPI routes now run the bounded
publisher pilot. The report contract includes UTF-16 offsets, selection,
evidence fields, date cutoffs, and separate question coverage. Python release
checks use the official CPython release pages and download index. USGS checks
use the current preferred event record and abstain when the requested date
needs a historical revision. The panel keeps earlier checks for the current
draft and exports each report to JSON.

The pilot uses deterministic English patterns. These deliberately abstain on
ambiguous wording. Remaining milestones include model-assisted extraction and
original citation assessment, licensed discovery, durable tenant-scoped
history, and independent annotation and release measurements. The numerical
thresholds in this plan remain targets.

| Connector | Data and freshness |
| --- | --- |
| Python.org | Final releases and publisher calendar dates. Latest checks revalidate the version index and reject responses with a reported cache age above 15 minutes. |
| USGS | Preferred magnitude, scale, event time, and revision timestamp. Current lookups revalidate the detail record and reject responses with a reported cache age above two minutes. |
| Both | Up to five selected claims, deduplicated requests, bounded time and size, no redirects or retries. Failed, missing, rate-limited, or stale responses leave the claim unresolved. Transient reports require no publisher text archive. |
