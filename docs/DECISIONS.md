# Decisions

Dated record of technical choices and the facts behind them. Newest entries go at
the top of each section. Re-check a fact before acting on it after its date.

## Toolchain

### 2026-10-18: Node 24, moving to Node 26 after 2026-10-28

Node 24 is Active LTS until 2026-10-20. Node 26 becomes LTS on 2026-10-28; bump
`.nvmrc`, `engines` and `@types/node` then.

### 2026-10-18: TypeScript pinned to 6.0.3

typescript-eslint 8.71.2 supports TypeScript below 6.1, and TypeScript 7.0 is too
new for the toolchain. Revisit when typescript-eslint supports a newer release.

### 2026-10-18: Worker tests use @cloudflare/vitest-plugin

`@cloudflare/vitest-pool-workers` is deprecated. Its replacement,
`@cloudflare/vitest-plugin` 1.4.4 (the `cloudflareTest()` plugin), works with
vitest 5.0.5.

### 2026-10-18: Install scripts allow-listed in package.json

npm 11.19 blocks dependency install scripts by default. Only esbuild and workerd,
which need theirs to fetch platform binaries, are approved in `allowScripts`.

### 2026-10-18: Worker `Env` type is generated

`wrangler types` writes `bot/worker-configuration.d.ts` (git-ignored). The
`pretypecheck` and `prelint` scripts regenerate it. Listing secret names under
`[secrets] required` in `wrangler.toml` keeps the output the same on every machine.

### 2026-10-18: nodejs_compat is not set explicitly

It is on by default for compatibility dates from 2026-08-04, and `wrangler.toml`
uses 2026-10-12.

## CI

### 2026-10-18: GitHub Action versions

checkout v7, setup-node v7, gitleaks-action v3. setup-uv no
longer publishes a floating major tag, so it is pinned to v10.3.0; bump it by hand.

### 2026-10-18: gitleaks-action without a licence key

gitleaks-action is free for repositories on personal accounts, so CI uses it with
only `GITHUB_TOKEN`.

### 2026-10-18: No AI attribution, enforced in three places

The `commit-msg` hook, CI (commit messages, PR title and body) and
`scripts/repo_guard.py tracked-files` (no AI-tool files such as `CLAUDE.md`) all
use the same rules in `scripts/repo_guard.py`.

## Config and taxonomy

### 2026-10-18: config/ layout and loading

`config/taxonomy/job_titles.yaml` and `tracks.yaml` are the owner's files, copied
unchanged (their SHA-256 sums match the originals). Matching rules live beside
them in `title_rules.yaml`; tunables in `app.yaml`; skills and Bangladesh places in
`skills.yaml` and `locations.yaml`. Every file is validated by a pydantic model
that rejects unknown keys, and `jobhunt validate-config` runs in CI. Cross-file
rules (track domains exist and are selectable; every `include_titles` entry is in
`job_titles.yaml` verbatim) are checked at load time.

The taxonomy marks the seniority ladder with `kind: seniority_ladder`; code reads
that field instead of a hard-coded slug.

### 2026-10-18: Python dependencies

pydantic 2.13.5 (2.14 was ten days old), PyYAML 6.0.3 with types-PyYAML,
RapidFuzz 3.14.6, Hypothesis 6.170.1 for property tests.

### 2026-10-18: Title matching design

Exact -> alias -> fuzzy, then (in the extraction phase) a batched LLM classifier
for what is left.

- Both sides go through one normalizer: segments that are only places, work-mode
  words or job codes are dropped; abbreviations expand; "engineer", "developer"
  and "programmer" fold together; seniority words at either end become a
  separate signal. The match key ignores word order but keeps repeats.
- Aliases are taxonomy titles without brackets or a dash qualifier.
- Fuzzy matching repairs typos with RapidFuzz, then scores IDF-weighted token
  overlap. Plain token-set ratio was rejected: it scores "Civil Engineer" close to
  "Software Engineer". Listing words that the candidate lacks cost full weight
  unless they belong to the candidate's domains. A candidate must share the
  listing's role noun (last word).
- A bracket-free or segment variant of a listing title is tried only when every
  word it drops is a taxonomy word, so "Production Engineer (Garments)" never
  becomes "Production Engineer".

### 2026-10-18: Title matching calibration

Measured on `pipeline/tests/data/title_cases.txt` (390 real-world titles, labels
written before tuning) and `non_cse_titles.txt` (64 non-CSE titles):

| min_similarity | correct | wrong domain | unmatched | non-CSE matched |
| --- | --- | --- | --- | --- |
| 0.65 | 96.4 % | 5 | 9 | 3 |
| **0.70** | **95.6 %** | **4** | **13** | **2** |
| 0.75 | 94.4 % | 3 | 19 | 2 |
| 0.80 | 93.8 % | 3 | 21 | 0 |

0.70 is used (re-measured after one-word titles stopped matching fuzzily; see
the gates section). The 4 wrong-domain cases land in an adjacent domain (for example
"Applied Scientist" in data science). The 2 non-CSE matches ("Industrial
Engineer", "IT Sales Executive") are on `non_cse_exclusions`, which the CSE gate
applies. Unmatched titles use words the taxonomy lacks ("CodeIgniter", "Cloud
Architect") and go to the LLM classifier. Re-run the table after any rule change.

### 2026-10-18: build-shared is a CLI command

The brief suggested `scripts/build_shared`. It is `jobhunt build-shared` instead,
so it reuses the config loader and its validation. It writes
`bot/src/generated/config.json` (domains, tracks, skills, preferred cities), and CI
fails if the committed file is stale.

## Database

### 2026-10-18: Cloudflare D1 facts (Workers Free plan)

Checked in the D1 docs and in wrangler 4.151.1's source:

- REST endpoint `POST /accounts/{account}/d1/database/{database}/query`, body
  `{sql, params}` or `{batch: [{sql, params}, ...]}`; one `sql` string may also
  hold several `;`-separated statements. Batched statements run as one SQL
  transaction.
- Limits: 500 MB per database, 5 GB per account, 5 million rows read and 100,000
  rows written per day (reset 00:00 UTC; queries fail until then), 50 queries per
  Worker invocation, 100 bound parameters per query, 100 KB per statement, 2 MB per
  row. The brief's "5 GB" is the account total, not one database.
- The Cloudflare API allows 1,200 requests per five minutes per user and answers
  429 with Retry-After. `D1HttpBackend` retries 429, 5xx and network errors with
  backoff and honours Retry-After.
- Foreign keys are always enforced and can't be turned off by queries (a
  migration may use `PRAGMA defer_foreign_keys = on`). The SQLite backend
  switches them on to match.
- `d1_migrations(id, name UNIQUE, applied_at)`; wrangler runs each file together
  with the INSERT that records it, from `migrations_dir` (files `NNNN_name.sql`).
  `jobhunt.db.apply_migrations` copies this exactly.
- `database_id` is optional in `wrangler.toml`, so the id stays out of the repo.

To verify against a live database in the automation phase: the REST docs type
`params` as strings, while the backend sends JSON numbers and nulls.

### 2026-10-18: Schema conventions

STRICT tables (column types enforced in both D1 and SQLite), ISO 8601 UTC text
timestamps, CHECK constraints on enums and `json_valid` on JSON columns.
Product defaults (minimum score, delivery mode, caps) are not schema defaults:
the application writes them from config.

Additions to the brief's data model:

- `notifications.fingerprint` with `UNIQUE (user_id, fingerprint)`, so a job seen
  on two boards reaches a user once, even across overlapping runs.
- `job_domains.is_primary` with a partial unique index: one primary per job.
- `jobs.remote_eligibility_evidence` for the location gate's quote.
- `user_prefs.include_adjacent` (the per-user adjacent-domains toggle) and
  `preferred_cities_json` (the soft city preference, apart from the location gate).
- Deleting a user cascades to prefs, profile, matches, notifications, feedback and
  audits, which is what `/delete` needs.

### 2026-10-18: One async database interface

`jobhunt.db.Database` has `query`, `execute`, `batch` (atomic) and
`execute_script`. `D1HttpBackend` (httpx 0.28.1) serves production;
`SqliteBackend` serves development and tests. `open_database` picks D1 when
`CLOUDFLARE_ACCOUNT_ID`, `D1_DATABASE_ID` and `CLOUDFLARE_API_TOKEN` are all set,
else `JOBHUNT_SQLITE_PATH`. Constraint violations raise `ConstraintError` on both.
The Worker uses the D1 binding directly through `bot/src/db/` with prepared
statements; its tests apply the same migrations with `applyD1Migrations`.

## Sources

### 2026-10-18: Fetching

httpx 0.28.1 with HTTP/2 (h2 4.4.1). One `Fetcher` per run: per-host concurrency
and minimum spacing between requests (overrides per host in `sources.yaml`),
retries on 429/5xx/network errors with jittered exponential backoff, Retry-After
honoured but capped, other 4xx fail at once. Feeds that return their whole list in
one response use conditional GETs; the validators live in `source_state.state_json`
per URL, since several sources poll more than one URL (migration 0002). Sources run
concurrently; one failing never stops the others.

### 2026-10-18: Source terms decide what is enabled

Checked each site's terms and robots.txt (details in docs/RUNBOOK.md):

- Enabled: BDJobs, Remote OK, We Work Remotely, Jobicy, Working Nomads, Himalayas.
  Their attribution and Apply-link rules are recorded in `sources.yaml` and will
  shape the alert message.
- Remotive is implemented but disabled: its terms forbid using its jobs to collect
  signups and ask for at most four requests a day. The owner can enable it.
- Himalayas forbids passing its jobs on to "other job boards, aggregators or job
  search engines". A bot that delivers jobs to its own users, with Himalayas
  credited and Apply on Himalayas' link, is the integration their clause 113
  allows ("personal and commercial integrations"), not a further job board.

### 2026-10-18: BDJobs by category, not by keyword

The search API's `category=8` (IT/Telecommunication) covers the whole IT market
(about 300 open jobs) in four pages, instead of hundreds of keyword searches.
`postedWithin` keeps incremental runs small; details are fetched only for jobs not
yet stored. A bootstrap run of ~300 detail requests at 1.5 s spacing takes about
eight minutes, inside the brief's ten-minute bootstrap target.

### 2026-10-18: Fixtures are recorded, not hand-written

`jobhunt fetch --record` saves real responses; tests replay them through the same
`Fetcher`, so parsing and paging are tested end to end without network access.
Fixtures are trimmed to a few items, and emails and phone numbers in job text are
replaced with `[email]` and `[phone]`.

### 2026-10-18: Company boards, HN and LinkedIn

- Company boards are one source (`company_boards`) over a verified company list,
  so adding a company is a config change. Job ids are `<ats>:<token>:<id>`.
  Workable's v3 list endpoint is POST-only; its public widget API
  (`/api/v1/widget/accounts/<token>?details=true`) gives the same jobs with
  descriptions in one GET. SmartRecruiters (not in the brief's list) was added
  because a Dhaka employer (Polygon Technology) uses it.
- Seven companies passed the check; most well-known remote employers did not,
  because their current roles are region-restricted.
- HN keep/skip patterns live in config. A post's title is never invented: with no
  role segment, the poster's own first line is the title.
- LinkedIn alerts are read over IMAP, read-only, and only when the owner's IMAP
  variables are set (`required_env`: such a source is "not configured", never
  "failed"). The parser was written against a synthetic email until a real,
  redacted one is available.

## Normalization and storage

### 2026-10-18: Listings to jobs

- Descriptions become plain text (`html_to_text`): block tags become line breaks,
  list items keep a "• " bullet, entities and double-escaped HTML are decoded,
  NFKC, spaces collapsed. Stored text is capped at `jd_max_chars_stored` at a word
  boundary; `jd_max_chars_llm` is the extraction phase's cap.
- Canonical URLs drop tracking parameters (`normalization.tracking_params`),
  lower-case scheme and host, drop the fragment and sort the remaining query.
- Fingerprint = sha1(company | title key | seniority | city). Company names drop
  configured suffixes ("Ltd", "Limited", ...); the title key comes from the same
  normalizer the taxonomy uses, so "Sr. Software Engineer" and "Senior Software
  Developer" agree, while seniority keeps a senior and a junior opening apart;
  the city is the Bangladesh district a location names ("Gulshan" and "Dhaka" are
  both `dhaka`), else the first part of the location, else "remote".
- Fields with no column (work mode, employment type, salary, restrictions, tags,
  source extras) go to `jobs.listing_json` (migration 0003), so later stages can
  re-process a job without fetching it again.
- Upserts keep `first_seen_at`, refresh `last_seen_at`, keep the earliest known
  posting date, and replace the description only with a longer one: a job seen
  again without its details request never loses its full text.

## Gates

### 2026-10-18: Three answers, not two

Each gate returns pass, fail or `needs_facts`. `needs_facts` means the listing
alone can't decide (a remote job with no stated eligibility, a tech title the
taxonomy doesn't know, no posting date); such a job stays open, goes to LLM
extraction, and the gate runs again on the extracted facts. Gates are pure
functions; `jobs/gating.py` stores every result with its reason and quote in
`jobs.gates_json` (migration 0004), the first failure as `filter_reason`, the
title match in `job_domains`, and the location quote in
`remote_eligibility_evidence`.

### 2026-10-18: CSE gate

- The owner's `non_cse_exclusions` match whole words on normalized titles.
  An entry with "(Non-X)" ("Sales Engineer (Non-Software)") is a "depends": a title
  without X goes to extraction instead of failing. Found on real data: "Ubuntu
  Sales Engineer" at Canonical is software sales.
- Unknown titles go to the LLM only with a tech word in the title
  (`cse_gate.tech_signals`). On 938 live jobs this cut LLM-bound titles from 509 to
  about 127 ("Video Creator", "Client Advisor" fail as `no_tech_signal`). Listing
  tags were dropped as a signal: Remote OK tags nearly everything "technical".
- One-word titles ("Analyst", "Head of Growth" once seniority is stripped) are
  matched exactly or not at all; fuzzy matching on one word gave wrong domains.

### 2026-10-18: Location gate

- Strict by default, each eligibility entry judged on its own: any entry that names
  a Bangladeshi place, or says worldwide/anywhere without naming another country or
  region, passes the job. "Home based - EMEA; Home based - Worldwide" passes;
  "REMOTE (Worldwide: US / Canada / Europe)" does not.
- Places come from data: Bangladesh from `locations.yaml`, everything else from
  `geography.yaml` (84 countries with spellings and cities, regions, worldwide
  phrases, remote words, time-zone markers, filler words). Aliases of up to three
  capitals ("US", "EU") match only in capitals, so "join us" is not the US.
- An unknown place on a non-Bangladesh source fails (`not_bangladesh`): it is
  neither Bangladesh nor worldwide. On BDJobs an unknown place passes unless a
  foreign place or overseas note shows up (defect D5).
- Time-zone requirements never reject; they are returned as warnings for the
  message.

### 2026-10-18: Freshness and seniority

- Freshness is judged in Asia/Dhaka: posted at most `max_age_days` (10) ago,
  exactly 10 days included; deadline not passed. With no posting date: only a
  future deadline, first seen within 10 days, outside a bootstrap run. LinkedIn
  alerts have no posting date; the alert's send time stands in for it.
- The seniority gate is per user and lives in config (`seniority_gate`): blocked
  title seniority per level, a maximum years gap, and default years per level.
- Jobs from a source's first run are stored with `seeded: true` and never notified.

### 2026-10-18: Measured

- BDJobs bootstrap (303 IT jobs with details): 459 s, within the 10-minute target.
- On 938 live jobs from the other sources: 70 passed every gate, 127 need
  extraction, the rest were filtered (320 no tech signal, 193 too old, 183
  region-restricted, 24 not in Bangladesh, 17 regions without Bangladesh, 4 non-CSE
  titles).

## Extraction

### 2026-10-18: Providers and models

Both providers serve OpenAI-compatible chat completions with strict JSON-schema
output (`response_format: json_schema, strict: true`):

- Gemini: `https://generativelanguage.googleapis.com/v1beta/openai`. Current
  models `gemini-3.8-flash` and `gemini-3.5-flash-lite`; reasoning can't be turned
  off on Gemini 3, so `reasoning_effort: low`. Free-tier limits are shown only in
  AI Studio for a key's project, so `config/llm.yaml` holds conservative
  placeholders to replace once a key exists. Free-tier inputs may be used to
  improve Google's products: job text only, never CVs.
- Groq: `https://api.groq.com/openai/v1`. `openai/gpt-oss-120b`,
  `qwen/qwen3.8-27b`, `openai/gpt-oss-20b`: 30 requests/min, 8K tokens/min,
  1,000 requests and 200K tokens a day each. Strict mode needs every property
  required (optional ones nullable) and `additionalProperties: false`;
  `strict_schema` produces exactly that from the pydantic model.

Not yet verified live: no keys were available. Owner action: add
`GEMINI_API_KEY` and `GROQ_API_KEY`, then run `jobhunt enrich --limit 5` and
check the answers.

### 2026-10-18: Budget

`llm_usage` keeps daily requests and tokens per model across runs; per-minute
requests and tokens are tracked in memory for the run. A model is skipped
before a request would pass 95 % of a daily limit (`daily_safety_margin`), the
budget waits up to `max_wait_seconds` for per-minute room before moving on, and a
429 skips that model for the rest of the run. Groq's 8K tokens/minute allows
only two or three extractions a minute per model, which the budget spreads over
the chain.

### 2026-10-18: Facts are grounded

- `prompts/extraction.v1.md` (v2 since, below): facts only, a verbatim quote next to every fact,
  temperature 0, the schema pinned to the taxonomy's domain slugs. A schema miss
  gets one retry with the validation error.
- The grounding validator resets any fact whose quote isn't in the posting
  (fuzzy match at least 90 after normalization), and also requires every number
  in a quote to be in the posting and `min_years` to be in its quote: a test
  showed fuzzy matching alone accepting "5 years" for "1 year". Skills must
  appear in the posting; known ones become skills.yaml ids.
- Years and deadline are cross-checked against a regex and the listing;
  disagreements go to `gates_json.audit_flags` for the auditor.
- Facts are cached in `job_facts` by an input hash (prompt version, title,
  company, location, description); a job is re-extracted only when that changes.

### 2026-10-18: Rules-only facts never decide a gate

When no model has room, `extract/rules.py` produces facts from regex and the
vocabulary (years only next to "experience", degrees, non-ambiguous skills,
structured fields). They are stored for scoring, but gates keep their listing
verdict and the job is extracted again by an LLM on a later run. Skills that are
ordinary words ("R", "Unity", "Excel") are marked `ambiguous` in skills.yaml and
skipped by the rules.

### 2026-10-18: Title classification

Tech titles the taxonomy doesn't know are classified in batches of 25 into a
domain slug or "none" (`prompts/title_classification.v1.md`, v2 since), cached per
normalized title in `title_classes` (migration 0005). "none" filters the job
without spending an extraction call; a slug becomes a `job_domains` row with
method `llm`.

## Scoring

### 2026-10-18: The rubric is code and config, never the LLM

`config/scoring.yaml` holds every weight; `score/scorer.py` applies them to
grounded facts and the user's profile. Components are rounded to 2 decimals and
the total to 1 decimal with `Decimal` ROUND_HALF_UP, so the parts in a message
add up to the score shown. The config is checked at load time: weights sum to
10, each component's top value equals its weight, labels run down to 0.
`scorer_version` is stored on every match.

- Role: primary domain of a chosen track 3.0; a secondary domain or the track's
  `include_titles` 2.25 (the owner's example: the AI track gets Python and R
  developer roles); an adjacent domain 1.5 if the user keeps adjacent domains;
  otherwise a hard gate (a security-only user never gets a frontend job).
- Skills: (2 × must matched + nice matched) / (2 × must + nice) × 3; 1.5 when the
  posting lists none. Skills compare as skills.yaml ids.
- Experience: met 2.0; 1 year short 1.0; 2 years short 0.5; unknown 1.5; a job
  seniority that doesn't fit the user's level costs 0.5.
- Education: CSE/CS/IT/software or no degree required 1.0; any engineering or
  science 0.75; another specific field 0.
- Preferences (capped at 1): preferred city 0.5, work mode 0.3, salary shown 0.2.

Per-user hard gates: chosen tracks, the user's location choice (a worldwide
remote job needs "remote"; an on-site Bangladesh job needs "Bangladesh"; a remote
job open to Bangladesh suits either), job type, the seniority gate and scam
markers (`red_flags` in app.yaml). A pair failing a gate is counted in the run
summary, not stored.

Property tests (Hypothesis): adding a matching skill never lowers the score;
asking for more years never raises the experience points; the components always
add up to the score.

### 2026-10-18: Messages

`score/render.py` renders brief §7.3's alert and the "Why this score?" view as
Telegram HTML from `locales/en.json`: every word is in the locale, every number
comes from the stored breakdown, values are escaped (`& < >`) exactly once, and
each alert credits its source ("via Jobicy"), as the sources' terms require.
Jobs scored on rules-only facts say "Quick match: AI review pending". A test
checks the locale covers every label, enum value and rule the renderer can hit.

## Notifications

### 2026-10-18: Outbox, then send

`jobhunt match` stores matches and queues one `notifications` row per new match
at or above the user's minimum score; `jobhunt notify` sends what is queued. The
row is unique per (user, job fingerprint), so a job seen on two boards, or
matched by two overlapping runs, is sent once. Seeded jobs (a source's first
run) and users who are not active get no rows.

Sending re-checks freshness and the deadline, honours delivery mode (instant
users every run, digest users on the digest run or `/digest`) and quiet hours,
and sends at most `max_per_cycle` full alerts per user; the rest go out as one
list. Every row ends sent (with Telegram's message id), failed (with the error;
retried on later runs up to `max_attempts`) or skipped (with the reason), and
the run's counts say exactly that: a failed send is never counted as sent.

### 2026-10-18: Telegram limits

The Bot FAQ allows about 30 messages a second overall and one a second per chat;
the client stays under both (25/s, 1.1 s). A 429 waits Telegram's `retry_after`,
5xx and network errors back off, and a 403 marks the user blocked so they get
nothing more. Messages use HTML with link previews off. Inline buttons send
`<code>:<match id>` (codes in `config/app.yaml`, shared with the Worker through
build-shared), well under Telegram's 64-byte `callback_data` limit.

## Bot

### 2026-10-18: grammY on the Worker, webhook only

grammY 1.46.0 (the Workers build, chosen by wrangler's bundler conditions) and
zod 4.6.5 (the newest release more than two weeks old). The Worker checks the
webhook secret in constant time, ignores anything but private chats, and always
answers 200 once the secret is right: a retried update would repeat whatever
part of it already ran, so errors are logged instead. One `Bot` per isolate;
`getMe` runs once, on the first update that needs it.

### 2026-10-18: Onboarding is a stored draft

Onboarding and /settings edit a draft in `users.onboarding_state`, so a
half-finished setup survives restarts and isolates. Every button carries a
short action (`o:t:3` toggles the fourth track) that is valid on one step only;
a press on an older menu gets "out of date" and changes nothing. The state
machine (`onboarding/draft.ts`) and the menus (`onboarding/view.ts`) are pure
and tested on their own. Saving writes `user_prefs` and `user_profiles` in the
shape the pipeline reads, and ends the draft, in one batch. Option lists,
defaults and limits are in `config/app.yaml` (`bot`); every word is in
`locales/en.json`.

### 2026-10-18: "Why this score?" is rendered by the pipeline

`matches.why_html` (migration 0006) holds the pipeline's rendering of the
explanation, made when the match is stored. The Worker shows that text as is,
so its numbers are exactly the stored breakdown (brief §7.3) and the renderer
exists once, in Python.

### 2026-10-18: Per-user limit in D1

`rate_limits` keeps one fixed one-minute window per user (one upsert per
update). Over the limit, a button gets a "slow down" popup and a message gets
one "slow down" reply per window; the rest are dropped. An in-isolate counter
would cost nothing but resets whenever Cloudflare moves the user to another
isolate.

### 2026-10-18: The bot asks the pipeline through repository_dispatch

Backfill after onboarding (and, later, CV parsing and /digest) runs in the
pipeline. The Worker sends a `repository_dispatch` event with a fine-grained
PAT limited to this repository; GitHub requires Contents read and write for
that endpoint. Without the token the bot still works and says the first
matches come with the next scheduled run.

### 2026-10-18: Alert buttons check ownership

Every alert button carries `<code>:<match id>` (codes shared with the
pipeline). The Worker answers only when the match belongs to the user pressing
it; anything else gets "no longer available", whether the match is someone
else's or gone. Applied and Save toggle; Hide records the feedback and deletes
the alert (Telegram allows that for 48 hours); 👍 and 👎 replace each other, and
👎 asks for one of `bot.feedback_reasons`.

### 2026-10-18: CVs go to Groq only, after consent

Gemini's unpaid tier may use prompts to improve Google's products, and human
reviewers may read them; its terms say not to send personal information
(ai.google.dev/terms). Groq does not keep inference inputs by default or train
on them (console.groq.com/docs/your-data). So CV text is sent only to Groq, the
bot asks before doing it, and the pipeline deletes the text once parsed. The
Worker never handles the PDF: it keeps Telegram's file id and dispatches
`parse-cv`. A CV sent during setup completes the skills step; skills it yields
are kept when setup ends with none typed.

### 2026-10-18: /broadcast and /digest run in the pipeline

A Worker on the free plan may make 50 subrequests per request, too few to
message every user, and alerts are rendered in Python. So `/broadcast` (after a
preview, admins only) and `/digest` dispatch events and the pipeline sends,
within Telegram's limits. `/digest` checks first that something is waiting.

## Automation

### 2026-10-18: Two Worker crons, the rest in the pipeline

The free plan allows five Cron Triggers per account; the Worker uses two: every
10 minutes it sends `repository_dispatch run-pipeline`, and hourly (at :05) it
checks the heartbeat. The daily digest needs no cron of its own: each digest
user is served by the first run after `notifications.digest_time`, which needs
no extra state (the last `sent_at` says whether today's digest went out).
Daily housekeeping likewise runs in the first run of each local day. Which cron
does what is set in `wrangler.toml`'s `[vars]` next to the expressions, so no
cron string lives in code. `pipeline.yml` keeps a `7,37 * * * *` schedule as a
fallback.

### 2026-10-18: Overlapping runs can't double-send

Full runs share one concurrency group; a user's job (backfill, CV, digest,
broadcast) gets its own, so it starts at once instead of replacing a pending
run (GitHub keeps one pending run per group and cancels the older one). They
can overlap with a full run, which is safe: `matches` inserts skip a pair
another run stored first, `notifications` is unique per (user, fingerprint),
and the sender claims each row with a lease (`lease_id`, `lease_until`;
migration 0007) in one `UPDATE ... WHERE lease is free` statement per row, so
exactly one run wins a row. A lease that runs out (the run died) frees the row.

### 2026-10-18: A user's first matches are a backfill

Whichever run scores a new user first (the backfill job or a scheduled run),
only their best `backfill_top_n` matches are queued, seeded jobs included; the
rest are stored and never queued. Without this, a scheduled run that beat the
backfill job would queue every current match. (Changed 2026-12-05: the
backfill now lasts until that many notifications are queued; see below.)

### 2026-10-18: Payloads never reach the public logs

The repository is public, so its Actions logs are too. `pipeline.yml` passes
`$GITHUB_EVENT_PATH` to `jobhunt event`, which reads and validates the payload
(pydantic, strict) itself, so user ids never appear on a command line or in an
`env:` block. The step summary has counts and source names only.

### 2026-10-18: Deploy uploads the Worker's secrets

`wrangler deploy --secrets-file` (wrangler 4.151.1) uploads secrets with the
version, additively, so the Worker's secrets live in GitHub secrets like the
pipeline's and a rotation is one `gh secret set` and a deploy. The file is
written to `$RUNNER_TEMP` and removed. GitHub reserves secret names starting
with `GITHUB_`, so the dispatch token is the GitHub secret `GH_DISPATCH_TOKEN`
and the Worker secret `GITHUB_DISPATCH_TOKEN`. The D1 id is added to a copy of
`wrangler.toml` in the runner, never committed.

### 2026-10-18: set_webhook in TypeScript, run by Node directly

`bot/scripts/set_webhook.ts` runs with `node` (Node 24 strips types natively),
so the deploy job needs nothing beyond npm ci. The request-building part
(`telegram-setup.ts`) is pure and tested in vitest; the script calls
`setWebhook` (secret token, `allowed_updates` message and callback_query),
`setMyCommands` (from `bot.commands` in the locale) and checks
`getWebhookInfo`. The webhook path is `bot.webhook_path` in `config/app.yaml`,
shared with the Worker's router.

### 2026-10-18: CV reading

`jobhunt.cv.parse`: pypdf 6.19.0 reads at most `cv.max_pages` pages; under
`cv.min_chars` characters means an image-only scan, and the user is told so.
Only providers with `trains_on_inputs: false` may see the text (Groq today).
The answer is grounded like job facts: each skill must appear in the CV, and the
years and education quotes must match it; a summary with contact details is
dropped. Skills are merged with any the user typed. Years go to
`user_profiles.years_experience` (migration 0007), which the pipeline owns, so a
CV read before setup ends isn't overwritten; a years value in `user_prefs` wins.
The Telegram file id is cleared whatever the outcome.

### 2026-10-18: Logs

The CLI logs one JSON object per line with the Actions run id. httpx's request
log is turned down to WARNING, because Telegram API URLs contain the bot token.

## Evaluation

### 2026-10-19: The evaluator runs the real pipeline

`jobhunt eval` stores each golden job in an in-memory SQLite database and runs
the production code on it: gates, enrichment (title classes and facts), gates
again, then the scorer for every profile. Only the hard-gate oracle is
independent: it applies the product's hard rules (CSE, location, tracks,
seniority) to the hand-checked labels, so a wrong extraction that lets a job
through shows up as a violation. The clock is the latest `seen_at` in the set.
Recorded answers are keyed by a hash of the system and user messages; with
recordings the per-minute and daily limits are lifted, live runs keep them.
Metrics: field accuracy (the domain counts when the system's primary is any
labelled domain), skills precision/recall/F1, grounding failure rate,
hard-gate violations, Spearman rho between score and pair label, precision@5
per profile and the false-positive rate at each profile's threshold, for all,
gold and silver labels.

### 2026-10-19: Defects the golden set found

Fixed in the evaluation PR, each with a regression test:

- `PhraseFinder` built `(?<!\w)A|B|C(?!\w)`, so the word boundaries bound to
  the first and last phrases only: every other phrase matched inside words
  ("ITSM" read as `TS`, "restore" as `rest`, "EUR" as the region `EU`). This
  touched skills, tech signals, regions and red flags. On the 1,244 live jobs
  it let 31 non-engineering titles through the tech-signal check ("HealthTech
  Co-Founder / Head of Sales" via "tech").
- The spelling "REST" matched the word "rest" ("the rest of the team"):
  `skills.yaml` now has `exact` spellings matched only as written.
- We Work Remotely tags some region-locked jobs "Anywhere in the World" next to
  the real countries, and some US-only postings say so only in the text. A
  worldwide tag now waits for the description when the text limits who may
  apply (`restriction_phrases` in `geography.yaml`) or, on boards in
  `mixed_tags_need_facts`, when the listing also names countries. Three
  region-restricted jobs in the set were reaching users.
- The rules-only years regex didn't cross line breaks, missing BDJobs'
  "Experience / • At least 4 years" layout (a student was shown a 4-year job);
  it now does, and ignores age ranges.
- The title matcher threw away "Software Engineer" from "Software Engineer -
  Auth" because "auth" is not a taxonomy word. Words dropped from dash or comma
  segments now only block a match when they mark a non-computing role (the
  owner's `non_cse_exclusions` words plus `non_cse_markers` in
  `title_rules.yaml`); bracketed words keep the strict rule. The 390-title test
  set stays at 95.6%.
- Gender markers "(m/f/d)" blocked European titles; they are noise words now.
- Reading JSONL with `str.splitlines()` broke on U+2028 inside descriptions;
  the readers split on `\n` only.

### 2026-10-19: Prompts v2, from the first live recordings

The first 74 recorded answers showed three prompt problems, fixed in
`extraction.v2` and `titles.v2` (a new version invalidates every cached fact and
title class, so the golden set was recorded again):

- The title classifier answered "none" for Head of IT, IT Assistant, CTO,
  Manager - MIS and Engineering Manager, because the prompt said an ambiguous
  title is "none". These are common Bangladeshi computing jobs. The prompt now
  names IT, MIS and ERP roles and technology leads as computing roles; only
  titles like "Analyst", "Consultant" or "Executive" alone stay "none".
- The model chose the employer's field over the role's work ("Postgres
  Deployment Engineer (Nix)" at a database company as software-engineering, a
  track leak in the golden set). The prompt now defines the primary domain as
  the role's daily work and shows the board's tags ("DevOps & Infrastructure").
  Tags are not part of the text quotes are grounded in: some boards generate
  them.
- Skills came back as phrases ("AWS EC2 and S3", "writing queries"), which the
  grounder rightly dropped. The prompt asks for one name per entry.

Two evaluator fixes came with it. A quote joined with an ellipsis ("Location:
Anywhere in the World, ...") wasn't recognised as the doubted We Work Remotely
tag, so a region-locked job reached a user; each piece is now checked on its
own. And `remote_eligibility` accuracy now scores the value the gates act on:
when the listing decides the location by itself (a source that only lists
worldwide jobs, a Bangladeshi city, a named country), the model's answer is
unused, and scoring it measured nothing (0.68 then; 0.90 on the same answers).

### 2026-10-19: Extraction v3, and which domain wins

The v2 recordings showed two more domain problems. The model listed products
the posting mentions as secondary domains ("our AI tools" made a full-stack job
an AI job), so `extraction.v3` defines a secondary domain as work the role
itself does, at most two. And a title class, judged from the title alone,
overrode the domain of a model that had read the whole posting ("Distribution
Network" at a bank read as networking). Now a taxonomy match decides the
primary domain, a model's extraction comes next, and a title class only counts
when no model has read the posting (`score.matching.job_domains`, used by the
scorer and the evaluator alike).

### 2026-10-19: A model's answer stands only on a quote that says it

With Gemini's answers in the golden set, three location answers were wrong in
ways the grounder can't catch, because the quotes were real:
"worldwide" quoting "Remote work is an option for this role";
"bangladesh_included" quoting a list of Asian countries without Bangladesh;
and a listing with no restriction field passing as worldwide while the model
quoted "100% Remoto LATAM". `LocationGate.with_facts` now requires a phrase
from `worldwide_phrases` in a worldwide quote (`worldwide_not_stated`) and a
Bangladeshi place in a bangladesh_included quote (`bangladesh_not_named`), and
lets a quoted region restriction override a listing that only looked
worldwide (`region_restricted_in_text`).

### 2026-10-19: The model's secondary domains don't match tracks

Model-listed secondary domains stayed noisy with every model tried (a Supabase
auth engineer as "cloud", a full-stack job as "ai-ml"). The tracks gate is a
hard rule, so it now rests on the primary domain, the taxonomy's own
secondary domains (from the owner's `job_titles.yaml`) and the tracks'
include titles. The model's secondary domains stay in `job_facts` for the
auditor.

### 2026-10-19: CI thresholds after the recordings

With 82 recorded answers (`extraction.v3`, `titles.v2`), the thresholds in
`scoring.yaml` were raised to just under the measured values
(docs/EVAL_REPORT.md). The rules-only baseline is below several of them, so a
change that loses the recordings fails CI, as it should.

### 2026-10-19: Few listed skills cap the skills marks (scorer.v2)

Coverage is also bounded from the other side: a posting listing 27 skills
(editors and app stores included) gave a matching Flutter developer 0.68/3.
At most `max_counted` (10) listed skills count, required ones first, and the
alert names at most `max_missing_skills_shown` (6, app.yaml) missing skills,
then "+N more". Skills outside skills.yaml keep the posting's spelling.

In the manual review of live pairs, Supabase's "Postgres Engineer" listed one
skill the rules recognise, so a data engineer who knows PostgreSQL got 3/3 for
skills and 8.8 overall for a senior role. Coverage over one or two skills says
little about fit. A posting naming fewer than `few_listed` (3) skills now earns
at most `few_listed_cap` (2.25) for skills, and the alert says "only 1 listed".
Weights are unchanged, so most scores are unchanged.

### 2026-10-19: Thresholds are regression guards

The CI thresholds (`eval` in `scoring.yaml`) sit a little under the measured
values. Until live answers are recorded they guard the rules-only baseline;
they are raised after each recording that improves a metric
(docs/EVAL_REPORT.md).

### 2026-10-19: The auditor never sees the system's score

The auditor gets the rubric, the posting and the user's settings, and answers
with its own per-part points and quotes. The verdict is computed in code from
the two scores (`agree_within`), so the model can't anchor on the system's
number. Its provider must not train on inputs (validated at config load), since
it sees user settings; quotes that aren't in the posting are noted.
`actions/upload-artifact` v7.0.2 keeps the live evaluation's answers.

### 2026-10-19: What the first live run showed about Groq's free tier

The first live evaluation (Groq key only) extracted 2 jobs and fell back to
rules for the rest:

- `qwen/qwen3.8-27b` spent its 2,000 output tokens reasoning and returned
  nothing valid; `openai/gpt-oss-20b` returned invalid JSON. Per Groq's
  reasoning docs (checked 2026-10-19) Qwen 3.8 now runs with
  `reasoning_effort: none` and GPT-OSS with `reasoning_effort: low` and
  `include_reasoning: false`.
- The budget planned every request at prompt + 2,000 output tokens (about
  4,500), so 8,000 tokens a minute allowed one request a minute per model and
  the 30-second wait cap sent the rest to rules. Requests are now planned at
  `expected_output_tokens` (900) and the real count replaces the plan in the
  per-minute window once the answer arrives; `max_output_tokens` stays the hard
  cap sent to the provider.
- Groq's free 200,000 tokens a day per model allow roughly 50-60 extractions per
  model per day. A Gemini key (its free tier is far larger) is what makes full
  coverage possible; SETUP section 9 says so.
- The live evaluation reuses answers it recorded before and only asks for the
  rest, so weekly runs build up full coverage within the daily limits.

## Performance

### 2026-10-19: Matching 1,000 users x 300 jobs

`jobhunt bench` scores synthetic users against synthetic jobs. Before: 9.7 s for
300,000 pairs, 83% of it normalizing the job title once per pair. The scorer now
caches title keys and red-flag hits per job: 2.0 s on the development machine
(brief target: under 5 s).

### 2026-10-19: Staying inside D1's free tier

D1 Free allows 5 million rows read and 100,000 rows written a day, counting
every row a statement touches and every index entry it changes (checked in the
database phase). Estimating the pipeline at 144 runs a day showed three
problems, fixed in migration 0008:

- Every run re-upserted every listing the sources returned (about 69,000 a
  day, BDJobs alone ~300 every 10 minutes), each also rewriting the
  `last_seen_at` index: ~140,000 rows written a day. Listings now carry a
  `record_hash`; an unchanged one is written at most once a day
  (`last_seen_refresh_hours`).
- Matching read every stored match on every run (growing with users x jobs).
  It now scores only jobs not yet scored against everyone (`jobs.scored_at`,
  cleared whenever a job is gated again) and users whose settings changed
  (`user_prefs.scored_at`), reading only their match rows.
- The digest check ran a subquery over each pending user's sent notifications
  on every run; `users.last_sent_at` replaces it.

Estimate after the fixes, 1,000 users and ~400 new listings a day: about
70,000 rows written a day (mostly new matches and notifications, with their
indexes) and under 1 million read. With 100 users it is about 15,000 written.
The write limit is the one to watch past ~1,000 active users; `/admin` and the
Cloudflare dashboard show D1 usage.

### 2026-12-05: The backfill lasts until it has been sent

A user counted as new only while they had no stored match. The owner's first
run stored five matches below their minimum score, so nothing was queued, the
backfill was over, and the seeded jobs whose facts arrived on later runs were
never sent. A user's backfill now lasts until `backfill_top_n` notifications
have been queued for them; each run queues their best new matches up to what
is left of it. Matches below the minimum score are never queued and so never
use it up.

### 2026-12-05: The title's seniority when the posting gives none

The seniority gate read only the extraction's level, so "unknown" let
"Principal Program Manager" through to a student. When the extraction says
"unknown", the title's level (title_rules.yaml) counts, for the gate and the
experience fit. A range title ("Junior / Senior Developer") counts at its
lower end, so it can still reach junior users.

### 2026-12-05: Extraction overrides a title class, not the taxonomy

A domain from the LLM title classifier is a guess from the title alone; it
had "Hebrew Translator & Copy Editor" as language-specialists. When the
extraction read the posting and says `is_cse_role: false`, the CSE gate fails
the job and matching drops the title class's domain. A taxonomy match is the
owner's own list and still decides ("UI/UX Designer" is tech-product-ux there).

## Applications

### 2026-12-06: Applications are assembled from CV quotes, not generated

The owner asked for tailored applications that use only facts from their CV.
A model writing the letter could add a claim the CV doesn't make, and checking
free text against a CV is fuzzy. So nothing is generated: an application is
the approved templates, one approved intro sentence, the job's title and
company, the CV skills the job lists and the CV facts that fit it best, each
copied word for word. The applicant file is checked against the CV's own text
on every load (normalized: case, spacing and quote marks), and anything the CV
doesn't contain stops the run. Tailoring is the choice of facts (points for
required and preferred skills and the job's domain) and skills.

### 2026-12-06: Style approval is a hash

The owner approves the style once, after reading a sample. The approval is the
hash of the templates, the intro and the signature, stored in `kv`; drafting
and sending both refuse until the current hash is approved, and approving
needs the hash the sample printed, so a style can't be approved unseen. A
changed style rewrites unsent drafts and needs approving again.

### 2026-12-06: Email only when the posting names an address to apply to

An address counts when an apply word (apply, CV, resume, send, ...) is within
`channel.window_chars` of it and it isn't a no-reply, privacy or similar
address. Everything else is a portal application the owner submits by hand:
filling in third-party forms automatically is brittle and many boards forbid
it. The text around the address is stored, so `jobhunt apply show` says why.

### 2026-12-06: Paced sends from the owner's Gmail, dry run by default

Sends go over SMTP with an app password: no Google Cloud project, and the
messages sit in the owner's Sent folder. One email per run at most, never
sooner than `min_minutes_between_sends` after the last and at most
`max_sends_per_day` a local day, so a burst of matches can't look like spam
and a mistake reaches few employers. Without `--live` the message is written
as an .eml file and nothing changes in the database.

### 2026-12-06: The Google Sheet through Apps Script, plus an Excel workbook

Writing to a sheet from the API needs a service account and a JWT signing
library; an Apps Script web app bound to the owner's sheet needs neither, only
a shared secret. Rows are upserted by id and only the configured columns are
written, so the owner's own columns (notes, interview dates) survive. The same
rows go to `output/applications.xlsx` (openpyxl) on every sync, for offline use.
