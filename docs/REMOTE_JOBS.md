# Remote program management jobs

The Remote Jobs tab is independent of the main Jobs shortlist. Matches require:

User preference excludes Amazon/AWS from this tab and its processing. Historical scores/application records and the main Jobs tab remain intact.

- Program-management responsibilities, including TPM, EPM, broader PM, PMO and portfolio leadership titles.
- A US-based work location. Foreign-only and unknown-US locations are outside this board.
- No explicit on-site/hybrid requirement. Missing remote-work wording is listed with a confirmation note.
- A published applicable annual USD base maximum of at least $100,000, inclusive, or missing pay listed with a note.
- A current validated Strong or Middle **career_fit** under the approved private skill.
- A current source listing or an independently verified active employer posting.

Missing pay or remote-work wording does not hold assessment or completion: Strong/Middle career-fit results appear on the board with explicit notes. Missing job descriptions, failed assessments and unavailable source listings remain honestly unassessed or unresolved. Confirmed mismatches and closed postings have an explicit audit reason. Unknown company stage does not prevent discovery. Investor portfolio provenance is labelled as a discovery source and does not assert company stage.

## Data flow

The private Downloads/job-fitment-check.md applies ONLY to Remote Jobs through JOBSEARCH_REMOTE_FITMENT_SKILL. The source file stays intact. Its effective remote policy incorporates the user's override: annual USD base MAXIMUM at least $100K, inclusive, for both listing and rating; floors/midpoints do not downgrade an otherwise suitable role, and missing pay is informational. The main tab keeps its original skill and $250K rules.

Remote mode `validate` stages readable in-scope sample results without changing active ratings. After review, remote mode `activate` verifies the same skill, candidate evidence and job inputs, then activates `remote_fit_policy.json`. Independent `remote_skill_fit_scores.json` and `remote_skill_fit_state.json` protect new results from older in-flight workers. Changed skill content requires fresh semantic review; unchanged inputs reuse the private cache and retain the paid-attempt ceiling.

Explicit employer workplace metadata (Hybrid/OnSite) overrides an isRemote flag, a generated Remote location prefix, and generic body text. Ashby workplace fields are retained through collection and cached snapshots. `python -m src.refresh_workplace` repairs saved Ashby workplace facts once per employer board without AI or changing assessment identities.

Verified workplace facts are persisted independently in `docs/remote_workplace_checks.json`, bound to the job snapshot and source-check timestamp. Publication reapplies them before classifying any older assessment checkpoint, preventing an in-flight worker from restoring a false remote label. Newer employer workplace checks supersede older facts.

1. `src.poll` collects the raw employer/public-feed/discovery results before the main seniority/title screen. Broad remote role queries live in `config/discovery.yml`; learned ATS boards use the existing persistent registry and source rotation.
2. `src.remote_program_jobs.collect` builds `docs/remote_jobs.json`. ATS descriptions are stored as remote-specific metadata so existing main assessment snapshots do not change. Description checks are bounded, cached by posting input and fairly shared between visibly remote roles and roles whose work arrangement is only in the description. Failed sources and deferred work are reported.
3. The existing serialized `fit.yml` worker runs `src.remote_assess` after the main lane. There is no competing assessment workflow. Unfinished remote batches automatically continue through the same worker and watchdog.
4. `docs/remote_fit_scores.json` and `docs/remote_fit_state.json` retain remote outcomes and public retry state. The existing private semantic assessment cache and reservation ledger remain authoritative. No forced rescoring or attempt reset is used.
5. The checkpoint publisher merges both lanes and recomputes the remote view against the latest main/remote scores. Publication reports previously qualified rows that changed status and their reasons.

The existing assessment cutoff still limits **new paid processing**, not collection or reuse of valid saved reviews. A lower UI salary threshold does not alter the private fitment skill or invalidate existing assessments. Remote eligibility is derived from career fit separately from the original main salary recommendation.

## Navigation and saved actions

Reviewed results, Waiting/processing, Blocked and Excluded/closed have separate views. Results default to all active posting dates and $100K maximum-or-higher or pay not published, with 25 rows per page. The tab includes level, source, startup provenance, company stage, US-state, employment, date, salary, status and text filters. Application/ignore actions use the existing authenticated private history, including known duplicate aliases.

## Coverage limits

Internet-wide completeness is unknown. Search-index truncation, failed/partial sources, description budget deferrals and unmatched email-alert references remain visible. An unobserved posting is not automatically closed; bounded independent checks confirm 404/410 closure or verify supported employer detail before restoring it.

Hourly pay is annualized only with explicit annual paid hours; the UI identifies that calculation. Equity, bonuses, inferred pay and foreign-currency bands never establish the USD base threshold.

## Processing and completion

The remote worker freezes a cohort at the start and admits new discoveries to a subsequent batch. It verifies public employer facts with up to 16 concurrent checks, then starts with six concurrent approved-skill assessments and ramps toward a remote-only cap of 24 after successful waves, backing off after partial failures for a ten-minute admission budget. The old six-jobs-per-workflow cap is removed. Outstanding work continues through the serialized workflow; no second writer or independent AI agent is needed.

Facts with a saved full employer description are parsed locally. Missing salary or remote wording is informational; once career-fit review completes, suitable US roles are finalized with visible notes. Unavailable job descriptions and failed assessments remain explicitly unassessed. The dashboard separates waiting/processing from genuine blockers and shows a fixed denominator, progress bar, new arrivals and measured assessments/minute. A batch is complete only when every member is finalized or outside the authorized assessment date scope. A failed assessment wave pauses automatic remote admission instead of spending across the entire backlog. Existing private reservations and the two-attempt ceiling remain unchanged.

Each assessment result is saved locally immediately and public checkpoints publish periodically and at exit. Concurrent collection preserves verification facts only when substantive employer inputs are unchanged. The time budget stops new admission; in-flight provider calls finish within existing request limits. Fifteen minutes is a performance target requiring live provider throughput measurement, not a guaranteed completion time.

## Validation

Python fixtures cover inclusive salary boundaries, semantic reuse without inference, remote geography/state restrictions, hybrid exceptions, total versus base pay, posting failures, retries, deduplication and source-backed stage classification. Browser/Node checks cover all three dashboard tabs, filtering, pagination, safe URLs, shared application status and mobile overflow. Run the existing shortlist guard before publishing as required by AGENTS.md.


Remote drain continuations use remote_mode=drain and skip main-tab scoring. An explicit remote_mode=resume clears only the provider pause, never attempt history. Content-review failures remain job-specific and cannot collapse the worker pool or stop unrelated jobs. Transport failures still back off and pause an entirely failed wave. Readable saved postings proceed with an open-status warning; missing descriptions and exhausted unrecoverable reviews remain visibly unassessed. Exhausted reviews get one cache-only repair check, without paid inference.

Finite processing outcomes: missing employer descriptions after bounded source/archive recovery, or exhausted unresolved reviews, are terminal `unassessed` records. They carry no Strong/Middle/Pass verdict, are never matches, and remain visible under Unassessed / manual review with job links and reasons. The progress bar measures finalized processing dispositions, including these explicit unavailable outcomes; its summary always shows the unassessed count separately. Explicit source recovery remains queued until its one-pass check finishes.

Remote assessments use rolling admission into the existing evidence executor, capped at 24 workers. A worker immediately takes another eligible job after finishing; slow results do not hold a whole wave. The monotonic deadline stops new admission without reserving or charging future jobs. Every completed review is privately durable before publication. Six consecutive transport failures stop admission; content validation and exhausted per-job budgets remain local to their jobs. Main Jobs scheduling and assessment identity are unchanged.

The browser reads compact remote_jobs_view.json, containing the same filters, table rows, salary evidence, outcomes, links and history keys. Full employer bodies stay in remote_jobs.json for backend assessment. Both are generated together; checkpoint publication regenerates the view from merged data. Conditional browser revalidation replaces cache-busting downloads. Older deployments can fall back to the full report when the view is absent.
