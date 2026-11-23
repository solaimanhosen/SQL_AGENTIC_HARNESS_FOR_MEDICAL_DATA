"""What every dataset declares. The registry of them is in __init__.py."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..config import Settings

PACKAGE_DIR = Path(__file__).resolve().parent.parent
SEMANTIC_DIR = PACKAGE_DIR / "semantic"
EVALS_DIR = PACKAGE_DIR.parent / "evals"


@dataclass(frozen=True)
class Dataset:
    id: str
    """A short name used in settings, addresses and the conversations file. Never rename one that has shipped."""
    label: str
    """What people see, such as "Synthea patient records"."""
    description: str
    db_setting: str
    """The Settings field holding the path of its database file."""
    source_setting: str
    """The Settings field holding the folder the loader reads."""
    blocked_columns: Mapping[str, frozenset[str]]
    """Columns the agent may never read, by table. The authorizer in db.py enforces them."""
    latest_date_sql: str
    """A SELECT returning the latest date in the data, which is the as-of date unless a setting pins it."""
    examples: tuple[str, ...]
    """Questions the chat page offers before the first one is asked."""
    as_of_setting: str | None = None
    """The Settings field that may pin the as-of date, or None to always use the latest date in the data."""

    @property
    def semantic_dir(self) -> Path:
        return SEMANTIC_DIR / self.id

    @property
    def catalog_path(self) -> Path:
        return self.semantic_dir / "schema_catalog.yaml"

    @property
    def definitions_path(self) -> Path:
        return self.semantic_dir / "definitions.yaml"

    @property
    def guidance_path(self) -> Path:
        """Who the agent is for this data, and the rules that are this data's own."""
        return self.semantic_dir / "guidance.md"

    def guidance(self) -> str:
        return self.guidance_path.read_text(encoding="utf-8").strip()

    @property
    def questions_path(self) -> Path:
        """The evaluation set, with hand-verified answers."""
        return EVALS_DIR / self.id / "questions.yaml"

    def db_path(self, settings: Settings) -> Path:
        return getattr(settings, self.db_setting)

    def source_dir(self, settings: Settings) -> Path:
        return getattr(settings, self.source_setting)

    def as_of(self, settings: Settings) -> str:
        """latest, today or a YYYY-MM-DD date, as in Documents/decisions/0002."""
        return getattr(settings, self.as_of_setting) if self.as_of_setting else "latest"
