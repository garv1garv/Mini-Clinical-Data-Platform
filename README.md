# Mini Clinical Data Platform

A **privacy-preserving clinical data pipeline, safe query API, and local web dashboard** built with **Python 3.11**, **DuckDB**, **FastAPI**, and **pytest**.

It turns raw synthetic patient records (4 CSV files, ~1.89M rows) into a clean, de-identified dataset that researchers can query safely—without ever exposing names, addresses, birth dates, or raw patient IDs.

> **Verified Research Answer:** **`66`** patients aged **18+** when starting metformin, with **Type 2 diabetes** (`SNOMED 44054006`), had at least one **HbA1c > 5.7%** (`LOINC 4548-4`) on a strictly later day.  
> Confirmed identically in **DuckDB SQL** and **pandas**, both **before** and **after** per-patient date shifting.

---

## Quickstart (One Command)

```bash
pip install -r requirements.txt
python run.py --data coherent-clinical-data-csv
```

**Reusable by design:** Pass **any** folder with the same 4-CSV layout (`patients.csv`, `conditions.csv`, `medications.csv`, `observations.csv`). No patient IDs or answers are hardcoded in the code.

```bash
python run.py --data <path-to-another-folder> --out my-output
```

Query the API directly in PowerShell (with `serve.py` running):

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/query/count `
  -ContentType "application/json" `
  -Body '{"diagnosis_code":"44054006","drug_name":"metformin","lab_code":"4548-4","lab_gt":5.7,"adult_metformin_only":true,"lab_after_first_metformin":true}'
```

---

## Local Web Dashboard (Why Local?)

Launch the interactive dashboard after running the pipeline:

```bash
python serve.py
```

Then open **`http://127.0.0.1:8000`** in your browser.

### What you can do in the dashboard
* **View the Data Receipt:** Research answer (`66`), `4/4 MATCH` verification badge, and `Leak Canary: PASS`.
* **Explore the Suppressed Cohort Funnel:** Visual bar chart showing how the cohort shrinks (`3,539 → 382 → 215 → 215 → 66`) with `<10` suppression—even on step-to-step differences.
* **Run Live Safe Queries:** Use the interactive form (calling `POST /query/count`) with one-click presets for:
  * **Research Question** (`allowed: 66`)
  * **Single-Patient Attack** (`suppressed: count_under_10_or_zero`)
* **Inspect Rejects:** See exact rejected-row counts by file and reason (`1,249` `EXACT_DUPLICATE` rows in `observations.csv`).

### Why it runs locally (not hosted on Cloudflare or any cloud platform)
We **intentionally did not deploy** this dashboard to Cloudflare Pages/Workers or any public cloud host because:
1. **Hackathon rule compliance:** The problem explicitly states *"Don't upload the data"* and requires a one-command local pipeline.
2. **Privacy-by-design:** Uploading raw CSVs or a clinical database to a third-party host would weaken the exact privacy guarantees this project demonstrates.

**What we did instead:** We built [serve.py](serve.py) — a self-contained, zero-dependency FastAPI dashboard bound strictly to `127.0.0.1:8000` that reads only from the de-identified local `output/clinical.duckdb` and `output/receipt.json`.

**Why this is better:** Reviewers get a modern, interactive web UI with live safe queries, zero data leaves the machine, no cloud credentials or API keys are needed, and the entire demo works offline in one command.

---

## How the Pipeline Works (4 Steps)

1. **Ingest (`src/ingest/loader.py`)**  
   Validates exact CSV headers, hashes each input file (SHA-256), and loads every column as text so broken values are never silently guessed. Blank key fields go to a PII-free `rejects` table.
2. **Normalize (`src/normalize/transform.py`)**  
   Extracts calendar `YYYY-MM-DD` dates as written (no timezone conversion), removes exact duplicates, checks that every record belongs to a known patient, standardizes generic drug names (including metformin combinations), and normalizes HbA1c to `%` (`mmol/mol → %` supported; unknown units rejected).
3. **Privacy & Security (`src/privacy/deidentify.py`)**  
   Replaces raw IDs with stable `HMAC-SHA256` pseudonyms using a local `.hmac_secret` (`0o600`), shifts every patient's dates consistently across all 4 files (preserving leap-day age boundaries), drops all raw/PII tables, and runs a **Leak Canary** that scans outputs for raw identifiers.
4. **Query & Verify (`src/query/`)**  
   Cross-verifies the research answer in SQL and pandas before and after date shifting. The FastAPI endpoint (`POST /query/count`) allows fixed filters only, suppresses counts `<10` (with identical output for `0` and `1–9`), includes a pairwise differencing guard, and supports optional **Laplace Differential Privacy** (`dp_epsilon`).

---

## Testing & Verification

| Check | Command | What It Proves |
| :--- | :--- | :--- |
| **Metamorphic self-check** | `python run.py --data coherent-clinical-data-csv --self-check` | Shuffling rows, adding duplicates, renaming IDs, and shifting dates all still return `66` |
| **Unit & bad-input tests** | `python -m pytest -v` | Wrong unit, `mmol/mol` conversion, impossible date, unknown patient, duplicate, blank key, leap-day age, leak canary, API guards |
| **Adversarial attack script** | `python attack.py` | 5 isolation/injection attempts against the API — **0 unsafe leaks** get through |
| **Lint & type checks** | `ruff check src tests run.py attack.py && mypy src` | Clean, typed, maintainable Python code |

---

## Generated Outputs (Gitignored)

* `output/clinical.duckdb` — Safe, pseudonymized tables + PII-free `rejects` table (no raw/norm tables remain).
* `output/receipt.json` — **Data Receipt**: input SHA-256 hashes, per-rule rejects, dual verification, and suppressed cohort funnel.
* `output/audit.jsonl` — PII-free API query audit log (created when querying via `serve.py`).
* `.hmac_secret` — Locally generated secret for stable pseudonyms and date shifting.

---

## Project Layout & Docs

```text
src/
  config.py          # Single source of truth for codes, schemas, units, privacy thresholds
  db_utils.py        # Shared DuckDB helpers
  ingest/loader.py   # Strict schema validation, raw load, blank-key rejection
  normalize/         # Calendar dates, deduplication, FK checks, generic drugs & HbA1c units
  privacy/           # HMAC pseudonyms, date shifting, leap-day flag, leak canary
  query/             # Dual SQL/pandas verifier + FastAPI Query API
tests/               # Synthetic bad-input, leap-day, canary, and API privacy tests
run.py               # One-command CLI + --self-check
serve.py             # Local FastAPI Web Dashboard (http://127.0.0.1:8000)
attack.py            # Adversarial single-patient isolation test script
```

* [DESIGN.md](DESIGN.md) — One-page architecture, data profiling decisions, known limits (incl. pairwise differencing guard), and omissions.
* [AI_LOG.md](AI_LOG.md) — Honest log of AI usage, errors caught, and fixes made.
