# -*- coding: utf-8 -*-
"""
Test de plusieurs configurations du recuit simulé.
Lance ce script depuis le dossier src/ :  python -u test_sa_params.py

Pour chaque configuration (proba_initiale, T_finale) on fait NB_GRAINES runs
avec des graines différentes, puis on affiche un tableau comparatif.
"""

import sys, os, statistics, time
sys.path.insert(0, os.path.dirname(__file__))

from source import instance_selector, fitness_inner
from Scripts.simulated_annealing import main as sa_main

# ─── Paramètres du test ───────────────────────────────────────────────────────
INSTANCE_NUM = 2        # instance à tester (1 à 9)
BUDGET       = 300      # évals Qiskit par run  (~5 min par run à 1s/éval)
NB_GRAINES   = 2        # nombre de graines par configuration

BEST_KNOWN = {1:50, 2:59, 3:108, 4:35, 5:323, 6:25, 7:22, 8:17, 9:51}

# Configurations à comparer :  (proba_initiale, T_finale,  label)
CONFIGS = [
    (0.60, 0.10, "Exploration faible  (p=0.60, Tf=0.10)"),
    (0.80, 0.05, "Config par défaut   (p=0.80, Tf=0.05)"),
    (0.90, 0.01, "Exploration forte   (p=0.90, Tf=0.01)"),
    (0.80, 0.001,"Refroid. lent       (p=0.80, Tf=0.001)"),
]
# ─────────────────────────────────────────────────────────────────────────────

backend, circuit, n, m = instance_selector(INSTANCE_NUM)

def fitness(mapping):
    return fitness_inner(mapping, circuit, backend)

best_known = BEST_KNOWN.get(INSTANCE_NUM, "?")

print(f"\n{'='*65}")
print(f"  Recuit simulé — Instance {INSTANCE_NUM}  (n={n}, m={m})")
print(f"  Budget : {BUDGET} évals/run   |   Graines : {NB_GRAINES}")
print(f"  Meilleur coût connu : {best_known}")
print(f"{'='*65}\n")

resultats = []

for p_init, t_fin, label in CONFIGS:
    couts = []
    mappings = []
    print(f"── {label} ──")
    for graine in range(NB_GRAINES):
        print(f"   graine {graine}...", end=" ", flush=True)
        t0 = time.time()
        _, best_map, best_c, duree, nb_ev = sa_main(
            func_fitness=fitness, nb_q=n, nb_phys=m,
            bud=BUDGET, t_fin=t_fin, p_init=p_init,
            graine=graine, verbose=False
        )
        couts.append(best_c)
        mappings.append(best_map)
        print(f"coût = {best_c}  ({duree:.0f}s)")

    meilleur  = min(couts)
    moyenne   = statistics.mean(couts)
    ecart_type = statistics.stdev(couts) if len(couts) > 1 else 0.0
    ecart_bk  = meilleur - best_known if isinstance(best_known, int) else "?"

    resultats.append({
        "label"     : label,
        "meilleur"  : meilleur,
        "moyenne"   : moyenne,
        "std"       : ecart_type,
        "ecart_bk"  : ecart_bk,
        "mapping"   : mappings[couts.index(meilleur)],
    })
    print()

# ─── Tableau récapitulatif ────────────────────────────────────────────────────
print(f"\n{'='*65}")
print(f"  RÉSULTATS — Instance {INSTANCE_NUM} — Meilleur connu : {best_known}")
print(f"{'='*65}")
print(f"{'Configuration':<38} {'Meilleur':>8} {'Moyenne':>8} {'Écart-T':>8} {'Δ connu':>8}")
print(f"{'-'*65}")
for r in sorted(resultats, key=lambda x: x["meilleur"]):
    signe = "+" if r["ecart_bk"] >= 0 else ""
    print(f"{r['label']:<38} {r['meilleur']:>8} {r['moyenne']:>8.1f} "
          f"{r['std']:>8.2f} {signe+str(r['ecart_bk']):>8}")
print(f"{'='*65}")

# ─── Meilleure solution globale ───────────────────────────────────────────────
best_global = min(resultats, key=lambda x: x["meilleur"])
print(f"\nMeilleure configuration : {best_global['label']}")
print(f"Coût : {best_global['meilleur']}  |  Association : {best_global['mapping']}")

# Écriture du fichier de rendu avec la meilleure solution
nom_groupe = "GroupeC"
fichier = f"{nom_groupe}_Instance_{INSTANCE_NUM}.txt"
with open(fichier, "w") as f:
    f.write(" ".join(str(x) for x in best_global["mapping"]) + f" {best_global['meilleur']}\n")
print(f"Résultat écrit dans : {fichier}")
