import dataclasses
from datetime import date

import pytest

from sql_agent.config import load_settings
from sql_agent.datasets import DATASET_IDS, DATASETS, DEFAULT_DATASET, SYNTHEA, UnknownDataset, find_dataset, get_dataset
from sql_agent.db import BLOCKED_COLUMNS, ReadOnlyDatabase
from sql_agent.semantic import load_dataset_layer, resolve_as_of_date


def test_every_dataset_has_a_unique_id_and_the_default_is_synthea():
    assert len(set(DATASET_IDS)) == len(DATASETS)
    assert DEFAULT_DATASET == "synthea"
    assert get_dataset("synthea") is SYNTHEA
    assert find_dataset("nowhere") is None
    with pytest.raises(UnknownDataset):
        get_dataset("nowhere")


@pytest.mark.parametrize("dataset", DATASETS, ids=DATASET_IDS)
def test_every_dataset_has_its_files_and_examples(dataset):
    assert dataset.catalog_path.is_file()
    assert dataset.definitions_path.is_file()
    assert dataset.questions_path.is_file()
    assert dataset.label and dataset.description and dataset.examples
    assert dataset.latest_date_sql.lstrip().upper().startswith("SELECT")


@pytest.mark.parametrize("dataset", DATASETS, ids=DATASET_IDS)
def test_every_dataset_names_settings_that_exist(dataset):
    settings = load_settings({})
    assert dataset.db_path(settings).name.endswith(".db")
    assert dataset.source_dir(settings).is_dir()
    assert dataset.as_of(settings) == "latest"


@pytest.mark.parametrize("dataset", DATASETS, ids=DATASET_IDS)
def test_every_layer_loads_and_documents_no_blocked_column(dataset):
    layer = load_dataset_layer(dataset)
    assert layer.tables and layer.definitions
    for name, table in layer.tables.items():
        leaked = {column.lower() for column in table.columns} & dataset.blocked_columns.get(name, frozenset())
        assert not leaked, f"{dataset.id}: {name} documents blocked columns {leaked}"


def test_synthea_keeps_what_it_had_before_datasets(sample_db_path):
    settings = dataclasses.replace(load_settings({}), db_path=sample_db_path)
    db = ReadOnlyDatabase.for_dataset(SYNTHEA, settings)
    assert db.db_path == sample_db_path
    assert db.blocked_columns == BLOCKED_COLUMNS
    assert ReadOnlyDatabase.from_settings(settings).blocked_columns == db.blocked_columns
    assert resolve_as_of_date(settings, db, SYNTHEA) == date(2026, 3, 1)
    pinned = dataclasses.replace(settings, as_of="2026-01-31")
    assert resolve_as_of_date(pinned, db, SYNTHEA) == date(2026, 1, 31)
