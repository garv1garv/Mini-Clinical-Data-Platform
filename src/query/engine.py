"""Compute the research question in both DuckDB SQL and pandas, before and after shifting."""

from __future__ import annotations

from dataclasses import dataclass

import duckdb
import pandas as pd

from src.config import (
    DIABETES_SNOMED_CODE,
    HBA1C_LOINC_CODE,
    HBA1C_THRESHOLD_PCT,
    MIN_ADULT_AGE,
    MIN_CELL_SIZE,
)
from src.privacy.deidentify import calendar_age


@dataclass(frozen=True)
class CohortFunnel:
    """Cohort shrinking counts with small-cell suppression."""

    total_patients: str
    with_diabetes: str
    with_diabetes_and_metformin: str
    adult_at_first_metformin: str
    hba1c_above_threshold_after: str
    dropped_diabetes: str
    dropped_metformin: str
    dropped_age: str
    dropped_hba1c: str


@dataclass(frozen=True)
class ResearchResult:
    """Verified count from SQL and pandas before and after date shifting."""

    sql_before_shift: int
    pandas_before_shift: int
    sql_after_shift: int
    pandas_after_shift: int
    final_count: int
    funnel: CohortFunnel


def suppress_count(value: int) -> str:
    """Suppress counts under MIN_CELL_SIZE; return identical label for 0 and 1..9."""
    if value < MIN_CELL_SIZE:
        return f"<{MIN_CELL_SIZE}"
    return str(value)


def _sql_before_shift(con: duckdb.DuckDBPyConnection) -> int:
    """Compute exact cohort count on normalized (unshifted) tables in DuckDB SQL."""
    row = con.execute(
        """
        WITH diabetes AS (
            SELECT DISTINCT patient_id
            FROM norm_conditions
            WHERE code = ?
        ),
        first_met AS (
            SELECT patient_id, MIN(start_date) AS first_met_date
            FROM norm_medications
            WHERE is_metformin = true
            GROUP BY patient_id
        ),
        adults AS (
            SELECT
                fm.patient_id,
                fm.first_met_date
            FROM first_met fm
            JOIN diabetes d ON fm.patient_id = d.patient_id
            JOIN norm_patients p ON fm.patient_id = p.patient_id
            WHERE (
                year(fm.first_met_date) - year(p.birth_date)
                - CASE
                    WHEN (month(fm.first_met_date), day(fm.first_met_date))
                       < (month(p.birth_date), day(p.birth_date))
                    THEN 1 ELSE 0
                  END
            ) >= ?
        )
        SELECT COUNT(DISTINCT a.patient_id)
        FROM adults a
        JOIN norm_observations o
            ON a.patient_id = o.patient_id
           AND o.code = ?
           AND o.unit_norm = '%'
           AND o.value_num > ?
           AND o.obs_date > a.first_met_date
        """,
        [DIABETES_SNOMED_CODE, MIN_ADULT_AGE, HBA1C_LOINC_CODE, HBA1C_THRESHOLD_PCT],
    ).fetchone()
    assert row is not None
    return int(row[0])


def _sql_after_shift(con: duckdb.DuckDBPyConnection) -> int:
    """Compute cohort count on pseudonymized, date-shifted safe_* tables in DuckDB SQL."""
    row = con.execute(
        """
        WITH diabetes AS (
            SELECT DISTINCT PATIENT_TOKEN
            FROM safe_conditions
            WHERE CODE = ?
        ),
        first_met AS (
            SELECT PATIENT_TOKEN, MIN(START_DATE) AS first_met_date
            FROM safe_medications
            WHERE IS_METFORMIN = true
            GROUP BY PATIENT_TOKEN
        ),
        adults AS (
            SELECT
                fm.PATIENT_TOKEN,
                fm.first_met_date
            FROM first_met fm
            JOIN diabetes d ON fm.PATIENT_TOKEN = d.PATIENT_TOKEN
            JOIN safe_patients p ON fm.PATIENT_TOKEN = p.PATIENT_TOKEN
            WHERE p.IS_ADULT_AT_FIRST_METFORMIN = true
        )
        SELECT COUNT(DISTINCT a.PATIENT_TOKEN)
        FROM adults a
        JOIN safe_observations o
            ON a.PATIENT_TOKEN = o.PATIENT_TOKEN
           AND o.CODE = ?
           AND o.UNIT_NORM = '%'
           AND o.VALUE_NUM > ?
           AND o.OBS_DATE > a.first_met_date
        """,
        [DIABETES_SNOMED_CODE, HBA1C_LOINC_CODE, HBA1C_THRESHOLD_PCT],
    ).fetchone()
    assert row is not None
    return int(row[0])


def _pandas_before_shift(con: duckdb.DuckDBPyConnection) -> tuple[int, CohortFunnel]:
    """Independently compute the cohort count and funnel in pandas before date shifting."""
    patients = con.execute("SELECT patient_id, birth_date FROM norm_patients").df()
    conditions = con.execute(
        "SELECT patient_id, code FROM norm_conditions WHERE code = ?",
        [DIABETES_SNOMED_CODE],
    ).df()
    meds = con.execute(
        "SELECT patient_id, start_date FROM norm_medications WHERE is_metformin = true"
    ).df()
    obs = con.execute(
        """
        SELECT patient_id, obs_date, value_num
        FROM norm_observations
        WHERE code = ? AND unit_norm = '%' AND value_num > ?
        """,
        [HBA1C_LOINC_CODE, HBA1C_THRESHOLD_PCT],
    ).df()

    total_n = int(patients["patient_id"].nunique())
    diab_ids = set(conditions["patient_id"].astype(str))
    diab_n = len(diab_ids)

    first_met = meds.groupby("patient_id", as_index=False)["start_date"].min()
    first_met = first_met.rename(columns={"start_date": "first_met_date"})
    cohort = patients.merge(first_met, on="patient_id", how="inner")
    cohort = cohort[cohort["patient_id"].isin(diab_ids)].copy()
    diab_met_n = int(cohort["patient_id"].nunique())

    def _is_adult(row: pd.Series) -> bool:
        bdate = pd.Timestamp(row["birth_date"]).date()
        fdate = pd.Timestamp(row["first_met_date"]).date()
        return calendar_age(bdate, fdate) >= MIN_ADULT_AGE

    cohort["is_adult"] = cohort.apply(_is_adult, axis=1) if not cohort.empty else False
    adults = cohort[cohort["is_adult"]][["patient_id", "first_met_date"]].copy()
    adult_n = int(adults["patient_id"].nunique())

    merged_obs = adults.merge(obs, on="patient_id", how="inner")
    later_obs = merged_obs[merged_obs["obs_date"] > merged_obs["first_met_date"]]
    final_n = int(later_obs["patient_id"].nunique())

    funnel = CohortFunnel(
        total_patients=suppress_count(total_n),
        with_diabetes=suppress_count(diab_n),
        with_diabetes_and_metformin=suppress_count(diab_met_n),
        adult_at_first_metformin=suppress_count(adult_n),
        hba1c_above_threshold_after=suppress_count(final_n),
        dropped_diabetes=suppress_count(total_n - diab_n),
        dropped_metformin=suppress_count(diab_n - diab_met_n),
        dropped_age=suppress_count(diab_met_n - adult_n),
        dropped_hba1c=suppress_count(adult_n - final_n),
    )
    return final_n, funnel


def _pandas_after_shift(con: duckdb.DuckDBPyConnection) -> int:
    """Independently compute cohort count in pandas on date-shifted safe_* tables."""
    patients = con.execute(
        "SELECT PATIENT_TOKEN, IS_ADULT_AT_FIRST_METFORMIN FROM safe_patients"
    ).df()
    conditions = con.execute(
        "SELECT PATIENT_TOKEN FROM safe_conditions WHERE CODE = ?",
        [DIABETES_SNOMED_CODE],
    ).df()
    meds = con.execute(
        "SELECT PATIENT_TOKEN, START_DATE FROM safe_medications WHERE IS_METFORMIN = true"
    ).df()
    obs = con.execute(
        """
        SELECT PATIENT_TOKEN, OBS_DATE, VALUE_NUM
        FROM safe_observations
        WHERE CODE = ? AND UNIT_NORM = '%' AND VALUE_NUM > ?
        """,
        [HBA1C_LOINC_CODE, HBA1C_THRESHOLD_PCT],
    ).df()

    diab_ids = set(conditions["PATIENT_TOKEN"].astype(str))
    first_met = meds.groupby("PATIENT_TOKEN", as_index=False)["START_DATE"].min()
    first_met = first_met.rename(columns={"START_DATE": "first_met_date"})
    adults = patients[patients["IS_ADULT_AT_FIRST_METFORMIN"].fillna(False)].merge(
        first_met, on="PATIENT_TOKEN", how="inner"
    )
    adults = adults[adults["PATIENT_TOKEN"].isin(diab_ids)][
        ["PATIENT_TOKEN", "first_met_date"]
    ]
    merged_obs = adults.merge(obs, on="PATIENT_TOKEN", how="inner")
    later_obs = merged_obs[merged_obs["OBS_DATE"] > merged_obs["first_met_date"]]
    return int(later_obs["PATIENT_TOKEN"].nunique())


def compute_research_question(con: duckdb.DuckDBPyConnection) -> ResearchResult:
    """Cross-verify SQL and pandas before and after date shifting; fail loudly on mismatch."""
    sql_before = _sql_before_shift(con)
    pandas_before, funnel = _pandas_before_shift(con)
    sql_after = _sql_after_shift(con)
    pandas_after = _pandas_after_shift(con)

    if len({sql_before, pandas_before, sql_after, pandas_after}) != 1:
        raise AssertionError(
            "Research question mismatch detected! "
            f"sql_before={sql_before}, pandas_before={pandas_before}, "
            f"sql_after={sql_after}, pandas_after={pandas_after}"
        )

    return ResearchResult(
        sql_before_shift=sql_before,
        pandas_before_shift=pandas_before,
        sql_after_shift=sql_after,
        pandas_after_shift=pandas_after,
        final_count=sql_after,
        funnel=funnel,
    )
