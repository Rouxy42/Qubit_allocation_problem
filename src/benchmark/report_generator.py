# -*- coding: utf-8 -*-
"""
Générateur de rapport HTML dynamique V2 pour le benchmark Qubit Allocation Problem.
Lit tous les *.csv de `src/benchmark/runs/` et les fichiers `src/solutions/GroupeC_Challenge_*.txt`,
puis génère un dashboard HTML autonome (`benchmark_report.html`) avec Chart.js.
"""

import csv
import glob
import json
import math
import os
import re
from datetime import datetime


CSV_FIELDS = [
    "run_id",
    "timestamp_iso",
    "timestamp_label",
    "auteur",
    "git_branch",
    "git_commit",
    "git_dirty",
    "note",
    "nb_runs",
    "instance",
    "n",
    "m",
    "algo",
    "nom_affiche",
    "cout_min",
    "cout_moy",
    "cout_max",
    "cout_std",
    "temps_moy",
    "temps_min",
    "temps_max",
    "evals_moy",
    "meilleur_mapping",
]


def _to_number(val, default=0.0):
    if val is None or val == "":
        return default
    try:
        f = float(val)
        return int(f) if f.is_integer() else f
    except ValueError:
        return default


def charger_historique_csv(csv_or_dir):
    """Charge un fichier CSV ou tous les *.csv d'un dossier sous forme de liste de dicts typés."""
    if os.path.isdir(csv_or_dir):
        csv_files = sorted(glob.glob(os.path.join(csv_or_dir, "*.csv")))
    elif os.path.exists(csv_or_dir):
        csv_files = [csv_or_dir]
    else:
        return []

    rows = []
    for csv_path in csv_files:
        with open(csv_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows.append({
                    "run_id": row.get("run_id", ""),
                    "timestamp_iso": row.get("timestamp_iso", ""),
                    "timestamp_label": row.get("timestamp_label", row.get("run_id", "")),
                    "auteur": row.get("auteur", ""),
                    "git_branch": row.get("git_branch", "unknown"),
                    "git_commit": row.get("git_commit", "unknown"),
                    "git_dirty": row.get("git_dirty", "clean"),
                    "note": row.get("note", ""),
                    "nb_runs": int(_to_number(row.get("nb_runs"), 1)),
                    "instance": int(_to_number(row.get("instance"), 0)),
                    "n": int(_to_number(row.get("n"), 0)),
                    "m": int(_to_number(row.get("m"), 0)),
                    "algo": row.get("algo", ""),
                    "nom_affiche": row.get("nom_affiche", row.get("algo", "")),
                    "cout_min": _to_number(row.get("cout_min")),
                    "cout_moy": float(_to_number(row.get("cout_moy"))),
                    "cout_max": _to_number(row.get("cout_max")),
                    "cout_std": float(_to_number(row.get("cout_std"))),
                    "temps_moy": float(_to_number(row.get("temps_moy"))),
                    "temps_min": float(_to_number(row.get("temps_min"))),
                    "temps_max": float(_to_number(row.get("temps_max"))),
                    "evals_moy": float(_to_number(row.get("evals_moy"))),
                    "meilleur_mapping": row.get("meilleur_mapping", ""),
                })
    rows.sort(key=lambda r: (r["timestamp_iso"] or r["run_id"], r["instance"], r["algo"]))
    return rows


def charger_records_challenge(base_dir, nom_groupe="GroupeC"):
    """Lit les fichiers GroupeC_Challenge_X.txt existants."""
    records = {}
    pattern = os.path.join(base_dir, f"{nom_groupe}_Challenge_*.txt")
    for path in sorted(glob.glob(pattern)):
        match = re.search(r"_Challenge_(\d+)\.txt$", path)
        if not match:
            continue
        inst = int(match.group(1))
        try:
            with open(path, "r", encoding="utf-8") as f:
                tokens = f.read().strip().split()
            if tokens:
                records[inst] = {
                    "instance": inst,
                    "cout": _to_number(tokens[-1]),
                    "mapping": " ".join(tokens[:-1]),
                    "fichier": os.path.basename(path),
                }
        except OSError:
            continue
    return records


def calculer_classement_global(rows, w_cout=3.0, w_temps=1.0):
    """Calcule le classement global des algos (dernier run connu par couple algo/instance)."""
    if not rows:
        return []

    latest = {}
    for r in rows:
        if r["instance"]:
            latest[(r["instance"], r["algo"])] = r
    consol = list(latest.values())
    if not consol:
        return []

    min_c, min_t = {}, {}
    for r in consol:
        inst = r["instance"]
        min_c[inst] = min(min_c.get(inst, float("inf")), float(r["cout_min"]))
        min_t[inst] = min(min_t.get(inst, float("inf")), float(r["temps_moy"]))

    scores = {}
    for r in consol:
        inst = r["instance"]
        nc = float(r["cout_min"]) / max(min_c[inst], 1e-6)
        nt = float(r["temps_moy"]) / max(min_t[inst], 1e-6)
        scores[id(r)] = w_cout * math.log(1.0 + nc) + w_temps * math.log(1.0 + nt)

    ranks = {}
    instances = sorted(min_c.keys())
    for inst in instances:
        inst_rows = sorted([r for r in consol if r["instance"] == inst], key=lambda x: scores[id(x)])
        for idx, r in enumerate(inst_rows, start=1):
            ranks[id(r)] = idx

    by_algo = {}
    for r in consol:
        by_algo.setdefault(r["algo"], []).append(r)

    ranking = []
    for algo, algo_rows in by_algo.items():
        avg_score = sum(scores[id(r)] for r in algo_rows) / len(algo_rows)
        avg_rank = sum(ranks[id(r)] for r in algo_rows) / len(algo_rows)
        ranking.append({
            "algo": algo,
            "avg_score": avg_score,
            "avg_rank": avg_rank,
            "count": len(algo_rows),
            "total_instances": len(instances),
            "by_inst": {r["instance"]: r for r in algo_rows},
        })

    ranking.sort(key=lambda x: (x["avg_score"], -x["count"]))
    return ranking


def generer_details_solutions(csv_path, solutions_dir, nom_groupe="GroupeC"):
    """Génère un fichier détaillé Instance_X_details.txt par instance sans modifier les .txt officiels."""
    rows = charger_historique_csv(csv_path)
    records = charger_records_challenge(solutions_dir, nom_groupe=nom_groupe)
    if not rows and not records:
        return []

    os.makedirs(solutions_dir, exist_ok=True)
    ranking = calculer_classement_global(rows)
    best_global = ranking[0] if ranking else None

    # Meilleur run CSV par instance
    best_csv_by_inst = {}
    for r in rows:
        inst = r["instance"]
        if not inst:
            continue
        prev = best_csv_by_inst.get(inst)
        if prev is None or float(r["cout_min"]) < float(prev["cout_min"]) or (
            float(r["cout_min"]) == float(prev["cout_min"]) and float(r["temps_moy"]) < float(prev["temps_moy"])
        ):
            best_csv_by_inst[inst] = r

    all_instances = sorted(set(best_csv_by_inst.keys()) | set(records.keys()))
    generated_files = []

    for inst in all_instances:
        csv_best = best_csv_by_inst.get(inst)
        txt_rec = records.get(inst)
        n = csv_best["n"] if csv_best else "?"
        m = csv_best["m"] if csv_best else "?"

        lines = [
            "================================================================",
            f"INSTANCE {inst} (n={n}, m={m}) — DÉTAILS DES SOLUTIONS",
            "================================================================",
            "",
            f"1) RECORD ABSOLU SUR L'INSTANCE {inst}",
            "----------------------------------------------------------------",
        ]

        if txt_rec and (not csv_best or float(txt_rec["cout"]) < float(csv_best["cout_min"])):
            lines.extend([
                f"Coût record      : {txt_rec['cout']}",
                f"Mapping          : {txt_rec['mapping']}",
                f"Source           : {txt_rec['fichier']} (antérieur aux runs CSV actuels)",
            ])
        elif csv_best:
            lines.extend([
                f"Coût record      : {csv_best['cout_min']}",
                f"Mapping          : {csv_best['meilleur_mapping']}",
                f"Algorithme       : {csv_best['algo']} ({csv_best['nom_affiche']})",
                f"Auteur           : {csv_best['auteur'] or '-'}",
                f"Date             : {csv_best['timestamp_label']}",
                f"Version Git      : {csv_best['git_branch']} @ {csv_best['git_commit']} ({csv_best['git_dirty']})",
                f"Note benchmark   : {csv_best['note'] or '-'}",
                f"Run ID           : {csv_best['run_id']}",
            ])
        else:
            lines.append("Aucun record enregistré.")

        lines.extend([
            "",
            "2) MEILLEUR ALGORITHME GLOBAL (SCORE QUALITÉ+TEMPS À RENDRE)",
            "----------------------------------------------------------------",
        ])

        if best_global:
            g_row = best_global["by_inst"].get(inst)
            lines.append(
                f"Meilleur algo global : {best_global['algo']} "
                f"(Score moy: {best_global['avg_score']:.3f} | "
                f"Rang moy: {best_global['avg_rank']:.2f} | "
                f"{best_global['count']}/{best_global['total_instances']} instances)"
            )
            if g_row:
                lines.extend([
                    f"Coût sur Inst {inst}     : {g_row['cout_min']} (moy: {g_row['cout_moy']:.2f}, std: {g_row['cout_std']:.2f}, temps moy: {g_row['temps_moy']:.2f}s)",
                    f"Mapping              : {g_row['meilleur_mapping']}",
                    f"Auteur               : {g_row['auteur'] or '-'}",
                    f"Date                 : {g_row['timestamp_label']}",
                    f"Version Git          : {g_row['git_branch']} @ {g_row['git_commit']} ({g_row['git_dirty']})",
                    f"Note benchmark       : {g_row['note'] or '-'}",
                    f"Run ID               : {g_row['run_id']}",
                ])
            else:
                lines.append(f"(Pas encore exécuté sur l'instance {inst})")
        else:
            lines.append("Aucun run CSV disponible pour calculer le classement global.")

        out_path = os.path.join(solutions_dir, f"Instance_{inst}_details.txt")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        generated_files.append(out_path)

    return generated_files


def generate_html_report(
    csv_path="runs",
    output_html="benchmark_report.html",
    nom_groupe="GroupeC",
    records_dir=None,
):
    """Génère le rapport HTML autonome à partir des runs CSV et des fichiers Challenge."""
    base_dir = records_dir or (os.path.dirname(os.path.abspath(csv_path)) or ".")
    rows = charger_historique_csv(csv_path)
    records = charger_records_challenge(base_dir, nom_groupe=nom_groupe)
    generated_at = datetime.now().strftime("%d/%m/%Y à %H:%M:%S")

    payload = {
        "rows": rows,
        "records": records,
        "generated_at": generated_at,
        "csv_filename": os.path.basename(csv_path),
    }
    payload_json = json.dumps(payload, ensure_ascii=False)

    html = _HTML_TEMPLATE.replace("__BENCHMARK_DATA_JSON__", payload_json)

    tmp_html = f"{output_html}.tmp"
    with open(tmp_html, "w", encoding="utf-8") as f:
        f.write(html)
    os.replace(tmp_html, output_html)

    return output_html


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Benchmark Qubit Allocation — Dashboard V2</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
  <style>
    :root {
      --bg: #0b1120;
      --surface: #131c2e;
      --surface-2: #1c2840;
      --border: #293548;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --green: #34d399;
      --red: #f87171;
      --amber: #fbbf24;
      --purple: #a78bfa;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .container {
      max-width: 1460px;
      margin: 0 auto;
      padding: 22px 24px;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 14px;
      margin-bottom: 18px;
      padding-bottom: 14px;
      border-bottom: 1px solid var(--border);
    }
    h1 {
      margin: 0;
      font-size: 1.45rem;
      font-weight: 700;
      letter-spacing: -0.02em;
    }
    .subtitle {
      color: var(--muted);
      font-size: 0.85rem;
    }
    .header-actions {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .btn {
      background: var(--surface);
      color: var(--text);
      border: 1px solid var(--border);
      padding: 7px 13px;
      border-radius: 8px;
      cursor: pointer;
      font-size: 0.84rem;
      font-weight: 500;
      transition: background 0.15s, border-color 0.15s;
    }
    .btn:hover { background: var(--surface-2); border-color: var(--accent); }
    .btn-sm { padding: 4px 9px; font-size: 0.78rem; }
    .btn-primary {
      background: rgba(56, 189, 248, 0.14);
      border-color: var(--accent);
      color: var(--accent);
    }
    .controls {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 14px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px 16px;
      margin-bottom: 18px;
    }
    .control-group label {
      display: block;
      font-size: 0.74rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--muted);
      margin-bottom: 6px;
      font-weight: 600;
    }
    select, input[type="number"] {
      width: 100%;
      background: var(--bg);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 7px 10px;
      font-size: 0.88rem;
    }
    .checkbox-row {
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 7px 10px;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      cursor: pointer;
      font-size: 0.88rem;
      user-select: none;
    }
    .checkbox-row input { width: 16px; height: 16px; accent-color: var(--accent); cursor: pointer; }
    .algo-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 10px 16px;
      margin-bottom: 18px;
    }
    .algo-bar-title {
      font-size: 0.75rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--muted);
      font-weight: 600;
      margin-right: 4px;
    }
    .pill-list { display: flex; flex-wrap: wrap; gap: 6px; flex: 1; }
    .pill {
      padding: 4px 11px;
      border-radius: 999px;
      font-size: 0.8rem;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--muted);
      cursor: pointer;
      user-select: none;
      transition: all 0.12s;
    }
    .pill.active {
      background: rgba(56, 189, 248, 0.16);
      border-color: var(--accent);
      color: var(--text);
    }
    .tabs {
      display: flex;
      gap: 8px;
      margin-bottom: 18px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 10px;
    }
    .tab-btn {
      background: transparent;
      border: 1px solid transparent;
      color: var(--muted);
      padding: 8px 16px;
      border-radius: 8px;
      cursor: pointer;
      font-size: 0.92rem;
      font-weight: 600;
    }
    .tab-btn.active {
      background: var(--surface);
      border-color: var(--border);
      color: var(--accent);
    }
    .tab-panel { display: none; }
    .tab-panel.active { display: block; }
    .charts-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 18px;
      margin-bottom: 20px;
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px 18px;
      margin-bottom: 18px;
    }
    .charts-grid .card { margin-bottom: 0; }
    .card h2 {
      margin: 0 0 10px;
      font-size: 1rem;
      font-weight: 600;
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }
    .formula-controls {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 10px;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px;
      margin-bottom: 10px;
    }
    .formula-preview {
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 0.8rem;
      color: var(--accent);
      background: rgba(56, 189, 248, 0.08);
      border: 1px solid rgba(56, 189, 248, 0.25);
      border-radius: 8px;
      padding: 6px 10px;
      margin-bottom: 10px;
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }
    .ranking-strip {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 8px;
      margin-top: 12px;
    }
    .rank-chip {
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 11px;
      font-size: 0.82rem;
    }
    .rank-chip.best {
      border-width: 2px;
    }
    .algo-dot {
      display: inline-block;
      width: 9px;
      height: 9px;
      border-radius: 50%;
      margin-right: 6px;
      vertical-align: middle;
    }
    .score-explain {
      margin-top: 12px;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px 14px;
      font-size: 0.83rem;
      color: var(--muted);
    }
    .score-explain summary {
      cursor: pointer;
      color: var(--text);
      font-weight: 600;
      user-select: none;
    }
    .score-explain ul { margin: 8px 0 0; padding-left: 18px; }
    .score-explain li { margin-bottom: 4px; }
    .chart-wrap {
      position: relative;
      height: 360px;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.86rem;
    }
    th, td {
      padding: 9px 10px;
      text-align: left;
      border-bottom: 1px solid var(--border);
    }
    th {
      color: var(--muted);
      font-weight: 600;
      font-size: 0.75rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      cursor: pointer;
      user-select: none;
    }
    th:hover { color: var(--text); }
    tr:hover td { background: rgba(255, 255, 255, 0.025); }
    .badge {
      display: inline-block;
      padding: 2px 7px;
      border-radius: 6px;
      font-size: 0.74rem;
      font-weight: 600;
    }
    .badge-good { background: rgba(52, 211, 153, 0.16); color: var(--green); }
    .badge-bad { background: rgba(248, 113, 113, 0.16); color: var(--red); }
    .badge-neutral { background: rgba(148, 163, 184, 0.16); color: var(--muted); }
    .badge-warn { background: rgba(251, 191, 36, 0.16); color: var(--amber); }
    .mono {
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 0.78rem;
    }
    .mapping-cell {
      max-width: 240px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      cursor: pointer;
    }
    .empty-state {
      text-align: center;
      padding: 48px 20px;
      color: var(--muted);
      background: var(--surface);
      border: 1px dashed var(--border);
      border-radius: 12px;
    }
    @media (max-width: 980px) {
      .charts-grid { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>Qubit Allocation — Benchmark &amp; Suivi des Versions</h1>
        <div class="subtitle" id="subtitle-info">Chargement...</div>
      </div>
      <div class="header-actions">
        <label class="btn btn-primary" for="csv-upload">Importer un CSV</label>
        <input id="csv-upload" type="file" accept=".csv" style="display:none" />
      </div>
    </header>

    <div id="empty-container" class="empty-state" style="display:none">
      <h2>Aucune donnée de benchmark disponible</h2>
      <p>Lancez <code>python3 src/benchmark/benchmark.py</code> ou importez un fichier CSV.</p>
    </div>

    <div id="main-content" style="display:none">
      <div class="controls">
        <div class="control-group">
          <label for="run-select">Version du benchmark</label>
          <select id="run-select"></select>
        </div>
        <div class="control-group">
          <label for="baseline-select">Comparer avec (Baseline)</label>
          <select id="baseline-select"></select>
        </div>
        <div class="control-group">
          <label for="scope-select">Instance affichée</label>
          <select id="scope-select"></select>
        </div>
        <div class="control-group">
          <label>Lisibilité</label>
          <label class="checkbox-row" for="toggle-mean">
            <input type="checkbox" id="toggle-mean" />
            <span>Afficher la moyenne (± std)</span>
          </label>
        </div>
      </div>

      <div class="algo-bar">
        <span class="algo-bar-title">Algorithmes :</span>
        <div class="pill-list" id="algo-pills"></div>
        <button class="btn btn-sm" id="btn-algos-all" type="button">Tous</button>
        <button class="btn btn-sm" id="btn-algos-none" type="button">Aucun</button>
      </div>

      <div class="tabs">
        <button class="tab-btn active" data-tab="snapshot">Comparatif</button>
        <button class="tab-btn" data-tab="records">Records globaux</button>
        <button class="tab-btn" data-tab="evolution">Historique des versions</button>
      </div>

      <!-- ONGLET 1 : COMPARATIF -->
      <section id="tab-snapshot" class="tab-panel active">
        <div class="charts-grid">
          <div class="card">
            <h2>
              <span>1. Coût minimal obtenu</span>
              <span class="subtitle" id="cost-subtitle">Plus bas = meilleur</span>
            </h2>
            <div class="chart-wrap" id="wrap-cost"><canvas id="chart-cost"></canvas></div>
          </div>

          <div class="card">
            <h2>
              <span>2. Temps d'exécution moyen (s)</span>
              <span class="subtitle">Plus bas = plus rapide</span>
            </h2>
            <div class="chart-wrap" id="wrap-time"><canvas id="chart-time"></canvas></div>
          </div>
        </div>

        <div class="card">
          <h2>
            <span>3. Score global Qualité + Temps (plus bas = meilleur)</span>
            <span class="subtitle" id="ratio-scope-label">Classement multi-algos</span>
          </h2>
          <div class="formula-controls">
            <div class="control-group">
              <label for="ratio-mode">Formule</label>
              <select id="ratio-mode">
                <option value="weighted_sum">Somme pondérée : w₁·f(Coût) + w₂·f(Temps)</option>
                <option value="weighted_product">Produit pondéré : f(Coût)^w₁ × f(Temps)^w₂</option>
                <option value="cost_over_time">Rapport : (w₁·f(Coût)) / (w₂·f(Temps))</option>
                <option value="time_over_cost">Rapport : (w₁·f(Temps)) / (w₂·f(Coût))</option>
              </select>
            </div>
            <div class="control-group">
              <label for="ratio-fn">Fonction f(x)</label>
              <select id="ratio-fn">
                <option value="ln">Logarithmique : ln(1 + x)</option>
                <option value="linear">Linéaire : x</option>
                <option value="log10">Log10 : log10(1 + x)</option>
                <option value="sqrt">Racine carrée : √x</option>
              </select>
            </div>
            <div class="control-group">
              <label for="ratio-w-num" id="label-w1">Poids Coût (w₁)</label>
              <input id="ratio-w-num" type="number" step="0.5" min="0" value="3" />
            </div>
            <div class="control-group">
              <label for="ratio-w-den" id="label-w2">Poids Temps (w₂)</label>
              <input id="ratio-w-den" type="number" step="0.5" min="0.01" value="1" />
            </div>
            <div class="control-group">
              <label>Multi-instances</label>
              <label class="checkbox-row" for="ratio-normalize">
                <input type="checkbox" id="ratio-normalize" checked />
                <span>Normaliser par instance</span>
              </label>
            </div>
          </div>
          <div class="formula-preview">
            <span id="formula-text">Score = ...</span>
            <span id="formula-hint">...</span>
          </div>
          <div class="chart-wrap" id="wrap-ratio" style="height:370px"><canvas id="chart-ratio"></canvas></div>
          <div class="ranking-strip" id="ratio-ranking"></div>
          <details class="score-explain">
            <summary>Comment est calculé et interprété ce Score de Qualité ?</summary>
            <div style="margin-top:10px; display:grid; gap:10px;">
              <div>
                <strong>Objectif :</strong> classer les algorithmes en combinant <strong>la qualité du mapping</strong> (<code>cout_min</code>, le plus bas possible) et <strong>la rapidité</strong> (<code>temps_moy</code>, le plus bas possible) sur toutes les instances.
              </div>
              <ul>
                <li>
                  <strong>Étape 1 — Normalisation par instance (si cochée) :</strong>
                  pour chaque instance, on divise les valeurs par le meilleur score observé sur cette instance :<br />
                  <code>C_norm = cout_min / min_inst(cout_min)</code> et <code>T_norm = temps_moy / min_inst(temps_moy)</code>.<br />
                  Une valeur de <code>1.00</code> signifie « égal au meilleur algo de cette instance », <code>1.10</code> = « 10 % moins bon », <code>2.00</code> = « 2× moins bon ».
                  Cela permet de comparer équitablement l'Instance 1 (coût ~30) et l'Instance 3 (coût ~110) ou l'Instance 5 (coût ~310).
                </li>
                <li>
                  <strong>Étape 2 — Choix de la fonction <code>f(x)</code> :</strong>
                  <ul>
                    <li><code>ln(1 + x)</code> <em>(recommandée)</em> : amortit les gros écarts de temps. Par exemple, un algo 2× plus lent mais avec un meilleur coût n'est pas écrasé, tout en pénalisant les algos inutilement longs (300s+). Le <code>+ 1</code> garantit que <code>ln(1 + x) ≥ 0</code> même si un temps est &lt; 1s en mode non normalisé.</li>
                    <li><code>log10(1 + x)</code> : même principe en base 10.</li>
                    <li><code>√x</code> : compromis intermédiaire entre logarithmique et linéaire.</li>
                    <li><code>Linéaire (x)</code> : pénalité strictement proportionnelle (utile avec un poids coût élevé, ex. <code>w₁ = 5, w₂ = 1</code>, où perdre 1 % de coût pèse autant que perdre 5 % de temps).</li>
                  </ul>
                </li>
                <li>
                  <strong>Étape 3 — Formules et poids <code>w₁</code> / <code>w₂</code> :</strong>
                  <ul>
                    <li><strong>Somme pondérée (défaut) :</strong> <code>w₁·f(C) + w₂·f(T)</code> — <strong>plus bas = meilleur</strong>. Avec <code>w₁ = 3, w₂ = 1</code>, la qualité du circuit compte 3× plus que la vitesse.</li>
                    <li><strong>Produit pondéré :</strong> <code>f(C)^w₁ × f(T)^w₂</code> — <strong>plus bas = meilleur</strong>, pénalise davantage un algo très mauvais sur l'un des deux critères.</li>
                    <li><strong>Rapports <code>Coût/Temps</code> et <code>Temps/Coût</code> :</strong> fournis pour exploration, mais attention : comme on veut minimiser les <em>deux</em> grandeurs, une division peut être trompeuse (un temps énorme réduit artificiellement <code>Coût/Temps</code>).</li>
                  </ul>
                </li>
                <li>
                  <strong>Exemple concret (avec normalisation, <code>ln(1+x)</code>, <code>w₁=3, w₂=1</code>) :</strong>
                  si sur une instance le record de coût est <code>30</code> et le temps mini est <code>10s</code> :
                  <ul>
                    <li>Un algo à <code>Coût=30, Temps=12s</code> → <code>C_norm=1.00, T_norm=1.20</code> → Score = <code>3·ln(2.00) + 1·ln(2.20) = 2.079 + 0.788 = <strong>2.867</strong></code>.</li>
                    <li>Un algo à <code>Coût=33, Temps=10s</code> → <code>C_norm=1.10, T_norm=1.00</code> → Score = <code>3·ln(2.10) + 1·ln(2.00) = 2.226 + 0.693 = <strong>2.919</strong></code>.</li>
                  </ul>
                  Le premier gagne car il obtient un meilleur circuit (+10 % meilleur) pour seulement +2s.
                </li>
                <li>
                  <strong>Bien lire le podium (<code>Score moy</code> vs <code>Rang moy</code> vs <code>k/N inst.</code>) :</strong>
                  <ul>
                    <li><strong><code>Score moy</code></strong> (point losange <em>Moyenne globale</em> à droite) : moyenne des scores obtenus par l'algo sur ses instances testées — mesure l'<em>amplitude</em> des performances.</li>
                    <li><strong><code>Rang moy</code></strong> : moyenne de sa position (1er, 2e, 3e…) sur chaque instance — mesure la <em>régularité</em> sans être faussée par une seule instance atypique.</li>
                    <li><strong><code>k/N inst.</code></strong> : nombre d'instances sur lesquelles l'algo a réellement tourné. Pour une comparaison 100 % équitable, vérifiez que les algos comparés ont tous <code>N/N inst.</code> !</li>
                  </ul>
                </li>
              </ul>
            </div>
          </details>
        </div>

        <div class="card">
          <h2>
            <span>4. Nombre d'évaluations Qiskit</span>
            <span class="subtitle">Appels réels moyens par run</span>
          </h2>
          <div class="chart-wrap" id="wrap-evals"><canvas id="chart-evals"></canvas></div>
        </div>

        <div class="card">
          <h2>Détails des résultats <span class="subtitle">(cliquer sur une colonne pour trier)</span></h2>
          <div style="overflow-x:auto">
            <table id="snapshot-table">
              <thead>
                <tr>
                  <th data-sort="instance">Instance</th>
                  <th data-sort="algo">Algorithme</th>
                  <th data-sort="cout_min">Coût Min</th>
                  <th class="col-mean" data-sort="cout_moy">Coût Moy ± Std</th>
                  <th class="col-mean" data-sort="cout_max">Coût Max</th>
                  <th data-sort="temps_moy">Temps Moy</th>
                  <th data-sort="ratio_score">Score Ratio</th>
                  <th data-sort="evals_moy">Évals Qiskit</th>
                  <th>Meilleur Mapping</th>
                </tr>
              </thead>
              <tbody></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- ONGLET 2 : RECORDS GLOBAUX -->
      <section id="tab-records" class="tab-panel">
        <div class="card">
          <h2>
            <span>Records globaux par instance</span>
            <span class="subtitle">Calculés dynamiquement depuis tous les runs/*.csv et solutions/*.txt</span>
          </h2>
          <div style="overflow-x:auto">
            <table id="records-table">
              <thead>
                <tr>
                  <th>Instance</th>
                  <th>Meilleur Coût</th>
                  <th>Algorithme(s)</th>
                  <th>Auteur &amp; Date</th>
                  <th>Fichier .txt</th>
                  <th>Meilleur Mapping (clic pour copier)</th>
                </tr>
              </thead>
              <tbody></tbody>
            </table>
          </div>
        </div>
      </section>

      <!-- ONGLET 3 : HISTORIQUE DES VERSIONS -->
      <section id="tab-evolution" class="tab-panel">
        <div class="controls" style="margin-bottom:18px">
          <div class="control-group">
            <label for="evo-metric">Métrique suivie</label>
            <select id="evo-metric">
              <option value="cout_min">Meilleur coût (cout_min)</option>
              <option value="cout_moy">Coût moyen (cout_moy)</option>
              <option value="temps_moy">Temps moyen (s)</option>
              <option value="evals_moy">Évaluations Qiskit moyennes</option>
            </select>
          </div>
          <div class="control-group">
            <label for="evo-instance">Instance</label>
            <select id="evo-instance"></select>
          </div>
        </div>

        <div class="card">
          <h2>Évolution chronologique des versions</h2>
          <div class="chart-wrap" style="height:360px"><canvas id="chart-evolution"></canvas></div>
        </div>

        <div class="card">
          <h2>Journal des lancements</h2>
          <div style="overflow-x:auto">
            <table id="history-table">
              <thead>
                <tr>
                  <th>Date &amp; Heure</th>
                  <th>Auteur</th>
                  <th>Branche</th>
                  <th>Commit</th>
                  <th>Note</th>
                  <th>Algos</th>
                  <th>Instances</th>
                  <th>Runs</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody></tbody>
            </table>
          </div>
        </div>
      </section>
    </div>
  </div>

  <script>
    const INITIAL_DATA = __BENCHMARK_DATA_JSON__;

    const LATEST_PER_ALGO_ID = "__LATEST_PER_ALGO__";
    const BEST_PER_ALGO_ID = "__BEST_PER_ALGO__";
    const ALL_INSTANCES_ID = "__ALL__";

    const PALETTE = [
      "#38bdf8", // Cyan vif
      "#f43f5e", // Rouge framboise
      "#22c55e", // Vert franc
      "#facc15", // Jaune vif
      "#c084fc", // Violet clair
      "#fb923c", // Orange vif
      "#e2e8f0", // Blanc perle
      "#ec4899", // Magenta
      "#a3e635", // Vert citron
      "#2dd4bf", // Turquoise
      "#818cf8", // Indigo
      "#fbbf24"  // Ambre
    ];

    const LINE_DASHES = [
      [],
      [8, 4],
      [2, 3],
      [10, 4, 2, 4],
      [14, 5],
      [5, 5]
    ];

    const POINT_STYLES = ["circle", "triangle", "rect", "star", "crossRot", "rectRounded"];

    let state = {
      rows: INITIAL_DATA.rows || [],
      records: INITIAL_DATA.records || {},
      generatedAt: INITIAL_DATA.generated_at || "",
      runs: [],
      selectedRunId: LATEST_PER_ALGO_ID,
      baselineRunId: "",
      selectedScope: ALL_INSTANCES_ID,
      showMean: false,
      activeAlgos: new Set(),
      allAlgos: [],
      allInstances: [],
      sortKey: "instance",
      sortAsc: true,
      charts: {}
    };

    function algoIndex(algo) {
      const idx = state.allAlgos.indexOf(algo);
      return idx >= 0 ? idx : 0;
    }

    function algoColor(algo) {
      return PALETTE[algoIndex(algo) % PALETTE.length];
    }

    function algoDash(algo) {
      return LINE_DASHES[algoIndex(algo) % LINE_DASHES.length];
    }

    function algoPointStyle(algo) {
      return POINT_STYLES[algoIndex(algo) % POINT_STYLES.length];
    }

    function algoSwatchSvg(algo) {
      const c = algoColor(algo);
      const dash = algoDash(algo);
      const dashAttr = dash.length ? `stroke-dasharray="${dash.join(",")}"` : "";
      return `<svg width="26" height="12" viewBox="0 0 26 12" style="vertical-align:middle;margin-right:6px"><line x1="1" y1="6" x2="25" y2="6" stroke="${c}" stroke-width="2.4" ${dashAttr}/><circle cx="13" cy="6" r="3" fill="${c}" stroke="#0b1120" stroke-width="1"/></svg>`;
    }

    function parseCSV(text) {
      const lines = text.trim().split(/\r?\n/);
      if (lines.length < 2) return [];
      const splitCSVLine = (line) => {
        const res = [];
        let cur = "";
        let inQuotes = false;
        for (let i = 0; i < line.length; i++) {
          const ch = line[i];
          if (ch === '"') {
            if (inQuotes && line[i + 1] === '"') { cur += '"'; i++; }
            else inQuotes = !inQuotes;
          } else if (ch === ',' && !inQuotes) {
            res.push(cur); cur = "";
          } else {
            cur += ch;
          }
        }
        res.push(cur);
        return res;
      };
      const headers = splitCSVLine(lines[0]);
      return lines.slice(1).filter(Boolean).map(line => {
        const vals = splitCSVLine(line);
        const obj = {};
        headers.forEach((h, i) => obj[h] = vals[i] ?? "");
        const num = (v, d = 0) => (v === "" || v === undefined || isNaN(Number(v))) ? d : Number(v);
        return {
          run_id: obj.run_id || "",
          timestamp_iso: obj.timestamp_iso || "",
          timestamp_label: obj.timestamp_label || obj.run_id || "",
          auteur: obj.auteur || "",
          git_branch: obj.git_branch || "unknown",
          git_commit: obj.git_commit || "unknown",
          git_dirty: obj.git_dirty || "clean",
          note: obj.note || "",
          nb_runs: num(obj.nb_runs, 1),
          instance: num(obj.instance, 0),
          n: num(obj.n, 0),
          m: num(obj.m, 0),
          algo: obj.algo || "",
          nom_affiche: obj.nom_affiche || obj.algo || "",
          cout_min: num(obj.cout_min),
          cout_moy: num(obj.cout_moy),
          cout_max: num(obj.cout_max),
          cout_std: num(obj.cout_std),
          temps_moy: num(obj.temps_moy),
          temps_min: num(obj.temps_min),
          temps_max: num(obj.temps_max),
          evals_moy: num(obj.evals_moy),
          meilleur_mapping: obj.meilleur_mapping || ""
        };
      });
    }

    function buildRunsIndex() {
      const map = new Map();
      for (const r of state.rows) {
        if (!map.has(r.run_id)) {
          map.set(r.run_id, {
            run_id: r.run_id,
            timestamp_iso: r.timestamp_iso,
            timestamp_label: r.timestamp_label,
            auteur: r.auteur || "",
            git_branch: r.git_branch,
            git_commit: r.git_commit,
            git_dirty: r.git_dirty,
            note: r.note,
            nb_runs: r.nb_runs,
            algos: new Set(),
            instances: new Set()
          });
        }
        const entry = map.get(r.run_id);
        entry.algos.add(r.algo);
        entry.instances.add(r.instance);
      }
      state.runs = Array.from(map.values()).sort((a, b) =>
        (a.timestamp_iso || a.run_id).localeCompare(b.timestamp_iso || b.run_id)
      );
    }

    function formatRunOption(run) {
      const dirty = run.git_dirty === "dirty" ? "*" : "";
      const auteur = run.auteur ? ` • ${run.auteur}` : "";
      const note = run.note ? ` — "${run.note}"` : "";
      return `${run.timestamp_label}${auteur} • ${run.git_branch} @ ${run.git_commit}${dirty}${note}`;
    }

    function initControls() {
      buildRunsIndex();
      const emptyEl = document.getElementById("empty-container");
      const mainEl = document.getElementById("main-content");
      const subEl = document.getElementById("subtitle-info");

      if (state.rows.length === 0) {
        emptyEl.style.display = "block";
        mainEl.style.display = "none";
        subEl.textContent = `Rapport généré le ${state.generatedAt} • Aucune donnée`;
        return;
      }

      emptyEl.style.display = "none";
      mainEl.style.display = "block";

      state.allAlgos = Array.from(new Set(state.rows.map(r => r.algo))).sort();
      state.allInstances = Array.from(new Set(state.rows.map(r => r.instance))).sort((a, b) => a - b);
      state.activeAlgos = new Set(state.allAlgos);

      subEl.textContent = `Mis à jour le ${state.generatedAt} • ${state.runs.length} lancement(s) • ${state.allAlgos.length} algos • ${state.allInstances.length} instances`;

      const runSelect = document.getElementById("run-select");
      const baseSelect = document.getElementById("baseline-select");
      runSelect.innerHTML = "";
      baseSelect.innerHTML = '<option value="">Aucune</option>';

      const specialOpts = [
        ["Vue consolidée (dernier résultat de chaque algo)", LATEST_PER_ALGO_ID],
        ["Meilleur historique par algo (tous runs)", BEST_PER_ALGO_ID],
      ];
      specialOpts.forEach(([label, val]) => {
        runSelect.add(new Option(label, val));
        baseSelect.add(new Option(label, val));
      });

      const runsDesc = [...state.runs].reverse();
      runsDesc.forEach(run => {
        runSelect.add(new Option(formatRunOption(run), run.run_id));
        baseSelect.add(new Option(formatRunOption(run), run.run_id));
      });

      state.selectedRunId = LATEST_PER_ALGO_ID;
      state.baselineRunId = "";
      runSelect.value = state.selectedRunId;
      baseSelect.value = state.baselineRunId;

      const scopeSelect = document.getElementById("scope-select");
      scopeSelect.innerHTML = "";
      state.allInstances.forEach(inst => scopeSelect.add(new Option(`Instance ${inst}`, String(inst))));
      scopeSelect.add(new Option("Toutes les instances (vue globale)", ALL_INSTANCES_ID));
      state.selectedScope = state.allInstances.length ? String(state.allInstances[0]) : ALL_INSTANCES_ID;
      scopeSelect.value = state.selectedScope;

      const evoInst = document.getElementById("evo-instance");
      evoInst.innerHTML = '<option value="all">Moyenne sur toutes les instances</option>';
      state.allInstances.forEach(inst => evoInst.add(new Option(`Instance ${inst}`, String(inst))));

      renderAlgoPills();
      renderAll();
    }

    function renderAlgoPills() {
      const algoPills = document.getElementById("algo-pills");
      algoPills.innerHTML = "";
      state.allAlgos.forEach(algo => {
        const el = document.createElement("span");
        el.className = "pill" + (state.activeAlgos.has(algo) ? " active" : "");
        el.textContent = algo;
        el.onclick = () => {
          if (state.activeAlgos.has(algo)) state.activeAlgos.delete(algo);
          else state.activeAlgos.add(algo);
          el.classList.toggle("active", state.activeAlgos.has(algo));
          renderAll();
        };
        algoPills.appendChild(el);
      });
    }

    function resolveRunRows(runId, scopeInstances = null) {
      if (!runId) return [];
      const instSet = scopeInstances ? new Set(scopeInstances) : null;
      const matchesFilters = (r) =>
        state.activeAlgos.has(r.algo) && (!instSet || instSet.has(r.instance));

      if (runId === LATEST_PER_ALGO_ID) {
        const latestMap = new Map();
        const ordered = [...state.rows].sort((a, b) =>
          (a.timestamp_iso || a.run_id).localeCompare(b.timestamp_iso || b.run_id)
        );
        for (const r of ordered) {
          if (!matchesFilters(r)) continue;
          latestMap.set(`${r.instance}::${r.algo}`, r);
        }
        return Array.from(latestMap.values());
      }

      if (runId === BEST_PER_ALGO_ID) {
        const bestMap = new Map();
        for (const r of state.rows) {
          if (!matchesFilters(r)) continue;
          const key = `${r.instance}::${r.algo}`;
          const prev = bestMap.get(key);
          if (!prev || r.cout_min < prev.cout_min || (r.cout_min === prev.cout_min && r.temps_moy < prev.temps_moy)) {
            bestMap.set(key, r);
          }
        }
        return Array.from(bestMap.values());
      }

      return state.rows.filter(r => r.run_id === runId && matchesFilters(r));
    }

    function applyFn(val, fnName) {
      const x = Math.max(0, Number(val) || 0);
      if (fnName === "ln") return Math.log(1 + x);
      if (fnName === "log10") return Math.log10(1 + x);
      if (fnName === "sqrt") return Math.sqrt(x);
      return x;
    }

    function getRatioConfig() {
      const mode = document.getElementById("ratio-mode").value;
      const fn = document.getElementById("ratio-fn").value;
      const wNum = Math.max(0, parseFloat(document.getElementById("ratio-w-num").value) || 0);
      const wDen = Math.max(0.0001, parseFloat(document.getElementById("ratio-w-den").value) || 1);
      const normalize = document.getElementById("ratio-normalize").checked;
      return { mode, fn, wNum, wDen, normalize };
    }

    function computeRowRatioScores(rows, cfg) {
      // Calcul des minimums par instance pour la normalisation optionnelle
      const minByInst = {};
      for (const r of rows) {
        if (!minByInst[r.instance]) {
          minByInst[r.instance] = { cost: r.cout_min, time: r.temps_moy };
        } else {
          minByInst[r.instance].cost = Math.min(minByInst[r.instance].cost, r.cout_min);
          minByInst[r.instance].time = Math.min(minByInst[r.instance].time, r.temps_moy);
        }
      }

      const scores = new Map();
      for (const r of rows) {
        const normCost = cfg.normalize ? (r.cout_min / Math.max(minByInst[r.instance].cost, 1e-6)) : r.cout_min;
        const normTime = cfg.normalize ? (r.temps_moy / Math.max(minByInst[r.instance].time, 1e-6)) : r.temps_moy;
        const fc = applyFn(normCost, cfg.fn);
        const ft = applyFn(normTime, cfg.fn);
        let score = 0;
        if (cfg.mode === "weighted_product") {
          score = Math.pow(Math.max(fc, 1e-6), cfg.wNum) * Math.pow(Math.max(ft, 1e-6), cfg.wDen);
        } else if (cfg.mode === "cost_over_time") {
          score = (cfg.wNum * fc) / Math.max(cfg.wDen * ft, 1e-6);
        } else if (cfg.mode === "time_over_cost") {
          score = (cfg.wNum * ft) / Math.max(cfg.wDen * fc, 1e-6);
        } else {
          score = cfg.wNum * fc + cfg.wDen * ft;
        }
        scores.set(r, score);
      }
      return scores;
    }

    function updateFormulaBanner(cfg) {
      const fnLabels = {
        linear: (v) => v,
        ln: (v) => `ln(1 + ${v})`,
        log10: (v) => `log10(1 + ${v})`,
        sqrt: (v) => `√(${v})`
      };
      const cExpr = fnLabels[cfg.fn](cfg.normalize ? "Coût/min" : "Coût");
      const tExpr = fnLabels[cfg.fn](cfg.normalize ? "Temps/min" : "Temps");

      const l1 = document.getElementById("label-w1");
      const l2 = document.getElementById("label-w2");
      const textEl = document.getElementById("formula-text");
      const hintEl = document.getElementById("formula-hint");

      if (cfg.mode === "weighted_product") {
        l1.textContent = "Exposant Coût (w₁)";
        l2.textContent = "Exposant Temps (w₂)";
        textEl.textContent = `Score = (${cExpr})^${cfg.wNum} × (${tExpr})^${cfg.wDen}`;
        hintEl.textContent = "Plus petit = meilleur compromis (coût bas ET temps bas)";
      } else if (cfg.mode === "cost_over_time") {
        l1.textContent = "Poids numérateur (w₁)";
        l2.textContent = "Poids dénominateur (w₂)";
        textEl.textContent = `Score = (${cfg.wNum} × ${cExpr}) / (${cfg.wDen} × ${tExpr})`;
        hintEl.textContent = "Attention : un temps élevé réduit ce ratio";
      } else if (cfg.mode === "time_over_cost") {
        l1.textContent = "Poids numérateur (w₁)";
        l2.textContent = "Poids dénominateur (w₂)";
        textEl.textContent = `Score = (${cfg.wNum} × ${tExpr}) / (${cfg.wDen} × ${cExpr})`;
        hintEl.textContent = "Attention : un coût élevé réduit ce ratio";
      } else {
        l1.textContent = "Poids Coût (w₁)";
        l2.textContent = "Poids Temps (w₂)";
        textEl.textContent = `Score = ${cfg.wNum} × ${cExpr} + ${cfg.wDen} × ${tExpr}`;
        hintEl.textContent = "Plus petit = meilleur compromis (coût bas ET temps bas)";
      }
    }

    function destroyChart(id) {
      if (state.charts[id]) {
        state.charts[id].destroy();
        delete state.charts[id];
      }
    }

    function setWrapHeight(wrapId, count, isHorizontal) {
      const el = document.getElementById(wrapId);
      if (!el) return;
      el.style.height = isHorizontal ? `${Math.max(300, count * 38 + 60)}px` : "380px";
    }

    function makeHorizontalChart(canvasId, wrapId, items, baselineItems = [], valueUnit = "", extraSeries = null) {
      destroyChart(canvasId);
      setWrapHeight(wrapId, items.length, true);
      const labels = items.map(it => it.label);
      const datasets = [{
        label: extraSeries ? extraSeries.mainLabel : "Valeur",
        data: items.map(it => it.value),
        backgroundColor: items.map(it => algoColor(it.algo) + "cc"),
        borderColor: items.map(it => algoColor(it.algo)),
        borderWidth: 1.8,
        borderRadius: 5
      }];

      if (extraSeries && extraSeries.values) {
        datasets.push({
          label: extraSeries.extraLabel,
          data: items.map(it => extraSeries.values.get(it.algo) ?? null),
          backgroundColor: items.map(it => algoColor(it.algo) + "44"),
          borderColor: items.map(it => algoColor(it.algo)),
          borderWidth: 1.5,
          borderDash: [4, 3],
          borderRadius: 5
        });
      }

      if (baselineItems && baselineItems.length) {
        const bMap = new Map(baselineItems.map(b => [b.algo, b.value]));
        datasets.push({
          label: "Baseline",
          data: items.map(it => bMap.get(it.algo) ?? null),
          backgroundColor: "rgba(148, 163, 184, 0.25)",
          borderColor: "#94a3b8",
          borderWidth: 1.5,
          borderRadius: 5
        });
      }

      state.charts[canvasId] = new Chart(document.getElementById(canvasId), {
        type: "bar",
        data: { labels, datasets },
        options: {
          indexAxis: "y",
          responsive: true,
          maintainAspectRatio: false,
          plugins: {
            legend: { display: datasets.length > 1, labels: { color: "#cbd5e1" } },
            tooltip: {
              callbacks: {
                label: (ctx) => `${ctx.dataset.label}: ${Number(ctx.raw).toFixed(2).replace(/\.00$/, "")}${valueUnit}`
              }
            }
          },
          scales: {
            x: { ticks: { color: "#94a3b8" }, grid: { color: "rgba(148,163,184,0.1)" } },
            y: { ticks: { color: "#e2e8f0", font: { weight: "600" } }, grid: { display: false } }
          }
        }
      });
    }

    function makeGroupedBarChart(canvasId, wrapId, instances, algos, getValueFn, extraGetValueFn = null, extraLabel = "Moyenne") {
      destroyChart(canvasId);
      setWrapHeight(wrapId, instances.length, false);
      const labels = instances.map(i => `Inst ${i}`);
      const datasets = [];

      for (const algo of algos) {
        const c = algoColor(algo);
        datasets.push({
          label: extraGetValueFn ? `${algo} (min)` : algo,
          data: instances.map(inst => getValueFn(inst, algo)),
          backgroundColor: c + "cc",
          borderColor: c,
          borderWidth: 1.5
        });
        if (extraGetValueFn) {
          datasets.push({
            label: `${algo} (${extraLabel})`,
            type: "line",
            data: instances.map(inst => extraGetValueFn(inst, algo)),
            borderColor: c,
            backgroundColor: c,
            borderDash: [4, 4],
            borderWidth: 2,
            tension: 0.25,
            fill: false
          });
        }
      }

      state.charts[canvasId] = new Chart(document.getElementById(canvasId), {
        type: "bar",
        data: { labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: "#cbd5e1", boxWidth: 12 } } },
          scales: {
            x: { ticks: { color: "#94a3b8" }, grid: { color: "rgba(148,163,184,0.08)" } },
            y: { ticks: { color: "#94a3b8" }, grid: { color: "rgba(148,163,184,0.1)" } }
          }
        }
      });
    }

    function renderRatioChartAndRanking(allScopeRows, allScopeScores, ratioCfg) {
      destroyChart("chart-ratio");
      const wrap = document.getElementById("wrap-ratio");
      if (wrap) wrap.style.height = "370px";

      const instances = Array.from(new Set(allScopeRows.map(r => r.instance))).sort((a, b) => a - b);
      const algos = Array.from(new Set(allScopeRows.map(r => r.algo)));

      // Calcul du rang par instance (1 = meilleur/plus petit score)
      const rankByRow = new Map();
      for (const inst of instances) {
        const instRows = allScopeRows
          .filter(r => r.instance === inst)
          .sort((a, b) => (allScopeScores.get(a) ?? 0) - (allScopeScores.get(b) ?? 0));
        instRows.forEach((r, idx) => rankByRow.set(r, idx + 1));
      }

      // Agrégation par algo : moyenne des scores + rang moyen + couverture
      const summaries = algos.map(algo => {
        const rows = allScopeRows.filter(r => r.algo === algo);
        const vals = rows.map(r => allScopeScores.get(r) ?? 0);
        const ranks = rows.map(r => rankByRow.get(r) ?? 1);
        const avgScore = vals.length ? vals.reduce((s, v) => s + v, 0) / vals.length : null;
        const avgRank = ranks.length ? ranks.reduce((s, v) => s + v, 0) / ranks.length : null;
        return { algo, rows, avgScore, avgRank, count: rows.length };
      }).sort((a, b) => (a.avgScore ?? Infinity) - (b.avgScore ?? Infinity));

      const labels = [...instances.map(i => `Inst ${i}`), "Moyenne globale"];
      const lastIdx = labels.length - 1;

      const datasets = summaries.map(s => {
        const c = algoColor(s.algo);
        const dash = algoDash(s.algo);
        const ptStyle = algoPointStyle(s.algo);
        const data = [
          ...instances.map(inst => {
            const m = s.rows.find(r => r.instance === inst);
            return m ? Number((allScopeScores.get(m) ?? 0).toFixed(4)) : null;
          }),
          s.avgScore !== null ? Number(s.avgScore.toFixed(4)) : null
        ];
        return {
          label: `${s.algo} (moy: ${s.avgScore !== null ? s.avgScore.toFixed(3) : "-"})`,
          data,
          borderColor: c,
          backgroundColor: c + "33",
          borderWidth: 2.6,
          borderDash: dash,
          tension: 0.16,
          spanGaps: true,
          pointRadius: data.map((_, i) => (i === lastIdx ? 8 : 5.5)),
          pointHoverRadius: data.map((_, i) => (i === lastIdx ? 10 : 8)),
          pointStyle: data.map((_, i) => (i === lastIdx ? "rectRot" : ptStyle)),
          pointBackgroundColor: c,
          pointBorderColor: "#0b1120",
          pointBorderWidth: 1.5
        };
      });

      state.charts["chart-ratio"] = new Chart(document.getElementById("chart-ratio"), {
        type: "line",
        data: { labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: "index", intersect: false },
          plugins: {
            legend: {
              labels: { color: "#cbd5e1", boxWidth: 28, padding: 14 }
            },
            tooltip: {
              callbacks: {
                label: (ctx) => ctx.raw !== null ? `${ctx.dataset.label.split(" (")[0]}: ${Number(ctx.raw).toFixed(3)}` : null
              }
            }
          },
          scales: {
            x: {
              ticks: {
                color: (ctx) => (ctx.index === lastIdx ? "#38bdf8" : "#94a3b8"),
                font: (ctx) => (ctx.index === lastIdx ? { weight: "700" } : {})
              },
              grid: { color: "rgba(148,163,184,0.1)" }
            },
            y: {
              ticks: { color: "#94a3b8" },
              grid: { color: "rgba(148,163,184,0.1)" },
              title: { display: true, text: "Score (plus bas = meilleur)", color: "#94a3b8" }
            }
          }
        }
      });

      const rankEl = document.getElementById("ratio-ranking");
      const totalInst = instances.length;
      rankEl.innerHTML = summaries.map((s, idx) => {
        const c = algoColor(s.algo);
        const bestStyle = idx === 0
          ? `style="border-color: ${c}; background: ${c}1a; box-shadow: 0 0 0 1px ${c}44;"`
          : "";
        return `
        <div class="rank-chip ${idx === 0 ? "best" : ""}" ${bestStyle}>
          <div>${algoSwatchSvg(s.algo)}<strong>#${idx + 1} ${s.algo}</strong></div>
          <div class="subtitle">
            Score moy: <strong>${s.avgScore !== null ? s.avgScore.toFixed(3) : "-"}</strong>
            • Rang moy: <strong>${s.avgRank !== null ? s.avgRank.toFixed(2) : "-"}</strong>
            • ${s.count}/${totalInst} inst.
          </div>
        </div>
      `;
      }).join("");
    }

    function renderSnapshotCharts(currentRows, baselineRows, allScopeRows, allScopeScores, ratioCfg) {
      const isGlobal = state.selectedScope === ALL_INSTANCES_ID;
      const activeAlgos = Array.from(state.activeAlgos).sort();
      const instances = Array.from(new Set(currentRows.map(r => r.instance))).sort((a, b) => a - b);

      document.getElementById("cost-subtitle").textContent = state.showMean
        ? "Coût minimal + moyenne (plus bas = meilleur)"
        : "Coût minimal uniquement (plus bas = meilleur)";
      document.getElementById("ratio-scope-label").textContent =
        `Par instance + Moyenne globale (${allScopeRows.length} mesures sur ${new Set(allScopeRows.map(r => r.instance)).size} instances)`;

      if (!isGlobal) {
        const costItems = [...currentRows]
          .sort((a, b) => a.cout_min - b.cout_min || a.temps_moy - b.temps_moy)
          .map(r => ({ algo: r.algo, label: r.algo, value: r.cout_min }));
        const costBase = baselineRows.map(r => ({ algo: r.algo, value: r.cout_min }));
        const meanMap = state.showMean ? new Map(currentRows.map(r => [r.algo, r.cout_moy])) : null;

        makeHorizontalChart(
          "chart-cost", "wrap-cost", costItems, costBase, "",
          meanMap ? { mainLabel: "Coût min", extraLabel: "Coût moy", values: meanMap } : null
        );

        const timeItems = [...currentRows]
          .sort((a, b) => a.temps_moy - b.temps_moy)
          .map(r => ({ algo: r.algo, label: r.algo, value: r.temps_moy }));
        const timeBase = baselineRows.map(r => ({ algo: r.algo, value: r.temps_moy }));
        makeHorizontalChart("chart-time", "wrap-time", timeItems, timeBase, "s");

        const evalsItems = [...currentRows]
          .sort((a, b) => a.evals_moy - b.evals_moy)
          .map(r => ({ algo: r.algo, label: r.algo, value: r.evals_moy }));
        const evalsBase = baselineRows.map(r => ({ algo: r.algo, value: r.evals_moy }));
        makeHorizontalChart("chart-evals", "wrap-evals", evalsItems, evalsBase, "");
      } else {
        const findVal = (rows, inst, algo, field) => {
          const m = rows.find(r => r.instance === inst && r.algo === algo);
          return m ? m[field] : null;
        };

        makeGroupedBarChart(
          "chart-cost", "wrap-cost", instances, activeAlgos,
          (inst, algo) => findVal(currentRows, inst, algo, "cout_min"),
          state.showMean ? (inst, algo) => findVal(currentRows, inst, algo, "cout_moy") : null,
          "moy"
        );
        makeGroupedBarChart(
          "chart-time", "wrap-time", instances, activeAlgos,
          (inst, algo) => findVal(currentRows, inst, algo, "temps_moy")
        );
        makeGroupedBarChart(
          "chart-evals", "wrap-evals", instances, activeAlgos,
          (inst, algo) => findVal(currentRows, inst, algo, "evals_moy")
        );
      }

      renderRatioChartAndRanking(allScopeRows, allScopeScores, ratioCfg);
    }

    function deltaBadge(curr, prev, unit = "", lowerIsBetter = true) {
      if (prev === undefined || prev === null) return "";
      const diff = curr - prev;
      if (Math.abs(diff) < 1e-6) return '<span class="badge badge-neutral">=</span>';
      const better = lowerIsBetter ? diff < 0 : diff > 0;
      const sign = diff > 0 ? "+" : "";
      const formatted = Number.isInteger(diff) ? `${sign}${diff}` : `${sign}${diff.toFixed(2)}`;
      return `<span class="badge ${better ? "badge-good" : "badge-bad"}">${formatted}${unit}</span>`;
    }

    function renderSnapshotTable(currentRows, baselineRows, ratioScores) {
      const showMeanCols = state.showMean;
      document.querySelectorAll(".col-mean").forEach(el => {
        el.style.display = showMeanCols ? "" : "none";
      });

      const enriched = currentRows.map(r => ({ ...r, ratio_score: ratioScores.get(r) ?? 0 }));
      const sorted = enriched.sort((a, b) => {
        const av = a[state.sortKey];
        const bv = b[state.sortKey];
        const cmp = typeof av === "string" ? av.localeCompare(bv) : av - bv;
        return state.sortAsc ? cmp : -cmp;
      });

      const isConsolidated = state.selectedRunId === LATEST_PER_ALGO_ID || state.selectedRunId === BEST_PER_ALGO_ID;
      const tbody = document.querySelector("#snapshot-table tbody");
      tbody.innerHTML = sorted.map(r => {
        const base = baselineRows.find(b => b.instance === r.instance && b.algo === r.algo);
        const runMeta = isConsolidated
          ? `<br><span class="subtitle">${r.timestamp_label}${r.auteur ? ` • ${r.auteur}` : ""}</span>`
          : "";
        return `
          <tr>
            <td><strong>Inst ${r.instance}</strong> <span class="subtitle">(${r.n}→${r.m})</span></td>
            <td><strong>${r.algo}</strong>${runMeta}</td>
            <td><strong>${r.cout_min}</strong> ${deltaBadge(r.cout_min, base?.cout_min)}</td>
            <td class="col-mean" style="display:${showMeanCols ? "" : "none"}">${r.cout_moy.toFixed(2)} <span class="subtitle">± ${r.cout_std.toFixed(2)}</span></td>
            <td class="col-mean" style="display:${showMeanCols ? "" : "none"}">${r.cout_max}</td>
            <td>${r.temps_moy.toFixed(2)}s ${deltaBadge(r.temps_moy, base?.temps_moy, "s")}</td>
            <td><strong>${r.ratio_score.toFixed(3)}</strong></td>
            <td>${Math.round(r.evals_moy)} ${deltaBadge(r.evals_moy, base?.evals_moy)}</td>
            <td class="mono mapping-cell" title="Cliquer pour copier : ${r.meilleur_mapping}" onclick="navigator.clipboard?.writeText('${r.meilleur_mapping}')">${r.meilleur_mapping || "-"}</td>
          </tr>
        `;
      }).join("");
    }

    function renderRecords() {
      // Agrégation dynamique depuis TOUS les runs CSV + fichiers .txt
      const globalBest = new Map();
      for (const r of state.rows) {
        if (!r.instance) continue;
        const prev = globalBest.get(r.instance);
        if (!prev || r.cout_min < prev.cout) {
          globalBest.set(r.instance, {
            instance: r.instance,
            n: r.n,
            m: r.m,
            cout: r.cout_min,
            algos: new Set([r.algo]),
            auteur: r.auteur || "-",
            date: r.timestamp_label,
            mapping: r.meilleur_mapping
          });
        } else if (r.cout_min === prev.cout) {
          prev.algos.add(r.algo);
        }
      }

      // Fusion avec les fichiers .txt de solutions/
      const allInst = Array.from(new Set([
        ...globalBest.keys(),
        ...Object.values(state.records || {}).map(rec => rec.instance)
      ])).sort((a, b) => a - b);

      const recBody = document.querySelector("#records-table tbody");
      recBody.innerHTML = allInst.length ? allInst.map(inst => {
        const csvBest = globalBest.get(inst);
        const txtRec = (state.records || {})[inst] || (state.records || {})[String(inst)];

        let bestCost = csvBest ? csvBest.cout : txtRec.cout;
        let mapping = csvBest ? csvBest.mapping : txtRec.mapping;
        let algosTxt = csvBest ? Array.from(csvBest.algos).join(", ") : "-";
        let metaTxt = csvBest ? `${csvBest.auteur} • ${csvBest.date}` : "Fichier .txt uniquement";
        let txtBadge = '<span class="badge badge-neutral">Non généré</span>';

        if (txtRec) {
          if (!csvBest || txtRec.cout <= csvBest.cout) {
            bestCost = txtRec.cout;
            mapping = txtRec.mapping;
            if (csvBest && txtRec.cout < csvBest.cout) {
              algosTxt = "Antérieur aux runs CSV";
              metaTxt = txtRec.fichier;
            }
            txtBadge = `<span class="badge badge-good">${txtRec.fichier} (${txtRec.cout})</span>`;
          } else {
            txtBadge = `<span class="badge badge-warn">${txtRec.fichier} (${txtRec.cout} &gt; ${csvBest.cout})</span>`;
          }
        }

        return `
          <tr>
            <td><strong>Instance ${inst}</strong>${csvBest ? ` <span class="subtitle">(${csvBest.n}→${csvBest.m})</span>` : ""}</td>
            <td><span class="badge badge-good">${bestCost}</span></td>
            <td><strong>${algosTxt}</strong></td>
            <td>${metaTxt}</td>
            <td>${txtBadge}</td>
            <td class="mono mapping-cell" title="Cliquer pour copier : ${mapping}" onclick="navigator.clipboard?.writeText('${mapping}')">${mapping}</td>
          </tr>
        `;
      }).join("") : '<tr><td colspan="6" class="subtitle">Aucun record trouvé.</td></tr>';
    }

    function renderEvolutionAndHistory() {
      const metric = document.getElementById("evo-metric").value;
      const instFilter = document.getElementById("evo-instance").value;
      const activeAlgos = Array.from(state.activeAlgos).sort();

      const labels = state.runs.map(run => {
        const note = run.note ? ` (${run.note})` : "";
        return `${run.timestamp_label} [${run.git_commit}]${note}`;
      });

      const datasets = activeAlgos.map(algo => {
        const c = algoColor(algo);
        const data = state.runs.map(run => {
          const rows = state.rows.filter(r =>
            r.run_id === run.run_id &&
            r.algo === algo &&
            (instFilter === "all" || r.instance === Number(instFilter))
          );
          if (rows.length === 0) return null;
          const avg = rows.reduce((s, r) => s + r[metric], 0) / rows.length;
          return Number(avg.toFixed(3));
        });
        return {
          label: algo,
          data,
          borderColor: c,
          backgroundColor: c + "33",
          borderWidth: 2.5,
          borderDash: algoDash(algo),
          pointStyle: algoPointStyle(algo),
          pointRadius: 5,
          pointBackgroundColor: c,
          pointBorderColor: "#0b1120",
          pointBorderWidth: 1.5,
          spanGaps: true,
          tension: 0.2
        };
      });

      destroyChart("chart-evolution");
      state.charts["chart-evolution"] = new Chart(document.getElementById("chart-evolution"), {
        type: "line",
        data: { labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: "#cbd5e1" } } },
          scales: {
            x: { ticks: { color: "#94a3b8", maxRotation: 25 }, grid: { color: "rgba(148,163,184,0.1)" } },
            y: { ticks: { color: "#94a3b8" }, grid: { color: "rgba(148,163,184,0.1)" } }
          }
        }
      });

      const histBody = document.querySelector("#history-table tbody");
      histBody.innerHTML = [...state.runs].reverse().map(run => `
        <tr>
          <td><strong>${run.timestamp_label}</strong></td>
          <td>${run.auteur || '<span class="subtitle">-</span>'}</td>
          <td class="mono">${run.git_branch}</td>
          <td class="mono">${run.git_commit} ${run.git_dirty === "dirty" ? '<span class="badge badge-warn">dirty</span>' : ""}</td>
          <td>${run.note || '<span class="subtitle">-</span>'}</td>
          <td>${Array.from(run.algos).sort().join(", ")}</td>
          <td>${Array.from(run.instances).sort((a, b) => a - b).join(", ")}</td>
          <td>${run.nb_runs}</td>
          <td><button class="btn btn-sm" onclick="selectRunFromHistory('${run.run_id}')">Comparer</button></td>
        </tr>
      `).join("");
    }

    function selectRunFromHistory(runId) {
      state.selectedRunId = runId;
      document.getElementById("run-select").value = runId;
      document.querySelector('.tab-btn[data-tab="snapshot"]').click();
      renderAll();
    }

    function renderAll() {
      const scopeInstances = state.selectedScope === ALL_INSTANCES_ID ? null : [Number(state.selectedScope)];
      const currentRows = resolveRunRows(state.selectedRunId, scopeInstances);
      const baselineRows = state.baselineRunId ? resolveRunRows(state.baselineRunId, scopeInstances) : [];
      const allScopeRows = resolveRunRows(state.selectedRunId, null);
      const ratioCfg = getRatioConfig();
      updateFormulaBanner(ratioCfg);

      const allScopeScores = computeRowRatioScores(allScopeRows, ratioCfg);

      renderSnapshotCharts(currentRows, baselineRows, allScopeRows, allScopeScores, ratioCfg);
      renderSnapshotTable(currentRows, baselineRows, allScopeScores);
      renderRecords();
      renderEvolutionAndHistory();
    }

    // Événements UI
    document.getElementById("run-select").addEventListener("change", (e) => {
      state.selectedRunId = e.target.value;
      renderAll();
    });
    document.getElementById("baseline-select").addEventListener("change", (e) => {
      state.baselineRunId = e.target.value;
      renderAll();
    });
    document.getElementById("scope-select").addEventListener("change", (e) => {
      state.selectedScope = e.target.value;
      renderAll();
    });
    document.getElementById("toggle-mean").addEventListener("change", (e) => {
      state.showMean = e.target.checked;
      renderAll();
    });

    ["ratio-mode", "ratio-fn", "ratio-w-num", "ratio-w-den", "ratio-normalize"].forEach(id => {
      document.getElementById(id).addEventListener("input", renderAll);
      document.getElementById(id).addEventListener("change", renderAll);
    });

    document.getElementById("btn-algos-all").addEventListener("click", () => {
      state.activeAlgos = new Set(state.allAlgos);
      renderAlgoPills();
      renderAll();
    });
    document.getElementById("btn-algos-none").addEventListener("click", () => {
      state.activeAlgos = new Set();
      renderAlgoPills();
      renderAll();
    });

    document.getElementById("evo-metric").addEventListener("change", renderEvolutionAndHistory);
    document.getElementById("evo-instance").addEventListener("change", renderEvolutionAndHistory);

    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
        document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
      });
    });

    document.querySelectorAll("#snapshot-table th[data-sort]").forEach(th => {
      th.addEventListener("click", () => {
        const key = th.dataset.sort;
        if (state.sortKey === key) state.sortAsc = !state.sortAsc;
        else { state.sortKey = key; state.sortAsc = true; }
        renderAll();
      });
    });

    document.getElementById("csv-upload").addEventListener("change", (e) => {
      const file = e.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = (ev) => {
        state.rows = parseCSV(ev.target.result);
        state.generatedAt = `Import CSV (${file.name})`;
        initControls();
      };
      reader.readAsText(file, "utf-8");
    });

    initControls();
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    out = generate_html_report()
    print(f"Rapport HTML généré : {out}")
