"""Synthea's synthetic patient records, the dataset the agent was built on."""

from __future__ import annotations

from .base import Dataset

# Direct identity columns: names, the street address, exact coordinates and identifiers such
# as the social security number. The data is synthetic, but the agent should never have a path
# to columns like these. Coarse geography such as city, state, county and postal code stays
# available, because analysts group by it and it does not identify a person on its own.
BLOCKED_COLUMNS: dict[str, frozenset[str]] = {
    "patients": frozenset(
        {
            "ssn", "drivers", "passport", "prefix", "first", "middle",
            "last", "suffix", "maiden", "address", "lat", "lon", "birthplace",
        }
    ),
}

SYNTHEA = Dataset(
    id="synthea",
    label="Synthea patient records",
    description=(
        "Synthetic clinical records for 108 patients: visits, conditions, medications, lab results, "
        "procedures and costs, up to 16 August 2026."
    ),
    db_setting="db_path",
    source_setting="csv_dir",
    as_of_setting="as_of",
    blocked_columns=BLOCKED_COLUMNS,
    latest_date_sql="SELECT date(MAX(start)) FROM encounters",
    examples=(
        "How many patients have diabetes?",
        "How many diabetic patients had an emergency visit in the last 12 months?",
        "Which age band has the most hospital visits?",
    ),
)
