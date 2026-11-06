# The semantic layer

The agent does not guess what a question means. Terms such as "diabetic patient" or "ER
visit" are defined once, in files the whole team can read and review, and every answer says
which definition it used. This document explains what is in those files and how to add to
them.

Each dataset has its own folder under `Backend/sql_agent/semantic/`: `synthea/` for the
patient records and `um/` for Telligen's utilization management data (decision record 0010).
Three files hold its content:

| File | Holds |
|---|---|
| `schema_catalog.yaml` | What each table means, what each column holds, how tables join, and which values a column can take. |
| `definitions.yaml` | The shared definitions: code sets, filters, expressions, grade tables and measures. |
| `guidance.md` | Who the agent is for this data, and the rules that are this data's own. It opens the agent's instructions. |

Run the checker after any change. It compares the catalog against the live database and
runs every definition against the data:

```bash
cd Backend
.venv/bin/python -m sql_agent.check_semantics                     # the dataset in SQL_AGENT_DATASET
.venv/bin/python -m sql_agent.check_semantics --dataset um
.venv/bin/python -m sql_agent.check_semantics --dataset um --show-prompt   # what the agent will read
```

## Why definitions are written down

In this data, asking for patients whose condition mentions "diabet" returns 37 people.
Only 8 of them have diabetes. The rest have prediabetes, which is a different clinical
state with a different code. A definition that lives in one file, is reviewed once and is
checked against the data prevents that error from reappearing in every new question.

## Adding a definition

Add an entry under `definitions:` in `definitions.yaml`. A minimal one looks like this:

```yaml
  asthma:
    label: Patient with asthma
    kind: cohort
    status: assumed
    summary: Patients with an asthma diagnosis.
    applies_to: conditions
    sql: SELECT DISTINCT patient FROM conditions WHERE code IN (195967001)
    codes:
      195967001: Asthma
    checks:
      - description: Patients with asthma
        sql: SELECT COUNT(*) FROM ({sql})
        equals: 12
```

The fields:

- **kind** is one of four shapes. `cohort` returns patient identifiers. `filter` is a WHERE
  predicate for one table. `expression` computes a value, such as age. `grade_table` bands a
  value into named groups, such as age bands or A1c thresholds.
- **status** is `assumed` until Telligen confirms it, then `confirmed`. The agent tells
  users when an answer rests on an assumed definition, so this field is not decoration.
- **sql** is the fragment the agent uses. Write it for the `kind` you chose.
- **codes** and **excludes** document each code in plain language. Excluding a code is a
  decision, so record why, as the diabetes definition does for prediabetes.
- **notes** carry warnings an analyst would otherwise learn the hard way.
- **checks** are required. Each runs its SQL and compares the single value it returns
  against `equals`, `min` or `max`.

Two placeholders are substituted before a query runs. `{as_of}` becomes the as-of date, and
`{sql}` inside a check becomes that definition's own SQL, so a code list is written once.

### Choosing the expectation

Use `equals` when the number is a fact worth protecting, such as the size of a cohort. A
reload that changes it should fail loudly. Use `min` when you only care that the definition
matches something, for example when the exact count is incidental.

## Adding or changing a table description

Add an entry under `tables:` in `schema_catalog.yaml` with a grain, a description and the
columns worth documenting. Not every column needs an entry, but each one you name must
exist. The test suite fails if the catalog names a table or column the database does not
have, if a documented list of allowed values disagrees with the data, or if a blocked
identity column is documented.

Say how a column joins inside its description, for example "Joins to patients.id". The
agent reads these descriptions as its map of the database.

## The as-of date

Relative windows such as "the last 12 months" count back from the latest date in the data,
rather than from today. The reasoning is in [0002-as-of-date.md](decisions/0002-as-of-date.md).
For Synthea that is 2026-08-16, the latest encounter, and `SQL_AGENT_AS_OF_DATE` can change it
to `today` or a fixed date. For UM it is 2024-03-31, the last day of care in the quarter.
Case management dates run on into May and are left out of it, since the reporting period
ends there.

## Review with Telligen

Every definition currently carries `status: assumed`. Two need a decision before they can
be confirmed:

- Whether urgent care counts as an emergency visit. Today it does not.
- What a hospital visit means. Today it counts emergency and inpatient encounters, and
  excludes outpatient and ambulatory care that also happens at hospitals.

Two more are worth raising, because the data disagrees with itself. Only 2 patients ever
record a hemoglobin A1c in the diabetes range while 8 carry a diabetes diagnosis, and 36
patients have a diabetes self management care plan. A cohort built from lab results, from
diagnoses or from care plans gives three different answers to the same question.

## The UM dataset

Telligen's UM package is nine files for January to March 2024: 125 inpatient and 200
outpatient review cases, avoided days, rates, ICD-10 chapters, UM fees, readmissions, case
management and enrollment. `python -m sql_agent.load_data --dataset um` loads them, as
delivered, into `um.db`. Member and case manager names are blocked, and member ids stay
readable as pseudonymous keys.

Its catalog's rules carry the traps found in the files:

- Savings calculated by Telligen's system are null for 7 of the 17 denied cases.
- The approved end date is the last covered night, so discharge the day after is normal.
- Covered lives are `total_members_with_dependents` as stored, never subscribers times 2.3.
- In `rate_tables`, inpatient rows use `review_type` and outpatient rows use `service_type`.
  Imaging, Procedures and DME have no outpatient rate, and Home Health Care is listed as
  Home Health Care (G0299).
- `case_management.days_open` was counted up to the day the data was generated, in October
  2026, and must not be used.

Every UM definition is `assumed`. Where Telligen's README or Q&A states a figure, the
definition's note says whether the files agree:

| Measure | README or Q&A | The files |
|---|---|---|
| Inpatient approval rate | about 82% | 80.0%, with cancelled cases in the denominator (85.5% without) |
| Outpatient approval rate | about 70% | 78.0% |
| Completed inpatient cases | 102 | 100, so the 30-day readmission rate is 1.0% |
| Covered lives, quarter average | 4,623 | 4,646. 4,623 is January alone |
| Engaged in case management | about 22 | 19, with 9 rejected and 3 pending |
| Savings without a value | about 30% | 7 of 17, or 41% |

Four rules were chosen by us and need Telligen's answer:

- whether the approval rate counts cancelled cases;
- whether inpatient savings are denied days times the rate table ($96,269) or the system's
  savings column ($51,569, with gaps);
- how Imaging, Procedures, DME and Home Health Care are valued;
- whether days per 1,000 is annualised (948.8) or for the quarter (237.2).
