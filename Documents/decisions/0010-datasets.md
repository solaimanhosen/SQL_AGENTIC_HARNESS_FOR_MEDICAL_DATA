# ADR 0010: Two datasets, one active at a time, with conversations kept per dataset

- **Status:** Accepted on 2026-11-06.
- **Decision:** The agent answers from one of a fixed set of datasets, Synthea and Telligen's
  Utilization Management (UM) data. An admin chooses which one is active in the admin console.
  Every conversation belongs to the dataset it was started on, and only the active dataset's
  conversations are listed, opened or continued. Switching deletes nothing.

## Context

Telligen delivered a second synthetic dataset, a UM reporting package for January to March
2024: nine Excel and CSV files from its own generator. The user asked to keep Synthea and
everything built on it, to add UM beside it, to let an admin switch between them, and to show
each person only the conversations of the dataset in use, hiding the others until it is
switched back. The admin switches when nobody is using the service.

The two datasets share almost nothing. Synthea is clinical records with SNOMED codes, 18
tables and an as-of date of 2026-08-16. UM is utilization reviews, rates, fees and savings, 9
tables and an as-of date of 2024-03-31. Each needs its own loader, catalog, definitions,
identity columns, attacks, golden answers and domain wording in the prompt.

## Decision

1. **A registry in code.** `sql_agent/datasets/` names each dataset: its label, description,
   the settings holding its database and source folder, its identity columns, the SQL that
   finds its latest date, and its example questions. A dataset's semantic layer, prompt
   guidance and evaluation set live in folders named after it: `semantic/<id>/` and
   `evals/<id>/`. Adding a dataset means a module, those folders, a loader and an attack list,
   which no form could supply, as with the model catalog (ADR 0005).
2. **One database file per dataset.** `synthea.db` is unchanged; UM is `um.db`, built by
   `python -m sql_agent.load_data --dataset um` from the files in `data/um/` as delivered.
   Rerunning Telligen's generator would change its dates. Building one never touches the
   other. Both are opened read-only behind the same three safety layers.
3. **The active dataset** is a row in `app_settings`, so it survives a restart. With none, or
   one no longer offered, the service uses `SQL_AGENT_DATASET`, which defaults to `synthea`.
   It is read on every request.
4. **Conversations.** Schema version 7 adds `conversations.dataset`, NOT NULL with the
   default `'synthea'`, so every conversation from before is Synthea's without a row being
   rewritten. Every `ConversationStore` method that finds a conversation takes `dataset=`
   beside `owner=`.
   - Someone else's conversation is still unknown (404).
   - Your own from another dataset is refused with 409 `inactive_dataset`, naming its dataset,
     and is left exactly as it was.
   - The cap of 1,000 conversations counts per owner and dataset. Otherwise the hidden
     conversations, being the least recently used, would be evicted first.
5. **The run keeps its dataset.** A question claims its conversation on the active dataset
   and runs on that dataset's agent until it finishes. Switching is refused while any question
   is running.
6. **Switching** is `POST /api/admin/datasets/{id}/activate`, for admins only. It is refused
   for an unknown dataset (404) and for one whose database is not built or readable (409, with
   the command that builds it). `GET /api/admin/datasets` shows each dataset's state and
   conversation count.
7. **The prompt.** Each dataset's `guidance.md` says who the agent is and what is particular
   to the data. The core rules and the answer contract in `prompts.py` are the same for every
   dataset. Editing the prompt from the console was asked for and then paused by the user. The
   guidance file is where an edited prompt would plug in.
8. **Checks.** `check_semantics`, `check_security`, `evaluate` and the console's jobs take a
   dataset. The security catalogue shares the attacks that name no table and adds each
   dataset's own: Synthea keeps its 78 cases and UM has 82.

## Alternatives turned down

| Alternative | Why not |
|---|---|
| Loading UM into `synthea.db` | The loader replaces the file, the table names are unrelated, and the identity columns and as-of dates differ |
| A dataset chosen by each person | The user asked for an admin's switch. Per-person choice would need a dataset on every request and in every budget |
| Deleting or archiving conversations on a switch | The user asked for them to be hidden and come back |
| Running Telligen's generator in the loader | It stamps rows with the time it ran, so every load would differ from what Telligen validated |
| An editable prompt now | The user paused it: it adds a store, routes and a tab, and an edit could lower answer quality |

## Consequences

- v4.1.0 refuses a conversations file at schema 7 as newer. Rolling back means restoring the
  backup taken before the upgrade, which loses conversations made since. Switching back to
  Synthea is the rollback that loses nothing.
- Every UM definition is assumed. Telligen's README states several figures the delivered
  files do not give. The checks hold the files' values, and the notes name the difference.
- Budgets and usage are per person, whatever the dataset. The admin's people page counts
  every dataset's conversations together.
