# AI Usage Log

Honest log of real AI assistance used while building this project:

- **Profiling & Planning:** Used AI to profile all four CSVs (`patients.csv`, `conditions.csv`, `medications.csv`, `observations.csv`) for row counts, duplicates, blanks, date formats, units, and orphan rows.
- **Module Implementation:** Used AI to scaffold `src/{ingest,normalize,privacy,query}/`, `src/db_utils.py`, `run.py`, `serve.py`, `attack.py`, `tests/test_pipeline.py`, and `Proposal.pdf`.
- **Errors Caught & Fixed:**
  1. **DuckDB `read_csv` option error:** AI initially passed `all_varchar = true` with `auto_detect = false`, which failed in DuckDB 2.0.1 with a `BinderException` requiring explicit `columns = {...}`. Fixed by specifying explicit `'col': 'VARCHAR'` schemas for all four files (stricter and safer).
  2. **Attack script test threshold:** AI initially set Attack #4's threshold to `lab_gt: 6.0` on synthetic patients whose HbA1c was `6.2`, producing a symmetric difference of `0` instead of `1`. Fixed to `lab_gt: 6.5` so the attack actually tests isolation of a single patient.
  3. **Lint & type-check cleanup:** Fixed `ruff` (`SIM105` -> `contextlib.suppress(OSError)` around `os.chmod`, `E501`, `UP017`) and eliminated 11 `mypy` `fetchone()` index warnings by extracting a shared `scalar_int()` helper in `src/db_utils.py`.
  4. **Proposal PDF quoting error:** Inline `python -c` generation failed under PowerShell quoting rules; moved into a dedicated script to build `Proposal.pdf` cleanly.
- **What I Chose / Rejected:**
  - Rejected hosting the dashboard on Cloudflare or any public cloud to comply with *"Don't upload the data"* and privacy-by-design; built a local FastAPI dashboard (`serve.py` on `127.0.0.1:8000`) instead.
  - Added optional **Laplace Differential Privacy** (`dp_epsilon`) to `POST /query/count` to strengthen protection beyond the pairwise differencing guard while preserving exact verified counts when omitted.
  - Added `DEMO_SCRIPT.md` to `.gitignore` to keep presentation notes personal.
