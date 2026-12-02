# -*- coding: utf-8 -*-
import argparse
import csv
import glob
import inspect
import os
import re
import statistics
import subprocess
import sys
from datetime import datetime

BENCHMARK_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.dirname(BENCHMARK_DIR)
INSTANCES_DIR = os.path.join(SRC_DIR, "Instances")
SOLUTIONS_DIR = os.path.join(SRC_DIR, "solutions")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from report_generator import (
    CSV_FIELDS,
    charger_historique_csv,
    generate_html_report,
    generer_details_solutions,
)

# =======================================================
# 1. CONFIGURATION DU BENCHMARK (À MODIFIER SELON VOS BESOINS)
# =======================================================
NOM_GROUPE = "GroupeC"
INSTANCES_A_TESTER = [1, 2, 3, 4]             # Ou "all" via --instances all pour toutes les instances de Instances/
ALGORITHMES = None                            # None = détection auto dans Scripts/ (ou liste ex: ["genetique", "memetique"])
NB_RUNS = 3                                   # Nombre de répétitions par couple (algo, instance)
SAUVEGARDER_MEILLEURS_TXT = True              # Met à jour solutions/GroupeC_Challenge_X.txt dès qu'un record est battu
RUNS_DIR = os.path.join(BENCHMARK_DIR, "runs")
RAPPORT_HTML = os.path.join(BENCHMARK_DIR, "benchmark_report.html")


# =======================================================
# 2. DÉCOUVERTE DES ALGORITHMES, INSTANCES & MÉTADONNÉES GIT
# =======================================================
ALGORITHMES_IGNORES = {"example"}             # Scripts utilitaires/exemples à ignorer lors de la détection auto


def _accepte_args_benchmark(main_fn):
    """Retourne True si main() accepte (inst, fitness, n, m), False si main() s'appelle sans argument."""
    sig = inspect.signature(main_fn)
    params = list(sig.parameters.values())
    accepts_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
    positional_count = sum(
        1 for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    )
    return accepts_varargs or positional_count >= 4


def decouvrir_algorithmes(scripts_pkg, selection=None):
    """Retourne les algorithmes de Scripts/ ayant une fonction main()."""
    if selection:
        return list(selection)

    compatibles = []
    for nom, mod in sorted(scripts_pkg._MODULES.items()):
        if nom in ALGORITHMES_IGNORES:
            continue
        main_fn = getattr(mod, "main", None)
        if callable(main_fn):
            compatibles.append(nom)
    return compatibles


def decouvrir_instances():
    """Retourne la liste triée des numéros d'instances présents dans src/Instances/."""
    trouvees = []
    for path in glob.glob(os.path.join(INSTANCES_DIR, "Instance_*.qasm")):
        m = re.search(r"Instance_(\d+)\.qasm$", path)
        if m:
            trouvees.append(int(m.group(1)))
    return sorted(trouvees)


def _git_cmd(*args):
    try:
        res = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=3,
        )
        return res.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return ""


def collecter_metadonnees_version(note=""):
    """Collecte l'horodatage, l'auteur et les informations Git du lancement courant."""
    now = datetime.now()
    auteur = _git_cmd("config", "user.name") or os.environ.get("USER") or "unknown"
    branch = _git_cmd("rev-parse", "--abbrev-ref", "HEAD") or "unknown"
    commit = _git_cmd("rev-parse", "--short", "HEAD") or "unknown"
    porcelain = _git_cmd("status", "--porcelain")
    dirty = "dirty" if porcelain else "clean"

    return {
        "run_id": now.strftime("%Y-%m-%d_%Hh%Mm%S"),
        "timestamp_iso": now.isoformat(timespec="seconds"),
        "timestamp_label": now.strftime("%d/%m/%Y à %Hh%M"),
        "auteur": auteur,
        "git_branch": branch,
        "git_commit": commit,
        "git_dirty": dirty,
        "note": note.strip(),
    }


# =======================================================
# 3. GESTION DES RECORDS (.txt) & SYNCHRONISATION
# =======================================================
def _format_cout(cout):
    f = float(cout)
    return str(int(f)) if f.is_integer() else str(f)


def lire_record_existant(inst):
    """Lit le meilleur coût déjà enregistré dans solutions/GroupeC_Challenge_inst.txt."""
    nom_fichier = os.path.join(SOLUTIONS_DIR, f"{NOM_GROUPE}_Challenge_{inst}.txt")
    if os.path.exists(nom_fichier):
        with open(nom_fichier, "r", encoding="utf-8") as f:
            ligne = f.read().strip().split()
            if ligne:
                return float(ligne[-1])
    return float("inf")


def sauvegarder_si_record(inst, mapping, cout):
    """Met à jour le fichier de soumission si le nouveau coût est strictement meilleur."""
    if not mapping:
        return False
    ancien_record = lire_record_existant(inst)
    if float(cout) < ancien_record:
        os.makedirs(SOLUTIONS_DIR, exist_ok=True)
        nom_fichier = os.path.join(SOLUTIONS_DIR, f"{NOM_GROUPE}_Challenge_{inst}.txt")
        contenu = " ".join(map(str, mapping)) + f" {_format_cout(cout)}\n"
        with open(nom_fichier, "w", encoding="utf-8") as f:
            f.write(contenu)
        print(
            f"   [RECORD] Nouveau record sauvegardé dans solutions/{os.path.basename(nom_fichier)} : "
            f"{_format_cout(cout)} (ancien : {ancien_record})"
        )
        return True
    return False


def synchroniser_records_depuis_runs(runs_dir=RUNS_DIR):
    """Synchronise solutions/GroupeC_Challenge_X.txt avec le meilleur score de tous les runs/*.csv."""
    rows = charger_historique_csv(runs_dir)
    if not rows:
        return 0

    best_by_inst = {}
    for r in rows:
        inst = r["instance"]
        mapping_str = (r.get("meilleur_mapping") or "").strip()
        if not inst or not mapping_str:
            continue
        cout = float(r["cout_min"])
        if inst not in best_by_inst or cout < best_by_inst[inst][0]:
            best_by_inst[inst] = (cout, mapping_str.split())

    maj = 0
    for inst, (cout, mapping) in sorted(best_by_inst.items()):
        if sauvegarder_si_record(inst, mapping, cout):
            maj += 1
    return maj


# =======================================================
# 4. EXÉCUTION DU BENCHMARK
# =======================================================
def lancer_benchmark(instances, algos, nb_runs, meta, save_txt=SAUVEGARDER_MEILLEURS_TXT):
    from source import instance_selector, fitness_inner
    import Scripts

    algos_a_lancer = decouvrir_algorithmes(Scripts, algos)
    if not algos_a_lancer:
        raise RuntimeError("Aucun algorithme compatible trouvé dans Scripts/.")

    os.makedirs(RUNS_DIR, exist_ok=True)
    safe_auteur = "".join(c if c.isalnum() or c in "-_" else "_" for c in meta["auteur"]).strip("_") or "user"
    run_csv_path = os.path.join(RUNS_DIR, f"{meta['run_id']}_{safe_auteur}.csv")

    print("==========================================================")
    print(f"DÉMARRAGE DU BENCHMARK — Version {meta['timestamp_label']} ({meta['git_branch']} @ {meta['git_commit']})")
    print(f"{len(algos_a_lancer)} algos ({', '.join(algos_a_lancer)}) x {len(instances)} instances x {nb_runs} runs")
    if meta["note"]:
        print(f"Note : {meta['note']}")
    print("==========================================================")

    for inst in instances:
        backend, circuit, n, m = instance_selector(inst)
        print(f"\n>>> INSTANCE {inst} (n={n} qubits virtuels, m={m} qubits physiques) <<<")

        def fitness_inst(mapping):
            return fitness_inner(mapping, circuit, backend)

        # Expose le contexte sur __main__ pour les scripts qui utilisent `from __main__ import ...` (ex: aco.py)
        main_mod = sys.modules["__main__"]
        main_mod.instance_num = inst
        main_mod.backend = backend
        main_mod.circuit = circuit
        main_mod.n = n
        main_mod.m = m
        main_mod.fitness = fitness_inst

        for algo_name in algos_a_lancer:
            module_algo = getattr(Scripts, algo_name)
            passe_args = _accepte_args_benchmark(module_algo.main)
            couts_runs = []
            temps_runs = []
            evals_runs = []
            meilleur_mapping_algo = None
            meilleur_cout_algo = float("inf")
            nom_affiche_final = algo_name

            for r in range(1, nb_runs + 1):
                print(f"  -> [{algo_name}] Run {r}/{nb_runs}...", end=" ", flush=True)
                if passe_args:
                    res = module_algo.main(inst, fitness_inst, n, m)
                else:
                    res = module_algo.main()
                nom_affiche, mapping, cout, duree, nb_evals = res
                nom_affiche_final = nom_affiche or algo_name
                couts_runs.append(cout)
                temps_runs.append(duree)
                evals_runs.append(nb_evals)

                if cout < meilleur_cout_algo:
                    meilleur_cout_algo = cout
                    meilleur_mapping_algo = list(mapping)

                if save_txt:
                    sauvegarder_si_record(inst, mapping, cout)

                print(f"Coût = {cout} | Temps = {duree:.2f}s | Évals Qiskit = {nb_evals}")

            cout_min = min(couts_runs)
            cout_max = max(couts_runs)
            cout_moy = sum(couts_runs) / nb_runs
            cout_std = statistics.stdev(couts_runs) if nb_runs > 1 else 0.0
            temps_moy = sum(temps_runs) / nb_runs
            temps_min = min(temps_runs)
            temps_max = max(temps_runs)
            evals_moy = sum(evals_runs) / nb_runs

            print(
                f"  [BILAN {algo_name} | Inst {inst}] "
                f"Best: {cout_min} | Moy: {cout_moy:.2f} (±{cout_std:.2f}) | Temps moy: {temps_moy:.2f}s"
            )

            ligne = {
                **meta,
                "nb_runs": nb_runs,
                "instance": inst,
                "n": n,
                "m": m,
                "algo": algo_name,
                "nom_affiche": nom_affiche_final,
                "cout_min": cout_min,
                "cout_moy": cout_moy,
                "cout_max": cout_max,
                "cout_std": cout_std,
                "temps_moy": temps_moy,
                "temps_min": temps_min,
                "temps_max": temps_max,
                "evals_moy": evals_moy,
                "meilleur_mapping": " ".join(map(str, meilleur_mapping_algo or [])),
            }

            # Sauvegarde incrémentale : fichier CSV dédié à ce run + HTML consolidé + fiches détails
            ajouter_a_historique_csv([ligne], run_csv_path)
            generer_details_solutions(RUNS_DIR, SOLUTIONS_DIR, nom_groupe=NOM_GROUPE)
            generate_html_report(RUNS_DIR, RAPPORT_HTML, nom_groupe=NOM_GROUPE, records_dir=SOLUTIONS_DIR)

    return run_csv_path


# =======================================================
# 5. SAUVEGARDE HISTORIQUE CSV & CLI
# =======================================================
def ajouter_a_historique_csv(resultats, csv_path):
    """Ajoute les nouveaux résultats au CSV du run courant."""
    if not resultats:
        return

    file_exists = os.path.exists(csv_path) and os.path.getsize(csv_path) > 0
    fieldnames = CSV_FIELDS
    if file_exists:
        with open(csv_path, "r", newline="", encoding="utf-8") as rf:
            existing_header = next(csv.reader(rf), None)
            if existing_header:
                fieldnames = existing_header

    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        if not file_exists:
            writer.writeheader()
        writer.writerows(resultats)


def _resoudre_instances(raw_instances):
    if not raw_instances:
        return list(INSTANCES_A_TESTER)
    if len(raw_instances) == 1 and str(raw_instances[0]).lower() == "all":
        toutes = decouvrir_instances()
        return toutes if toutes else list(INSTANCES_A_TESTER)
    return [int(x) for x in raw_instances]


def parser_args():
    parser = argparse.ArgumentParser(description="Benchmark comparatif & suivi de versions.")
    parser.add_argument(
        "--instances",
        nargs="+",
        default=[str(i) for i in INSTANCES_A_TESTER],
        help="Numéros d'instances (ex: 1 2 3 4) ou 'all' pour toutes les instances de Instances/",
    )
    parser.add_argument("--algos", nargs="+", default=ALGORITHMES, help="Liste des algos dans Scripts/ (défaut: auto)")
    parser.add_argument("--runs", type=int, default=NB_RUNS, help="Nombre de runs par couple (algo, instance)")
    parser.add_argument("--note", type=str, default="", help="Note/label pour identifier cette version")
    parser.add_argument("--save-txt", dest="save_txt", action="store_true", default=SAUVEGARDER_MEILLEURS_TXT, help="Met à jour solutions/GroupeC_Challenge_X.txt (actif par défaut)")
    parser.add_argument("--no-save-txt", dest="save_txt", action="store_false", help="Ne modifie pas solutions/GroupeC_Challenge_X.txt")
    parser.add_argument("--report-only", action="store_true", help="Synchronise les records .txt et régénère le HTML sans relancer les algos")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="Ouvre le dashboard HTML après génération")
    return parser.parse_args()


if __name__ == "__main__":
    args = parser_args()
    if not args.report_only:
        instances = _resoudre_instances(args.instances)
        meta = collecter_metadonnees_version(note=args.note)
        run_csv = lancer_benchmark(instances, args.algos, args.runs, meta, save_txt=args.save_txt)
        print(f"\nRun sauvegardé dans : {run_csv}")

    if args.save_txt:
        synchroniser_records_depuis_runs(RUNS_DIR)

    generer_details_solutions(RUNS_DIR, SOLUTIONS_DIR, nom_groupe=NOM_GROUPE)
    out_html = generate_html_report(RUNS_DIR, RAPPORT_HTML, nom_groupe=NOM_GROUPE, records_dir=SOLUTIONS_DIR)
    print(f"Dashboard HTML dynamique généré : {out_html}")

    if args.open_browser:
        cmd = ["open", out_html] if sys.platform == "darwin" else ["xdg-open", out_html]
        subprocess.run(cmd, check=False)
