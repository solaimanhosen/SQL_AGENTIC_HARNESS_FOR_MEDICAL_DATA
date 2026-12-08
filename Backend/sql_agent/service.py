"""The HTTP service the web interface calls.

Like the command line, this is a thin layer over `SqlAgent.answer`. It adds nothing to the
answer except what the interface must not work out for itself: each definition's
confirmation status and the dates of the time window come from our own records, never from
the model's prose.

It answers from one dataset at a time, the one an admin made active (sql_agent/datasets/),
with an agent for each dataset. A conversation belongs to the dataset it was started on, and
only the active dataset's conversations are listed, opened or continued.

Run it from the Backend folder:

    .venv/bin/python -m sql_agent.serve

The agent runs in a worker thread, so a slow question does not block health checks or
other requests. Questions belong to a conversation, so a follow-up such as "what about
heart disease?" is understood, and `/api/ask/stream` sends each step as it happens, then
the answer as it is written. Conversations are stored, so they can be listed and reopened,
and any stored answer can be downloaded as a self-contained HTML report.

When a shared token is configured, every endpoint except health requires it. Request bodies
are capped, and the limits in limits.py refuse a question before it reaches the model when
too many are running or a token budget is spent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Literal

import anthropic
import anyio
from fastapi import APIRouter, Depends, FastAPI, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, model_serializer, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.datastructures import Headers
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from .account_routes import InvalidCredentials, account_router
from .admin_routes import DatasetError, SelfChange, admin_router
from .accounts import AccountError, AccountStore, User
from .agent import (
    TRANSPORT_ERRORS,
    AgentError,
    AgentOverLimit,
    AgentResult,
    AgentStopped,
    ModelCall,
    SqlAgent,
    Turn,
    describe_failure,
)
from .appdb import AppDatabase
from .auth import CSRF_HEADER, CsrfGuard, NotAllowed, NotSignedIn, Sessions, SignInThrottle, Throttled
from .config import Settings, load_settings
from .datasets import SYNTHEA, ActiveDataset, Dataset, find_dataset
from .google_login import GoogleConfig, TokenExchange, exchange_code, load_google_config
from .jobs import JobError, JobRunner
from .passwords import PasswordRejected
from .answer import Draft
from .conversations import (
    MAX_SEARCH_CHARS,
    MAX_TITLE_CHARS,
    ConversationBusy,
    ConversationInOtherDataset,
    ConversationStore,
    ConversationSummary,
    UnknownConversation,
)
from . import localserver
from .limits import LimitExceeded, Reservation, SpendingLimits
from .mailer import Mailer, load_mailer
from .models import ModelChoiceError, available_models, call_cost, find_model, resolve_choice
from .requestlog import RequestLogMiddleware
from .payload import AnswerOut, DefinitionOut, answer_payload, definition_payload
from .report import CONTENT_SECURITY_POLICY, render_report, report_filename
from .runlog import log_run
from .usage import (
    WHOLE_QUESTION,
    UsageLimit,
    UsageStore,
    describe_reset,
    period_end,
    period_start,
    refusal,
    standing_for,
)

MAX_QUESTION_CHARS = 2_000
# A question of the longest allowed length, in any script, fits well inside this.
MAX_BODY_BYTES = 16 * 1024
CONVERSATION_ID_PATTERN = r"^[0-9a-f]{32}$"

logger = logging.getLogger(__name__)

# The least output a model call is given. A question whose limit leaves less than this is
# refused before it starts, since a reply cut off that short is paid for and useless.
MIN_OUTPUT_TOKENS = 4_000

# What each kind of failure means to a caller. The agent could not answer the question as
# asked, or the model provider failed, which is not the caller's fault.
FAILURE_STATUS = {"agent": 422, "stopped": 409, "user_budget": 429, "auth": 502, "api": 502, "connection": 503}


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    conversation_id: str | None = Field(
        default=None,
        pattern=CONVERSATION_ID_PATTERN,
        description="Continue this conversation. Leave it out to start a new one.",
    )
    model: str | None = Field(
        default=None, max_length=64, description="A model id from /api/models. Leave it out for the default."
    )
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = Field(
        default=None, description="Leave it out for the model's default."
    )


class ModelOut(BaseModel):
    id: str
    label: str
    description: str
    input_price: float
    """USD per million input tokens, at the base rate."""
    output_price: float
    """USD per million output tokens, at the base rate."""
    efforts: list[str]
    default_effort: str
    evaluated: str | None
    """The evaluation result on this model, or null if it has not been evaluated."""
    self_hosted: bool = False
    """Runs on our own GPU server, with no per-token charge, rather than on Anthropic's API."""


class ModelsOut(BaseModel):
    default_model: str
    default_effort: str
    models: list[ModelOut]


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    database: bool
    tables: int
    model: str
    as_of: date
    dataset: str = SYNTHEA.id
    """The dataset questions are answered from."""
    dataset_label: str = SYNTHEA.label


class DatasetOut(BaseModel):
    """The dataset questions are answered from now, as the chat page introduces it."""

    id: str
    label: str
    description: str
    examples: list[str]
    as_of: date


class ColumnOut(BaseModel):
    name: str
    description: str


class TableOut(BaseModel):
    name: str
    grain: str
    description: str
    primary_key: str | None
    columns: list[ColumnOut]
    enums: dict[str, list[str]]
    notes: list[str]


class StepOut(BaseModel):
    """One thing the agent did (steps.py). Only `kind` and `detail` are always there.

    A step is sent when it starts and again when it changes, whole each time, with the same
    `id`. Steps stored before they had ids carry `kind` and `detail` alone, and a result
    or a failure was then a step of its own (`sql_result`, `sql_error`).
    """

    kind: str
    detail: str = ""
    id: int | None = None
    status: Literal["running", "ok", "error"] | None = None
    tool: str | None = None
    """The tool called, and `input` what it was called with."""
    input: dict[str, Any] | None = None
    sql: str | None = None
    """The whole statement, for a tool that runs one."""
    query_number: int | None = None
    """The number findings cite, once the statement has succeeded."""
    row_count: int | None = None
    elapsed_ms: float | None = None
    truncated: bool | None = None
    columns: list[str] | None = None
    preview: list[list[Any]] | None = None
    """The first rows, with long text cut short. Left out of stored steps when rows are not kept."""
    error: str | None = None
    retry: int | None = None
    """How many attempts in a row had failed when this one started."""
    input_tokens: int | None = None
    output_tokens: int | None = None
    """What one model call used, on a `turn` step."""
    at_ms: int | None = None
    """When the step started, in milliseconds from the start of the question."""

    @model_serializer(mode="wrap")
    def _leave_out_what_is_not_set(self, handler):
        return {name: value for name, value in handler(self).items() if value is not None}


class ConversationOut(BaseModel):
    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    turns: int
    """Questions answered in it so far."""
    pinned_at: datetime | None = None
    """When it was pinned, or nothing if it is not."""
    last_model: str | None = None
    """The model of its latest answer, so a reopened conversation continues with it."""
    last_effort: str | None = None
    dataset: str = SYNTHEA.id
    """The dataset it was started on, which it keeps."""


class StoredTurnOut(BaseModel):
    turn: int
    question: str
    created_at: datetime
    answer: AnswerOut
    """The answer as it was sent when the question was asked."""
    steps: list[StepOut]


class ConversationDetailOut(ConversationOut):
    busy: bool
    """True while a question is being answered, so its turn is not stored yet."""
    history: list[StoredTurnOut]


class UpdateConversationRequest(BaseModel):
    """A new title, a pin or an unpin, or both. Fields left out are not changed."""

    title: str | None = Field(default=None, min_length=1, max_length=MAX_TITLE_CHARS, pattern=r"\S")
    pinned: bool | None = None

    @model_validator(mode="after")
    def _something(self) -> "UpdateConversationRequest":
        if self.title is None and self.pinned is None:
            raise ValueError("Send a title, pinned, or both.")
        return self


ConversationId = Path(pattern=CONVERSATION_ID_PATTERN)


class ErrorOut(BaseModel):
    error: str
    message: str


class UsageOut(BaseModel):
    day: date
    running: int
    max_concurrent_runs: int
    spent_today: int
    """Model tokens used today by questions that have finished."""
    reserved_today: int
    """Tokens held for questions still running, counted against the budget until they finish."""
    daily_token_budget: int


HTTP_ERROR_KINDS = {404: "not_found", 405: "method_not_allowed", 413: "too_large"}


# Read Google's client and the mailer from the environment unless a test passes them, or None for off.
FROM_ENVIRONMENT = object()

JOB_ERROR_STATUS = {
    "unknown_job": 404,
    "unknown_run": 404,
    "job_busy": 409,
    "not_running": 409,
    "job_disabled": 403,
    "invalid_choice": 422,
}

DATASET_ERROR_STATUS = {"unknown_dataset": 404, "questions_running": 409, "dataset_unavailable": 409}

ACCOUNT_ERROR_STATUS = {
    "already_verified": 409,
    "email_off": 503,
    "email_taken": 409,
    "invalid_link": 400,
    "registration_closed": 403,
    "wrong_password": 403,
    "unknown_session": 404,
    "unknown_user": 404,
}


def create_app(
    agent: SqlAgent | None = None,
    conversations: ConversationStore | None = None,
    *,
    agents: Mapping[str, SqlAgent] | None = None,
    limits: SpendingLimits | None = None,
    accounts: AccountStore | None = None,
    google: GoogleConfig | None | object = FROM_ENVIRONMENT,
    token_exchange: TokenExchange = exchange_code,
    throttle: SignInThrottle | None = None,
    mailer: Mailer | None | object = FROM_ENVIRONMENT,
    email_throttle: SignInThrottle | None = None,
    jobs: JobRunner | None = None,
    local_models: Callable[[], frozenset[str]] | None = None,
) -> FastAPI:
    """Build the service around an agent per dataset, each safe to share between requests.

    `agent` is the agent for its own dataset, and `agents` gives one per dataset id. A dataset
    with none gets a SqlAgent the first time it is used. The active dataset's agent is built
    now, so a missing database stops the service from starting. Each call to `answer` builds
    its own tools and graph, and the database opens a fresh read-only connection per query, so
    concurrent questions do not share state. Every endpoint except health and signing in needs
    an account's session (see auth.py).

    `local_models` says which self-hosted models the model server holds now; by default it
    asks the server at SQL_AGENT_LOCAL_MODEL_URL, at most every 30 seconds.
    """
    given = dict(agents or {})
    if agent is not None:
        given.setdefault(_dataset_of(agent).id, agent)
    settings = next(iter(given.values())).settings if given else load_settings()
    if conversations is None:
        conversations = ConversationStore(database=AppDatabase(settings.conversations_path))
    pool = Agents(settings, given)
    held = local_models or localserver.HeldModels(settings.local_model_url).get
    active = ActiveDataset(conversations.database, default=settings.dataset)
    pool.get(active.get())
    accounts = AccountStore(conversations.database) if accounts is None else accounts
    if google is FROM_ENVIRONMENT:
        google = load_google_config(settings.public_url)
    if mailer is FROM_ENVIRONMENT:
        mailer = load_mailer()
    sessions = Sessions(accounts)
    limits = SpendingLimits.from_settings(settings) if limits is None else limits
    usage_store = UsageStore(conversations.database)
    jobs = JobRunner(conversations.database) if jobs is None else jobs
    # Streaming runs outlive their connection, so they are held here until they finish.
    background: set[asyncio.Task] = set()
    # The question each conversation is answering, so Stop can reach it.
    running: dict[str, _Claim] = {}
    app = FastAPI(
        title="SQL agent",
        summary="Questions about synthetic patient data, answered with traceable SQL.",
        responses={status: {"model": ErrorOut} for status in (401, 404, 409, 413, 422, 429, 502, 503)},
    )
    # Added innermost first: the request log wraps everything, so refusals are logged too.
    # Starlette's limit counts the bytes of a body that does not declare its length, and
    # the check outside it refuses a declared oversized body with the usual error shape.
    app.add_middleware(CsrfGuard, allowed_origins=settings.cors_origins)
    app.add_middleware(RequestBodyLimitMiddleware, max_body_size=MAX_BODY_BYTES)
    app.add_middleware(DeclaredLengthLimit, max_body_size=MAX_BODY_BYTES)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", CSRF_HEADER],
        allow_credentials=True,
    )
    if settings.request_log_path is not None:
        app.add_middleware(RequestLogMiddleware, path=settings.request_log_path)

    signed_in = Depends(sessions.current)
    protected = APIRouter(dependencies=[signed_in])

    def in_use() -> tuple[Dataset, SqlAgent]:
        """The active dataset, read afresh for each request, and its agent."""
        dataset = active.get()
        return dataset, pool.get(dataset)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'][1:]) or 'body'}: {error['msg']}"
            for error in exc.errors()
        )
        return _error(422, "invalid_request", problems)

    @app.exception_handler(AgentError)
    @app.exception_handler(anthropic.APIError)
    async def failed(_: Request, exc: Exception) -> JSONResponse:
        return _error(*_failure(exc))

    # A dropped connection to a model server, read part-way through a streamed reply.
    for transport_error in TRANSPORT_ERRORS:
        app.add_exception_handler(transport_error, failed)

    @app.exception_handler(NotSignedIn)
    async def not_signed_in(request: Request, _: NotSignedIn) -> JSONResponse:
        request.state.refused = "unauthenticated"
        return _error(401, "unauthenticated", "Sign in to continue.")

    @app.exception_handler(InvalidCredentials)
    async def invalid_credentials(request: Request, _: InvalidCredentials) -> JSONResponse:
        request.state.refused = "invalid_credentials"
        return _error(401, "invalid_credentials", "The email or password is not correct.")

    @app.exception_handler(NotAllowed)
    async def not_allowed(request: Request, _: NotAllowed) -> JSONResponse:
        request.state.refused = "forbidden"
        return _error(403, "forbidden", "This needs an administrator.")

    @app.exception_handler(Throttled)
    async def throttled(request: Request, exc: Throttled) -> JSONResponse:
        request.state.refused = "too_many_attempts"
        response = _error(429, "too_many_attempts", exc.message)
        response.headers["Retry-After"] = "600"
        return response

    @app.exception_handler(AccountError)
    async def account_error(_: Request, exc: AccountError) -> JSONResponse:
        return _error(ACCOUNT_ERROR_STATUS.get(exc.kind, 422), exc.kind, exc.message)

    @app.exception_handler(JobError)
    async def job_error(_: Request, exc: JobError) -> JSONResponse:
        return _error(JOB_ERROR_STATUS.get(exc.kind, 422), exc.kind, exc.message)

    @app.exception_handler(SelfChange)
    async def self_change(_: Request, exc: SelfChange) -> JSONResponse:
        return _error(409, "self_change", exc.message)

    @app.exception_handler(PasswordRejected)
    async def weak_password(_: Request, exc: PasswordRejected) -> JSONResponse:
        return _error(422, "weak_password", str(exc))

    @app.exception_handler(LimitExceeded)
    async def limited(request: Request, exc: LimitExceeded) -> JSONResponse:
        request.state.refused = exc.kind
        response = _error(429, exc.kind, exc.message)
        if exc.kind == "too_many_runs":
            response.headers["Retry-After"] = "10"
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        kind = HTTP_ERROR_KINDS.get(exc.status_code, "http_error")
        if exc.status_code == 413:
            request.state.refused = kind
            message = f"The request body is larger than {MAX_BODY_BYTES} bytes."
        else:
            message = str(exc.detail)
        return _error(exc.status_code, kind, message)

    @app.exception_handler(ModelChoiceError)
    async def model_choice(_: Request, exc: ModelChoiceError) -> JSONResponse:
        return _error(422, "model_choice", str(exc))

    @app.exception_handler(UnknownConversation)
    async def unknown_conversation(_: Request, exc: UnknownConversation) -> JSONResponse:
        return _error(404, "unknown_conversation", "This conversation was deleted or never existed. Start a new one.")

    @app.exception_handler(ConversationInOtherDataset)
    async def other_dataset(_: Request, exc: ConversationInOtherDataset) -> JSONResponse:
        found = find_dataset(exc.dataset)
        label = found.label if found else exc.dataset
        return _error(
            409,
            "inactive_dataset",
            f"This conversation uses {label}, which is not the data in use now. It is kept, and comes "
            f"back when an admin switches to {label} again.",
        )

    @app.exception_handler(DatasetError)
    async def dataset_error(_: Request, exc: DatasetError) -> JSONResponse:
        return _error(DATASET_ERROR_STATUS.get(exc.kind, 422), exc.kind, exc.message)

    @app.exception_handler(ConversationBusy)
    async def busy_conversation(_: Request, exc: ConversationBusy) -> JSONResponse:
        return _error(409, "busy", "This conversation is still answering the previous question.")

    @app.get("/api/health")
    def health() -> HealthOut:
        dataset, agent = in_use()
        try:
            tables = len(agent.db.table_names())
        except Exception:
            tables = 0
        return HealthOut(
            status="ok" if tables else "degraded",
            database=bool(tables),
            tables=tables,
            model=settings.model,
            as_of=agent.as_of,
            dataset=dataset.id,
            dataset_label=dataset.label,
        )

    @protected.get("/api/dataset")
    def dataset_in_use() -> DatasetOut:
        dataset, agent = in_use()
        return DatasetOut(
            id=dataset.id,
            label=dataset.label,
            description=dataset.description,
            examples=list(dataset.examples),
            as_of=agent.as_of,
        )

    @protected.get("/api/schema")
    def schema() -> list[TableOut]:
        return schema_payload(in_use()[1])

    @protected.get("/api/usage")
    def usage() -> UsageOut:
        return UsageOut(**limits.usage())

    @protected.get("/api/definitions")
    def definitions() -> list[DefinitionOut]:
        layer = in_use()[1].layer
        return [definition_payload(layer, name) for name in layer.definitions]

    @protected.get("/api/conversations")
    def list_conversations(
        q: str | None = Query(default=None, max_length=MAX_SEARCH_CHARS, description="Text to look for in titles and questions."),
        user: User = signed_in,
    ) -> list[ConversationOut]:
        """Your conversations on the active dataset with at least one answer, most recently used first.

        With `q`, only those whose title or any question contains it, at most 50.
        """
        dataset = active.get().id
        if q and q.strip():
            found = conversations.search(q, owner=user.id, dataset=dataset)
        else:
            found = conversations.list(owner=user.id, dataset=dataset)
        return [_conversation_out(summary) for summary in found]

    @protected.get("/api/conversations/{conversation_id}")
    def get_conversation(conversation_id: str = ConversationId, user: User = signed_in) -> ConversationDetailOut:
        stored = conversations.get(conversation_id, owner=user.id, dataset=active.get().id)
        return ConversationDetailOut(
            **_conversation_out(stored.summary).model_dump(),
            busy=stored.busy,
            history=[
                StoredTurnOut(
                    turn=turn.turn, question=turn.question, created_at=turn.created_at, answer=turn.answer, steps=turn.steps
                )
                for turn in stored.turns
                if turn.answer is not None
            ],
        )

    @protected.get(
        "/api/conversations/{conversation_id}/turns/{turn}/report",
        response_class=Response,
        responses={200: {"content": {"text/html": {}}, "description": "A self-contained HTML report, as a download."}},
    )
    def report(conversation_id: str = ConversationId, turn: int = Path(ge=1), user: User = signed_in) -> Response:
        """One stored answer as an HTML file that opens with no network."""
        stored = conversations.get(conversation_id, owner=user.id, dataset=active.get().id)
        found = next((item for item in stored.turns if item.turn == turn and item.answer is not None), None)
        if found is None:
            return _error(404, "unknown_turn", f"This conversation has no answered question {turn}.")
        answer = AnswerOut.model_validate(found.answer)
        html = render_report(
            answer,
            generated_at=datetime.now(timezone.utc),
            earlier_questions=[item.question for item in stored.turns if item.turn < turn],
            # The report shows what the screen shows: this person's choice, or their role's default.
            show_caveats=user.show_caveats,
        )
        return Response(
            content=html,
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{report_filename(answer)}"',
                "Content-Security-Policy": CONTENT_SECURITY_POLICY,
                "X-Content-Type-Options": "nosniff",
            },
        )

    @protected.patch("/api/conversations/{conversation_id}")
    def update_conversation(
        request: UpdateConversationRequest, conversation_id: str = ConversationId, user: User = signed_in
    ) -> ConversationOut:
        """Rename, pin or unpin. Neither counts as using the conversation."""
        summary = None
        dataset = active.get().id
        if request.title is not None:
            summary = conversations.rename(conversation_id, request.title, owner=user.id, dataset=dataset)
        if request.pinned is not None:
            summary = conversations.pin(conversation_id, request.pinned, owner=user.id, dataset=dataset)
        return _conversation_out(summary)

    @protected.delete("/api/conversations/{conversation_id}", status_code=204)
    def delete_conversation(conversation_id: str = ConversationId, user: User = signed_in) -> Response:
        conversations.delete(conversation_id, owner=user.id, dataset=active.get().id)
        return Response(status_code=204)

    @protected.get("/api/models")
    def models(user: User = signed_in) -> ModelsOut:
        """The models you may pick, in the order to offer them, and where a new chat starts."""
        default_model, default_effort = _defaults(settings, user, held)
        return ModelsOut(
            default_model=default_model,
            default_effort=default_effort,
            models=[
                ModelOut(
                    id=option.id,
                    label=option.label,
                    description=option.description,
                    input_price=option.input_price,
                    output_price=option.output_price,
                    efforts=list(option.efforts),
                    default_effort=settings.effort if option.id == settings.model else option.default_effort,
                    evaluated=option.evaluated,
                    self_hosted=option.self_hosted,
                )
                for option in available_models(
                    admin=user.is_admin,
                    local_enabled=settings.local_models_enabled,
                    local_held=held() if settings.local_models_enabled else None,
                )
            ],
        )

    @protected.post("/api/conversations/{conversation_id}/stop", status_code=202)
    def stop_question(conversation_id: str = ConversationId, user: User = signed_in) -> dict:
        """Stop the question this conversation is answering. Nothing is saved for it."""
        conversations.get(conversation_id, owner=user.id, dataset=active.get().id)  # someone else's is unknown here
        claim = running.get(conversation_id)
        if claim is None:
            return _error(409, "not_running", "This conversation is not answering a question.")
        claim.stop.set()
        return {"stopping": True}

    @protected.post("/api/ask")
    async def ask(request: AskRequest, user: User = signed_in) -> AnswerOut:
        choice = _choose(settings, request, user, held)
        dataset, agent = in_use()
        claim = _claim(conversations, limits, usage_store, settings, request.conversation_id, user, dataset.id, choice)
        running[claim.conversation_id] = claim
        try:
            return await _run(agent, conversations, limits, usage_store, claim, request.question, choice=choice)
        finally:
            running.pop(claim.conversation_id, None)

    @protected.post(
        "/api/ask/stream",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}, "description": STREAM_DESCRIPTION}},
    )
    async def ask_stream(request: AskRequest, user: User = signed_in) -> StreamingResponse:
        # Claim the conversation and start the run before the stream starts, so an unknown
        # or busy conversation is an ordinary error response, and a reader that never
        # arrives cannot leave the conversation claimed. The model choice is checked first.
        # The run keeps the agent of the dataset it claimed the conversation on.
        choice = _choose(settings, request, user, held)
        dataset, agent = in_use()
        claim = _claim(conversations, limits, usage_store, settings, request.conversation_id, user, dataset.id, choice)
        running[claim.conversation_id] = claim
        events = _start(agent, conversations, limits, usage_store, claim, request.question, background, choice, running)
        return StreamingResponse(
            _relay(events, claim.conversation_id, claim.turn, claim.dataset),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    app.include_router(protected)
    app.include_router(
        account_router(
            accounts=accounts,
            sessions=sessions,
            settings=settings,
            google=google,
            token_exchange=token_exchange,
            throttle=throttle or SignInThrottle(),
            limits=limits,
            usage=usage_store,
            conversations=conversations,
            mailer=mailer,
            local_held=held,
            email_throttle=email_throttle
            or SignInThrottle(
                per_address=10,
                per_email=3,
                message="Too many emails asked for. Wait a few minutes, and check your spam folder.",
            ),
        )
    )
    app.include_router(
        admin_router(
            agents=pool,
            active=active,
            accounts=accounts,
            conversations=conversations,
            limits=limits,
            usage=usage_store,
            sessions=sessions,
            jobs=jobs,
            google_enabled=google is not None,
            email_enabled=mailer is not None,
        )
    )
    app.state.accounts = accounts
    app.state.conversations = conversations
    app.state.usage = usage_store
    app.state.jobs = jobs
    app.state.active_dataset = active
    app.state.agents = pool
    return app


def _dataset_of(agent: SqlAgent) -> Dataset:
    """The agent's dataset. One from before datasets, such as a test's stand-in, answers from Synthea."""
    return getattr(agent, "dataset", None) or SYNTHEA


class Agents:
    """One agent per dataset, built the first time its dataset is used.

    Building an agent opens its database to find the as-of date, so a dataset whose database
    is missing fails here, naming the database it looked for.
    """

    def __init__(self, settings: Settings, given: Mapping[str, SqlAgent] | None = None) -> None:
        self.settings = settings
        self._agents: dict[str, SqlAgent] = dict(given or {})
        self._lock = threading.Lock()

    def get(self, dataset: Dataset) -> SqlAgent:
        with self._lock:
            agent = self._agents.get(dataset.id)
            if agent is None:
                agent = self._agents[dataset.id] = SqlAgent(self.settings, dataset=dataset)
            return agent


class DeclaredLengthLimit:
    """Refuse a request whose Content-Length is over the limit, before reading any of it."""

    def __init__(self, app: ASGIApp, max_body_size: int) -> None:
        self.app = app
        self.max_body_size = max_body_size

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            declared = Headers(scope=scope).get("content-length", "")
            if declared.isdigit() and int(declared) > self.max_body_size:
                scope.setdefault("state", {})["refused"] = HTTP_ERROR_KINDS[413]
                response = _error(413, HTTP_ERROR_KINDS[413], f"The request body is larger than {self.max_body_size} bytes.")
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


@dataclass(frozen=True)
class _Choice:
    """The model and effort one question runs with, already checked against the catalog."""

    model: str
    effort: str


def _held_if_local(settings: Settings, model_id: str | None, held: Callable[[], frozenset[str]]) -> frozenset[str] | None:
    """What the model server holds, asked only when the model named is a self-hosted one."""
    option = find_model(model_id) if model_id else None
    if option is None or not option.self_hosted or not settings.local_models_enabled:
        return None
    return held()


def _defaults(settings: Settings, user: User, held: Callable[[], frozenset[str]]) -> tuple[str, str]:
    """Where a new chat starts: the person's own default if it is still offered to them."""
    if user.default_model:
        try:
            option, effort = resolve_choice(
                user.default_model,
                user.default_effort,
                default_model=settings.model,
                default_effort=settings.effort,
                admin=user.is_admin,
                local_enabled=settings.local_models_enabled,
                local_held=_held_if_local(settings, user.default_model, held),
            )
            return option.id, effort
        except ModelChoiceError:
            pass  # a model since withdrawn, one only admins may pick, or one the server lacks
    return settings.model, settings.effort


def _choose(settings: Settings, request: AskRequest, user: User, held: Callable[[], frozenset[str]]) -> _Choice:
    """Check the model and effort asked for. Admin-only models are refused to everyone else,
    and a self-hosted model the server does not hold now is refused to everyone."""
    default_model, default_effort = _defaults(settings, user, held)
    option, effort = resolve_choice(
        request.model,
        request.effort,
        default_model=default_model,
        default_effort=default_effort,
        admin=user.is_admin,
        local_enabled=settings.local_models_enabled,
        local_held=_held_if_local(settings, request.model or default_model, held),
    )
    return _Choice(option.id, effort)


@dataclass(frozen=True)
class _Claim:
    """A conversation claimed for one question, and the budget reserved for it."""

    conversation_id: str
    history: tuple[Turn, ...]
    turn: int
    reservation: Reservation
    user_id: str | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    """Set when the person presses Stop; the agent ends at its next step."""
    dataset: str = SYNTHEA.id
    """The dataset the conversation belongs to, and the run answers from."""
    limit: UsageLimit | None = None
    """The usage limit the person was held to when the question started."""
    max_tokens: int | None = None
    """The output limit for each model call, lowered to what the person's limit has left."""


def _claim(
    conversations: ConversationStore,
    limits: SpendingLimits,
    usage: UsageStore,
    settings: Settings,
    conversation_id: str | None,
    user: User,
    dataset: str,
    choice: _Choice,
) -> _Claim:
    """Claim the conversation, then the budget, releasing the conversation if that fails.

    The person's own limit is checked against what they have spent this period, which is
    read from the stored usage, and what their questions still running are held to. A
    question is held to the service's reserve of tokens, or what that many input tokens cost
    on the model chosen, so a limit in dollars has more room for a cheaper model.
    """
    conversation_id, history, turn = conversations.begin(conversation_id, owner=user.id, dataset=dataset)
    hold_usd = call_cost(choice.model, limits.reserve_tokens, 0)
    granted: dict = {}

    def check_user(held_tokens: int, held_usd: float) -> None:
        standing = standing_for(
            usage,
            user.limit,
            user.id,
            fallback_daily_tokens=settings.user_daily_token_budget,
            held=(held_tokens, held_usd),
        )
        limit = standing.limit
        hold = hold_usd if limit.unit == "usd" else limits.reserve_tokens
        reason = refusal(standing, hold=hold)
        if reason is not None:
            raise LimitExceeded("user_budget", reason)
        # What is left for this question once every other one has its hold.
        room = limit.amount - (standing.used - hold)
        cap = _output_cap(limit, room, choice.model, settings.max_tokens)
        if cap < min(MIN_OUTPUT_TOKENS, settings.max_tokens):
            raise LimitExceeded(
                "user_budget",
                f"What is left of your limit of {limit.describe()} is too little for an answer on this model. "
                f"It resets on {describe_reset(standing.resets_at)}.",
            )
        granted.update(limit=limit, max_tokens=cap)

    try:
        reservation = limits.reserve(
            conversation_id,
            already_spent=conversations.tokens_spent(conversation_id),
            user_id=user.id,
            hold_usd=hold_usd,
            check_user=check_user,
        )
    except BaseException:
        conversations.finish(conversation_id, None)
        raise
    return _Claim(
        conversation_id,
        history,
        turn,
        reservation,
        user.id,
        dataset=dataset,
        limit=granted.get("limit"),
        max_tokens=granted.get("max_tokens"),
    )


def _output_cap(limit: UsageLimit, room: float, model: str, ceiling: int) -> int:
    """The most output tokens one model call may be given: the usual ceiling, or what `room`
    buys if that is less. A model with no price is not capped by a limit in dollars."""
    if limit.unit == "tokens":
        return int(min(ceiling, max(0.0, room)))
    option = find_model(model)
    if option is None or option.output_price <= 0:
        return ceiling
    return int(min(ceiling, max(0.0, room) / option.output_price * 1_000_000))


STREAM_DESCRIPTION = """Server-sent events, read with fetch because the request is a POST.

- `conversation`: `{conversation_id, turn, dataset}`, sent first.
- `step`: one thing the agent did, sent when it starts and again when it changes, whole
  each time and with the same `id`, so a reader replaces what it had. `kind` is turn (a
  model call and what it asked for), reasoning (a summary of the model's thinking, its own
  account and unchecked), note (what it wrote beside its tool calls), sql, analysis,
  describe_table or lookup_definition. A tool's step carries `tool`, `input`, `status`
  (running, ok or error) and, for SQL, the statement, the row count, the time taken and
  the first rows as `preview`, or the `error` and how many attempts had failed (`retry`).
- `answer_delta`: `{headline, findings}`, the whole answer text written so far, sent as it
  grows. It is a draft: unchecked, and without citations, definitions or dates.
- `answer`: the same body `/api/ask` returns, which replaces any draft. The stream then ends.
- `error`: `{error, message, status}`. The stream then ends.
"""


async def _run(
    agent: SqlAgent,
    conversations: ConversationStore,
    limits: SpendingLimits,
    usage: UsageStore,
    claim: _Claim,
    question: str,
    on_step: Callable[[dict], None] | None = None,
    on_draft: Callable[[Draft], None] | None = None,
    *,
    choice: _Choice,
) -> AnswerOut:
    """Answer one claimed question, then store it, release its conversation and settle its budget.

    Each model call is written to the person's usage as it finishes, so a question that
    fails or is stopped has still recorded what it spent.
    """
    result = answer = None
    outcome = "failed"
    steps: list[dict] = []
    places: dict[int, int] = {}
    recorded = 0

    def record_call(call: ModelCall) -> None:
        nonlocal recorded
        usage.record(
            user_id=claim.user_id,
            conversation_id=claim.conversation_id,
            turn=claim.turn,
            dataset=claim.dataset,
            model=call.model,
            call_index=call.index,
            input_tokens=call.input_tokens,
            output_tokens=call.output_tokens,
            cache_read_tokens=call.cache_read_tokens,
            cache_write_tokens=call.cache_write_tokens,
            cost_usd=call_cost(
                call.model,
                call.input_tokens,
                call.output_tokens,
                cache_read_tokens=call.cache_read_tokens,
                cache_write_tokens=call.cache_write_tokens,
            ),
        )
        recorded += 1

    def over_limit() -> str | None:
        # Asked between model calls. What the person has really spent decides, not what is held.
        limit = claim.limit
        if limit is None:
            return None
        now = usage.now()
        spent = usage.spent(claim.user_id, since=period_start(limit.period, now))
        if spent.in_unit(limit.unit) < limit.amount:
            return None
        return (
            f"This question was stopped because it reached your limit of {limit.describe()}. "
            f"It resets on {describe_reset(period_end(limit.period, now))}. Nothing was saved for it."
        )

    def record_step(step: dict) -> None:
        # A step is reported again when it changes, and the latest report replaces the last.
        step_id = step.get("id")
        if step_id is not None and step_id in places:
            steps[places[step_id]] = step
        else:
            if step_id is not None:
                places[step_id] = len(steps)
            steps.append(step)
        if on_step is not None:
            on_step(step)

    try:
        result = await anyio.to_thread.run_sync(
            _answer_and_log,
            agent,
            question,
            claim.history,
            claim.conversation_id,
            record_step,
            on_draft,
            choice,
            claim.user_id,
            claim.stop.is_set,
            record_call,
            over_limit,
            claim.max_tokens,
        )
        answer = answer_payload(result, agent.layer, conversation_id=claim.conversation_id, turn=claim.turn)
        outcome = "answered"
        return answer
    except (AgentStopped, AgentOverLimit):
        outcome = "stopped"
        raise
    finally:
        if result is not None and not recorded and result.input_tokens + result.output_tokens > 0:
            # An agent that does not report its calls one by one: the question is one event.
            usage.record(
                user_id=claim.user_id,
                conversation_id=claim.conversation_id,
                turn=claim.turn,
                dataset=claim.dataset,
                model=result.model,
                call_index=WHOLE_QUESTION,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cost_usd=call_cost(result.model, result.input_tokens, result.output_tokens),
            )
        usage.close_question(claim.conversation_id, claim.turn, outcome)
        if answer is None:
            conversations.finish(claim.conversation_id, None)
        else:
            conversations.finish(
                claim.conversation_id,
                result.as_turn(),
                answer=_stored_answer(answer, keep_rows=agent.settings.store_result_rows),
                steps=_stored_steps(steps, keep_rows=agent.settings.store_result_rows),
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                model=result.model,
                effort=result.effort,
            )
        limits.settle(claim.reservation, result.input_tokens + result.output_tokens if result else None)


def _conversation_out(summary: ConversationSummary) -> ConversationOut:
    return ConversationOut(
        id=summary.id,
        title=summary.title,
        created_at=summary.created_at,
        updated_at=summary.updated_at,
        turns=summary.turn_count,
        pinned_at=summary.pinned_at,
        last_model=summary.last_model,
        last_effort=summary.last_effort,
        dataset=summary.dataset,
    )


def _stored_answer(answer: AnswerOut, *, keep_rows: bool) -> dict:
    """The answer as it is kept with its conversation, with or without the rows behind it."""
    stored = answer.model_dump(mode="json")
    if not keep_rows:
        for query in stored["queries"]:
            query["rows"] = []
    return stored


def _stored_steps(steps: list[dict], *, keep_rows: bool) -> list[dict]:
    """The steps as they are kept, each checked against StepOut, with or without their first rows."""
    stored = [StepOut.model_validate(step).model_dump(mode="json") for step in steps]
    if not keep_rows:
        for step in stored:
            step.pop("preview", None)
    return stored


def _answer_and_log(
    agent: SqlAgent,
    question: str,
    history: tuple[Turn, ...],
    conversation_id: str,
    on_step: Callable[[dict], None] | None,
    on_draft: Callable[[Draft], None] | None,
    choice: _Choice,
    user_id: str | None = None,
    should_stop: Callable[[], bool] | None = None,
    on_usage: Callable[[ModelCall], None] | None = None,
    over_limit: Callable[[], str | None] | None = None,
    max_tokens: int | None = None,
) -> AgentResult:
    result = agent.answer(
        question,
        history=history,
        on_step=on_step,
        on_draft=on_draft,
        model=choice.model,
        effort=choice.effort,
        should_stop=should_stop,
        on_usage=on_usage,
        over_limit=over_limit,
        max_tokens=max_tokens,
    )
    if agent.settings.log_path is not None:
        log_run(result, agent.settings.log_path, conversation_id=conversation_id, user_id=user_id)
    return result


def _start(
    agent: SqlAgent,
    conversations: ConversationStore,
    limits: SpendingLimits,
    usage: UsageStore,
    claim: _Claim,
    question: str,
    background: set[asyncio.Task],
    choice: _Choice,
    running: dict[str, "_Claim"] | None = None,
) -> asyncio.Queue[tuple[str, dict]]:
    """Run the question as its own task, returning the queue its events arrive on.

    The run is not tied to the connection. If the reader goes away, the question is still
    answered, logged and added to the conversation, so a reconnecting interface finds the
    conversation free and up to date.
    """
    loop = asyncio.get_running_loop()
    events: asyncio.Queue[tuple[str, dict]] = asyncio.Queue()

    def send(event: str, data: dict) -> None:
        # Called from the worker thread, so the event is handed to the event loop.
        try:
            loop.call_soon_threadsafe(events.put_nowait, (event, data))
        except RuntimeError:
            pass  # the event loop has closed, so nobody is listening

    def on_step(step: dict) -> None:
        send("step", StepOut.model_validate(step).model_dump(mode="json"))

    def on_draft(draft: Draft) -> None:
        send("answer_delta", {"headline": draft.headline, "findings": list(draft.findings)})

    async def run() -> None:
        try:
            answer = await _run(agent, conversations, limits, usage, claim, question, on_step, on_draft, choice=choice)
            events.put_nowait(("answer", answer.model_dump(mode="json")))
        except (AgentError, anthropic.APIError, *TRANSPORT_ERRORS) as exc:
            status, kind, message = _failure(exc)
            events.put_nowait(("error", {"error": kind, "message": message, "status": status}))
        except Exception:
            logger.exception("Streaming question failed")
            events.put_nowait(("error", {"error": "internal", "message": "The service failed unexpectedly.", "status": 500}))
        finally:
            if running is not None:
                running.pop(claim.conversation_id, None)

    task = asyncio.create_task(run())
    background.add(task)
    task.add_done_callback(background.discard)
    return events


async def _relay(
    events: asyncio.Queue[tuple[str, dict]], conversation_id: str, turn: int, dataset: str = SYNTHEA.id
) -> AsyncIterator[str]:
    """Server-sent events for one run, ending with its answer or its error."""
    yield _sse("conversation", {"conversation_id": conversation_id, "turn": turn, "dataset": dataset})
    while True:
        event, data = await events.get()
        yield _sse(event, data)
        if event in ("answer", "error"):
            return


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _failure(exc: Exception) -> tuple[int, str, str]:
    """The status, kind and message for a failure of the agent or of the model provider."""
    kind, message = describe_failure(exc) or ("api", "The model's server returned an unexpected response.")
    return FAILURE_STATUS[kind], kind, message


def _error(status: int, kind: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content=ErrorOut(error=kind, message=message).model_dump())


def schema_payload(agent: SqlAgent) -> list[TableOut]:
    """The documented catalog. Blocked columns are dropped even if someone documents one."""
    tables = []
    for doc in agent.layer.tables.values():
        blocked = agent.db.blocked_columns_for(doc.name)
        tables.append(
            TableOut(
                name=doc.name,
                grain=doc.grain,
                description=doc.description,
                primary_key=doc.primary_key,
                columns=[
                    ColumnOut(name=name, description=text)
                    for name, text in doc.columns.items()
                    if name.lower() not in blocked
                ],
                enums={column: list(values) for column, values in doc.enums.items() if column.lower() not in blocked},
                notes=list(doc.notes),
            )
        )
    return tables
