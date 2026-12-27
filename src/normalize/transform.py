"""Normalize raw clinical tables into clean typed tables with full reject logging."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

import duckdb

from src.config import (
    DRUG_RULES,
    HBA1C_LOINC_CODE,
    HBA1C_TARGET_UNIT,
    METFORMIN_RXNORM_CODES,
)
from src.db_utils import scalar_int

# Extracts calendar YYYY-MM-DD directly as written, ignoring any time/timezone suffix.
_ISO_PREFIX_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:$|[T\s])")


@dataclass(frozen=True)
class NormalizeStats:
    """Row-level accounting for one normalized table."""

    file_name: str
    input_rows: int
    kept_rows: int
    rejected_rows: int
    rule_counts: dict[str, int]


def parse_calendar_date(raw: str | None) -> date | None:
    """Parse calendar date as written (YYYY-MM-DD), rejecting impossible dates."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    match = _ISO_PREFIX_RE.match(text)
    if not match:
        return None
    year, month, day = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _build_drug_sql() -> tuple[str, str]:
    """Build SQL CASE expressions for generic drug name and metformin flag."""
    rx_list = ", ".join(f"'{code}'" for code in sorted(METFORMIN_RXNORM_CODES))
    generic_cases = "\n".join(
        f"WHEN lower(trim(DESCRIPTION)) LIKE '%{rule.pattern}%' THEN '{rule.canonical_name}'"
        for rule in DRUG_RULES
    )
    generic_expr = (
        f"CASE\n"
        f"    WHEN trim(CODE) IN ({rx_list}) THEN 'metformin'\n"
        f"    {generic_cases}\n"
        f"    ELSE lower(trim(DESCRIPTION))\n"
        f"END"
    )
    is_metformin_expr = (
        f"(trim(CODE) IN ({rx_list}) OR lower(trim(DESCRIPTION)) LIKE '%metformin%')"
    )
    return generic_expr, is_metformin_expr


def _date_expr(col: str) -> str:
    """DuckDB expression extracting calendar date strictly as written (no TZ conversion)."""
    return (
        f"CASE WHEN {col} IS NULL OR trim({col}) = '' THEN NULL "
        f"WHEN regexp_matches(trim({col}), '^\\d{{4}}-\\d{{2}}-\\d{{2}}($|[T\\s])') "
        f"THEN TRY_STRPTIME(substr(trim({col}), 1, 10), '%Y-%m-%d')::DATE "
        f"ELSE NULL END"
    )


def _table_stats(
    con: duckdb.DuckDBPyConnection,
    file_name: str,
    raw_table: str,
    norm_table: str,
) -> NormalizeStats:
    input_rows = scalar_int(con, f"SELECT COUNT(*) FROM {raw_table}")
    kept_rows = scalar_int(con, f"SELECT COUNT(*) FROM {norm_table}")
    rows = con.execute(
        """
        SELECT reason_code, COUNT(*)
        FROM rejects
        WHERE file_name = ? AND stage = 'normalize'
        GROUP BY reason_code
        ORDER BY reason_code
        """,
        [file_name],
    ).fetchall()
    rule_counts = {str(r[0]): int(r[1]) for r in rows}
    rejected_rows = sum(rule_counts.values())
    if input_rows != kept_rows + rejected_rows:
        raise AssertionError(
            f"Normalize invariant failed for {file_name}: "
            f"{input_rows} != {kept_rows} + {rejected_rows}"
        )
    return NormalizeStats(
        file_name=file_name,
        input_rows=input_rows,
        kept_rows=kept_rows,
        rejected_rows=rejected_rows,
        rule_counts=rule_counts,
    )


def _normalize_patients(con: duckdb.DuckDBPyConnection) -> NormalizeStats:
    bdate = _date_expr("BIRTHDATE")
    ddate = _date_expr("DEATHDATE")

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE tmp_patients AS
        SELECT
            source_row_num,
            trim(Id) AS patient_id,
            {bdate} AS birth_date,
            {ddate} AS death_date,
            DEATHDATE IS NOT NULL AND trim(DEATHDATE) != '' AS has_death_raw,
            trim(GENDER) AS gender,
            trim(RACE) AS race,
            trim(ETHNICITY) AS ethnicity,
            row_number() OVER (
                PARTITION BY Id, BIRTHDATE, DEATHDATE, SSN, FIRST, LAST, ADDRESS
                ORDER BY source_row_num
            ) AS dup_rn
        FROM raw_patients
        """
    )

    # Reject exact duplicates first, then impossible dates.
    con.execute(
        """
        INSERT INTO rejects (file_name, row_number, reason_code, stage)
        SELECT 'patients.csv', source_row_num, 'EXACT_DUPLICATE', 'normalize'
        FROM tmp_patients WHERE dup_rn > 1
        """
    )
    con.execute(
        """
        INSERT INTO rejects (file_name, row_number, reason_code, stage)
        SELECT 'patients.csv', source_row_num, 'IMPOSSIBLE_DATE', 'normalize'
        FROM tmp_patients
        WHERE dup_rn = 1 AND (birth_date IS NULL OR (has_death_raw AND death_date IS NULL))
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TABLE norm_patients AS
        SELECT
            patient_id,
            birth_date,
            death_date,
            gender,
            race,
            ethnicity
        FROM tmp_patients
        WHERE dup_rn = 1
          AND birth_date IS NOT NULL
          AND (NOT has_death_raw OR death_date IS NOT NULL)
        """
    )
    return _table_stats(con, "patients.csv", "raw_patients", "norm_patients")


def _normalize_conditions(con: duckdb.DuckDBPyConnection) -> NormalizeStats:
    sdate = _date_expr("START")
    edate = _date_expr("STOP")

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE tmp_conditions AS
        SELECT
            c.source_row_num,
            trim(c.PATIENT) AS patient_id,
            {sdate} AS start_date,
            {edate} AS stop_date,
            c.STOP IS NOT NULL AND trim(c.STOP) != '' AS has_stop_raw,
            trim(c.CODE) AS code,
            trim(c.DESCRIPTION) AS description,
            (p.patient_id IS NOT NULL) AS known_patient,
            row_number() OVER (
                PARTITION BY c.START, c.STOP, c.PATIENT, c.ENCOUNTER, c.CODE, c.DESCRIPTION
                ORDER BY c.source_row_num
            ) AS dup_rn
        FROM raw_conditions c
        LEFT JOIN norm_patients p ON trim(c.PATIENT) = p.patient_id
        """
    )

    con.execute(
        """
        INSERT INTO rejects (file_name, row_number, reason_code, stage)
        SELECT 'conditions.csv', source_row_num,
            CASE
                WHEN dup_rn > 1 THEN 'EXACT_DUPLICATE'
                WHEN NOT known_patient THEN 'UNKNOWN_PATIENT'
                WHEN start_date IS NULL OR (has_stop_raw AND stop_date IS NULL)
                    THEN 'IMPOSSIBLE_DATE'
            END AS reason_code,
            'normalize'
        FROM tmp_conditions
        WHERE dup_rn > 1
           OR NOT known_patient
           OR start_date IS NULL
           OR (has_stop_raw AND stop_date IS NULL)
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TABLE norm_conditions AS
        SELECT patient_id, start_date, stop_date, code, description
        FROM tmp_conditions
        WHERE dup_rn = 1
          AND known_patient
          AND start_date IS NOT NULL
          AND (NOT has_stop_raw OR stop_date IS NOT NULL)
        """
    )
    return _table_stats(con, "conditions.csv", "raw_conditions", "norm_conditions")


def _normalize_medications(con: duckdb.DuckDBPyConnection) -> NormalizeStats:
    sdate = _date_expr("START")
    edate = _date_expr("STOP")
    generic_expr, is_metformin_expr = _build_drug_sql()

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE tmp_medications AS
        SELECT
            m.source_row_num,
            trim(m.PATIENT) AS patient_id,
            {sdate} AS start_date,
            {edate} AS stop_date,
            m.STOP IS NOT NULL AND trim(m.STOP) != '' AS has_stop_raw,
            trim(m.CODE) AS code,
            {generic_expr} AS generic_name,
            {is_metformin_expr} AS is_metformin,
            (p.patient_id IS NOT NULL) AS known_patient,
            row_number() OVER (
                PARTITION BY
                    m.START, m.STOP, m.PATIENT, m.PAYER, m.ENCOUNTER, m.CODE, m.DESCRIPTION,
                    m.BASE_COST, m.PAYER_COVERAGE, m.DISPENSES, m.TOTALCOST,
                    m.REASONCODE, m.REASONDESCRIPTION
                ORDER BY m.source_row_num
            ) AS dup_rn
        FROM raw_medications m
        LEFT JOIN norm_patients p ON trim(m.PATIENT) = p.patient_id
        """
    )

    con.execute(
        """
        INSERT INTO rejects (file_name, row_number, reason_code, stage)
        SELECT 'medications.csv', source_row_num,
            CASE
                WHEN dup_rn > 1 THEN 'EXACT_DUPLICATE'
                WHEN NOT known_patient THEN 'UNKNOWN_PATIENT'
                WHEN start_date IS NULL OR (has_stop_raw AND stop_date IS NULL)
                    THEN 'IMPOSSIBLE_DATE'
            END AS reason_code,
            'normalize'
        FROM tmp_medications
        WHERE dup_rn > 1
           OR NOT known_patient
           OR start_date IS NULL
           OR (has_stop_raw AND stop_date IS NULL)
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TABLE norm_medications AS
        SELECT patient_id, start_date, stop_date, code, generic_name, is_metformin
        FROM tmp_medications
        WHERE dup_rn = 1
          AND known_patient
          AND start_date IS NOT NULL
          AND (NOT has_stop_raw OR stop_date IS NOT NULL)
        """
    )
    return _table_stats(con, "medications.csv", "raw_medications", "norm_medications")


def _normalize_observations(con: duckdb.DuckDBPyConnection) -> NormalizeStats:
    odate = _date_expr("DATE")

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE tmp_observations AS
        SELECT
            o.source_row_num,
            trim(o.PATIENT) AS patient_id,
            {odate} AS obs_date,
            trim(o.CODE) AS code,
            trim(o.DESCRIPTION) AS description,
            trim(o.VALUE) AS raw_value,
            TRY_CAST(trim(o.VALUE) AS DOUBLE) AS value_num_raw,
            coalesce(trim(o.UNITS), '') AS raw_unit,
            (p.patient_id IS NOT NULL) AS known_patient,
            row_number() OVER (
                PARTITION BY
                    o.DATE, o.PATIENT, o.ENCOUNTER, o.CODE, o.DESCRIPTION, o.VALUE, o.UNITS, o.TYPE
                ORDER BY o.source_row_num
            ) AS dup_rn
        FROM raw_observations o
        LEFT JOIN norm_patients p ON trim(o.PATIENT) = p.patient_id
        """
    )

    con.execute(
        f"""
        INSERT INTO rejects (file_name, row_number, reason_code, stage)
        SELECT 'observations.csv', source_row_num,
            CASE
                WHEN dup_rn > 1 THEN 'EXACT_DUPLICATE'
                WHEN NOT known_patient THEN 'UNKNOWN_PATIENT'
                WHEN obs_date IS NULL THEN 'IMPOSSIBLE_DATE'
                WHEN code = '{HBA1C_LOINC_CODE}' AND raw_unit NOT IN ('%', 'mmol/mol')
                    THEN 'UNKNOWN_UNIT'
                WHEN code = '{HBA1C_LOINC_CODE}' AND value_num_raw IS NULL
                    THEN 'NON_NUMERIC_VALUE'
            END AS reason_code,
            'normalize'
        FROM tmp_observations
        WHERE dup_rn > 1
           OR NOT known_patient
           OR obs_date IS NULL
           OR (code = '{HBA1C_LOINC_CODE}' AND raw_unit NOT IN ('%', 'mmol/mol'))
           OR (code = '{HBA1C_LOINC_CODE}' AND value_num_raw IS NULL)
        """
    )

    # Convert HbA1c mmol/mol -> % using NGSP formula: % = (value / 10.929) + 2.15
    con.execute(
        f"""
        CREATE OR REPLACE TABLE norm_observations AS
        SELECT
            patient_id,
            obs_date,
            code,
            description,
            CASE
                WHEN code = '{HBA1C_LOINC_CODE}' AND raw_unit = 'mmol/mol'
                    THEN (value_num_raw / 10.929) + 2.15
                ELSE value_num_raw
            END AS value_num,
            CASE
                WHEN code = '{HBA1C_LOINC_CODE}' THEN '{HBA1C_TARGET_UNIT}'
                ELSE raw_unit
            END AS unit_norm
        FROM tmp_observations
        WHERE dup_rn = 1
          AND known_patient
          AND obs_date IS NOT NULL
          AND NOT (code = '{HBA1C_LOINC_CODE}' AND raw_unit NOT IN ('%', 'mmol/mol'))
          AND NOT (code = '{HBA1C_LOINC_CODE}' AND value_num_raw IS NULL)
        """
    )
    return _table_stats(con, "observations.csv", "raw_observations", "norm_observations")


def normalize_all(con: duckdb.DuckDBPyConnection) -> list[NormalizeStats]:
    """Run normalization across all four tables in dependency order."""
    return [
        _normalize_patients(con),
        _normalize_conditions(con),
        _normalize_medications(con),
        _normalize_observations(con),
    ]
