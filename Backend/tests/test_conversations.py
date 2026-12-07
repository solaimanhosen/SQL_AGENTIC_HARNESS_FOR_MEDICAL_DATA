import sqlite3

import pytest

from sql_agent.agent import Turn
from sql_agent.appdb import MIGRATIONS
from sql_agent.conversations import (
    SCHEMA,
    SCHEMA_VERSION,
    ConversationBusy,
    ConversationInOtherDataset,
    ConversationStore,
    NewerSchema,
    UnknownConversation,
)
from sql_agent.datasets import ActiveDataset


def _turn(number: int) -> Turn:
    return Turn(question=f"question {number}", answer=f"answer {number}")


def test_a_new_conversation_starts_empty_and_busy():
    store = ConversationStore()
    conversation_id, history, turn = store.begin(None)
    assert len(conversation_id) == 32 and history == () and turn == 1
    with pytest.raises(ConversationBusy):
        store.begin(conversation_id)


def test_finished_turns_are_handed_to_the_next_question():
    store = ConversationStore()
    conversation_id, _, _ = store.begin(None)
    store.finish(conversation_id, _turn(1))
    _, history, turn = store.begin(conversation_id)
    assert history == (_turn(1),) and turn == 2


def test_only_the_most_recent_turns_are_kept_but_the_count_goes_on():
    store = ConversationStore(max_turns=2)
    conversation_id, _, _ = store.begin(None)
    store.finish(conversation_id, _turn(1))
    for number in (2, 3):
        store.begin(conversation_id)
        store.finish(conversation_id, _turn(number))
    _, history, turn = store.begin(conversation_id)
    assert history == (_turn(2), _turn(3)) and turn == 4


def test_an_unknown_conversation_is_refused():
    with pytest.raises(UnknownConversation):
        ConversationStore().begin("0" * 32)


def test_the_least_recently_used_idle_conversation_is_forgotten_first():
    store = ConversationStore(max_conversations=2)
    first, _, _ = store.begin(None)
    store.finish(first, None)
    second, _, _ = store.begin(None)
    store.finish(second, None)
    store.begin(first)
    store.finish(first, None)
    store.begin(None)
    assert len(store) == 2
    with pytest.raises(UnknownConversation):
        store.begin(second)
    store.begin(first)


def test_a_conversation_still_answering_is_never_forgotten():
    store = ConversationStore(max_conversations=1)
    busy, _, _ = store.begin(None)
    newer, _, _ = store.begin(None)
    store.finish(busy, _turn(1))
    store.finish(newer, None)
    _, history, _ = store.begin(busy)
    assert history == (_turn(1),)


ANSWER = {"headline": "Eight.", "queries": [{"sql": "SELECT 8", "rows": [[8]]}]}
STEPS = [{"kind": "sql", "detail": "SELECT 8"}]


def _answered(store, conversation_id=None, question="How many have diabetes?", tokens=(1200, 150)):
    conversation_id, _, _ = store.begin(conversation_id)
    store.finish(
        conversation_id,
        Turn(question=question, answer="Eight.", sql=("SELECT 8",)),
        answer=ANSWER,
        steps=STEPS,
        input_tokens=tokens[0],
        output_tokens=tokens[1],
    )
    return conversation_id


def test_a_conversation_survives_a_restart_and_can_be_continued(tmp_path):
    path = tmp_path / "nested" / "conversations.db"
    store = ConversationStore(path)
    conversation_id = _answered(store)
    store.close()

    reopened = ConversationStore(path)
    _, history, turn = reopened.begin(conversation_id)
    assert history == (Turn(question="How many have diabetes?", answer="Eight.", sql=("SELECT 8",)),)
    assert turn == 2


def test_a_stored_conversation_is_returned_as_the_interface_was_sent_it(tmp_path):
    store = ConversationStore(tmp_path / "conversations.db")
    conversation_id = _answered(store)
    stored = store.get(conversation_id)
    assert stored.busy is False and stored.summary.turn_count == 1
    (turn,) = stored.turns
    assert (turn.turn, turn.question, turn.answer, turn.steps) == (1, "How many have diabetes?", ANSWER, STEPS)


def test_every_turn_is_kept_even_though_only_recent_ones_are_replayed():
    store = ConversationStore(max_turns=2)
    conversation_id = _answered(store, question="question 1")
    for number in (2, 3):
        _answered(store, conversation_id, question=f"question {number}")
    assert [turn.question for turn in store.get(conversation_id).turns] == ["question 1", "question 2", "question 3"]
    _, history, _ = store.begin(conversation_id)
    assert [turn.question for turn in history] == ["question 2", "question 3"]


def test_the_title_is_the_first_question_on_one_line_and_cut_short():
    store = ConversationStore()
    short = _answered(store, question="  How many\npatients   have diabetes? ")
    long = _answered(store, question="word " * 40)
    _answered(store, short, question="And heart disease?")
    titles = {summary.id: summary.title for summary in store.list()}
    assert titles[short] == "How many patients have diabetes?", "a later question does not rename it"
    assert len(titles[long]) == 60 and titles[long].endswith("…")


def test_the_list_is_most_recently_used_first_and_leaves_out_unanswered_conversations():
    store = ConversationStore()
    first = _answered(store, question="first")
    second = _answered(store, question="second")
    unanswered, _, _ = store.begin(None)
    store.finish(unanswered, None)
    assert [summary.id for summary in store.list()] == [second, first]
    _answered(store, first, question="again")
    assert [summary.id for summary in store.list()] == [first, second]


def test_a_conversation_can_be_renamed():
    store = ConversationStore()
    conversation_id = _answered(store)
    assert store.rename(conversation_id, "  Diabetes\ncounts ").title == "Diabetes counts"
    assert store.get(conversation_id).summary.title == "Diabetes counts"
    with pytest.raises(ValueError):
        store.rename(conversation_id, "   ")
    with pytest.raises(UnknownConversation):
        store.rename("0" * 32, "x")


def test_deleting_a_conversation_removes_its_turns(tmp_path):
    store = ConversationStore(tmp_path / "conversations.db")
    conversation_id = _answered(store)
    store.delete(conversation_id)
    assert store.list() == []
    assert store._db.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 0
    with pytest.raises(UnknownConversation):
        store.begin(conversation_id)


def test_a_conversation_still_answering_cannot_be_deleted():
    store = ConversationStore()
    conversation_id, _, _ = store.begin(None)
    with pytest.raises(ConversationBusy):
        store.delete(conversation_id)
    assert store.get(conversation_id).busy is True


def test_a_run_that_finishes_after_its_conversation_was_removed_is_dropped():
    store = ConversationStore(max_conversations=1)
    conversation_id = _answered(store)
    store._db.execute("DELETE FROM conversations")
    store.finish(conversation_id, Turn(question="late", answer="late"))
    assert len(store) == 0


def test_the_tokens_a_conversation_spent_are_kept_with_it(tmp_path):
    path = tmp_path / "conversations.db"
    store = ConversationStore(path)
    conversation_id = _answered(store, tokens=(1000, 200))
    _answered(store, conversation_id, tokens=(2000, 300))
    store.close()
    assert ConversationStore(path).tokens_spent(conversation_id) == 3500
    assert ConversationStore().tokens_spent("0" * 32) == 0


def test_a_file_written_by_v3_is_upgraded_in_place_and_keeps_its_conversations(tmp_path):
    path = tmp_path / "conversations.db"
    old = sqlite3.connect(path)
    old.executescript(SCHEMA)  # exactly what v3.0.0 created, with user_version 0
    old.execute(
        "INSERT INTO conversations (id, title, created_at, updated_at, turn_count) VALUES (?, ?, ?, ?, 1)",
        ("a" * 32, "Old question", "2026-10-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00"),
    )
    old.commit()
    old.close()

    store = ConversationStore(path)
    assert store.schema_version() == SCHEMA_VERSION
    (summary,) = store.list()
    assert summary.title == "Old question" and summary.pinned_at is None
    assert store.pin("a" * 32, True).pinned_at is not None
    store.close()
    assert ConversationStore(path).schema_version() == SCHEMA_VERSION, "opening again changes nothing"


def test_a_new_file_starts_at_the_latest_version():
    assert ConversationStore().schema_version() == SCHEMA_VERSION


def test_a_file_from_a_newer_version_is_refused_untouched(tmp_path):
    path = tmp_path / "conversations.db"
    newer = sqlite3.connect(path)
    newer.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    newer.close()
    with pytest.raises(NewerSchema):
        ConversationStore(path)
    check = sqlite3.connect(path)
    assert check.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION + 1
    assert check.execute("SELECT name FROM sqlite_master").fetchall() == []


def test_pinning_keeps_its_time_and_does_not_count_as_use():
    store = ConversationStore()
    first = _answered(store, question="first")
    second = _answered(store, question="second")
    pinned = store.pin(first, True)
    assert pinned.pinned_at is not None
    assert store.pin(first, True).pinned_at == pinned.pinned_at, "pinning again keeps the original time"
    assert [summary.id for summary in store.list()] == [second, first], "the order of use is unchanged"
    assert store.pin(first, False).pinned_at is None
    with pytest.raises(UnknownConversation):
        store.pin("0" * 32, True)


def test_pinned_conversations_are_forgotten_only_after_unpinned_ones():
    store = ConversationStore(max_conversations=2)
    pinned = _answered(store, question="keep me")
    store.pin(pinned, True)
    older = _answered(store, question="older")
    _answered(store, question="newest")
    assert len(store) == 2
    assert {summary.id for summary in store.list()} >= {pinned}
    with pytest.raises(UnknownConversation):
        store.get(older)


def test_search_looks_in_titles_and_every_question_ignoring_case():
    store = ConversationStore()
    diabetes = _answered(store, question="How many have diabetes?")
    _answered(store, diabetes, question="And HEART disease?")
    visits = _answered(store, question="Emergency visits by month")
    store.rename(visits, "ER trend")
    assert [s.id for s in store.search("heart")] == [diabetes]
    assert [s.id for s in store.search("  er   trend ")] == [visits]
    assert {s.id for s in store.search("")} == {diabetes, visits}
    assert store.search("cancer") == []


def test_search_text_is_literal_so_wildcards_and_quotes_match_only_themselves():
    store = ConversationStore()
    percent = _answered(store, question="What % of patients smoke?")
    _answered(store, question="Patients by age_band")
    _answered(store, question="Plain question")
    assert [s.id for s in store.search("%")] == [percent]
    assert len(store.search("_")) == 1
    assert store.search("' OR 1=1 --") == []
    assert store.search("\\") == []


def test_the_latest_answer_s_model_and_effort_are_remembered():
    store = ConversationStore()
    conversation_id, _, _ = store.begin(None)
    store.finish(conversation_id, _turn(1), model="claude-haiku-5-5", effort="low")
    assert (store.list()[0].last_model, store.list()[0].last_effort) == ("claude-haiku-5-5", "low")
    store.begin(conversation_id)
    store.finish(conversation_id, None)  # a failed run changes nothing
    assert store.list()[0].last_model == "claude-haiku-5-5"


def test_a_v3_file_also_gets_accounts_and_its_conversations_wait_for_an_owner(tmp_path):
    path = tmp_path / "conversations.db"
    old = sqlite3.connect(path)
    old.executescript(SCHEMA)
    old.execute(
        "INSERT INTO conversations (id, title, created_at, updated_at, turn_count) VALUES (?, ?, ?, ?, 1)",
        ("a" * 32, "Old question", "2026-10-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00"),
    )
    old.commit()
    old.close()

    store = ConversationStore(path)
    tables = {row[0] for row in store._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"users", "sessions", "oauth_states", "app_settings"} <= tables
    assert [summary.id for summary in store.list()] == ["a" * 32], "unowned until claimed"
    assert store.list(owner="admin-id") == []
    assert store.claim_unowned("admin-id") == 1
    assert [summary.id for summary in store.list(owner="admin-id")] == ["a" * 32]
    assert store.list() == []


def test_another_owner_s_conversation_is_reported_as_unknown():
    store = ConversationStore()
    mine = _answered(store)
    store.claim_unowned("ann")
    for action in (
        lambda: store.get(mine, owner="bo"),
        lambda: store.rename(mine, "x", owner="bo"),
        lambda: store.pin(mine, True, owner="bo"),
        lambda: store.delete(mine, owner="bo"),
        lambda: store.begin(mine, owner="bo"),
    ):
        with pytest.raises(UnknownConversation):
            action()
    assert store.get(mine, owner="ann").summary.id == mine


def test_the_cap_is_per_owner_so_nobody_pushes_out_anyone_else():
    store = ConversationStore(max_conversations=1)
    ann, _, _ = store.begin(None, owner="ann")
    store.finish(ann, _turn(1))
    bo, _, _ = store.begin(None, owner="bo")
    store.finish(bo, _turn(1))
    assert len(store) == 2, "Bo's first conversation did not evict Ann's"
    newer, _, _ = store.begin(None, owner="bo")
    store.finish(newer, _turn(1))
    assert [s.id for s in store.list(owner="bo")] == [newer]
    assert [s.id for s in store.list(owner="ann")] == [ann]


# Datasets. Each conversation belongs to the dataset it was started on.


def _on(store, dataset, owner="u1", question="How many?"):
    conversation_id, _, _ = store.begin(None, owner=owner, dataset=dataset)
    store.finish(conversation_id, Turn(question=question, answer="Some."), answer=ANSWER, steps=STEPS)
    return conversation_id


def test_a_file_from_v4_1_keeps_every_conversation_as_synthea(tmp_path):
    path = tmp_path / "conversations.db"
    old = sqlite3.connect(path)
    old.executescript(SCHEMA)
    for script in MIGRATIONS[:5]:  # versions 2 to 6, what v4.1.0 wrote
        old.executescript(script)
    old.execute("PRAGMA user_version = 6")
    old.execute(
        "INSERT INTO users (id, email, created_at) VALUES ('u1', 'ann@example.org', '2026-10-01T00:00:00+00:00')"
    )
    for number, conversation_id in enumerate(("a" * 32, "b" * 32), start=1):
        old.execute(
            "INSERT INTO conversations (id, owner, title, created_at, updated_at, turn_count, pinned_at)"
            " VALUES (?, 'u1', ?, '2026-10-01T00:00:00+00:00', ?, 1, ?)",
            (conversation_id, f"Old {number}", f"2026-10-0{number}T00:00:00+00:00", None if number == 1 else "2026-10-03"),
        )
        old.execute(
            "INSERT INTO turns VALUES (?, 1, ?, '{\"answer\": \"Eight.\"}', '[]', 'Eight.', '[]',"
            " '2026-10-01T00:00:00+00:00', 10, 2)",
            (conversation_id, f"Question {number}"),
        )
    old.commit()
    before = old.execute("SELECT * FROM turns ORDER BY conversation_id").fetchall()
    old.close()

    store = ConversationStore(path)
    assert store.schema_version() == SCHEMA_VERSION
    assert [summary.title for summary in store.list(owner="u1", dataset="synthea")] == ["Old 2", "Old 1"]
    assert all(summary.dataset == "synthea" for summary in store.list(owner="u1"))
    assert store.list(owner="u1", dataset="um") == []
    assert store.get("b" * 32, owner="u1").summary.pinned_at == "2026-10-03"
    store.close()
    check = sqlite3.connect(path)
    assert check.execute("SELECT * FROM turns ORDER BY conversation_id").fetchall() == before
    assert check.execute("SELECT dataset, COUNT(*) FROM conversations GROUP BY dataset").fetchall() == [("synthea", 2)]


def test_only_the_dataset_asked_for_is_listed_and_searched():
    store = ConversationStore()
    synthea = [_on(store, "synthea", question=f"Synthea question {n}") for n in range(5)]
    um = [_on(store, "um", question=f"UM question {n}") for n in range(2)]

    assert {summary.id for summary in store.list(owner="u1", dataset="synthea")} == set(synthea)
    assert {summary.id for summary in store.list(owner="u1", dataset="um")} == set(um)
    assert store.search("question", owner="u1", dataset="um") == store.list(owner="u1", dataset="um")
    assert store.search("Synthea", owner="u1", dataset="um") == []
    assert store.counts_by_dataset() == {"synthea": 5, "um": 2}
    assert len(store) == 7, "nothing was removed"


@pytest.mark.parametrize(
    "use",
    [
        lambda store, cid: store.begin(cid, owner="u1", dataset="um"),
        lambda store, cid: store.get(cid, owner="u1", dataset="um"),
        lambda store, cid: store.rename(cid, "New", owner="u1", dataset="um"),
        lambda store, cid: store.pin(cid, True, owner="u1", dataset="um"),
        lambda store, cid: store.delete(cid, owner="u1", dataset="um"),
    ],
    ids=["begin", "get", "rename", "pin", "delete"],
)
def test_a_conversation_from_another_dataset_is_refused_and_kept_as_it_was(use):
    store = ConversationStore()
    conversation_id = _on(store, "synthea")
    before = store.get(conversation_id, owner="u1", dataset="synthea")

    with pytest.raises(ConversationInOtherDataset) as refused:
        use(store, conversation_id)

    assert refused.value.dataset == "synthea"
    assert store.get(conversation_id, owner="u1", dataset="synthea") == before
    store.begin(conversation_id, owner="u1", dataset="synthea")  # not left claimed


def test_someone_elses_conversation_is_still_unknown_whatever_the_dataset():
    store = ConversationStore()
    conversation_id = _on(store, "synthea", owner="u1")
    for dataset in ("synthea", "um"):
        with pytest.raises(UnknownConversation):
            store.get(conversation_id, owner="u2", dataset=dataset)


def test_using_one_dataset_never_removes_the_other_datasets_conversations():
    store = ConversationStore(max_conversations=2)
    hidden = [_on(store, "synthea", question=f"old {n}") for n in range(2)]
    for n in range(4):
        _on(store, "um", question=f"new {n}")

    assert {summary.id for summary in store.list(owner="u1", dataset="synthea")} == set(hidden)
    assert len(store.list(owner="u1", dataset="um")) == 2, "the cap still holds within a dataset"


def test_the_active_dataset_is_kept_in_the_file_and_falls_back_when_unknown(tmp_path):
    path = tmp_path / "conversations.db"
    store = ConversationStore(path)
    active = ActiveDataset(store.database)
    assert active.get().id == "synthea"
    assert active.set("um").id == "um"
    store.close()

    reopened = ConversationStore(path)
    assert ActiveDataset(reopened.database).get().id == "um"
    with reopened.database.lock:
        reopened.database.connection.execute("UPDATE app_settings SET value = 'gone' WHERE key = 'active_dataset'")
    assert ActiveDataset(reopened.database).get().id == "synthea"
    assert ActiveDataset(reopened.database, default="um").get().id == "um"


def test_a_file_from_v4_2_gains_the_caveats_choice_with_nobody_having_chosen(tmp_path):
    from sql_agent.accounts import AccountStore
    from sql_agent.appdb import AppDatabase

    path = tmp_path / "conversations.db"
    old = sqlite3.connect(path)
    old.executescript(SCHEMA)
    for script in MIGRATIONS[:6]:  # versions 2 to 7, what v4.2.0 wrote
        old.executescript(script)
    old.execute("PRAGMA user_version = 7")
    old.execute(
        "INSERT INTO users (id, email, role, default_model, created_at) VALUES"
        " ('u1', 'ann@example.org', 'user', 'claude-haiku-5-5', '2026-11-01T00:00:00+00:00'),"
        " ('u2', 'bo@example.org', 'admin', NULL, '2026-11-01T00:00:00+00:00')"
    )
    old.execute(
        "INSERT INTO conversations (id, owner, title, created_at, updated_at, turn_count, dataset)"
        " VALUES (?, 'u1', 'Kept', '2026-11-01T00:00:00+00:00', '2026-11-02T00:00:00+00:00', 1, 'um')",
        ("a" * 32,),
    )
    old.commit()
    old.close()

    database = AppDatabase(path)
    assert database.schema_version() == SCHEMA_VERSION
    accounts = AccountStore(database)
    ann, bo = accounts.find_by_email("ann@example.org"), accounts.find_by_email("bo@example.org")
    # Nobody has chosen, so the role decides, and everything else is as it was.
    assert (ann.caveats_choice, ann.show_caveats, ann.default_model) == (None, False, "claude-haiku-5-5")
    assert (bo.caveats_choice, bo.show_caveats) == (None, True)
    store = ConversationStore(database=database)
    assert [summary.title for summary in store.list(owner="u1", dataset="um")] == ["Kept"]
    store.close()

    assert AppDatabase(path).schema_version() == SCHEMA_VERSION, "opening again changes nothing"


def test_a_file_from_before_usage_was_recorded_keeps_what_each_person_had_spent(tmp_path):
    import json

    from sql_agent.accounts import AccountStore
    from sql_agent.appdb import AppDatabase
    from sql_agent.usage import UsageStore
    from datetime import datetime, timezone

    path = tmp_path / "conversations.db"
    old = sqlite3.connect(path)
    old.executescript(SCHEMA)
    for script in MIGRATIONS[:7]:  # versions 2 to 8, what the service wrote before usage limits
        old.executescript(script)
    old.execute("PRAGMA user_version = 8")
    old.execute(
        "INSERT INTO users (id, email, role, created_at, show_caveats) VALUES"
        " ('u1', 'ann@example.org', 'user', '2026-11-01T00:00:00+00:00', 1)"
    )
    old.execute(
        "INSERT INTO conversations (id, owner, title, created_at, updated_at, turn_count, dataset) VALUES"
        " ('a', 'u1', 'Hers', '2026-11-01T00:00:00+00:00', '2026-12-02T00:00:00+00:00', 2, 'um'),"
        " ('b', NULL, 'From before accounts', '2026-10-01T00:00:00+00:00', '2026-10-01T00:00:00+00:00', 1, 'synthea')"
    )
    turns = [
        ("a", 1, "2026-11-20T10:00:00+00:00", 20_000, 1_000, {"model": "claude-opus-5"}),
        ("a", 2, "2026-12-02T10:00:00+00:00", 26_000, 1_200, {"model": "claude-haiku-5-5"}),
        ("b", 1, "2026-10-01T10:00:00+00:00", 18_000, 900, {"model": "a-model-since-withdrawn"}),
    ]
    for conversation, turn, created, input_tokens, output_tokens, answer in turns:
        old.execute(
            "INSERT INTO turns (conversation_id, turn, question, answer_json, steps_json, context_answer,"
            " context_sql_json, created_at, input_tokens, output_tokens) VALUES (?, ?, 'q', ?, '[]', '', '[]', ?, ?, ?)",
            (conversation, turn, json.dumps(answer), created, input_tokens, output_tokens),
        )
    old.commit()
    old.close()

    database = AppDatabase(path)
    assert database.schema_version() == SCHEMA_VERSION == 9
    rows = database.connection.execute(
        "SELECT created_at, user_id, conversation_id, turn, dataset, model, call_index, input_tokens, output_tokens,"
        " cost_usd, outcome FROM usage_events ORDER BY created_at"
    ).fetchall()
    assert [tuple(row)[:9] for row in rows] == [
        ("2026-10-01T10:00:00+00:00", None, "b", 1, "synthea", "a-model-since-withdrawn", 0, 18_000, 900),
        ("2026-11-20T10:00:00+00:00", "u1", "a", 1, "um", "claude-opus-5", 0, 20_000, 1_000),
        ("2026-12-02T10:00:00+00:00", "u1", "a", 2, "um", "claude-haiku-5-5", 0, 26_000, 1_200),
    ]
    # Priced at the table as it stands; a model no longer in it is counted at no cost.
    assert [row["cost_usd"] for row in rows] == [0.0, pytest.approx(0.125), pytest.approx(0.0032)]
    assert {row["outcome"] for row in rows} == {"answered"}

    # Nobody's period starts again from nothing, and what else the file held is as it was.
    usage = UsageStore(database)
    december = usage.spent("u1", since=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert (december.tokens, december.questions) == (27_200, 1)
    ann = AccountStore(database).find_by_email("ann@example.org")
    assert (ann.limit, ann.show_caveats) == (None, True)
    store = ConversationStore(database=database)
    assert [summary.title for summary in store.list(owner="u1", dataset="um")] == ["Hers"]
    store.close()

    reopened = AppDatabase(path)
    assert reopened.schema_version() == SCHEMA_VERSION, "opening again changes nothing"
    assert reopened.connection.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0] == 3


def test_a_step_that_fails_part_way_leaves_the_file_at_the_last_good_version(tmp_path, monkeypatch):
    from sql_agent import appdb

    path = tmp_path / "conversations.db"
    appdb.AppDatabase(path).close()

    def breaks(db):
        db.execute("CREATE TABLE half_made (x)")
        raise sqlite3.OperationalError("the disk is full")

    monkeypatch.setattr(appdb, "MIGRATIONS", (*appdb.MIGRATIONS, breaks))
    monkeypatch.setattr(appdb, "SCHEMA_VERSION", appdb.SCHEMA_VERSION + 1)
    with pytest.raises(sqlite3.OperationalError, match="disk is full"):
        appdb.AppDatabase(path)
    check = sqlite3.connect(path)
    assert check.execute("PRAGMA user_version").fetchone()[0] == appdb.SCHEMA_VERSION - 1
    assert check.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'half_made'").fetchone()[0] == 0
