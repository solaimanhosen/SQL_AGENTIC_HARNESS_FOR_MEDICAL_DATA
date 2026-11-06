"""The datasets the agent answers questions about.

Each dataset is an entry in code, as each model is in models.py. A dataset needs a loader, a
semantic layer, checks and golden answers, none of which could be typed into a form, so adding
one means adding a module here, its folders under semantic/ and evals/, and its loader.
"""

from __future__ import annotations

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

