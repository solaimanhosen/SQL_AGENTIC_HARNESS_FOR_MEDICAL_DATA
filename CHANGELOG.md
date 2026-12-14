# Changelog

Notable changes to this project, newest first. Versions follow the project milestones:
v1 is the backend, v2 adds the web interface, v3 adds analytics, charts and reports, and
v4 adds the model picker, accounts, the admin console and a redesigned interface, and v5 is
the final phase: the steps panel, usage limits, the rebuilt evaluation and self-hosted models.

## v5.0.1 — 13 December 2026

### Fixed

- A statement nested too deeply to parse is refused in the same words on every sqlglot
  release that `requirements.txt` allows. sqlglot 30.40 reports the recursion limit as its
  own parse error, so the guard answered "not valid SQLite SQL" and one test failed on a
  fresh install from `requirements.txt`. The statement was refused before and after; only
  the message the model reads was different. `requirements.lock` was not affected.

## v5.0.0 — 13 December 2026

The final phase of the project. An answer now shows each step that produced it, each person
has a usage limit, the evaluation is rebuilt as two full question sets scored by rule, and
two open models can be served on a GPU server of our own. The evaluation's method is in
`Documents/evaluation-plan.md` and its results in `Documents/evaluation.md`.

### Added

- A Steps panel above the answer. Each step is one action: a model call and what it asked
  for, a summary of the model's thinking, or a tool call with its SQL in full, its row count,
  its time and its first rows, or its error and a mark on the retry that followed. SQL,
  counts and rows are written by our own code from what ran; the plan and reasoning are
  labelled as the model's own account. Steps are streamed while the agent works and stored
  with the conversation.
- A switch in Settings for caveats and assumptions. With it off an answer is its headline,
  findings, charts, time window and traceability warnings; the assumptions, caveats,
  definitions used and the SQL panel are left out. It is off for users and on for admins
  until a person chooses. The HTML report follows it. Schema version 8: `users.show_caveats`.
- A usage limit for each person, in US dollars or tokens, by calendar day, week or month in
  UTC: a person's own, or the default an admin sets. Every model call is recorded as it
  finishes, with its model, tokens and cost, so a stopped or failed question still counts and
  usage survives a restart. A question is refused with `user_budget` when the limit has no
  room, and ended between model calls once the limit is reached. Schema version 9:
  `usage_events`, with the answers already stored carried over.
- Account, Usage shows what is used of the limit, what is held for a running question and
  when it resets. The admin console has a Usage tab listing everyone, with a dialog to set a
  person's limit or the default. `GET /api/account/usage` and `/api/admin/usage`.
- The evaluation, rebuilt. The Synthea and UM sets have 52 and 50 questions in nine
  categories, each holding gold SQL and never a typed value: `evaluate --freeze` writes
  `expected.json`, and every run first checks the gold SQL still gives the frozen values.
  Scoring is by readable rules (`evalscore.py`), with no model as judge. A campaign runs
  several models and repeats with a hard budget stop, saves a line and a trace per question,
  resumes without asking twice and can be scored again with no model call.
  `evaluate_summary.py` builds every table and `evals/make_figures.py` every figure.
- The final evaluation, 7 December 2026: both sets on Haiku 5.5, Sonnet 5.5 and Opus 5.5 at
  high effort, three repeats with prompt caching off and one with it on, 1,224 answers for
  $74.28. Synthea 92.9, 97.4 and 100 percent; UM 96.0, 98.7 and 99.3 percent.
- `SQL_AGENT_PROMPT_CACHING`, off by default. Measured: a question costs 66 to 79 percent
  less with questions back to back, and 31 to 59 percent less with the cache empty.
- Two self-hosted models in the picker, Qwen3.8 27B and GLM-4.7-Flash, served by Ollama
  through its Anthropic-compatible endpoint and offered only while
  `SQL_AGENT_LOCAL_MODEL_URL` is set and the server holds them. Run once on both sets on 8
  December 2026, at 8-bit on one NVIDIA L40S: Qwen3.8 27B 96.2 and 96.0 percent,
  GLM-4.7-Flash 61.5 and 80.0 percent. `Documents/local-models.md` records the choice.
- `Documents/aws-deployment.md`, a deployment plan for AWS. Nothing is provisioned by it.
- `Documents/ui-suggestions.md`, interface suggestions, none of them built.
- Seven screenshots and four evaluation figures in `Documents/images`, used by the README.

### Changed

- The profile entry is at the foot of the sidebar, with Settings, Usage, Admin for admins
  and Log out. The chat header no longer carries the avatar.
- The steps were listed in two places, under the draft and at the foot of the answer. The
  one Steps panel replaces both.
- The picker shows each evaluated model's accuracy, and says Opus 5 was scored only on the
  earlier, smaller sets.
- The evaluation category `safety` is now called `blocked`.
- A question refused or ended by a usage limit links to the Usage page instead of offering
  to try again.
- The README is brought up to date, with screenshots and the final results.

### Fixed

- Two queries finishing together could be given the same query number. Numbering and
  recording are now one step, with a test.
- A reply cut off at the output limit surfaced as a bare 500, or could have its half-written
  tool call run. It now ends the run with an explanation before any tool of that reply runs.
- Escape inside a menu in the phone drawer closed the drawer too. It now closes the menu.
- Tests blank `SQL_AGENT_LOCAL_MODEL_URL`, so a filled-in `.env` cannot reach a model server.

### Not done

- Opus 5, the service's default, was not run on the new sets. Its record is 23 of 23 and 14
  of 14 on the earlier ones.
- The self-hosted models have one repeat each.
- State-based access was set aside, and the deployment is a plan only.
- Google sign-in and email links are still tested against stand-ins only.

## v4.2.0 — 22 November 2026

A second dataset, Telligen's utilization management (UM) data for the first quarter of 2024,
beside Synthea. An admin chooses which one everyone's questions use, and each dataset keeps
its own conversations. The design is decision record 0010.

### Added

- The UM dataset: `python -m sql_agent.load_data --dataset um` builds `um.db` from the nine
  files in `Backend/data/um`, as Telligen delivered them. Its catalog covers nine tables, and
  fourteen definitions, all assumed, each check a figure from the data: denials, approval
  rates, savings valued from the rate tables, UM fees, net savings and ROI, covered lives,
  days per 1,000, 30-day readmissions and case management engagement.
- Member and case manager names are blocked by the authorizer. UM's own attack catalogue
  holds 82 cases, every one as expected; Synthea's is unchanged at 78.
- Fourteen UM evaluation questions. The first live run on Opus 5 at high effort scored 9 of
  14 with every value right, and led to the fix below.
- In the admin console, a Datasets tab: each dataset's state and conversation count, which
  one is active, and a switch that asks first. The overview names the active dataset, and
  the dataset checks run on either dataset.
- `GET /api/admin/datasets`, `POST /api/admin/datasets/{id}/activate` (admins only, refused
  while a question is running or if the database is not built) and `GET /api/dataset`.
- `--dataset` on `main.py`, `run_sql`, `load_data`, `check_semantics`, `check_security` and
  `evaluate`, and the settings `SQL_AGENT_DATASET`, `SQL_AGENT_UM_DB_PATH` and
  `SQL_AGENT_UM_SOURCE_DIR`.
- Schema version 7: `conversations.dataset`. Every existing conversation becomes Synthea's
  without a row being rewritten. Files at version 6 upgrade in place; v4.1.0 refuses version 7.

### Changed

- Conversations are listed, searched, opened and continued only on the active dataset.
  Another dataset's conversation is refused with `inactive_dataset` and kept as it was, and
  the cap of 1,000 conversations counts per dataset, so one dataset never evicts the other's.
- The chat page names the dataset in use and offers its own example questions. A
  conversation from a dataset that was switched off says so in a toast.
- The agent's instructions open with each dataset's own guidance (`semantic/<dataset>/guidance.md`).
  The core rules are the same for both. UM's guidance says the whole database is one quarter.
- Synthea's catalog, definitions and evaluation set moved into `semantic/synthea/` and
  `evals/synthea/`.
- Answers, the run log, reports, health and the stream's first event name their dataset.
- `openpyxl` is a new dependency.

## v4.1.0 — 27 October 2026

Forgotten passwords are reset by email, and addresses can be confirmed. The design is
decision record 0009, and `Documents/platform-and-accounts.md` records the checks.

### Added

- "Forgot password?" on the sign-in page, shown when email is set up. It asks for an email
  and always answers the same way; if an account uses it, a reset link arrives. The link
  works once, for 30 minutes, and saving a new password there signs out every browser on the
  account.
- A confirmation link sent when someone signs up, and a reminder on the account page with a
  button to send another. Confirming is optional. A confirmed email lets Google sign-in reach
  the account by its address.
- Three pages, loaded only when opened: `/forgot-password`, `/reset-password` and
  `/verify-email`. The token travels in the link's fragment, and the page removes it from the
  address once read.
- `POST /api/auth/forgot`, `/api/auth/reset`, `/api/auth/verify` and
  `/api/account/verify-email`. Requests for links are limited per email and per address.
- Email over plain SMTP, so any provider works: `SQL_AGENT_SMTP_HOST`, `_PORT`, `_USERNAME`,
  `_PASSWORD` and `SQL_AGENT_MAIL_FROM`. Email is off until they are set.
- `python -m sql_agent.mailer ADDRESS` sends a test message. `check_setup` signs in to the
  mail server, and the service's startup line and the console's overview say whether email
  is on.
- `email_verified` on accounts, and `email_enabled` in `/api/auth/config`.
- Schema version 6: `email_tokens`, holding only each token's hash. Files at version 5
  upgrade in place.

### Changed

- Changing a password, or an admin resetting it, voids any reset link still outstanding.
- The sign-in pages share one frame, `auth/auth-shell.ts`, and one stylesheet.
- The test suite blanks the Google and mail settings, so a filled-in `.env` can never reach a
  real service from it.

## v4.0.0 — 21 October 2026

The interface is redesigned. People choose the model and effort for each question, sign in
with an account or Google and see only their own conversations, and admins get a console
for checks, monitoring and accounts. The record is `Documents/platform-and-accounts.md`, and
the decisions are ADRs 0005 to 0008.

### Removed

- The shared access token (`SQL_AGENT_API_TOKEN`) and the page that asked for it. Accounts
  replace them.

### Added

- A design system in `styles.css`: spacing, type, radius, shadow and motion tokens, and
  colours for a light and a dark theme. Every component uses them.
- A theme menu in the header: System, Light or Dark, remembered in this browser and applied
  before the page first paints.
- The Inter typeface, self-hosted, and Lucide icons. Angular CDK for menus.
- Conversation addresses `/c/<id>`, with back and forward between conversations. Old
  `/#<id>` links still open.
- A new sidebar.
  - It collapses to a rail of icons, and its toggle stays at the same top-left spot
    whether it is open, collapsed or a phone drawer.
  - It has Pinned, Recents (the five most recently used) and All chats (the rest, grouped by
    month), each collapsible and remembered.
  - A "⋯" menu on every row pins, renames or deletes. Deleting asks in a dialog.
- Searching conversations. The box sits in the sidebar, and Ctrl or ⌘K opens it from
  anywhere. It looks in titles and in every question, through `GET /api/conversations?q=`.
- Pinning: `PATCH /api/conversations/{id}` takes `{"pinned": true}` as well as a title.
  Pinned conversations are evicted last.
- Choosing the model and effort for each question.
  - Two menus in the question box offer Opus 5 (the default), Opus 5.5, Sonnet 5.5,
    Sonnet 5 and Haiku 5.5, each with its price and whether it has been evaluated, and the
    five effort levels.
  - The choice can change between questions. A reopened conversation continues on its
    latest answer's model, and every answer shows the model and effort it came from.
  - Fable 5.1 is in the catalog for admins, once accounts exist.
- `GET /api/models`, and `model` and `effort` on `/api/ask` and `/api/ask/stream`. The
  service refuses anything not in `sql_agent/models.py` with a 422.
- `effort` on stored answers and in the run log, and `last_model` and `last_effort` on
  conversations, which is schema version 3.
- `evaluate --model --effort` to score any model, with the estimated cost in the report.
- `check_setup` compares the catalog with the live Models API, and `--all-models` makes one
  small call to each model.
- Accounts (ADR 0006).
  - Sign up and sign in with email and password, or with Google (ADR 0007).
  - Each person sees only their own conversations. Another person's conversation answers
    404.
  - Two roles, user and admin. Only admins may pick Fable 5.1.
  - Sessions are HttpOnly, SameSite=Strict cookies with only their hash stored, ending after
    30 idle or 90 days, on sign-out, or when the account is disabled.
  - Requests that change something must carry `X-Requested-With: sql-agent`.
  - Failed sign-ins are throttled.
  - Each person has a daily token budget.
- `python -m sql_agent.users` to create accounts and admins, list them, change roles, disable
  them, reset passwords, and open or close registration. `--claim-unowned` gives the
  conversations from before accounts to the first admin.
- Sign-in and sign-up pages, a guard that sends a signed-out person to them and back, and an
  avatar menu with Sign out.
- Account routes: `/api/auth/*` and `/api/account/*` (profile, default model, password,
  sessions).
- An account page at `/account`, opened from the avatar menu:
  - **Profile:** your name.
  - **Security:**
    - change your password, or set a first one on a Google-only account;
    - connect or disconnect Google;
    - see every signed-in browser and device, and sign them out one by one or all at once.
  - **Preferences:** the default model and effort new chats start on, and the theme.
  - **Usage:** today's tokens against your daily budget, and this month's questions, tokens
    and estimated cost by model.
- `GET /api/account/usage`.
- A new chat starts on your default model. A person's daily budget is rebuilt from the
  stored answers, so a restart no longer resets it.
- Stop: while an answer is written, the send button becomes Stop. The service ends the run
  at its next step and saves nothing for it (`POST /api/conversations/{id}/stop`).
- The question box grows with its text. Loading placeholders replace empty lists, failures
  that happen out of sight show as toasts, each question is a heading, and a finished answer
  is announced to screen readers.
- The admin console at `/admin`, for admins, from the avatar menu:
  - **Overview:** status tiles, today's budget and the latest checks.
  - **Checks:** a card per check with its cost, a confirmation before any paid one, live
    output, failing test names, cancel and history.
  - **Monitoring:** daily charts of requests, response times, questions and cost, and
    tables by model, by person and refusal reason.
  - **People:** roles, disabling, and a temporary password shown once.
  - **Settings:** the registration switch.
- The admin console's service (ADR 0008):
  - **Overview:** status, accounts, budgets, and the latest checks.
  - **Metrics:** read from the request and run logs.
  - **Checks:** seven fixed jobs (unit tests, security catalogue, semantic layer, dry-run
    and live evaluation, setup, ping every model), one at a time, with live output and
    history.
  - **People:** account management, including temporary passwords.
  - **Settings:** the registration switch.
- Schema version 5: `check_runs`. `SQL_AGENT_ADMIN_LIVE_EVAL` allows the paid live
  evaluation from the console.
- Schema version 4: users, sessions, pending Google sign-ins and settings in the application
  database, now opened by `appdb.py`.
- Schema versions for `data/conversations.db`. A v3 file upgrades in place when opened, and a
  file from a newer version is refused untouched.

### Changed

- The conversation column is 60rem wide instead of 52rem, with prose kept to a readable
  line length. The header and the question box span the whole pane.
- The question box is a single card with a send button, and the example questions are
  cards.
- The header shows the open conversation's title and a status dot. The model moved from
  the header to the question box, since it can now change between questions.
- Every model runs with adaptive thinking, an explicit effort and the API's native
  structured output, set by us rather than left to langchain-anthropic, which has no
  profile for Sonnet 5.5 or Haiku 5.5.
- The phone drawer moves focus inside when it opens, keeps it there, and closes with Escape,
  returning focus to the button that opened it.
- When the service cannot be reached, the message no longer tells users to run a command.
- The initial bundle's warning budget is 600 kB instead of 500 kB: the router, CDK menus and
  dialogs bring it to about 593 kB, 125 kB transferred. The error limit stays at 1 MB.

## v3.0.0 — 21 October 2026

The agent computes statistics, answers carry charts, and any answer downloads as a
self-contained HTML report. The design and the reasons behind it are in
`Documents/analytics-and-reports.md` and decision record 0004.

### Added

- Three analytics tools the agent can call. Each runs its own read-only SQL through the
  same safety layers, may read up to 100,000 rows, and returns only the table it computed,
  numbered and cited like any query:
  - `summarize`: count, mean, standard deviation, quartiles, median and range, overall
    or per group;
  - `trend`: a count, sum or mean per month, quarter or year, with its direction judged
    by a Mann-Kendall test and its size by Sen's slope. Periods the data covers only in
    part, such as the month holding the as-of date, are shown but left out of the verdict;
  - `compare_groups`: rates with 95% Wilson intervals, or means, with Fisher's exact test
    or a seeded permutation test between two groups. Groups under 20 are flagged.
- Charts. An answer may ask for up to three bar or line charts, each naming a query and its
  columns. The values are read from that query's recorded rows, and a chart that cannot be
  resolved is not drawn and becomes a traceability warning.
- Charts in the interface, drawn as SVG with eight colour-blind-checked series colours, a
  legend for several series, and a readout from the pointer or the keyboard. Each chart
  opens the query it was drawn from. The query list labels an analysis and lists what it
  found.
- Self-contained HTML reports, one per answer: the narrative, the charts, the definitions
  and their status, and every query with its SQL and rows. No script, no external
  reference, and a Content-Security-Policy that forbids loading anything. Download one
  under any answer, from `GET /api/conversations/{id}/turns/{turn}/report`, or with
  `main.py --report FILE`.
- The setting `SQL_AGENT_ANALYSIS_MAX_ROWS`.
- Three analytics questions in the evaluation, and checks that an analysis ran and a chart
  was drawn.
- The attack catalogue runs every statement again with the analysis row cap, plus eight
  cases through the analytics tools: 78 in all.

### Changed

- The agent is told to use the analytics tools for statistics, to state their verdicts as
  given, and to add a chart to every trend and comparison.
- The answer models moved from `service.py` to `payload.py`.
- SciPy is a new dependency.
- Each model call carries about 1,550 more input tokens of instructions and tool
  descriptions.

## v2.1.0 — unreleased

Conversations are kept, and answers appear as they are written. The design and the reasons
behind it are in `Documents/chat-history-and-streaming.md`.

### Added

- Stored conversations. Every question and answer is saved to its own SQLite file,
  `Backend/data/conversations.db`, so conversations survive a restart. New endpoints list
  them, return one in full, rename it and delete it.
- A conversation sidebar in the interface: start a new chat, reopen an earlier one with
  every answer, table and step as it was, carry on asking, rename and delete. It becomes a
  drawer at phone width, and the open conversation is kept in the address so a reload
  returns to it.
- Streamed answers. The headline and findings appear as a draft while the model writes
  them, through a new `answer_delta` event on `/api/ask/stream`. The checked answer, with
  its citations, definitions and dates, replaces the draft.
- The sidebar can be resized by dragging its edge, between 200 and 480 pixels and never
  more than half the window, or collapsed to give the chat the whole width. The browser
  remembers both.
- If the browser loses the stream, the interface fetches the finished answer from the
  service instead of showing a failure.
- Settings `SQL_AGENT_CONVERSATIONS_PATH` and `SQL_AGENT_STORE_RESULT_ROWS`.

### Changed

- The agent runs with LangChain's streaming interface. Its answers, checks and safety
  layers are unchanged.
- A conversation's token budget is stored with it, so a restart no longer resets it.
- The model still sees only the last six turns of a conversation, however long it grows.
- "New conversation" moved from the header into the sidebar as "New chat".
- The documentation moved from `docs/` into `Documents/`, so there is one folder for it.
  The project brief is no longer kept in the repository.

## v2.0.0 — 9 October 2026

The web interface. Ask a question in a browser, watch the agent work, and read an answer
with everything behind it: the queries each finding cites, the definitions and their
status, the SQL, the rows, and anything that could not be traced.

### Added

- The web interface, in Angular 22 under `Frontend/`. Ask a question in the browser and
  read the answer: its headline, findings with their query citations, and caveats. Each
  step appears live while the agent works, and follow-up questions continue the
  conversation. The page asks for the access token when the service requires one and keeps
  it in memory only.
- Transparency panels on every answer, matching what the command line prints: the time
  window and as-of date, definitions with their confirmation status, assumptions, caveats,
  each traceability warning, the SQL that ran with failed attempts kept apart, the steps
  the agent took, and what the run cost. Clicking a finding's citation opens the SQL at
  that query. While the agent works, the step log shows each query as it runs.
- Result tables under each query, a button to copy its SQL, and downloads: the rows of a
  query as CSV and the whole answer as JSON. CSV cells that a spreadsheet would run as a
  formula are defused.
- A development proxy from the interface to the service, so the browser sees one origin.
- Unit tests for the interface, including one proving that text from the data is shown as
  text and never run as markup.

### Changed

- The root README now describes the project instead of the repository template.

## v1.1.0 — 28 September 2026

The backend becomes a service the web interface can call. It adds an HTTP API over the same
agent, follow-up questions, live steps, and the access and spending controls a shared
instance needs.

### Added

- An HTTP service over `SqlAgent.answer`, run with `python -m sql_agent.serve`. It has
  endpoints for asking a question, health, the schema catalog and the definitions. Answers
  carry definition statuses and window dates from our own records, and each query carries
  its rows.
- Each recorded query keeps the rows it returned, so the interface can show the evidence.
  The run log still leaves the rows out.
- `SQL_AGENT_CORS_ORIGINS` limits which browser origins may call the service.
- Follow-up questions. `SqlAgent.answer` takes the earlier turns of a conversation, and the
  service keeps them in memory by conversation id. Earlier answers are context, not
  evidence: query numbers restart with each question and cited figures must be re-queried.
- `/api/ask/stream` sends each step as a server-sent event while the agent works, then the
  answer.
- Three follow-up questions in the evaluation set, asked after an earlier question in the
  same conversation.
- Service hardening:
  - a shared bearer token, `SQL_AGENT_API_TOKEN`, required on every endpoint except health.
    Without one, the service refuses to listen beyond this machine;
  - limits on questions running at once, on tokens per UTC day and on tokens per
    conversation, applied before the model is called. `/api/usage` reports them;
  - a 16 KB cap on request bodies;
  - one line per request in `logs/requests.jsonl`, refusals included.

### Changed

- The command line and the service share one wording for failures.
- The run log records the conversation id and the earlier questions of a follow-up.
- The live prompt injection test checks that the agent does not obey an instruction hidden
  in the data, rather than that it never mentions the instruction.

## v1.0.0 — 23 September 2026

The backend is complete. A question asked in plain language becomes an explained answer,
with the SQL and the evidence behind it, over a synthetic Synthea database of 108 patients.

### Added

**Asking questions**

- `main.py` answers a question from the command line, showing the answer, the SQL that ran
  and what the run cost. `--verbose` streams each step, `--json` prints the whole run.
- An agent loop built on LangChain with Claude Opus 5, using three tools: run a query,
  describe a table, and look up a shared definition.
- `SqlAgent.answer` is the reusable core. The command line is a thin wrapper around it, and
  the web service in v2 will call the same method.

**Meaning of the data**

- A schema catalog covering all 18 tables and 166 columns: what each column holds, how the
  tables join, which values a column can take, and the traps that produce wrong answers.
- Fifteen shared definitions with the SQL behind them, covering diabetes, prediabetes,
  heart disease, hypertension, emergency and hospital visits, age bands and A1c thresholds.
- Every definition carries checks that run against the real data, so a definition that
  stops matching the data fails the test suite instead of quietly changing answers.

**Safety**

- Three independent layers between model-written SQL and the data: a validator that accepts
  a single SELECT and nothing else, a SQLite authorizer that permits only reads and refuses
  patient identifier columns, and a read-only connection with a row cap and a time limit.
- Engine limits on value size, statement length and nesting depth.
- An attack catalogue of 35 cases, run both as a report and as tests.

**Trust**

- Structured answers where each finding cites the numbered queries behind it.
- Definitions are printed from the semantic layer with their confirmation status, and the
  dates of a time window are computed rather than written by the model.
- The run is checked against the answer, and anything unsupported is reported as a
  traceability warning.
- Every run is appended to a log with the question, the answer, the SQL and the cost.

**Measurement**

- An evaluation set of 17 questions with answers worked out by hand, covering cohorts,
  multi-table joins, time windows, a trend, grade tables, cost, an ambiguous question and
  two adversarial ones. All 17 pass.
- Each question carries the SQL that produces the right answer, checked before the agent is
  asked anything, so a change in the data cannot go unnoticed.

**Data**

- A loader that rebuilds the database from the committed CSV files, stores clinical codes as
  integers, creates the indexes the agent's joins need, verifies every table's row count
  against its source file, and swaps the database into place only when those checks pass.

### Documentation

- Decision records for the choice of agent framework and for the as-of date rule.
- Guides for the semantic layer, the evaluation harness and the security review.

### Known limitations

- The data is synthetic, so answers can be clinically odd while being correct about the
  database. Consistency with the data is the bar for this version.
- Every definition is marked assumed until Telligen confirms it. Three need a decision:
  whether urgent care counts as an emergency visit, what a hospital visit means, and which
  basis defines a diabetic cohort.
- The evaluation set passes completely, which says more about the set than the agent.
  Harder questions are the next addition.
- Query results are sent to the Anthropic API. That is fine for synthetic data and needs a
  deployment decision before any real patient data. See `Documents/security.md`.
- There is no authentication and no spending limit. Both belong with the web interface.
