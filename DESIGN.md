# Design Document — Mini Clinical Data Platform

## Architecture

1. **Ingest (`src/ingest/loader.py`)**
   - Validates exact CSV column headers against `src/config.py`.
   - Computes SHA-256 hashes of all four input files for the Data Receipt.
   - Loads every column explicitly as `VARCHAR` in DuckDB so malformed dates/numbers are never silently coerced.
   - Records blank-key rows in `rejects(file_name, row_number, reason_code, stage)` with zero PII and asserts `input = kept + rejected`.

2. **Normalize (`src/normalize/transform.py`)**
   - Strips ISO timestamps to calendar `YYYY-MM-DD` directly as written (no timezone conversion) and rejects impossible dates (`IMPOSSIBLE_DATE`).
   - Removes exact duplicate rows (`EXACT_DUPLICATE`) and enforces patient foreign keys (`UNKNOWN_PATIENT`).
   - Normalizes medication names to canonical generic names while keeping RxNorm codes and flagging metformin (single-ingredient and combination products).
   - Converts HbA1c (`4548-4`) from `mmol/mol` to `%` using `(value / 10.929) + 2.15`; rejects unknown units (`UNKNOWN_UNIT`) and non-numeric values (`NON_NUMERIC_VALUE`).

3. **Privacy & Security (`src/privacy/deidentify.py`)**
   - Replaces raw patient IDs with stable `HMAC-SHA256` pseudonyms (`PT_<24 hex>`) using a locally generated `.hmac_secret` (gitignored).
   - Applies one deterministic per-patient date shift across all four tables.
   - Computes exact calendar-birthday adult status (`IS_ADULT_AT_FIRST_METFORMIN`) prior to shifting so Feb 29 leap-day boundaries cannot drift.
   - Drops all raw/PII tables before finalizing `output/clinical.duckdb`.
   - Runs a **leak canary** scanning `receipt.json` and safe table exports for raw IDs, SSNs, full names, and addresses; fails loudly on any hit.

4. **Query Engine & API (`src/query/`)**
   - Verifies the research question independently in **DuckDB SQL** and **pandas**, both **before** and **after** date shifting, asserting all four counts are identical.
   - FastAPI exposes only fixed filters (`POST /query/count`) with `extra="forbid"` and parameterized SQL only.
   - Suppresses counts `< 10` with an identical response for `0` and `1..9`.
   - Writes a PII-free audit log of filters and outcomes.

## Data Profiling Decisions (Why Each Rule Exists)

| Case Found in Data | How We Handled It | Why |
| :--- | :--- | :--- |
| **Mixed dates & timestamps** (`patients`/`conditions`: `YYYY-MM-DD`; `medications`/`observations`: `YYYY-MM-DDTHH:MM:SSZ`) | Extracted calendar `YYYY-MM-DD` directly as written (no timezone conversion) | Preserves calendar dates as written; timezone conversion could shift late-night events across day boundaries and break the "strictly later day" HbA1c rule. |
| **Exact repeated rows** (`1,249` duplicates in `observations.csv`, `0` in others) | Kept first occurrence, logged all `1,249` to `rejects` (`EXACT_DUPLICATE`) | Prevents double-counting observations with zero silent drops (`input == kept + rejected`). |
| **Blank optional vs. key fields** (`DEATHDATE`: 2,000, `conditions.STOP`: 22,007, `medications.STOP`: 11,819, `observations.UNITS`: 51,831, `REASONCODE`: 83,270) | Kept `NULL` for alive/ongoing/qualitative rows; rejected blank key fields (`BLANK_KEY_FIELD`) | Blank `STOP` means ongoing and blank `DEATHDATE` means alive—dropping them would corrupt the cohort. Only blank required keys are invalid. |
| **HbA1c units** (`31,234` rows in `%`, `0` non-numeric) | Kept `%`, added `mmol/mol -> %` (`value / 10.929 + 2.15`), rejected unknown units (`UNKNOWN_UNIT`) | Handles mixed-unit unseen folders safely without ever guessing. |

## Original Feature: Data Receipt

- **Where the idea came from:** Inspired by cryptographic build receipts and privacy-preserving cohort disclosures. When raw patient data is hidden or deleted, a single number (`66`) is hard to trust—the Data Receipt lets reviewers verify what went in, what was dropped, and why without ever touching identifying rows.

## Known Limits & Omissions

- **Pairwise Differencing Guard Only (Exact Mode):** In exact mode, the API refuses any query whose patient set differs from any *previously answered* query by `1..9` patients. Combining 3 or more overlapping exact queries can still infer small cells; to mitigate this, the API also supports **optional Laplace Differential Privacy** (`dp_epsilon` in `(0, 10]`, sensitivity = 1, clamped to `>= 10`) using `random.SystemRandom()`. A production system would additionally enforce a persistent per-user privacy budget.
- **In-memory API State:** `answered_sets` is held in memory for the lifetime of the server process. A production deployment would store hashed/encrypted query bitmaps per analyst session.
- **No Raw Record Export:** The API intentionally omits any endpoint returning patient-level rows or free-form SQL.
- **No Public Cloud / Cloudflare Hosting:** The web dashboard (`serve.py`) is intentionally bound to `127.0.0.1:8000` so no data ever leaves the local machine, complying with *"Don't upload the data"* and privacy-by-design.
- **Hardening Added:** `.hmac_secret` is created with `0o600` permissions, the Leak Canary also scans `DRIVERS`, `PASSPORT`, and `MAIDEN` full names, API responses carry `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Cache-Control: no-store` headers, non-finite `lab_gt` values (`NaN`/`Inf`) are rejected, and `run.py` asserts no `raw_*`/`norm_*` tables remain in `output/clinical.duckdb`.
