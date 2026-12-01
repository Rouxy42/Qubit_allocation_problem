# -*- coding: utf-8 -*-
"""
Module implémentant la Recherche à Voisinages Variables (VNS - Mladenovic & Hansen, 1997)
pour le Qubit Allocation Problem.

Intégration projet :
- Exécutable depuis StudentCode.py via `run("vns")`
- Détecté automatiquement par src/benchmark/benchmark.py
- Retourne le 5-uplet : (nom, best_mapping, best_cost, duree, nb_evals)
"""

import time
import random


# ==============================================================================
# CONFIGURATION & PARAMÈTRES
# ==============================================================================
nom = "Recherche VNS"
nom_groupe = "GroupeC"

INIT_CHOISIE = "GLOUTONNE"   # "GLOUTONNE", "ALEATOIRE" ou "NAIVE"

# --- A. Paramètres communs (Budget & Contrôle) ---
TIME_LIMIT = 120.0           # Temps maximum alloué en secondes (None = illimité)
MAX_ITER = 150               # Nombre maximal d'itérations (cycles) de la boucle principale
MAX_NO_IMPROV = 15           # Convergence précoce : 15 cycles sans amélioration
SEED = None                  # Graine aléatoire pour la reproductibilité (optionnel)
VERBOSE = True               # Afficher ou non les logs de progression

# --- C. Paramètres spécifiques à VNS ---
K_MAX = 3                    # Nombre total de structures de voisinages / force max de secousse
LS_STRATEGY = "first"        # Stratégie de recherche locale : 'first' ou 'best'
LS_MAX_STEPS = 10            # Nombre maximal d'améliorations consécutives en descente locale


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
# ALGORITHME : RECHERCHE À VOISINAGES VARIABLES (VNS)
# ==============================================================================
def extraire_aretes_physiques(backend, m=None):
    """Récupère les arêtes non orientées (u, v) du graphe physique (graphe bleu)."""
    if backend is None:
        return [(i, i + 1) for i in range((m or 0) - 1)]
    aretes = set()
    for u, v in backend.coupling_map.get_edges():
        if u != v:
            aretes.add((min(u, v), max(u, v)))
    return list(aretes)


def secousse_vns(s, k, m, aretes_physiques):
    """
    Secousse (Shaking) dans le voisinage N_k(s) :
    - k = 1 (N1) : échanger deux qubits voisins sur la puce physique.
    - k = 2 (N2) : déplacer un qubit vers une chaise vide inoccupée (ou échange si m == n).
    - k >= 3 (N3+) : transpositions aléatoires à longue distance (k - 1 échanges simultanés).
    """
    s_prime = list(s)
    n = len(s_prime)
    chaises_occupees = {s_prime[i]: i for i in range(n)}
    chaises_libres = [p for p in range(m) if p not in chaises_occupees]

    if k == 1:
        aretes_actives = [
            (u, v) for (u, v) in aretes_physiques
            if u in chaises_occupees or v in chaises_occupees
        ]
        if aretes_actives:
            u, v = random.choice(aretes_actives)
            if u in chaises_occupees and v in chaises_occupees:
                i, j = chaises_occupees[u], chaises_occupees[v]
                s_prime[i], s_prime[j] = s_prime[j], s_prime[i]
            elif u in chaises_occupees:
                s_prime[chaises_occupees[u]] = v
            else:
                s_prime[chaises_occupees[v]] = u
        else:
            i, j = random.sample(range(n), 2)
            s_prime[i], s_prime[j] = s_prime[j], s_prime[i]

    elif k == 2:
        if chaises_libres:
            i = random.randrange(n)
            s_prime[i] = random.choice(chaises_libres)
        else:
            i, j = random.sample(range(n), 2)
            s_prime[i], s_prime[j] = s_prime[j], s_prime[i]

    else:
        # Pour k = 3 : 2 transpositions ; pour k = 4 : 3 transpositions, etc.
        nb_swaps = max(2, k - 1)
        for _ in range(nb_swaps):
            i, j = random.sample(range(n), 2)
            s_prime[i], s_prime[j] = s_prime[j], s_prime[i]

    return s_prime


def descente_locale_N1(
    s_depart,
    aretes_physiques,
    evaluer_fn,
    ls_strategy="first",
    ls_max_steps=10,
    t_debut=None,
    time_limit=None
):
    """
    Recherche locale (Local Search) via le voisinage fin N1 (arêtes physiques de la puce).
    - ls_strategy  : 'first' (First-Improvement) ou 'best' (Best-Improvement)
    - ls_max_steps : nombre maximal d'améliorations consécutives autorisées
    """
    s_curr = list(s_depart)
    c_curr = evaluer_fn(s_curr)
    n = len(s_curr)
    strategy = ls_strategy.lower()

    steps = 0
    while ls_max_steps is None or steps < ls_max_steps:
        if time_limit is not None and t_debut is not None and (time.perf_counter() - t_debut) >= time_limit:
            break

        chaises_occupees = {s_curr[i]: i for i in range(n)}
        voisins_N1 = []

        for u, v in aretes_physiques:
            if u in chaises_occupees and v in chaises_occupees:
                i, j = chaises_occupees[u], chaises_occupees[v]
                voisin = list(s_curr)
                voisin[i], voisin[j] = voisin[j], voisin[i]
                voisins_N1.append(voisin)
            elif u in chaises_occupees:
                voisin = list(s_curr)
                voisin[chaises_occupees[u]] = v
                voisins_N1.append(voisin)
            elif v in chaises_occupees:
                voisin = list(s_curr)
                voisin[chaises_occupees[v]] = u
                voisins_N1.append(voisin)

        random.shuffle(voisins_N1)

        meilleur_voisin = None
        meilleur_cout = c_curr

        for voisin in voisins_N1:
            if time_limit is not None and t_debut is not None and (time.perf_counter() - t_debut) >= time_limit:
                break

            c_voisin = evaluer_fn(voisin)
            if c_voisin < meilleur_cout:
                meilleur_voisin = voisin
                meilleur_cout = c_voisin
                if strategy == "first":
                    break  # First-Improvement : accepte immédiatement la 1ère amélioration

        if meilleur_voisin is not None:
            s_curr = meilleur_voisin
            c_curr = meilleur_cout
            steps += 1
        else:
            break  # Minimum local atteint

    return s_curr, c_curr


def recherche_vns(
    n,
    m,
    backend,
    evaluer_fn,
    solution_initiale=None,
    # A. Paramètres communs (Budget & Contrôle)
    time_limit=30.0,
    max_iter=100,
    max_no_improv=15,
    seed=None,
    verbose=True,
    # C. Paramètres spécifiques à VNS
    k_max=3,
    ls_strategy="first",
    ls_max_steps=10
):
    """
    Algorithme de Recherche à Voisinages Variables (VNS) pour le Qubit Allocation Problem.

    Paramètres du problème :
    - n                 : nombre de qubits virtuels (taille du graphe orange)
    - m                 : nombre de qubits physiques (taille du graphe bleu)
    - backend           : machine quantique cible (fournit coupling_map pour N1)
    - evaluer_fn        : fonction objectif f(s) à minimiser
    - solution_initiale : liste de n entiers distincts dans {0, ..., m-1} (défaut : [0, ..., n-1])

    A. Paramètres communs (Budget & Contrôle) :
    - time_limit    (float) : temps maximum alloué en secondes (None = illimité)
    - max_iter      (int)   : nombre maximal d'itérations (cycles) de la boucle principale
    - max_no_improv (int)   : arrêt précoce si aucune amélioration après X itérations (None = désactivé)
    - seed          (int)   : graine aléatoire pour la reproductibilité (optionnel)
    - verbose       (bool)  : afficher ou non les logs de progression

    C. Paramètres spécifiques à VNS :
    - k_max        (int) : nombre total de structures de voisinages / force maximale de la secousse
    - ls_strategy  (str) : stratégie de recherche locale ('first' ou 'best')
    - ls_max_steps (int) : nombre maximal d'améliorations consécutives dans la descente locale
    """
    if seed is not None:
        random.seed(seed)

    t_debut = time.perf_counter()
    aretes_physiques = extraire_aretes_physiques(backend, m=m)

    # 1. Initialisation
    s = list(solution_initiale) if solution_initiale is not None else list(range(n))
    c_s = evaluer_fn(s)
    best_s = list(s)
    best_c = c_s
    no_improv = 0

    if verbose:
        print(
            f"[VNS] Initialisation : fitness = {best_c} | "
            f"k_max={k_max}, ls_strategy='{ls_strategy}', ls_max_steps={ls_max_steps}, time_limit={time_limit}s"
        )

    # 2. Boucle principale VNS
    for iteration in range(1, max_iter + 1):
        # Garde-fou : temps limite
        if time_limit is not None and (time.perf_counter() - t_debut) >= time_limit:
            if verbose:
                print(f"[VNS][Iter {iteration}] Arrêt : temps limite ({time_limit}s) atteint.")
            break

        # Garde-fou : convergence précoce
        if max_no_improv is not None and no_improv >= max_no_improv:
            if verbose:
                print(f"[VNS][Iter {iteration}] Arrêt : {max_no_improv} itérations sans amélioration.")
            break

        amelioration_globale = False
        k = 1

        while k <= k_max:
            if time_limit is not None and (time.perf_counter() - t_debut) >= time_limit:
                break

            # 1. Secousse (Shaking) : s' <- choisir_random(N_k(s))
            s_prime = secousse_vns(s, k, m, aretes_physiques)

            # 2. Recherche locale (Local Search) : s'' <- LocalSearch(s')
            s_seconde, c_seconde = descente_locale_N1(
                s_prime,
                aretes_physiques,
                evaluer_fn,
                ls_strategy=ls_strategy,
                ls_max_steps=ls_max_steps,
                t_debut=t_debut,
                time_limit=time_limit
            )

            # 3. Actualisation du voisinage (Règle de décision de Hansen)
            if c_seconde < c_s:
                s = s_seconde
                c_s = c_seconde
                k = 1  # Succès -> retour à N1 (intensification)
                if c_s < best_c:
                    best_s = list(s)
                    best_c = c_s
                    amelioration_globale = True
                    if verbose:
                        print(f"[VNS][Iter {iteration}] Nouveau fitness = {best_c}")
            else:
                k += 1  # Échec -> augmentation de la diversification

        if amelioration_globale:
            no_improv = 0
        else:
            no_improv += 1

    return best_s, best_c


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
        print(f"[VNS] Solution initiale ({INIT_CHOISIE}) : {solution_init}")

    # 2. Exécution de VNS
    best_mapping, best_cost = recherche_vns(
        n,
        m,
        backend,
        evaluer,
        solution_initiale=solution_init,
        time_limit=TIME_LIMIT,
        max_iter=MAX_ITER,
        max_no_improv=MAX_NO_IMPROV,
        seed=SEED,
        verbose=VERBOSE,
        k_max=K_MAX,
        ls_strategy=LS_STRATEGY,
        ls_max_steps=LS_MAX_STEPS,
    )

    duree = time.perf_counter() - debut
    return nom, best_mapping, best_cost, duree, len(memo_fitness)
