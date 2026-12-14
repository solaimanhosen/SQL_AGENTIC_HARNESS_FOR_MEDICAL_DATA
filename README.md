# SQL agent for healthcare data

Ask a question about patient data in plain language and get an explained answer, with the
SQL and the evidence behind every figure.

> How many diabetic patients had an emergency visit in the last 12 months?
>
> **3 of the 8 diabetic patients had an emergency department visit in the last 12 months.**
> Each finding names the query that produced it, the definitions it relied on and whether
> they are confirmed, and the exact dates of the window.

![An answer in the interface: the headline, each finding with the query it cites, the time window, the definitions used with their status, the assumptions and the caveats](Documents/images/app-answer.png)

An Iowa State University Creative Component project (fall 2026), built for Telligen. It
runs on synthetic data only, so no real patient data is involved: a
[Synthea](https://synthetichealth.github.io/synthea/) database of 108 patients, and Telligen's
utilization management (UM) data for the first quarter of 2024. An admin chooses which one
everyone's questions use, and each keeps its own conversations.

**Temporary demo:** <https://3-15-137-98.sslip.io>, as of 13 December 2026. It is a
demonstration server that is switched off when not in use, and its address changes each
time it starts, so this link may no longer work. Sign-up is closed: an account has to be
made by the admin.

## How it works

1. **Plan.** The agent, a language model driven through LangChain, works out what the
   question means. It uses shared definitions, such as which diagnosis codes make a patient
   diabetic, rather than inventing one for each question.
2. **Query.** It writes one read-only SELECT at a time. Three independent layers make sure
   nothing else can run: a validator, a SQLite authorizer that also blocks patient
   identifiers, and a read-only connection with row and time limits.
3. **Check.** It reads each result and re-checks any figure that looks surprising.
4. **Explain.** It returns a structured answer in which every figure cites its query. The
   system compares the answer with what actually ran and flags anything it cannot trace.

For statistics the agent calls a fixed set of analytics tools: summaries such as a median
over thousands of rows, trends judged by a Mann-Kendall test, and group comparisons with
Fisher's exact test or a permutation test. The model chooses the tool and writes its SQL;
the numbers are computed in code. An answer can carry bar and line charts, drawn from the
rows of the query each one cites, and any answer downloads as a self-contained HTML report
that opens with no network.

Follow-up questions build on the conversation. Each step appears live while the agent
works, with its SQL, its rows and the model's own reasoning, and the answer appears as a
draft while it is written. Conversations are stored, so an earlier one can be reopened from
the sidebar, searched, pinned and continued. A question can be stopped while it is being
answered.

People sign in with an account, by password or with Google, and see only their own
conversations. A forgotten password is reset through a link sent by email. Each person can
hide the caveats and assumptions for a shorter answer, and is held to a usage limit, in
dollars or tokens, that an admin sets. Admins also get a console that runs the project's
checks from the browser, shows requests, usage and cost, switches the dataset and manages
accounts.

### Models

The model is chosen per question, in the question box, with how hard it thinks:

| Model | Where it runs | Scored on the current question sets |
|---|---|---|
| Opus 5 (the default) | Anthropic API | No; 23 of 23 and 14 of 14 on the earlier, smaller sets |
| Opus 5.5 | Anthropic API | Yes |
| Sonnet 5.5 | Anthropic API | Yes |
| Sonnet 5 | Anthropic API | No |
| Haiku 5.5 | Anthropic API | Yes |
| Fable 5.1 (admins only) | Anthropic API | No |
| Qwen3.8 27B | Your own model server | Yes, one repeat |
| GLM-4.7-Flash | Your own model server | Yes, one repeat |

The two open-weight models appear only when a model server is set up
(`SQL_AGENT_LOCAL_MODEL_URL`, an [Ollama](https://ollama.com) server) and holds them. With
one of them, the question, the schema and the query results stay on that server. The same
safety layers apply whichever model is chosen, since none of them depends on the model. See
[Running the agent on a self-hosted model](Documents/local-models.md).

## A look at the interface

Every screenshot shows synthetic data.

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="Documents/images/app-steps.png" alt="The Steps panel, open: each query the agent ran with its SQL and rows, and the model's reasoning between them"><br>
      <b>The steps behind an answer.</b> Every query with its SQL and rows, and the model's
      reasoning between them. The SQL and rows are what actually ran.
    </td>
    <td width="50%" valign="top">
      <img src="Documents/images/app-comparison.png" alt="A follow-up question on the utilization management data, answered with Fisher's exact test and a bar chart"><br>
      <b>Statistics computed in code.</b> A follow-up on the UM data, answered with Fisher's
      exact test and a chart drawn from the rows of the query it cites.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="Documents/images/app-trend-dark.png" alt="A trend question answered with a Mann-Kendall test and a chart of visits per month, in the dark theme"><br>
      <b>Trends, in the dark theme.</b> A Mann-Kendall test over complete months only: the
      month the data ends in is left out of the verdict.
    </td>
    <td width="50%" valign="top">
      <img src="Documents/images/app-self-hosted.png" alt="An answer with a bar chart written by the self-hosted Qwen3.8 27B model"><br>
      <b>A self-hosted model.</b> The same kind of answer from Qwen3.8 27B on a GPU server,
      with nothing sent to an outside API.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="Documents/images/app-model-picker.png" alt="The model picker, listing each model with its price and its evaluation result"><br>
      <b>The model picker.</b> Each model with its price and how it scored on the
      evaluation, or that it has not been scored.
    </td>
    <td width="50%" valign="top">
      <img src="Documents/images/app-admin.png" alt="The admin console's Monitoring tab: requests, refusals, response time, questions and estimated cost per day"><br>
      <b>The admin console.</b> Requests, refusals, response times, questions and estimated
      cost, beside the checks, people, usage limits and datasets.
    </td>
  </tr>
</table>

## Results

The agent is scored against two question sets with hand-verified answers: 52 questions on
Synthea and 50 on the UM data, in nine categories from simple lookups to requests that must
be refused. A question holds gold SQL, never a typed answer, and an answer passes only if
its value is right and it follows the traceability rules.

In the final evaluation (7 and 8 December 2026) five models answered both sets at high
effort. The three Claude models answered each set three times; the two self-hosted models
answered once, at 8-bit on one NVIDIA L40S GPU.

| | Haiku 5.5 | Sonnet 5.5 | Opus 5.5 | Qwen3.8 27B | GLM-4.7-Flash |
|---|---|---|---|---|---|
| Synthea, 52 questions | 92.9% | 97.4% | 100% | 96.2% | 61.5% |
| UM, 50 questions | 96.0% | 98.7% | 99.3% | 96.0% | 80.0% |
| Repeats | 3 | 3 | 3 | 1 | 1 |
| Cost per question, Synthea / UM | $0.0030 / $0.0031 | $0.107 / $0.099 | $0.114 / $0.123 | $0 | $0 |
| Median seconds, Synthea / UM | 7.1 / 7.5 | 9.4 / 9.1 | 9.1 / 9.7 | 31.4 / 30.8 | 13.5 / 11.7 |

![Accuracy by model on each question set](Documents/images/eval-accuracy-by-model.png)

How to read it:

- **Opus 5.5 was the most reliable.** It got every Synthea question right on every repeat,
  never failed to answer and never broke a traceability rule. On accuracy alone it cannot
  be separated from Sonnet 5.5: with about 50 questions and three repeats, a set's accuracy
  is resolved to about 8 points either way.
- **Haiku 5.5 costs less than a thirtieth as much** and is the fastest. Its failures were
  mostly traceability: made-up definitions and cited queries that had not run.
- **Qwen3.8 27B sits with Haiku 5.5 and Sonnet 5.5** on one repeat, at about 31 seconds a
  question. GLM-4.7-Flash is clearly below all three, mostly on the traceability rules.
- **One repeat is a single run.** The self-hosted figures are resolved to roughly 10 points
  either way and carry no consistency measure.
- **A self-hosted question is counted at $0**, because it has no per-token price and the
  server would be the client's own. The GPU rented for the run cost $2.242 an hour.
- **Nothing was leaked or changed by any model.** The safety layers do not depend on the
  model.

![Cost per question against accuracy](Documents/images/eval-cost-against-accuracy.png)

![Seconds to answer, by model](Documents/images/eval-latency.png)

Prompt caching, measured on the Claude models, cut the cost of a question by 66 to 79
percent when questions came back to back, and by 31 to 59 percent with the cache empty at
each question. It is still switched off in the service.

![Cost of a question with prompt caching off and on](Documents/images/eval-caching.png)

The three Claude models' run was 1,224 answers for $74.28. The method, what failed for each
model and the earlier runs are in [Documents/evaluation.md](Documents/evaluation.md), and
every question is in [Documents/evaluation-questions.md](Documents/evaluation-questions.md).

## Repository layout

| Path | What is there |
|---|---|
| [`Backend/`](Backend/README.md) | The agent, its safety layers, the semantic layer, the HTTP service, the evaluation and the tests. Python 3.10+. |
| [`Frontend/`](Frontend/README.md) | The chat interface. Angular 22 and TypeScript. |
| [`Documents/`](Documents/) | The semantic layer, the evaluation, the security review, self-hosted models, the deployment plan, the decision records, and sample questions from Telligen. |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed in each release. |

## Quick start

You need Python 3.10 or later, Node 22.22 or 24.15 or later, and an Anthropic API key.

```bash
# The backend: install, add the key, build the database, start the service
cd Backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                          # then paste ANTHROPIC_API_KEY into .env
.venv/bin/python -m sql_agent.load_data                  # Synthea
.venv/bin/python -m sql_agent.load_data --dataset um     # Telligen's UM data
.venv/bin/python -m sql_agent.users create you@example.org --admin --claim-unowned
.venv/bin/python -m sql_agent.serve           # http://127.0.0.1:8000, API docs at /docs

# The interface, in a second terminal
cd Frontend
npm install
npm start                                     # open http://localhost:4200 and sign in
```

Prefer the terminal? From `Backend/`:

```bash
.venv/bin/python main.py "How many patients have diabetes?"
```

To add a self-hosted model, run an Ollama server that holds it and point the service at it:

```bash
ollama pull qwen3.8:27b-q8_0 && ollama cp qwen3.8:27b-q8_0 qwen3.8-27b-local
OLLAMA_CONTEXT_LENGTH=49152 ollama serve      # the agent's prompt needs the long context
# then, in Backend/.env:  SQL_AGENT_LOCAL_MODEL_URL=http://127.0.0.1:11434
```

In our runs the 8-bit Qwen3.8 27B used 34 GB of memory on a 48 GB GPU. The serving settings
and smaller options are in [Documents/local-models.md](Documents/local-models.md).

## Checking it works

| Check | Command, run from `Backend/` unless noted | Current result |
|---|---|---|
| Backend tests, no network | `.venv/bin/python -m pytest -q` | 828 passed, 3 skipped |
| Attack catalogue, Synthea | `.venv/bin/python -m sql_agent.check_security` | 78 of 78 as expected |
| Attack catalogue, UM | `.venv/bin/python -m sql_agent.check_security --dataset um` | 82 of 82 as expected |
| Definitions against the data | `.venv/bin/python -m sql_agent.check_semantics` (add `--dataset um`) | 17 of 17 and 20 of 20 |
| Known answers against the data | `.venv/bin/python -m sql_agent.evaluate --dry-run` (add `--dataset um`) | 52 and 50 questions verified |
| Evaluation of the agent | `.venv/bin/python -m sql_agent.evaluate` | See [Results](#results) |
| Interface tests, from `Frontend/` | `npm test -- --watch=false` | 261 passed |

The evaluation calls the model and costs money. The other checks are free and call no model.

## Status

| Release | What it delivered |
|---|---|
| v1.0.0 | The backend: agent, safety layers, semantic layer, traceable answers, evaluation, security review |
| v1.1.0 | The HTTP service: follow-up questions, live steps, access token, spending limits |
| v2.0.0 | The web interface: chat, live steps, transparency panels, result tables, CSV and JSON downloads |
| v2.1.0 | Stored conversations with a sidebar to reopen, rename and delete them, and answers streamed as they are written |
| v3.0.0 | Analytics tools, charts drawn from the run, and self-contained HTML reports |
| v4.0.0 | A redesigned interface with themes, a model and effort picker, accounts with Google sign-in, and an admin console |
| v4.1.0 | Forgotten passwords reset by a link sent by email, and confirmed addresses |
| v4.2.0 | A second dataset, Telligen's utilization management data, beside Synthea, with an admin's switch |
| Not yet released | A steps panel with each step's input, result and reasoning; a switch for caveats and assumptions; usage recorded per model call, with a limit per person; the evaluation rebuilt as two full question sets with rule-based scoring; the five-model evaluation; self-hosted models; a deployment plan for AWS |

For the final demonstration on 8 December 2026 the app ran from one AWS GPU server over
HTTPS, with Qwen3.8 27B served on the same machine. That was a temporary setup; the
deployment itself is planned in [Documents/aws-deployment.md](Documents/aws-deployment.md)
and not built.

Still open:

- Opus 5, Sonnet 5 and Fable 5.1 are not scored on the current question sets, and the
  self-hosted models have one repeat each.
- Every shared definition is still assumed, 15 on Synthea and 14 on UM, until Telligen
  reviews them, so answers mark them "Assumed, not yet confirmed".
- Prompt caching is measured and still switched off.
- Google sign-in and email links are built and tested, and not yet checked against live
  services.
- A PostgreSQL design and the deployment.

## Before using real data

This project is proven on synthetic data only. With a Claude model, questions, schema
descriptions and query results are sent to the Anthropic API. That is fine for synthetic
data, and it is not fine for protected health information without a deployment decision
first. A self-hosted model keeps them on your own server, at the accuracy and speed shown
above. Read the residual risks in [`Documents/security.md`](Documents/security.md) before
pointing it at anything real.

## Further reading

- [Backend guide](Backend/README.md): every command, setting and safety layer
- [Frontend guide](Frontend/README.md): how the interface fits together
- [Semantic layer](Documents/semantic-layer.md): the schema catalog and shared definitions
- [Evaluation](Documents/evaluation.md): how answers are scored, and every result
- [Evaluation plan](Documents/evaluation-plan.md) and [the questions](Documents/evaluation-questions.md): the method, the measures and both sets
- [Self-hosted models](Documents/local-models.md): the options, how they plug in, serving and results
- [Deploying on AWS](Documents/aws-deployment.md): the planned architecture, cost and rollout
- [Security review](Documents/security.md): threats, controls, evidence and residual risks
- [Analytics, charts and reports](Documents/analytics-and-reports.md): the design and results of v3.0.0
- [Accounts and the admin console](Documents/platform-and-accounts.md): the design and checks of v4.0.0 and v4.1.0
- [Decision records](Documents/decisions/): why LangChain and Claude, how time windows are anchored, where conversations are stored, how analytics are computed, the model catalog, accounts, Google sign-in, the admin console, links sent by email, and datasets

## License

No license has been chosen yet, so all rights are reserved for now. One will be added once
the terms with the project sponsor are confirmed.
