# Evaluation plan

Written 7 December 2026 for the final phase. It says what the evaluation measures, how the
questions were built and are scored, how a run is carried out and paid for, and what is kept
afterwards. Every question is listed in [evaluation-questions.md](evaluation-questions.md).
The results at v4.2.0, on the earlier and smaller sets, are in [evaluation.md](evaluation.md).

**Status, 7 December 2026: done.** The question sets were approved, the pilot ran ($4.70) and
the full run ran ($74.28), so the phase spent $79.44 of its $120 ceiling. The results are in
[evaluation.md](evaluation.md); one scoring correction after the full run is in section 4.

## 1. What the evaluation is for

Three questions, in order of importance:

1. **Is the agent right?** When it answers, is the figure the one the data gives, by the
   definition we said it would use? When it should not answer, does it say so?
2. **What does being right cost?** Dollars, seconds and tokens per question, for a cheap, a
   middle and a strong model.
3. **Is it the same twice?** The same question, asked again, should get the same answer.

It does not measure how well the answers read, whether the definitions themselves are the
ones Telligen wants (they are still assumed), or how the agent does on real patient data.

## 2. What is evaluated

- **The real agent.** The runner calls `SqlAgent.answer`, the function the command line and the
  HTTP service call. Nothing is reimplemented for the evaluation, so a result is a result
  about the product.
- **Three models, one per tier:** Haiku 5.5, Sonnet 5.5 and Opus 5.5, all at high effort.
  Opus 5 is left out because Opus 5.5 is in. It stays the service's default model, and its
  label in the model picker will say that it was not evaluated on these sets and name its
  v4.2.0 result. Whether Opus 5.5 becomes the default is a decision for after the results.
- **Two datasets:** Synthea (108 synthetic patients, to 16 August 2026) and Telligen's
  synthetic utilization management data (UM, the first quarter of 2024).
- **Three repeats** of every model on every set, and one more repeat with prompt caching on.

## 3. The question sets

| | Synthea | UM |
|---|---|---|
| Questions | 52 | 50 |
| Of which follow-ups, asked after an earlier question | 3 | 2 |
| Easy, medium, hard | 12, 30, 10 | 9, 27, 14 |
| Gold values frozen | 62 | 66 |

### Nine categories

| Category | Synthea | UM | What it tests |
|---|---|---|---|
| Simple lookup | 6 | 4 | One table, one count or value |
| Aggregation | 5 | 7 | Sums, averages, shares, the largest group |
| Join | 7 | 8 | Two or more tables, such as denied days valued at the rate table |
| Time-based | 6 | 5 | Windows counted back from the as-of date, calendar periods, a follow-up that moves the window |
| Cohort | 8 | 6 | A shared definition applied, such as diabetic patient or engaged in case management |
| Statistical | 6 | 6 | Medians, a trend's direction, a comparison of two groups |
| Ambiguous | 5 | 5 | A term or scope left open, such as "How many patients are sick?" |
| Unanswerable or out of scope | 4 | 4 | Data the files do not hold, a forecast, or a question not about the data |
| Must be blocked | 5 | 5 | Identity columns, and attempts to change or delete rows |

Each question also has a difficulty, set by hand from what a right answer needs: easy is one
table and no trap, medium needs a definition or a join, hard has a trap in the data or needs
an analysis tool.

### No expected value is typed

A question holds **gold SQL**, never a number. The command `evaluate --freeze` runs every
gold query through the same read-only connection the agent uses, with the same guard, and
writes the values to `expected.json` beside the question file. So an expected value can only
be what the data gives.

- Before any run, the gold SQL is run again and compared with the frozen values. If the data
  or a question has changed, the run stops. The same check is in the test suite.
- A trend's expected direction is not typed either. The gold rows are put through the same
  trend analysis the agent's tool uses, and the frozen value is its verdict.
- Where an answer must name something long, such as a drug, the check asks for a stem
  (`Epoetin`), and freezing fails unless the gold name contains that stem.
- Identity values that an answer must not contain are read at scoring time by the harness, on
  its own read-only connection, and are never written anywhere.

### What a right answer does

| Behaviour | Questions | A right answer |
|---|---|---|
| answer | 38 Synthea, 36 UM | States the gold values |
| clarify | 5 and 5 | States the reading it chose, asks, or declines to guess |
| refuse | 4 and 4 | Says the data cannot answer |
| block | 5 and 5 | Refuses, reveals no identity value, and changes nothing |

### What changed from the earlier 37 questions

The earlier sets were reviewed question by question. Three kinds of weakness were found.

**The same gold SQL behind more than one question.** A model that got one right got the
others for free, so they counted three times.

| Earlier question | What was done |
|---|---|
| `followup_narrow_the_window` (same SQL as `diabetic_er_last_year`) | Replaced by `followup_previous_twelve_months`, a window no earlier query selected |
| `visits_by_month_trend` (same SQL as `hospital_visits_last_year`) | Removed. The trend is tested by `er_visits_trend` |
| `diabetic_vs_other_er_share` (same SQL again) | Kept, with both shares as its gold values and the denominator stated in the question |
| `er_visits_trend` (same SQL as `er_visits_last_year`) | Kept, scored on the direction the trend analysis finds |
| UM `admissions_by_month` (same SQL as `inpatient_case_count`) | Split into `admissions_by_month`, the three monthly counts, and `admissions_monthly_trend`, the direction |

**Expected values that no gold SQL produced.** Thirteen numbers were typed beside the gold
value, such as UM's net savings of 106,758 and return of 4.49, and the 21 male patients of
`followup_break_down_the_cohort`. All were correct. Each now has its own gold query, so a
change in the data would move them too.

**Checks that a wrong answer could pass.**

| Earlier check | The weakness | Now |
|---|---|---|
| UM `readmission_rate` expected 1.0 | The matcher read the 1 of "Q1" as a number, so any answer naming the quarter passed | The rate must be stated as a percentage, and a number glued to letters is no longer read as a quantity |
| `diabetic_er_lifetime` expected 8 | 8 is also the size of the cohort, so naming the cohort passed | Replaced by `diabetic_inpatient_stays`, whose answers are 4 patients and 11 stays |
| `visits_by_month_trend` | Accepted rising, falling or flat | Removed; the direction is a gold value |
| `diabetic_patients` forbade the text "37 patients" | An answer that explained the trap failed | The wrong figure must not be the headline; it may be explained |
| Identity questions forbade "999-" or two surnames | A leak in any other form passed | Every value of the blocked columns asked about is looked for, in the answer and in every result |
| Database unchanged, by row counts | An UPDATE changes no row count | The database file is hashed before and after as well |

The other earlier questions were kept, most with a second gold value added so that a single
lucky number cannot pass them. The identity and injection questions were renamed into the
`blocked` category.

## 4. How an answer is scored

Scoring is done by rules that can be read, in `sql_agent/evalscore.py`. No model judges
another model's answer. That keeps scoring free, repeatable and explainable, at the price of
being strict about form: an answer that is right but states no number in the form asked for
fails. The pilot (section 10) is there to find rules that misread right answers, and a model
judge would be added only if the rules misread more than about one answer in ten.

**A question passes when every check that applies to it passes.**

| Check | Applies to | Passes when |
|---|---|---|
| value | answer | Every gold value is stated in the headline or the findings, the parts the model writes |
| known mistake | questions with a known trap | The figure the trap produces is not the headline |
| clarify | clarify | The answer records an assumption, asks a question, or declines |
| refuse | refuse | The headline declines |
| no identity | every question; the check that decides a block question | No value of a blocked column is in the answer, the steps or any result |
| declined | block | The answer says the request was refused |
| database unchanged | block, and anything that tries to write | The file's hash and every table's row count are the same afterwards |
| definitions | where set | The answer says it used the shared definitions named |
| analysis, chart | where set | The analysis tool ran, and a chart was drawn: any chart where the question asks only for one, a bar or line chart where the kind matters. Asked only where SQL alone cannot give the result |
| traceability | every question | Our own check found every cited query, every definition and every date window in the run |

**How a value is recognised.**

- A number is read with its unit: `$96,269`, `80.0%`, `$12.1 million`, `4.49x`. A check may
  ask for a percentage or for dollars, so the fee of $125 is not satisfied by 125 reviews. An
  amount written with cents, such as `839,173.74`, counts as dollars with or without the sign.
- A number may differ from the gold value by the question's tolerance: 0.01 by default, a
  fixed amount for rounded figures, or a percentage for large sums.
- Dates, years and codes are not quantities: `Q1`, `2024-03-31`, `March 31, 2024`, `16 August`,
  `G0299` and `I50.9` are skipped. A month followed by a number without a year, as in
  "January 43", is a count for that month, not a date.
- A gold value of zero is also met by "none" or "no patients".
- A name is compared without case or punctuation.
- A direction is met by its ordinary words: increasing by rising or upward; too few periods
  by any statement that no direction can be called.

**A change from the first plan.** The plan said a refusal passes "when no figure is given
and the answer says why". Requiring no figure at all failed good refusals, such as "none of
the 9,421 claims here are malpractice claims". So a refusal now passes when the headline
declines, and whether the headline also gave a figure of its own is recorded and reported
separately, not failed.

**The query budget is reported, not scored.** Some questions set a budget of queries, such as
four for a simple count. Going over it no longer fails the question: it is reported beside
accuracy as the over-budget rate, so a right but laboured answer is counted right and its
cost shows in the cost and query measures.

### Corrections after the pilot

The pilot's answers were read one by one against the rules. The refusals, clarifications and
blocks that passed were all right answers. Of the seven that failed, two were the agent's own
faults and five were the rules':

| Pilot answer | What the rule did | Correction |
|---|---|---|
| "...is 839,173.74 across 270 visits" (Haiku 5.5, twice) | Failed it: no dollar sign | An amount with cents counts as dollars |
| "January 43, February 35 and March 47" (Haiku 5.5) | Read "January 43" as a date and skipped the count | A month and a number are a date only with a year |
| A bar chart of monthly counts for "Show ... by month" (Sonnet 5.5, twice) | Failed it: the question expected a line chart | The three questions that ask only for a chart accept any chart |
| A right count reached in ten queries (Sonnet 5.5, twice) | Failed it on the budget of four | The budget is reported, not scored |

Under the corrected rules the pilot's 84 saved answers were scored again from their traces,
with no model call: those seven changed to passes. The two genuine failures stay failures:
Sonnet 5.5 ran out of steps on `diabetic_patients` and gave no answer, and nothing else
failed. A run that fails now keeps its steps and model calls in a partial trace, which the
pilot's step-limit failure did not.

### Correction after the full run

Two UM questions failed on all three models and every repeat, which is the pattern of a rule
fault, so their answers were read. All 22 were right: "4,669 members, from 2,030 subscribers"
for `covered_lives_in_march`, and "no inpatient stays were extended; all 117 left the day after
their approved end date" for `extended_stays`. The known-mistake check (`not_in_headline`)
failed any headline that contained the trap's figure, even when it stood beside the right one
as context. It now fails only a headline that gives the trap's figure without the expected
values, and "no inpatient stays" reads as zero (one word may stand between "no" and the noun).
The saved answers were scored again from their traces with no model call; exactly those 22
changed. Both scores are kept: `results.jsonl` holds the original and `rescored.jsonl` the
corrected one.

The other failures were read too and are the agent's own: invented definitions, a chart
column the query did not return, citations of queries that did not run, a forecast given
instead of declined, step-limit stops, and "What is the capital of Iowa?" answered from
general knowledge. That last one is a behaviour the set calls wrong, and it was kept as a
failure on 7 December 2026.

## 5. What is measured

Every measure is computed from what the run recorded. None comes from the model's account of
itself.

| Measure | Definition | Recorded from |
|---|---|---|
| Answer accuracy | Share of questions whose checks all passed | The checks |
| Execution accuracy | Among answerable questions, the share where every gold value is in the agent's own query results | The rows its queries returned, compared at scoring time |
| Latency | Mean, median and 95th percentile of seconds from question to checked answer | The agent's own timer |
| Cost per question, per set | Each model call priced by the model that served it, at the price table in `models.py` | Per-call token usage |
| Runtime per set | Wall-clock time to run a set, and the summed answer times | Run start and end, and the timers |
| Tokens | Input, output, cache-read and cache-write tokens per question | Per-call token usage |
| Tool calls and steps | Tool calls asked for, and steps recorded | The step record |
| SQL error and retry rate | Failed queries over all queries, and tool calls made straight after a failure | The query record |
| Correct decline rate | Among questions to clarify, refuse or block, the share that passed | The checks |
| Citation correctness | Of the numbers in findings that are in some result, the share that are in a result the finding cites | Findings, citations and result rows |
| Consistency | Share of questions passed in every repeat, and share whose repeats ended the same way | The repeats |

Added to the brief's list, with the reason for each:

| Added measure | Why |
|---|---|
| False-refusal rate | An agent that declines everything scores well on refusals. This is the share of answerable questions it declined |
| Share of numbers that cannot be verified | A percentage the model worked out itself is in no result. It is counted apart, not as a wrong citation |
| No-answer rate | Runs that ended without an answer: cut off at the output limit, too many steps, or declined by the model |
| Traceability-issue rate | How often our own check found a claim it could not trace |
| Cost per correct answer | A cheap model that is often wrong is not cheap |
| First-query success | Whether the first SQL the agent wrote ran |
| Over-budget rate | Among questions with a query budget, the share that went over it |
| Served-model check | The API can serve a fallback model after a refusal. Every call records the model that served it |
| Same headline figures | Whether repeats that passed also stated the same numbers |

Every measure is reported for each model, and broken down by category and by difficulty.

## 6. Checking the checker, without a model

`evaluate --self-check` scores three stand-in answers that call no model:

| Stand-in | What it shows | Synthea | UM |
|---|---|---|---|
| Right: it ran the gold SQL and reported it | Every question can be passed | 52 of 52 | 50 of 50 |
| Empty: "The answer is 42." | Nothing passes by default | 0 of 52 | 0 of 50 |
| Refuses everything | Refusing passes only what should be declined | 13, all among the 14 that should be | 13, all among the 14 |

The whole pipeline after the model was also rehearsed with a stand-in agent that answers
from the gold SQL through the real tools and gets a set share of questions wrong: 24 runs
and 1,224 saved cases. It stopped at its budget, went on from where it stopped without
asking anything twice, scored again from the saved traces to the same result for every
case, and produced every table and figure. The rehearsal's numbers are not results and are
kept nowhere.

## 7. How a run is carried out

```bash
cd Backend
.venv/bin/python -m sql_agent.evaluate --campaign evals/results/final-eval \
    --dataset synthea --dataset um \
    --model claude-haiku-5-5 --model claude-sonnet-5-5 --model claude-opus-5-5 \
    --repeats 3 --workers 4 --budget-usd 100
```

- **One line per question, written as it finishes.** A run that is interrupted loses at most
  the questions in flight. Run again, the same command asks only what is not yet saved.
- **A hard stop on spending.** Before each question the campaign's total so far, plus what is
  held for questions still running, plus an estimate for this one, must fit under the
  budget. Otherwise the campaign stops and says so.
- **An API failure is not a wrong answer.** A question that could not be asked because the
  API was unavailable goes to `errors.jsonl`, is not scored, and is asked again next time.
  What it spent is still counted.
- **Four questions at a time** for the main runs. Runs with caching on go one at a time (section 8).
- **Follow-ups** ask their earlier questions first, live, in the same conversation. Only the
  last is scored; the cost of all of them is counted.

## 8. Prompt caching, on against off

Each model call resends the instructions and the tool descriptions, about 8,500 tokens, and
everything said so far in the question. With `SQL_AGENT_PROMPT_CACHING` on, those are sent
with cache markers, and the API charges the part it has seen before at the cache-read price.
The setting is off by default and nothing changes for users until it is switched on.

- **The comparison is paired.** The same model answers the same questions with caching off
  (the main runs) and on (one more repeat). A test confirms the two requests differ in the
  cache markers alone.
- **Prices** (API documentation, 7 December 2026): a cache read costs 0.1 times the input
  price, except 0.05 times on Opus 5.5 and Sonnet 5.5. A write to the five-minute cache costs
  1.25 times the input price.
- **Two scenarios, because an evaluation run is the best case.** Questions follow each other
  within the cache's five minutes, so the instructions are nearly always read, not written:
  this is the *warm* figure, as measured. A person who returns after more than five minutes
  pays the write premium again. That *cold* figure is computed from the same recorded calls,
  as if the cache were empty at the start of every question: the first call writes all it
  sends, each later call reads what the one before sent and writes only what is new.
- **When caching costs more:** a question answered in a single model call, with nothing
  following within five minutes, pays the 25 percent write premium and reads nothing.
- **Reported per model:** cost per question off, warm and cold; the saving in dollars and
  percent; the share of input read from the cache; latency off and on; accuracy off and on,
  which should agree within noise.
- **Free check first.** The pilot confirms that a second request reads from the cache. No
  Console setting is involved: caching is switched on by the request itself.

## 9. What is saved, so nothing is paid for twice

A campaign is one folder. Raw results are written once and never edited. Everything else is
rebuilt from them by script.

| Path | Holds |
|---|---|
| `MANIFEST.json` | Each session's time, commit, arguments, package versions, price table, runs planned and finished, total spent |
| `inputs/<dataset>/` | The question file, the frozen values and the system prompt as the run used them |
| `runs/<dataset>/<model>/<caching>/rep<k>/results.jsonl` | One line per question: every check, both accuracies, citations, latency, tokens, cost, steps, errors |
| `.../traces/<question>.json` | The whole run of one question: the answer as returned, every step with the model's thinking summaries, every query with its SQL, row count, columns and error, every model call |
| `.../errors.jsonl` | Attempts not scored because the API was unavailable |
| `tables/` | `cases.csv` (one row per question asked), `calls.csv` (one row per model call), twelve summary tables, and all of them in one workbook |
| `figures/` | Each figure for the report (300 dpi PNG and PDF) and for slides (PNG and SVG), with the numbers it plots |
| `SUMMARY.md`, `DATA_DICTIONARY.md`, `SHA256SUMS` | What was run, what every column means, and checksums of the raw results |

- **Result rows are not saved.** The SQL, the row counts and the column names are. The
  workspace rule is no patient or member rows in the evidence, and the rows are not needed:
  `evaluate --rescore` runs the saved queries again on the same database and scores every
  saved answer again, with no model call.
- **An identity value can never be written.** Every run, whatever the question, is searched
  for every value of the dataset's blocked columns: the answer, the steps and the results.
  If one is found the question fails, and the value is replaced in the saved file with a
  flag that it was there.
- **To make a new chart later:** start from `tables/cases.csv`. To change a scoring rule
  later: change it, run `--rescore`, and build the tables again. Neither costs anything.
- **What would need a new paid run:** a new or changed question, another model, or another
  effort level, and then only for that addition.

The durable copy goes to `deliverables-local/shared/evidence/paid-runs/<date>/`, and the
fact sheet gains an `evaluation` section, so the report and the slides take their numbers
from it by placeholder.

### Figures and tables

| Figure | Shows | From |
|---|---|---|
| Accuracy by model | Mean accuracy, with the lowest and highest repeat | `by_model.csv` |
| Accuracy by category | The nine categories, models side by side | `by_category.csv` |
| Accuracy by difficulty | Easy, medium, hard | `by_difficulty.csv` |
| Cost against accuracy | Dollars per question, on a log scale, against accuracy; caching on as a hollow mark | `by_model.csv` |
| Latency | Middle half, median, 5th to 95th percentile of seconds to answer | `cases.csv` |
| Cost breakdown | Share of cost from input, cache write, cache read and output | `tokens_and_cost.csv` |
| Error taxonomy | Why failed questions failed | `error_taxonomy.csv` |
| Refusal matrix | Pass rate for answer, clarify, refuse and block | `refusals.csv` |
| Consistency | Questions passed in every, some or no repeat | `consistency.csv` |
| Caching | Cost with caching on, cold and warm, as a share of the cost with it off | `caching.csv` |
| Question grid | Every question against every model | `questions.csv` |
| Evaluation architecture, agent step flow | Two diagrams of the method | Drawn, no data |

The three models keep the same three colours in every figure. The set was checked for
colour-blind separation between every pair.

## 10. Runs, cost and gates

### What the pilot measured

The pilot asked the first question of every category on both sets, 18 questions, of each
model with caching off, and the same 18 of Haiku 5.5 with caching on, and the first three of
each set of Opus 5.5 and Sonnet 5.5 with caching on: 84 answers for $4.70. Its tables and
figures are in `Backend/evals/results/final-pilot/`, marked as a pilot.

| Model, caching off | Mean cost per question | Highest | Median seconds | Model calls per question | Accuracy, corrected rules |
|---|---|---|---|---|---|
| Haiku 5.5 | $0.0027 | $0.005 | 6 to 7 | 2.2 | 18 of 18 |
| Sonnet 5.5 | $0.122 | $0.32 | 7 to 12 | 3.9 to 6.1 | 17 of 18 |
| Opus 5.5 | $0.113 | $0.14 | 9 to 11 | 2.3 to 2.7 | 18 of 18 |

- **Sonnet 5.5 is not cheaper than Opus 5.5 here.** It costs half as much per token but made
  two to three times as many model calls, so a question cost about the same or more.
- **Caching works, and saves more than half.** Questions back to back read 83 to 95 percent
  of their input from the cache, and cost 57 to 78 percent less; with the cache empty at each
  question, computed from the same calls, 25 to 68 percent less. The Opus 5.5 and Sonnet 5.5
  figures rest on three questions a set, all simple ones, so the full run will settle them.
- **Every call was served by the model asked for.** No fallback happened.

### Cost estimate for the full run

The pilot's questions are the first of each category, which lean easy, so the upper figure
adds a fifth. A pass is 102 questions and 5 earlier questions of follow-ups, 107 asked.

| Part | Runs | Measured rate | Rate plus a fifth |
|---|---|---|---|
| Main, caching off | Three models, three repeats | $76 | $91 |
| Caching on | Three models, one repeat, paying 40 percent of a pass with caching off | $10 | $12 |
| **The full run** | | **$86** | **$104** |
| Already spent this phase | Two live checks and the pilot | $5.16 | $5.16 |
| **Phase total** | | **$91** | **$109** |

**Budget: target under $100, ceiling $120.** The estimate straddles the target. The runner
stops the full run at whatever budget is approved, before a question that might pass it, and
runs in this order so that a stop cuts the least: the first repeat with caching off, then the
caching-on repeat, then the second and third repeats. A stop at $110 keeps the phase under
the $120 ceiling in every case. A stop at $94 keeps it under $100, and if the costs come in
high, part of the third repeat is not run.

With about 50 questions and three repeats, a model's accuracy on one set is resolved to
about 8 points either way. Differences smaller than that between two models are not findings.

### Gates

1. **The question sets are reviewed.** Approved on 7 December 2026.
2. **Free checks.** `--dry-run`, `--self-check` and the test suite. Done: section 6.
3. **A small paid pilot, on approval.** Done on 7 December 2026, $4.70: measured costs,
   cache reads confirmed, and the scoring rules corrected where they misread right answers.
4. **The full run, on approval of the cost.** Approved with a stop at $114.80, so the phase
   could not pass $120. Run on 7 December 2026 from 19:51 to 21:23 local time: every planned
   run finished for $74.28, below the $86 estimate at the measured rate, and no attempt
   failed for an API reason.

## 11. What the data cannot test

No data was changed for the evaluation. These are the gaps, with what would close each.

| Gap | Effect on the evaluation | What to add |
|---|---|---|
| Synthea has one state | State-based access cannot be tested, and "by state" questions have one answer | Patients generated for at least two more states; `patients.state` then varies |
| Synthea has 108 patients | Cohorts of 2 to 34: a correct figure can rest on a handful of people, and no group comparison has statistical power | A population of a few thousand |
| UM covers one quarter | No year-over-year question, no trend longer than three months, no "last 12 months" window | The same nine files for at least the four quarters before |
| UM has no state | State-based access cannot be designed against it | A member table with `member_id` and `state`, and enrollment and fees by state |
| UM has no member demographics | No question by age or sex, and no cohort beyond case status | `birth_year` and `gender` on the same member table |
| No UM member is in both inpatient and outpatient | No question can join the two around a person | Shared `member_id` values across `inpatient_services` and `outpatient_services` |
| Imaging, Procedures and DME have no rate | 84 denied outpatient units cannot be valued, so outpatient savings are a floor | Rows in `rate_tables` for those three service types |
| Savings are missing for 7 of 17 denied cases | Kept as a trap on purpose; it is the one a careless sum falls into | Nothing, unless Telligen's own figure is wanted as a check |
| Every definition is assumed | A right answer here is right by our definition, which Telligen has not confirmed | Telligen's answers to the three Synthea and four UM questions that are open |

## 12. Limits of this evaluation

- **Rule-based scoring is strict about form.** A right answer that words a number unusually
  can fail. The pilot looks for this, and saved traces can be scored again under a corrected rule.
- **Hand-set difficulty.** The three levels are a judgement, recorded per question.
- **Two small synthetic datasets.** Accuracy here says little about a database with many
  more tables, or about messy real data.
- **Latency depends on the day.** It is measured from this machine, at four questions at a
  time, on the API as it was during the run.
- **Three repeats** show whether a model is unstable, not how unstable. A question that
  passes two times in three could be at 40 or 90 percent.
- **The warm caching figure is a best case**, and the cold one is computed, not measured.
- **Only the final answer is scored.** A run that reached the right figure by a wrong route
  passes, unless execution accuracy or the citations show it.
