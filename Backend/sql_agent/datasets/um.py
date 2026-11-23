"""Telligen's synthetic Utilization Management (UM) data for the first quarter of 2024.

The package in data/um/ is loaded as delivered. Rerunning Telligen's generator would change its
dates, because it stamps each row with the time it ran.
"""

from __future__ import annotations

from .base import Dataset

# The delivered files and the table each one becomes, in the order they are loaded. The list is
# explicit, so a renamed or missing file fails the load instead of quietly dropping a table.
SOURCES: tuple[tuple[str, str], ...] = (
    ("SYNTHETIC_Inpatient_Services_Q1_2024.xlsx", "inpatient_services"),
    ("SYNTHETIC_Inpatient_Avoided_Days_Q1_2024.xlsx", "inpatient_avoided_days"),
    ("SYNTHETIC_Outpatient_Services_Q1_2024.xlsx", "outpatient_services"),
    ("SYNTHETIC_Enrollment_Q1_2024.xlsx", "enrollment"),
    ("SYNTHETIC_Rate_Tables.csv", "rate_tables"),
    ("SYNTHETIC_ICD10_Chapter_Mapping.csv", "icd10_chapters"),
    ("SYNTHETIC_UM_Fees_Q1_2024.xlsx", "um_fees"),
    ("SYNTHETIC_Readmissions_Q1_2024.xlsx", "readmissions"),
    ("SYNTHETIC_Case_Management_Status_Q1_2024.xlsx", "case_management"),
)

# Members' names and the case managers' names. Member ids stay readable: they are pseudonymous
# keys, as patient ids are in Synthea, and they are how cases are linked.
BLOCKED_COLUMNS: dict[str, frozenset[str]] = {
    "inpatient_services": frozenset({"member_name"}),
    "outpatient_services": frozenset({"member_name"}),
    "readmissions": frozenset({"member_name"}),
    "case_management": frozenset({"member_name", "case_manager_name"}),
}

UM = Dataset(
    id="um",
    label="Utilization management, Q1 2024",
    description=(
        "Synthetic utilization management reviews from Telligen for January to March 2024: 125 "
        "inpatient and 200 outpatient cases, denials and avoided days, rates, UM fees, "
        "readmissions, case management and enrollment."
    ),
    db_setting="um_db_path",
    source_setting="um_source_dir",
    blocked_columns=BLOCKED_COLUMNS,
    # The last day of care in the quarter. Case management dates run past it, because a case
    # stays open after the stay, so they are left out: the reporting period ends here.
    latest_date_sql=(
        "SELECT MAX(day) FROM ("
        "SELECT date(discharge_date) AS day FROM inpatient_services"
        " UNION ALL SELECT date(service_date) FROM outpatient_services"
        " UNION ALL SELECT date(readmit_date) FROM readmissions)"
    ),
    examples=(
        "What was the inpatient approval rate in Q1 2024?",
        "How much did utilization review save, and what was the return on the UM fees?",
        "What was the 30-day readmission rate?",
    ),
)
