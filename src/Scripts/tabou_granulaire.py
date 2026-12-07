# -*- coding: utf-8 -*-
"""
Module implémentant la Recherche Tabou Granulaire (Granular Tabu Search - Toth & Vigo, 2003)
adaptée au Qubit Allocation Problem.

Adaptation depuis le CVRP vers le Qubit Allocation Problem :
- Graphe creux granulaire A'(beta) :
    Au lieu d'explorer tous les mouvements (swap / move) entre n'importe quelles paires
    de qubits physiques (O(n^2 + n(m-n))), on restreint les arcs générateurs aux paires
    physiques (p, q) vérifiant dist_phys(p, q) <= theta(beta), augmentées d'un ensemble
    d'arcs essentiels I (arêtes physiques directes de distance 1 + paires physiques
    portant les interactions virtuelles de la solution courante s et du record s*).
    Le seuil de granularité suit la formule de Toth & Vigo :
        theta = max(1.0, beta * d_moy_init)
    avec beta = 1.25 en intensification et beta_div = 1.75 en diversification.
- Double niveau d'évaluation (Surrogate O(deg) + Boîte noire Qiskit) :
    Comme dans GTS où chaque mouvement est évalué en O(1) par arc générateur, tous les
    mouvements du voisinage granulaire A' sont d'abord filtrés instantanément via le delta
    exact d'une fonction proxy pondérée chronologiquement (0 appel Qiskit). Seuls les
    meilleurs candidats (plus quelques candidats aléatoires et candidats tabous pour
    l'aspiration) sont évalués par la vraie fonction objectif Qiskit fitness().
- Mémoire taboue à durée aléatoire :
    T[canon(p1, p2)] = iter + Uniforme(t_min, t_max) (date d'expiration par arête physique).
- Diversification granulaire & reconstruction périodique de A' :
    En cas de stagnation (n_d itérations sans amélioration), retour à s*, élargissement
    du graphe creux (beta -> beta_div) pendant n_h itérations, puis retour à beta.

Intégration projet :
- Exécutable depuis src/StudentCode.py via `run("tabou_granulaire")`
- Détecté automatiquement par src/benchmark/benchmark.py
- Exécutable directement en standalone : `python src/Scripts/tabou_granulaire.py`
- Retourne le 5-uplet : (nom, best_mapping, best_cost, duree, nb_evals)
"""

import os
import sys
import time
import random


# ==============================================================================
# CONFIGURATION & PARAMÈTRES
# ==============================================================================
nom = "Tabou Granulaire (GTS)"
nom_groupe = "GroupeC"

INIT_CHOISIE = "GLOUTONNE"   # "GLOUTONNE", "ALEATOIRE" ou "NAIVE"

# --- A. Budget & contrôle ---
TIME_LIMIT = 120.0           # Temps maximum alloué en secondes (None = illimité)
MAX_ITER = 150               # Nombre maximal d'itérations de la boucle principale
MAX_NO_IMPROV = 40           # Arrêt précoce global après X itérations sans amélioration
SEED = None                  # Graine aléatoire (optionnel, ex: 42)
VERBOSE = True               # Afficher les logs de progression

# --- B. Paramètres spécifiques Granular Tabu Search (Toth & Vigo, 2003) ---
BETA = 1.25                  # Facteur de granularité en intensification
BETA_DIV = 1.75              # Facteur de granularité élargi en diversification
T_MIN = 5                    # Durée taboue minimale (tirage uniforme [T_MIN, T_MAX])
T_MAX = 10                   # Durée taboue maximale
N_D = 12                     # Stagnation (itérations) avant diversification granulaire
N_H = 6                      # Durée (itérations) de la phase de diversification (beta_div)
REBUILD_FACTOR = 2           # Reconstruction périodique de A' toutes les REBUILD_FACTOR * n itérations

# --- C. Budget d'évaluations Qiskit par itération (filtrage par surrogate O(deg)) ---
EVAL_TOP_SURROGATE = 10      # Meilleurs mouvements non-tabous selon le delta proxy
EVAL_RANDOM_EXPLORE = 3      # Mouvements granulaires non-tabous tirés au hasard (robustesse routing)
EVAL_TOP_ASPIRATION = 2      # Meilleurs mouvements tabous testés pour le critère d'aspiration


# Cache mémoire pour éviter de recalculer fitness() sur un mapping déjà testé
memo_fitness = {}


def evaluer(mapping):
    """Appelle la boîte noire fitness(mapping) avec mise en cache."""
    cle = tuple(mapping)
    if cle not in memo_fitness:
        memo_fitness[cle] = fitness(mapping)
    return memo_fitness[cle]


# ==============================================================================
# EXTRACTION DES GRAPHES (ORANGE : CIRCUIT / BLEU : PUCE PHYSIQUE)
# ==============================================================================
def extraire_structure_circuit(circuit, n):
    """
    Extrait les interactions à 2 qubits pondérées chronologiquement :
    poids = 1.0 + (nb_portes - rang) / nb_portes (~2.0 au début, ~1.0 à la fin).
    Retourne (criticite, interactions_mat, adj_virt).
    """
    criticite = [0.0] * n
    interactions = [[0.0] * n for _ in range(n)]

    if circuit is not None:
        portes_2q = []
        for instruction in circuit.data:
            if len(instruction.qubits) == 2:
                q1 = circuit.find_bit(instruction.qubits[0]).index
                q2 = circuit.find_bit(instruction.qubits[1]).index
                if q1 != q2 and q1 < n and q2 < n:
                    portes_2q.append((q1, q2))

        nb_portes = len(portes_2q)
        for rang, (q1, q2) in enumerate(portes_2q):
            poids = 1.0 + (nb_portes - rang) / max(1, nb_portes)
            criticite[q1] += poids
            criticite[q2] += poids
            interactions[q1][q2] += poids
            interactions[q2][q1] += poids

    # Liste d'adjacence creuse du circuit pour calcul rapide du delta proxy en O(deg)
    adj_virt = [
        [(v, interactions[u][v]) for v in range(n) if interactions[u][v] > 0.0]
        for u in range(n)
    ]
    return criticite, interactions, adj_virt


def extraire_structure_puce(backend, m):
    """
    Extrait la matrice des plus courtes distances physiques D[p][q] et les arêtes directes.
    """
    if backend is not None:
        raw_dm = backend.coupling_map.distance_matrix
        dist = [[int(raw_dm[i][j]) for j in range(m)] for i in range(m)]
        aretes_directes = set()
        for u, v in backend.coupling_map.get_edges():
            if 0 <= u < m and 0 <= v < m and u != v:
                aretes_directes.add((u, v))
                aretes_directes.add((v, u))
        return dist, aretes_directes

    # Repli linéaire si aucun backend n'est fourni
    dist = [[abs(i - j) for j in range(m)] for i in range(m)]
    aretes_directes = set()
    for i in range(m - 1):
        aretes_directes.add((i, i + 1))
        aretes_directes.add((i + 1, i))
    return dist, aretes_directes


# ==============================================================================
# SOLUTION INITIALE CONSTRUCTIVE (HEURISTIQUE GLOUTONNE)
# ==============================================================================
def generer_solution_initiale(circuit, backend, n, m):
    """
    Génère une solution initiale gloutonne (analogue à Clarke & Wright dans GTS) :
    1. Trie les qubits virtuels par criticité chronologique décroissante.
    2. Place le plus critique sur la chaise physique la plus centrale.
    3. Place chaque qubit suivant sur la chaise libre maximisant les interactions
       à distance 1 puis minimisant le coût de distance pondéré.
    """
    criticite, interactions, _ = extraire_structure_circuit(circuit, n)
    dist, aretes_directes = extraire_structure_puce(backend, m)

    qubits_tries = sorted(range(n), key=lambda q: criticite[q], reverse=True)

    voisins_physiques = {p: set() for p in range(m)}
    for u, v in aretes_directes:
        voisins_physiques[u].add(v)

    degre_physique = {p: len(voisins_physiques[p]) for p in range(m)}
    distance_moyenne = {
        p: sum(dist[p][autre] for autre in range(m)) / max(1, m)
        for p in range(m)
    }

    mapping = [-1] * n
    chaises_disponibles = set(range(m))
    qubits_deja_places = []

    q_plus_bavard = qubits_tries[0]
    chaise_centrale = max(
        chaises_disponibles,
        key=lambda p: (degre_physique[p], -distance_moyenne[p])
    )
    mapping[q_plus_bavard] = chaise_centrale
    chaises_disponibles.remove(chaise_centrale)
    qubits_deja_places.append(q_plus_bavard)

    for q in qubits_tries[1:]:
        partenaires = [qp for qp in qubits_deja_places if interactions[q][qp] > 0.0]

        if not partenaires:
            meilleure_chaise = max(
                chaises_disponibles,
                key=lambda p: (degre_physique[p], -distance_moyenne[p])
            )
        else:
            def score_chaise(p):
                bonus_d1 = sum(
                    interactions[q][qp]
                    for qp in partenaires
                    if dist[p][mapping[qp]] == 1
                )
                cout_d = sum(
                    interactions[q][qp] * dist[p][mapping[qp]]
                    for qp in partenaires
                )
                return (bonus_d1, -cout_d, degre_physique[p], -distance_moyenne[p])

            meilleure_chaise = max(chaises_disponibles, key=score_chaise)

        mapping[q] = meilleure_chaise
        chaises_disponibles.remove(meilleure_chaise)
        qubits_deja_places.append(q)

    return mapping


def generer_solution_aleatoire(n, m):
    """Génère un mapping admissible tiré uniformément au hasard."""
    return random.sample(range(m), n)


# ==============================================================================
# COMPOSANTS GRANULAR TABU SEARCH (GRAPHE CREUX A' + DELTA PROXY O(deg))
# ==============================================================================
def canon(u, v):
    """Représentation canonique d'une arête physique non orientée pour la liste tabou."""
    return (u, v) if u < v else (v, u)


def distance_moyenne_ponderee(mapping, adj_virt, dist):
    """
    Calcule la distance physique moyenne pondérée des portes à 2 qubits pour un mapping
    (analogue au coût moyen par arc z' / (n + K) dans Toth & Vigo).
    """
    num = 0.0
    den = 0.0
    for u, voisins in enumerate(adj_virt):
        pu = mapping[u]
        for v, w in voisins:
            if u < v:
                num += w * dist[pu][mapping[v]]
                den += w
    return (num / den) if den > 0.0 else 1.5


def extraire_arcs_solution(mapping, adj_virt):
    """
    Extrait les paires de qubits physiques actuellement reliées par une porte à 2 qubits
    dans `mapping` (analogue à arcs(s) et arcs(s*) dans Toth & Vigo).
    """
    arcs = set()
    for u, voisins in enumerate(adj_virt):
        pu = mapping[u]
        for v, _ in voisins:
            if u < v:
                pv = mapping[v]
                arcs.add((pu, pv))
                arcs.add((pv, pu))
    return arcs


def build_sparse_graph(m, dist, aretes_directes, theta, adj_virt, current_mapping, best_mapping):
    """
    Construit le graphe creux granulaire :
        A' = { (p, q) : p != q et dist[p][q] <= theta } U I
    où I regroupe :
    - toutes les arêtes physiques directes (dist == 1, analogue aux arcs du dépôt),
    - les paires physiques portant les interactions virtuelles de `current_mapping`
      et de `best_mapping` (analogue à arcs(s) U arcs(s*)).
    """
    sparse_arcs = set(aretes_directes)
    for p in range(m):
        row = dist[p]
        for q in range(p + 1, m):
            if row[q] <= theta:
                sparse_arcs.add((p, q))
                sparse_arcs.add((q, p))

    sparse_arcs.update(extraire_arcs_solution(current_mapping, adj_virt))
    if best_mapping is not None:
        sparse_arcs.update(extraire_arcs_solution(best_mapping, adj_virt))

    return sparse_arcs


def delta_proxy_move(s, i, p_libre, adj_virt, dist):
    """Delta exact du coût proxy H(s) lors d'un move (qubit virtuel i : p_old -> p_libre)."""
    p_old = s[i]
    delta = 0.0
    for v, w in adj_virt[i]:
        pv = s[v]
        delta += w * (dist[p_libre][pv] - dist[p_old][pv])
    return delta


def delta_proxy_swap(s, i, j, adj_virt, dist):
    """Delta exact du coût proxy H(s) lors d'un swap entre qubits virtuels i et j."""
    pi, pj = s[i], s[j]
    delta = 0.0
    for v, w in adj_virt[i]:
        if v != j:
            pv = s[v]
            delta += w * (dist[pj][pv] - dist[pi][pv])
    for v, w in adj_virt[j]:
        if v != i:
            pv = s[v]
            delta += w * (dist[pi][pv] - dist[pj][pv])
    return delta


# ==============================================================================
# ALGORITHME PRINCIPAL : GRANULAR TABU SEARCH (TOTH & VIGO, 2003)
# ==============================================================================
def recherche_tabou_granulaire(
    n,
    m,
    circuit,
    backend,
    evaluer_fn,
    solution_initiale=None,
    # A. Budget & contrôle
    time_limit=120.0,
    max_iter=150,
    max_no_improv=40,
    seed=None,
    verbose=True,
    # B. Paramètres Granular Tabu Search
    beta=1.25,
    beta_div=1.75,
    t_min=5,
    t_max=10,
    n_d=12,
    n_h=6,
    rebuild_factor=2,
    # C. Filtrage surrogate -> évaluations Qiskit par itération
    eval_top_surrogate=10,
    eval_random_explore=3,
    eval_top_aspiration=2,
):
    """
    Granular Tabu Search (Toth & Vigo, 2003) adaptée au Qubit Allocation Problem.
    Retourne (best_mapping, best_cost).
    """
    if seed is not None:
        random.seed(seed)

    t_debut = time.perf_counter()

    # Précalculs topologiques (faits une seule fois, coût quasi nul)
    _, _, adj_virt = extraire_structure_circuit(circuit, n)
    dist, aretes_directes = extraire_structure_puce(backend, m)

    # 1. Initialisation
    if solution_initiale is not None:
        current = list(solution_initiale)
    else:
        current = generer_solution_initiale(circuit, backend, n, m)

    cur_cost = evaluer_fn(current)
    best_mapping = list(current)
    best_cost = cur_cost

    # Référence de distance moyenne pour le seuil de granularité theta = beta * d_ref
    d_ref = distance_moyenne_ponderee(current, adj_virt, dist)

    current_beta = beta
    div_remaining = 0
    no_improve_div = 0
    no_improve_global = 0
    tabu_until = {}
    rebuild_period = max(10, rebuild_factor * n)

    def rebuild_graph(b_val):
        theta = max(1.0, b_val * d_ref)
        return build_sparse_graph(
            m, dist, aretes_directes, theta, adj_virt, current, best_mapping
        )

    sparse_arcs = rebuild_graph(current_beta)

    if verbose:
        total_paires = m * (m - 1) // 2
        nb_paires_a_prime = len(sparse_arcs) // 2
        print(
            f"[GTS] Initialisation : fitness = {best_cost} | "
            f"d_ref={d_ref:.2f}, |A'|={nb_paires_a_prime}/{total_paires} paires "
            f"(beta={beta}, beta_div={beta_div}), time_limit={time_limit}s"
        )

    # 2. Boucle principale
    for it in range(1, max_iter + 1):
        # Garde-fou : temps limite
        if time_limit is not None and (time.perf_counter() - t_debut) >= time_limit:
            if verbose:
                print(f"[GTS][Iter {it}] Arrêt : temps limite ({time_limit}s) atteint.")
            break

        # Garde-fou : convergence précoce globale
        if max_no_improv is not None and no_improve_global >= max_no_improv:
            if verbose:
                print(f"[GTS][Iter {it}] Arrêt : {max_no_improv} itérations sans amélioration.")
            break

        # Mapping inverse chaise physique -> qubit virtuel (O(n))
        occ = {current[i]: i for i in range(n)}

        # --- Exploration du voisinage granulaire multiple en O(|A'|) ---
        # Chaque arc générateur (p, q) ∈ A' produit :
        #   - un swap(i, j) si p et q sont tous deux occupés
        #   - un move(i, q) si p est occupé et q est libre (relocate)
        non_tabu_moves = []
        tabu_moves = []
        vus_swaps = set()

        for p, q in sparse_arcs:
            i = occ.get(p)
            if i is None:
                continue

            j = occ.get(q)
            edge_key = canon(p, q)
            is_tabu = tabu_until.get(edge_key, 0) > it

            if j is not None:
                # Mouvement 1 : Swap entre les deux qubits virtuels placés en p et q
                if edge_key in vus_swaps:
                    continue
                vus_swaps.add(edge_key)
                dh = delta_proxy_swap(current, i, j, adj_virt, dist)
                mvt = (dh, "swap", i, j, p, q)
            else:
                # Mouvement 2 : Relocate / Move du qubit virtuel i vers la chaise vide q
                dh = delta_proxy_move(current, i, q, adj_virt, dist)
                mvt = (dh, "move", i, q, p, q)

            if is_tabu:
                tabu_moves.append(mvt)
            else:
                non_tabu_moves.append(mvt)

        if not non_tabu_moves and not tabu_moves:
            break

        # --- Sélection des candidats granulaires à évaluer par Qiskit ---
        non_tabu_moves.sort(key=lambda x: (x[0], random.random()))
        tabu_moves.sort(key=lambda x: (x[0], random.random()))

        candidats = []
        # 1) Top mouvements non-tabous selon le surrogate O(deg)
        top_nt = non_tabu_moves[:eval_top_surrogate]
        candidats.extend((mvt, False) for mvt in top_nt)

        # 2) Exploration aléatoire dans le reste du voisinage granulaire A'
        reste_nt = non_tabu_moves[eval_top_surrogate:]
        if reste_nt and eval_random_explore > 0:
            echantillon = random.sample(reste_nt, min(eval_random_explore, len(reste_nt)))
            candidats.extend((mvt, False) for mvt in echantillon)

        # 3) Meilleurs mouvements tabous (permet au critère d'aspiration de s'exprimer)
        if tabu_moves and eval_top_aspiration > 0:
            candidats.extend((mvt, True) for mvt in tabu_moves[:eval_top_aspiration])

        # --- Évaluation réelle (boîte noire Qiskit) des candidats sélectionnés ---
        best_move = None
        best_move_cost = float("inf")
        fallback_move = None
        fallback_cost = float("inf")

        for mvt, is_tabu in candidats:
            if time_limit is not None and (time.perf_counter() - t_debut) >= time_limit:
                break

            _, kind, a, b, p1, p2 = mvt
            s_prime = list(current)
            if kind == "swap":
                s_prime[a], s_prime[b] = s_prime[b], s_prime[a]
            else:
                s_prime[a] = b

            cost_prime = evaluer_fn(s_prime)
            aspiration = cost_prime < best_cost

            if (not is_tabu or aspiration) and cost_prime < best_move_cost:
                best_move_cost = cost_prime
                best_move = (s_prime, p1, p2)
            elif cost_prime < fallback_cost:
                fallback_cost = cost_prime
                fallback_move = (s_prime, p1, p2)

        chosen = best_move if best_move is not None else fallback_move
        chosen_cost = best_move_cost if best_move is not None else fallback_cost
        if chosen is None:
            break

        # 3. Application du mouvement + mise à jour liste taboue & graphe creux A'
        current, p1, p2 = chosen
        cur_cost = chosen_cost

        tabu_until[canon(p1, p2)] = it + random.randint(t_min, t_max)
        sparse_arcs.add((p1, p2))
        sparse_arcs.add((p2, p1))

        # 4. Mise à jour du record global s*
        if cur_cost < best_cost:
            best_cost = cur_cost
            best_mapping = list(current)
            no_improve_div = 0
            no_improve_global = 0
            if verbose:
                phase = "DIV" if div_remaining > 0 else "INT"
                print(f"[GTS][Iter {it}][{phase}] Nouveau fitness = {best_cost}")
        else:
            no_improve_div += 1
            no_improve_global += 1

        # 5. Diversification granulaire (beta -> beta_div pendant n_h itérations)
        if div_remaining > 0:
            div_remaining -= 1
            if div_remaining == 0:
                current_beta = beta
                sparse_arcs = rebuild_graph(current_beta)
        elif no_improve_div >= n_d:
            current = list(best_mapping)
            cur_cost = best_cost
            current_beta = beta_div
            div_remaining = n_h
            no_improve_div = 0
            sparse_arcs = rebuild_graph(current_beta)
            if verbose:
                print(
                    f"[GTS][Iter {it}] Diversification granulaire : "
                    f"retour s* (fitness={best_cost}), beta={beta_div}, |A'|={len(sparse_arcs) // 2} paires"
                )

        # 6. Reconstruction périodique du graphe creux toutes les 2n itérations
        if it % rebuild_period == 0 and div_remaining == 0:
            sparse_arcs = rebuild_graph(current_beta)

    return best_mapping, best_cost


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
        print(f"[GTS] Solution initiale ({INIT_CHOISIE}) : {solution_init}")

    # 2. Exécution de la Recherche Tabou Granulaire
    best_mapping, best_cost = recherche_tabou_granulaire(
        n,
        m,
        circuit,
        backend,
        evaluer,
        solution_initiale=solution_init,
        time_limit=TIME_LIMIT,
        max_iter=MAX_ITER,
        max_no_improv=MAX_NO_IMPROV,
        seed=SEED,
        verbose=VERBOSE,
        beta=BETA,
        beta_div=BETA_DIV,
        t_min=T_MIN,
        t_max=T_MAX,
        n_d=N_D,
        n_h=N_H,
        rebuild_factor=REBUILD_FACTOR,
        eval_top_surrogate=EVAL_TOP_SURROGATE,
        eval_random_explore=EVAL_RANDOM_EXPLORE,
        eval_top_aspiration=EVAL_TOP_ASPIRATION,
    )

    duree = time.perf_counter() - debut
    return nom, best_mapping, best_cost, duree, len(memo_fitness)


# ==============================================================================
# EXÉCUTION DIRECTE EN STANDALONE (via source.py)
# ==============================================================================
if __name__ == "__main__":
    # Assure l'import de source.py et l'accès relatif à ./Instances/
    src_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    os.chdir(src_dir)

    from source import instance_selector, fitness_inner

    instance_num = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    backend, circuit, n, m = instance_selector(instance_num)

    def fitness(mapping):
        return fitness_inner(mapping, circuit, backend)

    print(f"=== {nom} | Instance {instance_num} (n={n}, m={m}) ===")
    nom_algo, best_mapping, best_cost, duree, nb_evals = main(instance_num, fitness, n, m)
    print(f"\n[{nom_algo}] Instance {instance_num} terminée en {duree:.2f}s")
    print(f"Évaluations Qiskit réelles : {nb_evals}")
    print(f"Meilleure association : {best_mapping}")
    print(f"Coût final : {best_cost}")
