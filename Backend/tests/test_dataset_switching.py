"""Switching the active dataset, and the conversations each dataset keeps. No model calls."""

import dataclasses
import json

import pytest
from fastapi.testclient import TestClient

from sql_agent.agent import AgentResult
from sql_agent.answer import AnswerIssues, StructuredAnswer
from sql_agent.config import load_settings
from sql_agent.conversations import ConversationStore
from sql_agent.datasets import SYNTHEA
from sql_agent.datasets.um import UM
from sql_agent.db import ReadOnlyDatabase
from sql_agent.limits import SpendingLimits
from sql_agent.semantic import load_dataset_layer, resolve_as_of_date
from sql_agent.service import create_app
from tests.test_service import CSRF, _events, _sign_in


class DatasetAgent:
    """Stands in for SqlAgent on one dataset: its real database and layer, but no model calls."""

    def __init__(self, settings, dataset):
        self.settings = settings
        self.dataset = dataset
        self.db = ReadOnlyDatabase.for_dataset(dataset, settings)
        self.layer = load_dataset_layer(dataset)
        self.as_of = resolve_as_of_date(settings, self.db, dataset)
        self.questions = []

    def answer(self, question, *, history=(), on_step=None, on_draft=None, model=None, effort=None, should_stop=None, **_):
        self.questions.append((question, tuple(turn.question for turn in history)))
        return AgentResult(
            question=question,
            answer=f"Answered from {self.dataset.id}.",
            structured=StructuredAnswer(headline=f"Answered from {self.dataset.id}."),
            issues=AnswerIssues(),
            queries=(),
            as_of=self.as_of,
            model=model or self.settings.model,
            effort=effort or self.settings.effort,
            elapsed_s=0.1,
            input_tokens=10,
            output_tokens=5,
            history=tuple(history),
            dataset=self.dataset.id,
        )


@pytest.fixture
def settings(sample_db_path, um_db_path, tmp_path):
    return dataclasses.replace(
        load_settings({}),
        db_path=sample_db_path,
        um_db_path=um_db_path,
        log_path=tmp_path / "runs.jsonl",
        request_log_path=None,
        conversations_path=None,
        secure_cookies=False,
    )


def _service(settings, *, conversations=None, limits=None, datasets=(SYNTHEA, UM)):
    agents = {dataset.id: DatasetAgent(settings, dataset) for dataset in datasets}
    app = create_app(agents=agents, conversations=conversations, limits=limits, google=None, mailer=None)
    return app, agents


def _clients(app):
    """An admin's browser and a regular user's, signed in to the same service."""
    admin = TestClient(app, headers=CSRF)
    _sign_in(admin, "admin@example.org", admin=True)
    user = TestClient(app, headers=CSRF)
    _sign_in(user, "ann@example.org")
    return admin, user


def _ask(client, question, conversation_id=None):
    payload = {"question": question} | ({"conversation_id": conversation_id} if conversation_id else {})
    return client.post("/api/ask", json=payload)


def _listed(client):
    return [item["id"] for item in client.get("/api/conversations").json()]


def _switch(admin, dataset_id):
    response = admin.post(f"/api/admin/datasets/{dataset_id}/activate")
    assert response.status_code == 200, response.text
    return response.json()


def test_each_dataset_shows_only_its_own_conversations_and_switching_back_restores_them(settings):
    app, agents = _service(settings)
    admin, user = _clients(app)

    synthea = [_ask(user, f"Synthea question {n}").json()["conversation_id"] for n in range(5)]
    assert sorted(_listed(user)) == sorted(synthea)

    assert _switch(admin, "um")["active"] is True
    assert _listed(user) == [], "the Synthea conversations are hidden"

    um = []
    for n in range(2):
        answer = _ask(user, f"UM question {n}").json()
        assert answer["dataset"] == "um"
        um.append(answer["conversation_id"])
    assert sorted(_listed(user)) == sorted(um)
    assert {item["dataset"] for item in user.get("/api/conversations").json()} == {"um"}

    _switch(admin, "synthea")
    assert sorted(_listed(user)) == sorted(synthea)
    assert len(app.state.conversations) == 7, "nothing was deleted"

    # A Synthea conversation can be continued, with its own history, by Synthea's agent.
    follow_up = _ask(user, "And the next one?", synthea[0])
    assert follow_up.status_code == 200 and follow_up.json()["turn"] == 2
    assert agents["synthea"].questions[-1] == ("And the next one?", ("Synthea question 0",))
    assert [question for question, _ in agents["um"].questions] == ["UM question 0", "UM question 1"]


def test_regular_users_can_neither_see_nor_switch_datasets(settings):
    app, _ = _service(settings)
    _, user = _clients(app)
    assert user.get("/api/admin/datasets").status_code == 403
    assert user.post("/api/admin/datasets/um/activate").status_code == 403
    assert app.state.active_dataset.get().id == "synthea"
    signed_out = TestClient(app, headers=CSRF)
    assert signed_out.post("/api/admin/datasets/um/activate").status_code == 401


def test_the_dataset_list_says_what_each_holds_and_which_is_active(settings):
    app, _ = _service(settings)
    admin, user = _clients(app)
    _ask(user, "How many?")

    datasets = {item["id"]: item for item in admin.get("/api/admin/datasets").json()}
    assert datasets["synthea"] | {"description": None} == {
        "id": "synthea",
        "label": "Synthea patient records",
        "description": None,
        "active": True,
        "available": True,
        "tables": 2,
        "as_of": "2026-03-01",
        "problem": None,
        "conversations": 1,
    }
    assert datasets["um"]["active"] is False and datasets["um"]["available"] is True
    assert (datasets["um"]["tables"], datasets["um"]["as_of"], datasets["um"]["conversations"]) == (9, "2024-03-31", 0)
    assert admin.get("/api/admin/overview").json()["dataset"] == {"id": "synthea", "label": "Synthea patient records"}


def test_the_active_dataset_survives_a_restart(settings, tmp_path):
    path = tmp_path / "conversations.db"
    first = ConversationStore(path)
    app, _ = _service(settings, conversations=first)
    admin, _ = _clients(app)
    _switch(admin, "um")
    first.close()

    again, _ = _service(settings, conversations=ConversationStore(path))
    health = TestClient(again).get("/api/health").json()
    assert (health["dataset"], health["dataset_label"], health["as_of"]) == ("um", UM.label, "2024-03-31")


def test_an_unknown_dataset_is_refused(settings):
    app, _ = _service(settings)
    admin, _ = _clients(app)
    assert admin.post("/api/admin/datasets/elsewhere/activate").json()["error"] == "unknown_dataset"
    assert admin.post("/api/admin/datasets/UM;drop/activate").status_code == 422


def test_a_dataset_whose_database_is_not_built_cannot_be_made_active(settings, tmp_path):
    unbuilt = dataclasses.replace(settings, um_db_path=tmp_path / "missing.db")
    app, _ = _service(unbuilt, datasets=(SYNTHEA,))
    admin, _ = _clients(app)

    listed = {item["id"]: item for item in admin.get("/api/admin/datasets").json()}
    assert listed["um"]["available"] is False and "load_data --dataset um" in listed["um"]["problem"]
    refused = admin.post("/api/admin/datasets/um/activate")
    assert refused.status_code == 409 and refused.json()["error"] == "dataset_unavailable"
    assert app.state.active_dataset.get().id == "synthea"
    assert not (tmp_path / "missing.db").exists(), "looking must not create the file"


def test_a_switch_waits_until_no_question_is_being_answered(settings):
    limits = SpendingLimits.from_settings(settings)
    app, _ = _service(settings, limits=limits)
    admin, _ = _clients(app)
    running = limits.reserve("c" * 32)

    refused = admin.post("/api/admin/datasets/um/activate")
    assert refused.status_code == 409 and refused.json()["error"] == "questions_running"
    assert app.state.active_dataset.get().id == "synthea"

    limits.settle(running, 0)
    assert _switch(admin, "um")["active"] is True


@pytest.mark.parametrize(
    "use",
    [
        lambda client, cid: client.get(f"/api/conversations/{cid}"),
        lambda client, cid: _ask(client, "And then?", cid),
        lambda client, cid: client.patch(f"/api/conversations/{cid}", json={"title": "Renamed"}),
        lambda client, cid: client.patch(f"/api/conversations/{cid}", json={"pinned": True}),
        lambda client, cid: client.delete(f"/api/conversations/{cid}"),
        lambda client, cid: client.get(f"/api/conversations/{cid}/turns/1/report"),
        lambda client, cid: client.post(f"/api/conversations/{cid}/stop"),
    ],
    ids=["open", "follow_up", "rename", "pin", "delete", "report", "stop"],
)
def test_a_hidden_conversation_is_refused_and_kept_until_its_dataset_returns(settings, use):
    app, agents = _service(settings)
    admin, user = _clients(app)
    conversation_id = _ask(user, "How many?").json()["conversation_id"]
    _switch(admin, "um")

    refused = use(user, conversation_id)
    assert refused.status_code == 409
    assert refused.json()["error"] == "inactive_dataset"
    assert "Synthea patient records" in refused.json()["message"]
    assert agents["um"].questions == [], "no question reached another dataset's agent"

    _switch(admin, "synthea")
    stored = user.get(f"/api/conversations/{conversation_id}").json()
    assert (stored["title"], stored["pinned_at"], len(stored["history"])) == ("How many?", None, 1)


def test_someone_elses_conversation_is_still_unknown_on_either_dataset(settings):
    app, _ = _service(settings)
    admin, user = _clients(app)
    theirs = _ask(admin, "Admin's question").json()["conversation_id"]
    assert user.get(f"/api/conversations/{theirs}").json()["error"] == "unknown_conversation"
    _switch(admin, "um")
    assert user.get(f"/api/conversations/{theirs}").json()["error"] == "unknown_conversation"


def test_the_dataset_in_use_shapes_what_the_chat_page_is_told(settings):
    app, _ = _service(settings)
    admin, user = _clients(app)
    assert user.get("/api/dataset").json()["id"] == "synthea"
    _switch(admin, "um")

    dataset = user.get("/api/dataset").json()
    assert dataset == {
        "id": "um",
        "label": UM.label,
        "description": UM.description,
        "examples": list(UM.examples),
        "as_of": "2024-03-31",
    }
    tables = {table["name"]: table for table in user.get("/api/schema").json()}
    assert "inpatient_services" in tables and "patients" not in tables
    assert "member_name" not in {column["name"] for column in tables["inpatient_services"]["columns"]}
    assert "inpatient_savings" in {item["name"] for item in user.get("/api/definitions").json()}
    assert TestClient(app).get("/api/dataset").status_code == 401, "only health is open without signing in"


def test_answers_streams_and_the_run_log_record_their_dataset(settings):
    app, _ = _service(settings)
    admin, user = _clients(app)
    _switch(admin, "um")

    events = _events(user.post("/api/ask/stream", json={"question": "What was the approval rate?"}))
    assert events[0][0] == "conversation" and events[0][1]["dataset"] == "um"
    assert events[-1][0] == "answer" and events[-1][1]["dataset"] == "um"
    stored = user.get(f"/api/conversations/{events[0][1]['conversation_id']}").json()
    assert stored["dataset"] == "um" and stored["history"][0]["answer"]["dataset"] == "um"
    logged = json.loads(settings.log_path.read_text().splitlines()[-1])
    assert logged["dataset"] == "um"


def test_the_checks_offer_each_dataset_from_a_fixed_list(settings):
    app, _ = _service(settings)
    admin, _ = _clients(app)
    jobs = {job["id"]: job for job in admin.get("/api/admin/jobs").json()}
    for job_id in ("security", "semantics", "evaluation_dry_run"):
        assert {"name": "dataset", "label": "Dataset", "options": ["synthea", "um"], "default": "synthea"} in jobs[
            job_id
        ]["choices"]
