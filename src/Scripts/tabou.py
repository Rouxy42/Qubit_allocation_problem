# -*- coding: utf-8 -*-
"""
Module implémentant la Recherche Tabou (Tabu Search - Glover, 1986)
pour le Qubit Allocation Problem.

Intégration projet :
- Exécutable depuis StudentCode.py via `run("tabou")`
- Détecté automatiquement par src/benchmark/benchmark.py
- Retourne le 5-uplet : (nom, best_mapping, best_cost, duree, nb_evals)
"""

import time
import random
from collections import deque


# ==============================================================================
# CONFIGURATION & PARAMÈTRES
# ==============================================================================
nom = "Recherche Tabou"
nom_groupe = "GroupeC"

INIT_CHOISIE = "GLOUTONNE"   # "GLOUTONNE", "ALEATOIRE" ou "NAIVE"

# --- A. Paramètres communs (Budget & Contrôle) ---
TIME_LIMIT = 120.0           # Temps maximum alloué en secondes (None = illimité)
MAX_ITER = 150               # Nombre maximal d'itérations de la boucle principale
MAX_NO_IMPROV = 40           # Convergence précoce : arrêt sans amélioration après X itérations
SEED = None                  # Graine aléatoire pour la reproductibilité (optionnel)
VERBOSE = True               # Afficher ou non les logs de progression

# --- B. Paramètres spécifiques à la Recherche Tabou ---
TABU_SIZE = 7                # Longueur de la mémoire FIFO
SAMPLE_SIZE = 20             # Sous-ensemble de voisins évalués par itération
USE_ASPIRATION = True        # Lever l'interdiction taboue si le voisin bat le record absolu


# Cache mémoire pour éviter de recalculer fitness() sur une association déjà testée
memo_fitness = {}


def evaluer(mapping):
    """Appelle la boîte noire fitness(mapping) avec mise en cache."""
    cle = tuple(mapping)
    if cle not in memo_fitness:
        memo_fitness[cle] = fitness(mapping)
    return memo_fitness[cle]


# ==============================================================================
# GÉNÉRATION DE LA SOLUTION INITIALE
# ==============================================================================
def generer_solution_initiale(circuit, backend, n, m):
    """
    Génère une solution initiale gloutonne (mapping de taille n parmi m) en deux étapes :
    1. Prioriser les qubits logiques par ordre de criticité :
       - Compte le degré pondéré d'interactions à 2 qubits dans le circuit,
         en accordant un poids plus fort aux portes situées au début du circuit (chronologie).
       - Trie les qubits virtuels du plus critique au moins critique.
    2. Affecter les qubits aux chaises physiques de la puce :
       - Place le qubit le plus bavard sur la chaise physique la plus centrale
         (plus fort degré de connectivité matérielle et plus petite distance moyenne).
       - Place chaque qubit suivant sur la chaise libre la plus proche physiquement
         (idéalement à distance 1) des qubits déjà placés avec lesquels il interagit en priorité.
    """
    # --- ÉTAPE 1 : Calcul de la criticité des qubits virtuels (graphe orange) ---
    portes_2q = []
    for instruction in circuit.data:
        if len(instruction.qubits) == 2:
            q1 = circuit.find_bit(instruction.qubits[0]).index
            q2 = circuit.find_bit(instruction.qubits[1]).index
            if q1 != q2:
                portes_2q.append((q1, q2))

    nb_portes = len(portes_2q)
    criticite = [0.0 for _ in range(n)]
    interactions = [[0.0 for _ in range(n)] for _ in range(n)]

    for rang, (q1, q2) in enumerate(portes_2q):
        # Poids chronologique décroissant : ~2.0 au début du circuit, ~1.0 à la fin
        poids = 1.0 + (nb_portes - rang) / max(1, nb_portes)
        criticite[q1] += poids
        criticite[q2] += poids
        interactions[q1][q2] += poids
        interactions[q2][q1] += poids

    # Tri des qubits virtuels du plus critique au moins critique
    qubits_tries = sorted(range(n), key=lambda q: criticite[q], reverse=True)

    # --- ÉTAPE 2 : Analyse de la puce physique (graphe bleu) ---
    matrice_distances = backend.coupling_map.distance_matrix
    voisins_physiques = {p: set() for p in range(m)}
    for u, v in backend.coupling_map.get_edges():
        if u != v:
            voisins_physiques[u].add(v)
            voisins_physiques[v].add(u)

    degre_physique = {p: len(voisins_physiques[p]) for p in range(m)}
    distance_moyenne = {
        p: sum(matrice_distances[p][autre] for autre in range(m)) / m
        for p in range(m)
    }

    # --- ÉTAPE 3 : Affectation gloutonne sur les chaises physiques ---
    mapping = [-1] * n
    chaises_disponibles = set(range(m))
    qubits_deja_places = []

    # 3.a) Qubit le plus bavard -> chaise la plus centrale (fort degré, faible distance moyenne)
    q_plus_bavard = qubits_tries[0]
    chaise_centrale = max(
        chaises_disponibles,
        key=lambda p: (degre_physique[p], -distance_moyenne[p])
    )
    mapping[q_plus_bavard] = chaise_centrale
    chaises_disponibles.remove(chaise_centrale)
    qubits_deja_places.append(q_plus_bavard)

    # 3.b) Qubits suivants -> chaise disponible la plus proche (distance 1 en priorité)
    #      des qubits déjà placés avec lesquels il interagit le plus
    for q in qubits_tries[1:]:
        partenaires = [q_place for q_place in qubits_deja_places if interactions[q][q_place] > 0]

        if not partenaires:
            meilleure_chaise = max(
                chaises_disponibles,
                key=lambda p: (degre_physique[p], -distance_moyenne[p])
            )
        else:
            def score_chaise(p):
                bonus_distance_1 = sum(
                    interactions[q][q_p]
                    for q_p in partenaires
                    if matrice_distances[p][mapping[q_p]] == 1
                )
                cout_distance = sum(
                    interactions[q][q_p] * matrice_distances[p][mapping[q_p]]
                    for q_p in partenaires
                )
                return (bonus_distance_1, -cout_distance, degre_physique[p], -distance_moyenne[p])

            meilleure_chaise = max(chaises_disponibles, key=score_chaise)

        mapping[q] = meilleure_chaise
        chaises_disponibles.remove(meilleure_chaise)
        qubits_deja_places.append(q)

    return mapping


def generer_solution_aleatoire(n, m):
    """Génère une solution initiale tirée uniformément au hasard (n entiers distincts parmi m)."""
    return random.sample(range(m), n)


# ==============================================================================
# ALGORITHME : RECHERCHE TABOU
# ==============================================================================
def recherche_tabou(
    n,
    m,
    evaluer_fn,
    solution_initiale=None,
    # A. Paramètres communs (Budget & Contrôle)
    time_limit=30.0,
    max_iter=150,
    max_no_improv=40,
    seed=None,
    verbose=True,
    # B. Paramètres spécifiques à la Recherche Tabou
    tabu_size=7,
    sample_size=20,
    use_aspiration=True
):
    """
    Algorithme de Recherche Tabou pour le Qubit Allocation Problem.

    Paramètres du problème :
    - n                 : nombre de qubits virtuels (taille du graphe orange)
    - m                 : nombre de qubits physiques (taille du graphe bleu)
    - evaluer_fn        : fonction objectif f(s) à minimiser
    - solution_initiale : liste de n entiers distincts dans {0, ..., m-1} (défaut : [0, ..., n-1])

    A. Paramètres communs (Budget & Contrôle) :
    - time_limit    (float) : temps maximum alloué en secondes (None = illimité)
    - max_iter      (int)   : nombre maximal d'itérations de la boucle principale
    - max_no_improv (int)   : arrêt précoce si aucune amélioration après X itérations (None = désactivé)
    - seed          (int)   : graine aléatoire pour la reproductibilité (optionnel)
    - verbose       (bool)  : afficher ou non les logs de progression

    B. Paramètres spécifiques à la Recherche Tabou :
    - tabu_size      (int)  : longueur de la mémoire FIFO (nombre d'itérations d'interdiction)
    - sample_size    (int)  : taille du sous-ensemble de voisins évalués à chaque itération (None = tous)
    - use_aspiration (bool) : lever l'interdiction taboue si le voisin bat le record absolu
    """
    if seed is not None:
        random.seed(seed)

    t_debut = time.perf_counter()

    # 1. Initialisation
    s = list(solution_initiale) if solution_initiale is not None else list(range(n))
    c_s = evaluer_fn(s)
    s_star = list(s)
    c_star = c_s

    liste_tabou = deque(maxlen=max(0, tabu_size))
    no_improv = 0

    if verbose:
        print(
            f"[Tabou] Initialisation : fitness = {c_star} | "
            f"tabu_size={tabu_size}, sample_size={sample_size}, time_limit={time_limit}s"
        )

    # 2. Boucle principale
    for iteration in range(1, max_iter + 1):
        # Garde-fou : temps limite
        if time_limit is not None and (time.perf_counter() - t_debut) >= time_limit:
            if verbose:
                print(f"[Tabou][Iter {iteration}] Arrêt : temps limite ({time_limit}s) atteint.")
            break

        # Garde-fou : convergence précoce
        if max_no_improv is not None and no_improv >= max_no_improv:
            if verbose:
                print(f"[Tabou][Iter {iteration}] Arrêt : {max_no_improv} itérations sans amélioration.")
            break

        # Génération des mouvements du voisinage N(s) (échanges + déplacements vers chaises vides)
        chaises_occupees = set(s)
        chaises_libres = [p for p in range(m) if p not in chaises_occupees]

        mouvements_possibles = []
        for i in range(n):
            for j in range(i + 1, n):
                mouvements_possibles.append(("swap", i, j))
            for p_libre in chaises_libres:
                mouvements_possibles.append(("move", i, p_libre))

        # Sous-ensemble de voisins à évaluer
        if sample_size is not None and len(mouvements_possibles) > sample_size:
            candidats = random.sample(mouvements_possibles, sample_size)
        else:
            candidats = mouvements_possibles

        meilleur_voisin = None
        meilleur_cout_voisin = float("inf")
        meilleur_mouvement_tabou = None

        for mouv in candidats:
            if time_limit is not None and (time.perf_counter() - t_debut) >= time_limit:
                break

            s_prime = list(s)
            if mouv[0] == "swap":
                _, i, j = mouv
                p1, p2 = s_prime[i], s_prime[j]
                s_prime[i], s_prime[j] = p2, p1
            else:
                _, i, p_libre = mouv
                p1, p2 = s_prime[i], p_libre
                s_prime[i] = p_libre

            attribut_tabou = (min(p1, p2), max(p1, p2))
            est_tabou = (tabu_size > 0) and (attribut_tabou in liste_tabou)

            cout_voisin = evaluer_fn(s_prime)

            # Critère d'acceptation : non tabou OU critère d'aspiration (bat le record absolu)
            if (not est_tabou) or (use_aspiration and cout_voisin < c_star):
                if cout_voisin < meilleur_cout_voisin:
                    meilleur_voisin = s_prime
                    meilleur_cout_voisin = cout_voisin
                    meilleur_mouvement_tabou = attribut_tabou

        if meilleur_voisin is None:
            break

        # Déplacement vers le meilleur voisin retenu (même si dégradant)
        s = meilleur_voisin
        if tabu_size > 0:
            liste_tabou.append(meilleur_mouvement_tabou)

        # Mise à jour du record global s*
        if meilleur_cout_voisin < c_star:
            s_star = list(meilleur_voisin)
            c_star = meilleur_cout_voisin
            no_improv = 0
            if verbose:
                print(f"[Tabou][Iter {iteration}] Nouveau fitness = {c_star}")
        else:
            no_improv += 1

    return s_star, c_star


# ==============================================================================
# POINT D'ENTRÉE COMPATIBLE StudentCode.py & benchmark.py
# ==============================================================================
def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
    else:
        from __main__ import fitness, n, m, instance_num

    try:
        from __main__ import circuit, backend
    except ImportError:
        circuit = None
        backend = None

    memo_fitness.clear()
    debut = time.perf_counter()

    # 1. Génération de la solution initiale
    if INIT_CHOISIE.upper() == "GLOUTONNE" and circuit is not None and backend is not None:
        solution_init = generer_solution_initiale(circuit, backend, n, m)
    elif INIT_CHOISIE.upper() == "ALEATOIRE":
        solution_init = generer_solution_aleatoire(n, m)
    else:
        solution_init = list(range(n))

    if VERBOSE:
        print(f"[Tabou] Solution initiale ({INIT_CHOISIE}) : {solution_init}")

    # 2. Exécution de la Recherche Tabou
    best_mapping, best_cost = recherche_tabou(
        n,
        m,
        evaluer,
        solution_initiale=solution_init,
        time_limit=TIME_LIMIT,
        max_iter=MAX_ITER,
        max_no_improv=MAX_NO_IMPROV,
        seed=SEED,
        verbose=VERBOSE,
        tabu_size=TABU_SIZE,
        sample_size=SAMPLE_SIZE,
        use_aspiration=USE_ASPIRATION,
    )

    duree = time.perf_counter() - debut
    return nom, best_mapping, best_cost, duree, len(memo_fitness)
