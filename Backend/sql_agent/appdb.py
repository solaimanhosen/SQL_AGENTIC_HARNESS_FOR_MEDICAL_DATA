"""The service's own SQLite database: conversations, users, sign-in sessions and settings.

It is never the patient database, which is read-only and replaced whenever the loader runs.
One file keeps the stores together, so a conversation's owner is a user in the same file.
With no path it is in memory, which is what the tests use and what
`SQL_AGENT_CONVERSATIONS_PATH=off` selects.

The file records its schema version. Opening a file from an earlier version upgrades it in
place, one transaction per step; a file from a newer version is refused untouched.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

from .models import call_cost

# The schema as v3.0.0 created it. A file it wrote has user_version 0; this is version 1.
SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    owner TEXT,
    title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    turn_count INTEGER NOT NULL DEFAULT 0,
    tokens_spent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS turns (
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    turn INTEGER NOT NULL,
    question TEXT NOT NULL,
    answer_json TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    context_answer TEXT NOT NULL,
    context_sql_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (conversation_id, turn)
);
CREATE INDEX IF NOT EXISTS conversations_by_use ON conversations(updated_at);
"""

def _add_usage(db: sqlite3.Connection) -> None:
    """9: what each person spends, one row per model call, and the limit they are held to.

    Usage rows name their conversation but are not tied to it, so deleting a conversation
    does not erase what it cost. A limit of NULL means the person follows the default.

    Every answer already stored becomes one row for its whole question, priced at the price
    table as it stands when the file is upgraded, so nobody's period starts again from
    nothing. An answer whose model is no longer in the table is counted at no cost.
    """
    db.execute(
        """
        CREATE TABLE usage_events (
            id INTEGER PRIMARY KEY,
            created_at TEXT NOT NULL,
            user_id TEXT,
            conversation_id TEXT,
            turn INTEGER,
            dataset TEXT,
            model TEXT NOT NULL,
            call_index INTEGER NOT NULL DEFAULT 0,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            cache_read_tokens INTEGER NOT NULL DEFAULT 0,
            cache_write_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL NOT NULL DEFAULT 0,
            outcome TEXT NOT NULL DEFAULT 'running'
                CHECK (outcome IN ('running', 'answered', 'failed', 'stopped'))
        )
        """
    )
    db.execute("CREATE INDEX usage_events_by_user ON usage_events(user_id, created_at)")
    db.execute("CREATE INDEX usage_events_by_question ON usage_events(conversation_id, turn)")
    db.execute("ALTER TABLE users ADD COLUMN limit_unit TEXT CHECK (limit_unit IN ('usd', 'tokens'))")
    db.execute("ALTER TABLE users ADD COLUMN limit_amount REAL")
    db.execute("ALTER TABLE users ADD COLUMN limit_period TEXT CHECK (limit_period IN ('day', 'week', 'month'))")
    stored = db.execute(
        "SELECT t.created_at, c.owner, t.conversation_id, t.turn, c.dataset,"
        " COALESCE(json_extract(t.answer_json, '$.model'), 'unknown') AS model, t.input_tokens, t.output_tokens"
        " FROM turns t JOIN conversations c ON c.id = t.conversation_id ORDER BY t.created_at"
    ).fetchall()
    db.executemany(
        "INSERT INTO usage_events (created_at, user_id, conversation_id, turn, dataset, model, call_index,"
        " input_tokens, output_tokens, cost_usd, outcome) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, 'answered')",
        [(*row, call_cost(row[5], row[6], row[7])) for row in stored],
    )


# Each entry takes the schema one version further: the first gives version 2. They only
# ever add, so a file written by any earlier version upgrades in place when it is opened.
# An entry is SQL, or a function given the connection when a step needs more than SQL.
# Never edit one that has shipped; add a new one.
MIGRATIONS: tuple[str | Callable[[sqlite3.Connection], None], ...] = (
    # 2: pinning. NULL means not pinned; otherwise when it was pinned, newest pin first.
    "ALTER TABLE conversations ADD COLUMN pinned_at TEXT;",
    # 3: the model and effort of the latest answer, so reopening restores the picker.
    "ALTER TABLE conversations ADD COLUMN last_model TEXT;"
    " ALTER TABLE conversations ADD COLUMN last_effort TEXT;",
    # 4: accounts. A conversation's owner is a user id; conversations from before accounts
    # have none, and are seen by nobody until an admin claims them.
    """
    CREATE TABLE users (
        id TEXT PRIMARY KEY,
        email TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
        password_hash TEXT,
        google_sub TEXT UNIQUE,
        email_verified INTEGER NOT NULL DEFAULT 0,
        disabled INTEGER NOT NULL DEFAULT 0,
        default_model TEXT,
        default_effort TEXT,
        created_at TEXT NOT NULL,
        last_seen_at TEXT
    );
    CREATE TABLE sessions (
        id TEXT PRIMARY KEY,
        token_hash TEXT NOT NULL UNIQUE,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        last_used_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        user_agent TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX sessions_by_user ON sessions(user_id);
    CREATE TABLE oauth_states (
        state_hash TEXT PRIMARY KEY,
        nonce TEXT NOT NULL,
        code_verifier TEXT NOT NULL,
        next_path TEXT NOT NULL,
        link_user_id TEXT,
        created_at TEXT NOT NULL
    );
    CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE INDEX conversations_by_owner ON conversations(owner, updated_at);
    """,
    # 5: the checks an admin ran from the console, with their output and verdict.
    """
    CREATE TABLE check_runs (
        id TEXT PRIMARY KEY,
        job TEXT NOT NULL,
        status TEXT NOT NULL,
        started_by TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        exit_code INTEGER,
        choices_json TEXT NOT NULL DEFAULT '{}',
        summary_json TEXT NOT NULL DEFAULT '{}',
        output TEXT NOT NULL DEFAULT '',
        truncated INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX check_runs_by_job ON check_runs(job, started_at);
    """,
    # 6: links sent by email, to reset a password or confirm an address. Only the hash is kept,
    # and a row is removed when its link is used or replaced.
    """
    CREATE TABLE email_tokens (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        purpose TEXT NOT NULL CHECK (purpose IN ('reset', 'verify')),
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    CREATE INDEX email_tokens_by_user ON email_tokens(user_id, purpose);
    """,
    # 7: datasets. A conversation belongs to the dataset it was started on and is listed only
    # while an admin has that dataset active. Every conversation from before is Synthea's.
    """
    ALTER TABLE conversations ADD COLUMN dataset TEXT NOT NULL DEFAULT 'synthea';
    CREATE INDEX conversations_by_owner_dataset ON conversations(owner, dataset, updated_at);
    """,
    # 8: whether a person is shown an answer's assumptions and caveats, and with them the
    # definitions it used and its SQL panel. NULL means they have
    # not chosen, so their role decides: shown to an admin, not to a user. 1 and 0 are their
    # own choice, which a later change of role leaves alone.
    "ALTER TABLE users ADD COLUMN show_caveats INTEGER;",
    _add_usage,
)
SCHEMA_VERSION = 1 + len(MIGRATIONS)


class NewerSchema(RuntimeError):
    """The file was written by a newer version of this program, which this one must not alter."""


class AppDatabase:
    """One connection, used only while `lock` is held, so any thread may call in."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.lock = threading.Lock()
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path or ":memory:", check_same_thread=False, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        if path is not None:
            self.connection.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def _migrate(self) -> None:
        """Create the tables, or bring a file from an earlier version up to date."""
        db = self.connection
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise NewerSchema(
                f"{self.path} is at schema version {version}, newer than this program's"
                f" {SCHEMA_VERSION}. Use the newer program, or another conversations file."
            )
        db.executescript(SCHEMA)
        for number, script in enumerate(MIGRATIONS, start=2):
            if max(version, 1) < number:
                # One transaction per step, so a failed step leaves the file at the last good one.
                try:
                    if callable(script):
                        db.execute("BEGIN")
                        script(db)
                        db.execute(f"PRAGMA user_version = {number}")
                        db.execute("COMMIT")
                    else:
                        db.executescript(f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;")
                except BaseException:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise

    def schema_version(self) -> int:
        with self.lock:
            return self.connection.execute("PRAGMA user_version").fetchone()[0]

    def close(self) -> None:
        with self.lock:
            self.connection.close()
