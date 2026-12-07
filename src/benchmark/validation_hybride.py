# -*- coding: utf-8 -*-
"""Validation harness with multiple seeds, real instances and holdout circuits.

The harness never touches StudentCode: it loads the instance (or a synthetic
circuit), injects the fitness function, and calls the ``main`` entry point of
the chosen algorithm. Results are appended to a CSV file as the campaign runs,
so a long campaign is never lost.

The noise of ``fitness_inner`` means a single run proves nothing: report the
median and the interquartile range over at least five seeds.
"""

import argparse
import csv
import statistics
import sys
from datetime import datetime
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from qiskit import QuantumCircuit  # noqa: E402

from source import backend_selector, fitness_inner, instance_selector  # noqa: E402

# Globals read by `from __main__ import ...` inside the algorithms
fitness = None
circuit = None
backend = None
n = 0
m = 0


def _fabriquer_fitness(circuit_utilise, backend_utilise):
    """Bind a fitness function to one circuit/backend pair."""

    def _fitness(mapping):
        return fitness_inner(mapping, circuit_utilise, backend_utilise)

    return _fitness


def charger_instance(num):
    """Load one of the nine provided instances."""
    global fitness, circuit, backend, n, m
    backend, circuit, n, m = instance_selector(num)
    fitness = _fabriquer_fitness(circuit, backend)
    return f"Instance_{num}"


def charger_qasm(chemin, nb_physiques):
    """Load a synthetic holdout circuit and its backend."""
    global fitness, circuit, backend, n, m
    circuit = QuantumCircuit().from_qasm_file(str(chemin))
    circuit.remove_final_measurements()
    backend = backend_selector(nb_physiques)
    n = circuit.num_qubits
    m = backend.num_qubits
    fitness = _fabriquer_fitness(circuit, backend)
    return chemin.stem


def charger_algo(nom):
    """Import an algorithm module and silence its verbose output."""
    if nom == "hybride":
        import Scripts.hybride_ag_vns_v1 as module
    elif nom == "genetique":
        import Scripts.genetique_hybride_v1 as module
    else:
        raise ValueError(f"Unknown algorithm: {nom}")
    if hasattr(module, "VERBOSE"):
        module.VERBOSE = False
    return module


def executer(algo, seed, budget=None):
    """Run one seeded execution and return the five tuple plus metrics."""
    if budget is not None and hasattr(algo, "MAX_EVALS"):
        algo.MAX_EVALS = budget
    algo.SEED = seed
    nom, mapping, cout, duree, nb_evals = algo.main(
        func_fitness=fitness, nb_q=n, nb_phys=m
    )
    metriques = dict(getattr(algo, "dernieres_metriques", {}) or {})
    return nom, mapping, cout, duree, nb_evals, metriques


def parser_instances(texte):
    """Parse '1-9' or '1,3,5' into a list of instance numbers."""
    numeros = []
    for bloc in texte.split(","):
        bloc = bloc.strip()
        if not bloc:
            continue
        if "-" in bloc:
            debut, fin = bloc.split("-", 1)
            numeros.extend(range(int(debut), int(fin) + 1))
        else:
            numeros.append(int(bloc))
    return numeros


def _mediane_ecart(valeurs):
    """Median and interquartile range of a small sample."""
    if not valeurs:
        return float("nan"), float("nan")
    triees = sorted(valeurs)
    mediane = statistics.median(triees)
    if len(triees) < 3:
        return mediane, 0.0
    quartiles = statistics.quantiles(triees, n=4)
    return mediane, quartiles[2] - quartiles[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instances", default="1-9")
    parser.add_argument("--holdout", default=None,
                        help="Directory of holdout .qasm files")
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument("--algos", default="hybride")
    parser.add_argument("--budget", type=int, default=2400)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    algos = [a.strip() for a in args.algos.split(",") if a.strip()]
    modules = {nom: charger_algo(nom) for nom in algos}

    circuits = []
    for num in parser_instances(args.instances):
        circuits.append(("instance", num, None))

    dossier_holdout = Path(args.holdout) if args.holdout else None
    if dossier_holdout is not None:
        if not dossier_holdout.is_dir():
            print(f"Dossier holdout introuvable : {dossier_holdout}")
        else:
            for chemin in sorted(dossier_holdout.glob("*.qasm")):
                try:
                    nb_physiques = int(chemin.stem.split("_")[-2].rstrip("q"))
                except (IndexError, ValueError):
                    print(f"Nom de fichier ignore : {chemin.name}")
                    continue
                circuits.append(("holdout", chemin, nb_physiques))

    if args.out:
        sortie = Path(args.out)
    else:
        horodatage = datetime.now().strftime("%Y-%m-%d_%Hh%Mm%Ss")
        sortie = Path(__file__).resolve().parent / "runs" / f"{horodatage}_validation.csv"
    sortie.parent.mkdir(parents=True, exist_ok=True)

    champs = [
        "nom_circuit", "algo", "seed", "cout", "cout_pool", "duree", "nb_evals",
        "record_cout", "record_evals", "evals_pool", "evals_ag",
        "evals_finalistes", "evals_polissage", "evals_reprise",
        "evals_verification", "arret_ag", "profil", "n", "m",
    ]
    resultats = []
    with sortie.open("w", newline="", encoding="utf-8") as fichier:
        writer = csv.DictWriter(fichier, fieldnames=champs)
        writer.writeheader()

        for categorie, cible, nb_physiques in circuits:
            if categorie == "instance":
                nom_circuit = charger_instance(cible)
            else:
                nom_circuit = charger_qasm(cible, nb_physiques)

            for nom_algo, algo in modules.items():
                for seed in range(args.seeds):
                    nom, mapping, cout, duree, nb_evals, metriques = executer(
                        algo, seed, args.budget
                    )
                    ligne = {
                        "nom_circuit": nom_circuit,
                        "algo": nom_algo,
                        "seed": seed,
                        "cout": cout,
                        "cout_pool": metriques.get("cout_pool", ""),
                        "duree": round(duree, 2),
                        "nb_evals": nb_evals,
                        "record_cout": metriques.get("record_cout", ""),
                        "record_evals": metriques.get("record_evals", ""),
                        "evals_pool": metriques.get("evals_pool", ""),
                        "evals_ag": metriques.get("evals_ag", ""),
                        "evals_finalistes": metriques.get("evals_finalistes", ""),
                        "evals_polissage": metriques.get("evals_polissage", ""),
                        "evals_reprise": metriques.get("evals_reprise", ""),
                        "evals_verification": metriques.get("evals_verification", ""),
                        "arret_ag": metriques.get("arret_ag", ""),
                        "profil": metriques.get("profil", ""),
                        "n": n,
                        "m": m,
                    }
                    writer.writerow(ligne)
                    fichier.flush()
                    resultats.append(ligne)
                    print(
                        f"{nom_circuit:<28} {nom_algo:<10} seed={seed} "
                        f"cout={cout} evals={nb_evals} "
                        f"record={ligne['record_cout']}"
                        f"@{ligne['record_evals']}"
                    )

    print(f"\nResultats ecrits dans {sortie}\n")
    print(
        f"{'circuit':<28} {'algo':<10} {'pool':>6} {'final':>6} "
        f"{'gain':>6} {'IQR':>6} {'evals':>7}"
    )
    groupes = {}
    for ligne in resultats:
        groupes.setdefault((ligne["nom_circuit"], ligne["algo"]), []).append(ligne)
    for (nom_circuit, nom_algo), lignes in sorted(groupes.items()):
        mediane, ecart = _mediane_ecart([l["cout"] for l in lignes])
        evals = _mediane_ecart([l["nb_evals"] for l in lignes])[0]
        couts_pool = [
            l["cout_pool"] for l in lignes
            if isinstance(l["cout_pool"], (int, float))
        ]
        ref = _mediane_ecart(couts_pool)[0] if couts_pool else float("nan")
        gain = ref - mediane if couts_pool else float("nan")
        print(
            f"{nom_circuit:<28} {nom_algo:<10} {ref:>6.0f} {mediane:>6.0f} "
            f"{gain:>+6.0f} {ecart:>6.1f} {evals:>7.1f}"
        )


if __name__ == "__main__":
    main()
