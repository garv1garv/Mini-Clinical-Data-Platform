"""Local privacy-preserving Web Dashboard & Query API server.

Usage:
    python serve.py
Then open http://127.0.0.1:8000 in your browser (100% local, zero data uploaded).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import uvicorn
from fastapi.responses import HTMLResponse, JSONResponse

from src.query.api import create_app

_DB_PATH = Path("output/clinical.duckdb")
_RECEIPT_PATH = Path("output/receipt.json")
_AUDIT_PATH = Path("output/audit.jsonl")

_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Mini Clinical Data Platform — Local Dashboard</title>
  <style>
    :root { --bg: #0b1220; --card: #121c30; --text: #e8eefc; --muted: #93a4c4;
            --accent: #38bdf8; --ok: #22c55e; --warn: #f59e0b; --err: #ef4444; }
    * { box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }
    body { margin: 0; background: var(--bg); color: var(--text); padding: 24px; }
    .wrap { max-width: 1020px; margin: 0 auto; }
    h1 { margin: 0 0 6px; font-size: 1.7rem; }
    .sub { color: var(--muted); margin-bottom: 22px; font-size: 0.95rem; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; }
    .card { background: var(--card); border: 1px solid #1e2e4d; border-radius: 12px;
            padding: 18px; margin-bottom: 16px; }
    .kpi { font-size: 2rem; font-weight: 700; color: var(--accent); }
    .label { color: var(--muted); font-size: 0.85rem; margin-bottom: 4px; }
    .badge { display: inline-block; padding: 3px 9px; border-radius: 999px; font-size: 0.78rem;
             font-weight: 600; background: #143528; color: var(--ok); }
    .bar-row { margin: 10px 0; }
    .bar-head { display: flex; justify-content: space-between; font-size: 0.9rem; margin-bottom: 4px; }
    .bar-bg { background: #1c2942; border-radius: 6px; height: 10px; overflow: hidden; }
    .bar-fill { background: linear-gradient(90deg, #0ea5e9, #22c55e); height: 100%; }
    label { display: block; font-size: 0.82rem; color: var(--muted); margin-bottom: 4px; }
    input, select { width: 100%; padding: 8px 10px; border-radius: 8px; border: 1px solid #2b3e63;
                    background: #0d1627; color: var(--text); }
    button { margin-top: 12px; padding: 9px 16px; border: 0; border-radius: 8px; cursor: pointer;
             background: var(--accent); color: #06131f; font-weight: 700; }
    button.sec { background: #263858; color: var(--text); margin-left: 8px; }
    pre { background: #09101d; border: 1px solid #1d2d4a; border-radius: 8px; padding: 12px;
          overflow-x: auto; font-size: 0.84rem; }
  </style>
</head>
<body>
<div class="wrap">
  <h1>Mini Clinical Data Platform</h1>
  <div class="sub">100% local · Pseudonymized · Date-shifted · Zero raw PII exported</div>

  <div class="grid">
    <div class="card">
      <div class="label">Research Question Answer</div>
      <div class="kpi" id="kpi-answer">—</div>
      <div class="label">Diabetes + Metformin + Age &ge;18 + HbA1c &gt;5.7% later</div>
    </div>
    <div class="card">
      <div class="label">Dual Verification (SQL &amp; pandas)</div>
      <div style="margin-top:8px"><span class="badge" id="kpi-verify">Checking...</span></div>
      <div class="label" style="margin-top:8px">Before &amp; after per-patient date shift</div>
    </div>
    <div class="card">
      <div class="label">Leak Canary</div>
      <div style="margin-top:8px"><span class="badge" id="kpi-canary">—</span></div>
      <div class="label" style="margin-top:8px">Scans outputs for IDs, SSNs, licenses, names, addresses</div>
    </div>
  </div>

  <div class="card">
    <h3 style="margin-top:0">Suppressed Cohort Funnel (Data Receipt)</h3>
    <div id="funnel"></div>
  </div>

  <div class="card">
    <h3 style="margin-top:0">Interactive Safe Query Explorer (<code>POST /query/count</code>)</h3>
    <div class="grid">
      <div>
        <label>Diagnosis SNOMED Code</label>
        <input id="f-diag" value="44054006" placeholder="e.g. 44054006" />
      </div>
      <div>
        <label>Generic Drug Name</label>
        <input id="f-drug" value="" placeholder="e.g. metformin" />
      </div>
      <div>
        <label>Lab LOINC Code</label>
        <input id="f-lab" value="" placeholder="e.g. 4548-4" />
      </div>
      <div>
        <label>Lab Value &gt;</label>
        <input id="f-gt" type="number" step="0.1" placeholder="e.g. 5.7" />
      </div>
    </div>
    <div style="margin-top:10px; display:flex; gap:18px; font-size:0.9rem;">
      <label style="display:flex;align-items:center;gap:6px;margin:0;color:var(--text)">
        <input type="checkbox" id="f-adult" style="width:auto" /> Adult at first metformin
      </label>
      <label style="display:flex;align-items:center;gap:6px;margin:0;color:var(--text)">
        <input type="checkbox" id="f-after" style="width:auto" /> Lab after first metformin
      </label>
    </div>
    <div>
      <button onclick="runQuery()">Run Safe Query</button>
      <button class="sec" onclick="presetResearch()">Preset: Research Question</button>
      <button class="sec" onclick="presetSingle()">Preset: Single-Patient Attack</button>
    </div>
    <pre id="q-out">Click "Run Safe Query" to query the pseudonymized DuckDB store.</pre>
  </div>

  <div class="card">
    <h3 style="margin-top:0">Normalization Rejects (Zero Silent Drops)</h3>
    <pre id="rejects">Loading...</pre>
  </div>
</div>

<script>
async function loadReceipt() {
  const res = await fetch('/api/receipt');
  const r = await res.json();
  document.getElementById('kpi-answer').textContent = r.research_question.answer_count;
  const v = r.research_question.verified_match;
  const ok = (v.sql_before_shift === v.pandas_before_shift &&
              v.sql_after_shift === v.pandas_after_shift &&
              v.sql_before_shift === v.sql_after_shift);
  document.getElementById('kpi-verify').textContent = ok ? '4/4 MATCH (' + v.sql_after_shift + ')' : 'MISMATCH';
  document.getElementById('kpi-canary').textContent = r.leak_canary;

  const f = r.cohort_funnel_suppressed;
  const maxN = Math.max(1, parseInt(f.total_patients, 10) || 1);
  const steps = [
    ['Total patients', f.total_patients, ''],
    ['With Diabetes (44054006)', f.with_diabetes, 'dropped: ' + f.dropped_diabetes],
    ['+ Metformin', f.with_diabetes_and_metformin, 'dropped: ' + f.dropped_metformin],
    ['+ Age >= 18 at first met', f.adult_at_first_metformin, 'dropped: ' + f.dropped_age],
    ['+ HbA1c > 5.7% later day', f.hba1c_above_threshold_after, 'dropped: ' + f.dropped_hba1c],
  ];
  document.getElementById('funnel').innerHTML = steps.map(([label, val, drop]) => {
    const num = parseInt(val, 10) || 0;
    const pct = Math.min(100, Math.round((num / maxN) * 100));
    return `<div class="bar-row">
      <div class="bar-head"><span>${label}</span><span><b>${val}</b> ${drop ? '('+drop+')' : ''}</span></div>
      <div class="bar-bg"><div class="bar-fill" style="width:${pct}%"></div></div>
    </div>`;
  }).join('');

  document.getElementById('rejects').textContent = JSON.stringify(r.normalization, null, 2);
}

function presetResearch() {
  document.getElementById('f-diag').value = '44054006';
  document.getElementById('f-drug').value = 'metformin';
  document.getElementById('f-lab').value = '4548-4';
  document.getElementById('f-gt').value = '5.7';
  document.getElementById('f-adult').checked = true;
  document.getElementById('f-after').checked = true;
  runQuery();
}

function presetSingle() {
  document.getElementById('f-diag').value = '44054006';
  document.getElementById('f-drug').value = '';
  document.getElementById('f-lab').value = '4548-4';
  document.getElementById('f-gt').value = '15.0';
  document.getElementById('f-adult').checked = false;
  document.getElementById('f-after').checked = false;
  runQuery();
}

async function runQuery() {
  const payload = {};
  const d = document.getElementById('f-diag').value.trim();
  const dr = document.getElementById('f-drug').value.trim();
  const l = document.getElementById('f-lab').value.trim();
  const gt = document.getElementById('f-gt').value.trim();
  if (d) payload.diagnosis_code = d;
  if (dr) payload.drug_name = dr;
  if (l) payload.lab_code = l;
  if (gt !== '') payload.lab_gt = Number(gt);
  if (document.getElementById('f-adult').checked) payload.adult_metformin_only = true;
  if (document.getElementById('f-after').checked) payload.lab_after_first_metformin = true;

  const res = await fetch('/query/count', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
  const body = await res.json();
  document.getElementById('q-out').textContent =
    `HTTP ${res.status}\n` + JSON.stringify(body, null, 2);
}

loadReceipt();
</script>
</body>
</html>
"""


def build_server_app() -> Any:
    if not _DB_PATH.is_file() or not _RECEIPT_PATH.is_file():
        raise FileNotFoundError(
            "Run `python run.py --data coherent-clinical-data-csv` first to generate output/."
        )
    con = duckdb.connect(str(_DB_PATH), read_only=True)
    app = create_app(con, audit_path=_AUDIT_PATH)

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> str:
        return _DASHBOARD_HTML

    @app.get("/api/receipt")
    def get_receipt() -> JSONResponse:
        return JSONResponse(json.loads(_RECEIPT_PATH.read_text(encoding="utf-8")))

    return app


if __name__ == "__main__":
    uvicorn.run(build_server_app(), host="127.0.0.1", port=8000)
