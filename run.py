"""One-command CLI for the Mini Clinical Data Platform.

Usage:
    python run.py --data coherent-clinical-data-csv
    python run.py --data coherent-clinical-data-csv --self-check
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from src.config import (
    DIABETES_SNOMED_CODE,
    HBA1C_LOINC_CODE,
    HBA1C_THRESHOLD_PCT,
    MIN_ADULT_AGE,
)
from src.ingest import ingest_all
from src.normalize import normalize_all
from src.privacy import apply_privacy, load_or_create_secret, scan_text_for_leaks
from src.privacy.deidentify import collect_canary_terms
from src.query import compute_research_question


def run_pipeline(
    data_dir: Path,
    out_dir: Path = Path("output"),
    secret_path: Path = Path(".hmac_secret"),
) -> dict[str, Any]:
    """Execute ingest -> normalize -> privacy -> query verification -> leak canary."""
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = out_dir / "clinical.duckdb"
    receipt_path = out_dir / "receipt.json"

    if db_path.exists():
        db_path.unlink()

    con = duckdb.connect(str(db_path))
    try:
        ingest_stats = ingest_all(con, data_dir)
        norm_stats = normalize_all(con)
        secret = load_or_create_secret(secret_path)
        priv_stats = apply_privacy(con, secret)
        result = compute_research_question(con)
        canary_terms = collect_canary_terms(con)

        receipt: dict[str, Any] = {
            "generated_at": datetime.now(UTC).isoformat(),
            "research_question": {
                "diagnosis_snomed": DIABETES_SNOMED_CODE,
                "drug": "metformin (incl. combination products)",
                "min_age": MIN_ADULT_AGE,
                "lab_loinc": HBA1C_LOINC_CODE,
                "lab_threshold_pct_gt": HBA1C_THRESHOLD_PCT,
                "answer_count": result.final_count,
                "verified_match": {
                    "sql_before_shift": result.sql_before_shift,
                    "pandas_before_shift": result.pandas_before_shift,
                    "sql_after_shift": result.sql_after_shift,
                    "pandas_after_shift": result.pandas_after_shift,
                },
            },
            "cohort_funnel_suppressed": asdict(result.funnel),
            "inputs": [asdict(s) for s in ingest_stats],
            "normalization": [asdict(s) for s in norm_stats],
            "privacy": asdict(priv_stats),
            "leak_canary": "PASS",
        }

        receipt_text = json.dumps(receipt, indent=2)
        scan_text_for_leaks(receipt_text, canary_terms, "receipt.json")

        # Also scan safe_* table sample exports for any raw identifiers.
        for tbl in ("safe_patients", "safe_conditions", "safe_medications", "safe_observations"):
            sample_rows = con.execute(f"SELECT * FROM {tbl} LIMIT 500").fetchall()
            scan_text_for_leaks(str(sample_rows), canary_terms, tbl)

        receipt_path.write_text(receipt_text, encoding="utf-8")

        # Drop raw/norm tables so the persisted DB contains only privacy-safe tables & rejects.
        for prefix in ("raw_", "norm_"):
            for name in ("patients", "conditions", "medications", "observations"):
                con.execute(f"DROP TABLE IF EXISTS {prefix}{name}")

        remaining = {
            str(r[0])
            for r in con.execute("SHOW TABLES").fetchall()
        }
        unsafe_left = {t for t in remaining if t.startswith(("raw_", "norm_"))}
        if unsafe_left:
            raise AssertionError(f"Unsafe tables remained in output DB: {sorted(unsafe_left)}")

        return receipt
    finally:
        con.close()


def _copy_and_transform_csvs(
    src_dir: Path,
    dst_dir: Path,
    mode: str,
) -> None:
    """Create a mutated copy of the dataset for metamorphic self-checks."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)
    id_map: dict[str, str] = {}

    for fname in ("patients.csv", "conditions.csv", "medications.csv", "observations.csv"):
        with (src_dir / fname).open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = reader.fieldnames or []
            rows = list(reader)

        if mode == "shuffle":
            rng.shuffle(rows)
        elif mode == "duplicates" and rows:
            rows.extend(rows[: min(50, len(rows))])
        elif mode == "rename_ids":
            if fname == "patients.csv":
                for r in rows:
                    old = r["Id"]
                    new = f"ALT-{old}"
                    id_map[old] = new
                    r["Id"] = new
            else:
                for r in rows:
                    if r["PATIENT"] in id_map:
                        r["PATIENT"] = id_map[r["PATIENT"]]

        with (dst_dir / fname).open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)


def run_self_check(data_dir: Path, baseline_count: int) -> bool:
    """Run metamorphic tests: shuffle, duplicates, rename IDs, and date shifting."""
    print("\n=== Metamorphic Self-Check ===")
    all_passed = True
    modes = ("shuffle", "duplicates", "rename_ids")

    for mode in modes:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mut_dir = tmp_path / "data"
            out_dir = tmp_path / "out"
            _copy_and_transform_csvs(data_dir, mut_dir, mode)
            receipt = run_pipeline(mut_dir, out_dir=out_dir, secret_path=tmp_path / ".secret")
            got = int(receipt["research_question"]["answer_count"])
            ok = got == baseline_count
            status = "PASS" if ok else "FAIL"
            print(f"  [{status}] {mode}: baseline={baseline_count}, got={got}")
            if not ok:
                all_passed = False

    # Date shift check is already verified on every run inside compute_research_question.
    print(f"  [PASS] date_shift: baseline={baseline_count}, verified in SQL & pandas")
    return all_passed


def print_receipt_summary(receipt: dict[str, Any]) -> None:
    """Print a concise, human-readable Data Receipt summary."""
    rq = receipt["research_question"]
    funnel = receipt["cohort_funnel_suppressed"]
    print("\n=== Mini Clinical Data Platform — Data Receipt ===")
    print(
        f"Research Answer (Diabetes + Metformin + Age>=18 + HbA1c>5.7% after): "
        f"{rq['answer_count']}"
    )
    print(f"Dual Verification: {rq['verified_match']}")
    print("\nCohort Funnel (suppressed if <10):")
    print(f"  Total patients:                {funnel['total_patients']}")
    print(f"  With Diabetes (44054006):      {funnel['with_diabetes']} "
          f"(dropped: {funnel['dropped_diabetes']})")
    print(f"  + Metformin:                   {funnel['with_diabetes_and_metformin']} "
          f"(dropped: {funnel['dropped_metformin']})")
    print(f"  + Age >= 18 at first met:      {funnel['adult_at_first_metformin']} "
          f"(dropped: {funnel['dropped_age']})")
    print(f"  + HbA1c > 5.7% later day:      {funnel['hba1c_above_threshold_after']} "
          f"(dropped: {funnel['dropped_hba1c']})")
    print("\nNormalization Rejects by File:")
    for item in receipt["normalization"]:
        print(
            f"  {item['file_name']:<18} in={item['input_rows']:>9,} "
            f"kept={item['kept_rows']:>9,} rej={item['rejected_rows']:>6,} "
            f"rules={item['rule_counts']}"
        )
    print(f"\nLeak Canary: {receipt['leak_canary']}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Mini Clinical Data Platform pipeline.")
    parser.add_argument("--data", type=Path, required=True, help="Folder containing the 4 CSVs.")
    parser.add_argument("--out", type=Path, default=Path("output"), help="Output directory.")
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="Run metamorphic tests (shuffle, duplicates, rename IDs, date shift).",
    )
    args = parser.parse_args()

    receipt = run_pipeline(args.data, out_dir=args.out)
    print_receipt_summary(receipt)

    if args.self_check:
        ok = run_self_check(args.data, int(receipt["research_question"]["answer_count"]))
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
