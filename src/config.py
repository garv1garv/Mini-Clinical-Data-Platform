"""Single source of truth for clinical codes, schemas, unit rules, and privacy settings."""

from __future__ import annotations

from dataclasses import dataclass

# Research question codes
DIABETES_SNOMED_CODE = "44054006"
HBA1C_LOINC_CODE = "4548-4"
HBA1C_THRESHOLD_PCT = 5.7
MIN_ADULT_AGE = 18

# Privacy thresholds
MIN_CELL_SIZE = 10
MAX_DIFF_LEAK = 9  # Refuse if symmetric difference from any prior query is 1..9

# Expected input schemas (strict validation)
EXPECTED_COLUMNS: dict[str, tuple[str, ...]] = {
    "patients.csv": (
        "Id",
        "BIRTHDATE",
        "DEATHDATE",
        "SSN",
        "DRIVERS",
        "PASSPORT",
        "PREFIX",
        "FIRST",
        "LAST",
        "SUFFIX",
        "MAIDEN",
        "MARITAL",
        "RACE",
        "ETHNICITY",
        "GENDER",
        "BIRTHPLACE",
        "ADDRESS",
        "CITY",
        "STATE",
        "COUNTY",
        "ZIP",
        "LAT",
        "LON",
        "HEALTHCARE_EXPENSES",
        "HEALTHCARE_COVERAGE",
    ),
    "conditions.csv": ("START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"),
    "medications.csv": (
        "START",
        "STOP",
        "PATIENT",
        "PAYER",
        "ENCOUNTER",
        "CODE",
        "DESCRIPTION",
        "BASE_COST",
        "PAYER_COVERAGE",
        "DISPENSES",
        "TOTALCOST",
        "REASONCODE",
        "REASONDESCRIPTION",
    ),
    "observations.csv": (
        "DATE",
        "PATIENT",
        "ENCOUNTER",
        "CODE",
        "DESCRIPTION",
        "VALUE",
        "UNITS",
        "TYPE",
    ),
}

# Allowlisted columns in privacy-safe output tables (everything else is dropped)
SAFE_PATIENTS_COLUMNS: tuple[str, ...] = (
    "PATIENT_TOKEN",
    "GENDER",
    "RACE",
    "ETHNICITY",
    "BIRTH_YEAR_APPROX",
)
SAFE_CONDITIONS_COLUMNS: tuple[str, ...] = (
    "PATIENT_TOKEN",
    "START_DATE",
    "STOP_DATE",
    "CODE",
    "DESCRIPTION",
)
SAFE_MEDICATIONS_COLUMNS: tuple[str, ...] = (
    "PATIENT_TOKEN",
    "START_DATE",
    "STOP_DATE",
    "CODE",
    "GENERIC_NAME",
    "IS_METFORMIN",
)
SAFE_OBSERVATIONS_COLUMNS: tuple[str, ...] = (
    "PATIENT_TOKEN",
    "OBS_DATE",
    "CODE",
    "DESCRIPTION",
    "VALUE_NUM",
    "UNIT_NORM",
)

# Unit normalization for HbA1c (LOINC 4548-4)
HBA1C_TARGET_UNIT = "%"
HBA1C_ACCEPTED_UNITS = frozenset({"%", "mmol/mol"})

# Known metformin RxNorm codes (single-ingredient + common combination products)
METFORMIN_RXNORM_CODES = frozenset(
    {
        "860975",   # 24 HR Metformin hydrochloride 500 MG ER Oral Tablet
        "861004",   # Metformin hydrochloride 500 MG Oral Tablet
        "861007",   # Metformin hydrochloride 850 MG Oral Tablet
        "861010",   # Metformin hydrochloride 1000 MG Oral Tablet
        "860999",   # 24 HR Metformin hydrochloride 750 MG ER Oral Tablet
        "860981",   # 24 HR Metformin hydrochloride 1000 MG ER Oral Tablet
        "1043563",  # Sitagliptin / Metformin combination
        "1043558",  # Sitagliptin / Metformin ER combination
        "854905",   # Glyburide / Metformin combination
        "854916",   # Glipizide / Metformin combination
        "897122",   # Pioglitazone / Metformin combination
        "1495055",  # Empagliflozin / Metformin combination
        "1545988",  # Dapagliflozin / Metformin combination
    }
)


@dataclass(frozen=True)
class DrugRule:
    """Maps raw medication text/code patterns to canonical generic drug names."""

    canonical_name: str
    pattern: str
    is_metformin: bool = False


DRUG_RULES: tuple[DrugRule, ...] = (
    DrugRule("metformin", "metformin", is_metformin=True),
    DrugRule("insulin", "insulin"),
    DrugRule("lisinopril", "lisinopril"),
    DrugRule("atorvastatin", "atorvastatin"),
    DrugRule("simvastatin", "simvastatin"),
    DrugRule("amlodipine", "amlodipine"),
    DrugRule("hydrochlorothiazide", "hydrochlorothiazide"),
    DrugRule("aspirin", "aspirin"),
    DrugRule("ibuprofen", "ibuprofen"),
    DrugRule("acetaminophen", "acetaminophen"),
    DrugRule("amoxicillin", "amoxicillin"),
    DrugRule("azithromycin", "azithromycin"),
    DrugRule("albuterol", "albuterol"),
    DrugRule("fluticasone", "fluticasone"),
    DrugRule("omeprazole", "omeprazole"),
    DrugRule("metoprolol", "metoprolol"),
    DrugRule("losartan", "losartan"),
    DrugRule("warfarin", "warfarin"),
    DrugRule("clopidogrel", "clopidogrel"),
    DrugRule("glipizide", "glipizide"),
    DrugRule("glyburide", "glyburide"),
    DrugRule("sitagliptin", "sitagliptin"),
)

# Date shift range in days (per patient, deterministic via HMAC)
DATE_SHIFT_MIN_DAYS = 1
DATE_SHIFT_MAX_DAYS = 365
