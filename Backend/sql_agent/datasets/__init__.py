"""The datasets the agent answers questions about, and which one the service is using.

Each dataset is an entry in code, as each model is in models.py. A dataset needs a loader, a
semantic layer, checks and golden answers, none of which could be typed into a form, so adding
one means adding a module here, its folders under semantic/ and evals/, and its loader.

The service answers from one dataset at a time. An admin chooses it, and the choice is kept in
the application database, so it survives a restart (see ActiveDataset).
"""

from __future__ import annotations

from ..appdb import AppDatabase
from .base import Dataset
from .synthea import SYNTHEA
from .um import UM

DATASETS: tuple[Dataset, ...] = (SYNTHEA, UM)
DATASET_IDS: tuple[str, ...] = tuple(dataset.id for dataset in DATASETS)
DEFAULT_DATASET = SYNTHEA.id


class UnknownDataset(KeyError):
    """No dataset has this id."""


def find_dataset(dataset_id: str | None) -> Dataset | None:
    return next((dataset for dataset in DATASETS if dataset.id == dataset_id), None)


def get_dataset(dataset_id: str) -> Dataset:
    dataset = find_dataset(dataset_id)
    if dataset is None:
        raise UnknownDataset(dataset_id)
    return dataset



class ActiveDataset:
    """The dataset the service answers from, kept in app_settings under `active_dataset`."""

    KEY = "active_dataset"

    def __init__(self, database: AppDatabase, default: str = DEFAULT_DATASET) -> None:
        self.database = database
        self.default = get_dataset(default)

    def get(self) -> Dataset:
        """The admin's choice, or the default if none was made or the dataset is no longer offered."""
        with self.database.lock:
            row = self.database.connection.execute(
                "SELECT value FROM app_settings WHERE key = ?", (self.KEY,)
            ).fetchone()
        return (find_dataset(row["value"]) if row else None) or self.default

    def set(self, dataset_id: str) -> Dataset:
        dataset = get_dataset(dataset_id)
        with self.database.lock:
            self.database.connection.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?)"
                " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (self.KEY, dataset.id),
            )
        return dataset
