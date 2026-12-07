# -*- coding: utf-8 -*-
"""
Hybrid Genetic Algorithm + Variable Neighborhood Search + tabu search.

Self-contained implementation for the Qubit Allocation Problem: nothing is
imported from the other ``Scripts`` modules, although several ideas are
inspired by them.

Pipeline
--------
1. Static analysis of the circuit and of the backend (zero Qiskit call).
2. Greedy embeddings started from a pool of physical roots, the pool size
   being proportional to m. Candidates are screened with an optimization
   level 1 transpilation (cheap proxy) and only a few of them are evaluated
   with the real fitness (optimization level 3).
3. Short genetic algorithm used as an exploration engine. Children are
   deduplicated *before* any evaluation, which is the main lever against
   wasted Qiskit calls.
4. VNS with plateau acceptance and a tabu memory on *moves* (never on whole
   solutions: a tabu list of mappings kills the memoization cache).
5. Finalists are selected by basin (Hamming distance) and verified with
   three measurements because the real fitness is not deterministic.

Integration contract: ``main()`` returns ``(nom, best_mapping, best_cost,
duree, nb_evals)`` like the other scripts and reads ``fitness``, ``circuit``,
``backend``, ``n`` and ``m`` from ``__main__`` unless they are injected.
"""

import random
import sys
import time
from collections import deque

from qiskit.transpiler import Layout
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager


# ==============================================================================
# CONFIGURATION
# ==============================================================================
nom = "AG + VNS tabou"
nom_groupe = "GroupeC"

SEED = None                  # Deterministic random stream when set
VERBOSE = True

# --- Budget (level 3 evaluations are the scarce resource) ---
MAX_EVALS = 2400
BUDGET_RESERVE = 340         # Finalists + final polish + verification
BUDGET_POOL = 4              # Level 3 evaluations spent on pool candidates
BUDGET_VNS_FINAL = 80        # Minimum budget per finalist and per final polish
REPETITIONS_VERIF = 3        # Measurements used to verify a finalist

# --- Genetic algorithm ---
TAILLE_POP = 24
NB_ENFANTS = 24
NB_IMMIGRANTS = 2
TAILLE_MIN_POP = 8
MAX_GENERATIONS = 250
PATIENCE_GEN = 12            # Generations without a significant record
PROB_MUTATION = 0.85
MAX_EVALS_AG = 350           # Hard cap on the exploration phase
PROB_MUTATION_GUIDEE = 0.7   # Share of structural moves inside the mutation

# --- Root pool ---
NB_POOL_MIN = 12
POOL_RATIO = 0.6             # nb_pool = min(m, max(NB_POOL_MIN, round(POOL_RATIO * m)))

# --- VNS + tabu ---
K_MAX_VNS = 3
TENURE_TABOU = 7
LS_MAX_PAS = 20
MAX_PLATEAUX = 4
LS_MAX_VOISINS = 12
PROB_CIBLE = 0.7

# --- Early stopping of a VNS run ---
PATIENCE_VNS_MIN = 100       # Evaluations without significant gain before stopping
PATIENCE_VNS_RATIO = 0.25    # ... or this share of the allocated budget, whichever is larger
MAX_CYCLES_SANS_GAIN = 60    # Hard anti-freeze when every neighbour is already cached

# --- Basin elites ---
ELITES_BASSIN = 5
DELTA_BRUIT = 2              # Improvement threshold used to reset stagnation


# ==============================================================================
# STATE
# ==============================================================================
fitness = None
circuit = None
backend = None
n = 0
m = 0

rng = random.Random()

# Level 3 cache and counters
memo_fitness = {}
_compteur_niveau3 = 0

# Level 1 proxy cache and counter (reported separately, never mixed with the
# real evaluation budget)
memo_proxy = {}
_compteur_niveau1 = 0

# Verification cache, deliberately kept outside the main cache so that the
# search comparisons stay untouched
memo_verification = {}

# Metrics exposed to the validation harness (never used by the search itself)
dernieres_metriques = {}
_cout_record = None
_eval_record = 0
_mapping_record = None


# ==============================================================================
# CACHE AND BUDGET
# ==============================================================================
def evaluer(mapping):
    """Return the fitness of a mapping, hitting the exact cache when possible."""
    global _compteur_niveau3
    cle = tuple(mapping)
    if cle not in memo_fitness:
        memo_fitness[cle] = fitness(list(mapping))
        _compteur_niveau3 += 1
    return memo_fitness[cle]


def nb_evaluations():
    """Number of real (optimization level 3) calls made so far."""
    return _compteur_niveau3


def budget_epuise(marge=0):
    """True when the level 3 budget, minus the given margin, is consumed."""
    return _compteur_niveau3 >= MAX_EVALS - marge


def _noter_record(cout, mapping=None):
    """Track the cheapest cost seen, its evaluations and its mapping."""
    global _cout_record, _eval_record, _mapping_record
    if _cout_record is None or cout < _cout_record:
        _cout_record = cout
        _eval_record = nb_evaluations()
        if mapping is not None:
            _mapping_record = list(mapping)


# ==============================================================================
# COMPACT DISPLAY
# ==============================================================================
def _nombre(valeur):
    """Thousands separator that stays readable in a terminal."""
    return f"{int(valeur):,}".replace(",", " ")


def _nom_instance():
    """Instance number when the caller provides it, otherwise a generic label."""
    module_main = sys.modules.get("__main__")
    numero = getattr(module_main, "instance_num", None)
    return f"Instance {numero}" if numero is not None else "Instance"


def _afficher_titre(lignes):
    """Draw a small box around the header lines."""
    largeur = max(len(ligne) for ligne in lignes) + 4
    print(f"\n╭{'─' * largeur}╮")
    for ligne in lignes:
        print(f"│  {ligne:<{largeur - 2}}│")
    print(f"╰{'─' * largeur}╯")


def _afficher_phase(label, texte):
    """One aligned line per phase, no internal detail."""
    print(f"  {label:<9} {texte}")


def _raison_courte(raison):
    """Keep the stop cause, drop the measured counters."""
    return raison.split(" (")[0]


def _transpiler(mapping, optimization_level):
    """Transpile the circuit with a fixed initial layout at a given level."""
    registre = circuit.qregs[0]
    layout = Layout({registre[i]: mapping[i] for i in range(len(mapping))})
    pm = generate_preset_pass_manager(
        optimization_level, backend, initial_layout=layout
    )
    pm.layout.remove(1)
    pm.layout.remove(1)
    return pm.run(circuit).depth()


def proxy_niveau1(mapping):
    """Cheap optimization level 1 depth, used only to rank the root pool."""
    global _compteur_niveau1
    cle = tuple(mapping)
    if cle not in memo_proxy:
        memo_proxy[cle] = _transpiler(mapping, 1)
        _compteur_niveau1 += 1
    return memo_proxy[cle]


# ==============================================================================
# STATIC ANALYSIS (ZERO QISKIT CALL)
# ==============================================================================
def _couches_portes_2q(portes_2q):
    """Split two-qubit gates into parallel layers with a greedy list schedule."""
    couches = []
    occupes = []
    for a, b in portes_2q:
        place = False
        for i, couche in enumerate(couches):
            if a not in occupes[i] and b not in occupes[i]:
                couche.append((a, b))
                occupes[i].add(a)
                occupes[i].add(b)
                place = True
                break
        if not place:
            couches.append([(a, b)])
            occupes.append({a, b})
    return couches


def analyser_structure(circuit_obj, backend_obj, n_q, m_q):
    """Build every static table needed by the search, without transpiling."""
    portes_2q = []
    for instruction in circuit_obj.data:
        if len(instruction.qubits) == 2:
            a = circuit_obj.find_bit(instruction.qubits[0]).index
            b = circuit_obj.find_bit(instruction.qubits[1]).index
            if a != b:
                portes_2q.append((a, b))

    adj_v = {v: {} for v in range(n_q)}
    criticite = [0.0] * n_q
    nb_portes = len(portes_2q)
    for rang, (a, b) in enumerate(portes_2q):
        # Chronological weight: about 2.0 at the beginning, 1.0 at the end
        poids = 1.0 + (nb_portes - rang) / max(1, nb_portes)
        criticite[a] += poids
        criticite[b] += poids
        adj_v[a][b] = adj_v[a].get(b, 0.0) + poids
        adj_v[b][a] = adj_v[b].get(a, 0.0) + poids

    aretes_v = {tuple(sorted((a, b))) for a, b in portes_2q}
    deg_v = {v: len(adj_v[v]) for v in range(n_q)}

    adj_p = {p: [] for p in range(m_q)}
    aretes_p = set()
    for u, v in backend_obj.coupling_map.get_edges():
        if u == v or u >= m_q or v >= m_q:
            continue
        arete = (min(u, v), max(u, v))
        if arete in aretes_p:
            continue
        aretes_p.add(arete)
        adj_p[u].append(v)
        adj_p[v].append(u)
    deg_p = {p: len(adj_p[p]) for p in range(m_q)}

    couches = _couches_portes_2q(portes_2q)

    densite_v = (
        2.0 * len(aretes_v) / (n_q * (n_q - 1)) if n_q > 1 else 0.0
    )
    paires_p = m_q * (m_q - 1) / 2.0
    densite_p = len(aretes_p) / paires_p if paires_p else 0.0
    nb_faibles = sum(1 for v in range(n_q) if deg_v[v] <= 2)

    ordre_virtuel = sorted(
        range(n_q), key=lambda v: (-criticite[v], -deg_v[v], v)
    )

    features = {
        "n": n_q,
        "m": m_q,
        "ratio_nm": n_q / m_q if m_q else 0.0,
        "densite_v": densite_v,
        "densite_p": densite_p,
        "deg_max_v": max(deg_v.values()) if deg_v else 0,
        "deg_max_p": max(deg_p.values()) if deg_p else 0,
        "nb_aretes_v": len(aretes_v),
        "nb_portes_2q": nb_portes,
        "profondeur_brute": circuit_obj.depth(),
        "nb_couches": len(couches),
        "fraction_degre_faible": nb_faibles / n_q if n_q else 0.0,
    }

    return {
        "n": n_q,
        "m": m_q,
        "portes_2q": portes_2q,
        "couches": couches,
        "adj_v": adj_v,
        "adj_p": adj_p,
        "aretes_v": aretes_v,
        "aretes_physiques": sorted(aretes_p),
        "deg_v": deg_v,
        "deg_p": deg_p,
        "criticite": criticite,
        "dist": backend_obj.coupling_map.distance_matrix,
        "ordre_virtuel": ordre_virtuel,
        "features": features,
    }


def classifier_profil(analyse):
    """Classify the circuit with relative rules only (no instance number)."""
    f = analyse["features"]
    if f["n"] == 0:
        return "generique"
    if f["densite_v"] >= 0.5:
        return "dense"
    # A star or hub has n - 1 edges for n vertices and no dense structure
    if f["deg_max_v"] >= 0.5 * f["n"] and f["nb_aretes_v"] <= f["n"] + 1:
        return "hub"
    if f["fraction_degre_faible"] >= 0.8 and f["nb_couches"] >= max(2, f["n"] // 3):
        return "chaine"
    return "generique"


# ==============================================================================
# GREEDY EMBEDDINGS AND ROOT POOL
# ==============================================================================
def _distance_hamming(a, b):
    return sum(1 for x, y in zip(a, b) if x != y)


def _delta_relocalisation(s, i, q, analyse):
    """Variation of the distance-weighted cost when virtual qubit i moves to q."""
    adj_v = analyse["adj_v"]
    dist = analyse["dist"]
    p = s[i]
    delta = 0.0
    for k, w in adj_v[i].items():
        if k == i:
            continue
        delta += w * (dist[q][s[k]] - dist[p][s[k]])
    return delta


def _delta_swap(s, i, j, analyse):
    """Variation of the distance-weighted cost when positions i and j are swapped."""
    adj_v = analyse["adj_v"]
    dist = analyse["dist"]
    si, sj = s[i], s[j]
    delta = 0.0
    for k, w in adj_v[i].items():
        if k == i or k == j:
            continue
        delta += w * (dist[sj][s[k]] - dist[si][s[k]])
    for k, w in adj_v[j].items():
        if k == i or k == j:
            continue
        delta += w * (dist[si][s[k]] - dist[sj][s[k]])
    return delta


def encastrement_glouton(analyse, racine_p, bruit=0.0, strategie="bfs"):
    """Embed the interaction graph on the coupling graph from one physical root."""
    n_q, m_q = analyse["n"], analyse["m"]
    adj_v, adj_p = analyse["adj_v"], analyse["adj_p"]
    dist, deg_p = analyse["dist"], analyse["deg_p"]
    mapping = {}
    utilises = set()

    def meilleur_libre(partenaires):
        libres = [p for p in range(m_q) if p not in utilises]
        if not libres:
            return None
        if partenaires:
            return min(
                libres,
                key=lambda c: (
                    sum(w * dist[c][mapping[u]] for u, w in partenaires),
                    -deg_p[c],
                    rng.random(),
                ),
            )
        return max(
            libres,
            key=lambda c: (deg_p[c], -dist[c][racine_p], rng.random()),
        )

    if strategie == "criticite":
        # Place virtual qubits by decreasing criticality, no breadth first walk
        for rang, v in enumerate(analyse["ordre_virtuel"]):
            if rang == 0:
                choix = racine_p
            else:
                partenaires = [(u, adj_v[v][u]) for u in adj_v[v] if u in mapping]
                libres = [p for p in range(m_q) if p not in utilises]
                if bruit > 0 and libres and rng.random() < bruit:
                    choix = rng.choice(libres)
                else:
                    choix = meilleur_libre(partenaires)
            if choix is None:
                break
            mapping[v] = choix
            utilises.add(choix)
    else:
        depart = analyse["ordre_virtuel"][0]
        mapping[depart] = racine_p
        utilises.add(racine_p)
        file = deque([depart])
        while file:
            v = file.popleft()
            p = mapping[v]
            voisins = [u for u in adj_v[v] if u not in mapping]
            voisins.sort(key=lambda u: (-len(adj_v[u]), -adj_v[v][u], u))
            for u in voisins:
                libres_adj = [q for q in adj_p[p] if q not in utilises]
                if libres_adj:
                    if bruit > 0 and rng.random() < bruit:
                        choix = rng.choice(libres_adj)
                    else:
                        choix = max(
                            libres_adj,
                            key=lambda q: (deg_p[q], -dist[p][q], rng.random()),
                        )
                else:
                    partenaires = [(w, adj_v[u][w]) for w in adj_v[u] if w in mapping]
                    choix = meilleur_libre(partenaires)
                if choix is None:
                    break
                mapping[u] = choix
                utilises.add(choix)
                file.append(u)

    restants = [p for p in range(m_q) if p not in utilises]
    rng.shuffle(restants)
    for v in range(n_q):
        if v not in mapping:
            mapping[v] = restants.pop() if restants else 0
    return [mapping[i] for i in range(n_q)]


def _racines_ordonnees(analyse):
    """Order physical roots; a chain like circuit starts from low degree qubits."""
    m_q, deg_p = analyse["m"], analyse["deg_p"]
    racines = sorted(range(m_q), key=lambda p: (-deg_p[p], p))
    if analyse.get("profil") == "chaine":
        extremites = sorted(range(m_q), key=lambda p: (deg_p[p], p))[:2]
        racines = extremites + [p for p in racines if p not in extremites]
    return racines


def generer_pool_racines(analyse):
    """Enumerate embeddings from many roots, sized proportionally to m."""
    n_q, m_q = analyse["n"], analyse["m"]
    nb_pool = min(m_q, max(NB_POOL_MIN, int(round(POOL_RATIO * m_q))))
    profil = analyse.get("profil", "generique")
    strategies = ["bfs"]
    if profil == "dense":
        strategies = ["criticite", "bfs"]
    elif profil == "hub":
        strategies = ["bfs", "criticite"]

    racines = _racines_ordonnees(analyse)
    pool, vus = [], set()
    for strategie in strategies:
        for racine in racines:
            if len(pool) >= nb_pool:
                break
            cand = encastrement_glouton(analyse, racine, strategie=strategie)
            cle = tuple(cand)
            if cle not in vus:
                vus.add(cle)
                pool.append(cand)

    essais = 0
    while len(pool) < nb_pool and essais < 100:
        essais += 1
        cand = encastrement_glouton(analyse, rng.choice(racines), bruit=0.2)
        cle = tuple(cand)
        if cle not in vus:
            vus.add(cle)
            pool.append(cand)
    return pool


def selectionner_pool_evalues(pool):
    """Screen the pool at level 1 then evaluate a few diverse candidates for real."""
    mesures = [(proxy_niveau1(cand), cand) for cand in pool]
    mesures.sort(key=lambda x: x[0])

    gardes = []
    for _, cand in mesures:
        if all(_distance_hamming(cand, g) >= 2 for g in gardes):
            gardes.append(cand)
        if len(gardes) >= BUDGET_POOL:
            break
    if not gardes and pool:
        gardes = [pool[0]]
    gardes.sort(key=lambda cand: evaluer(cand))
    return gardes


# ==============================================================================
# GENETIC ALGORITHM (EXPLORATION)
# ==============================================================================
def selection_tournoi(population, scores, k=3):
    """Pick the best of k random individuals."""
    k = min(k, len(population))
    indices = rng.sample(range(len(population)), k)
    return list(population[min(indices, key=lambda i: scores[i])])


def croisement_ox(p1, p2, m_q):
    """Order crossover adapted to a partial permutation of size n among m."""
    n_q = len(p1)
    if n_q < 2:
        return list(p1)
    a, b = sorted(rng.sample(range(n_q + 1), 2))
    enfant = [None] * n_q
    enfant[a:b] = p1[a:b]
    presents = set(p1[a:b])
    idx = 0
    for gene in p2:
        if gene in presents:
            continue
        while idx < n_q and enfant[idx] is not None:
            idx += 1
        if idx >= n_q:
            break
        enfant[idx] = gene
        presents.add(gene)
    if None in enfant:
        libres = [q for q in range(m_q) if q not in presents]
        rng.shuffle(libres)
        for i in range(n_q):
            if enfant[i] is None:
                enfant[i] = libres.pop() if libres else 0
    return enfant


def muter(individu, analyse):
    """Structural mutation: move a critical qubit where it costs the least.

    A random swap on a star only permutes leaves, whose position has almost no
    effect. The guided move relocates one of the most critical virtual qubits
    to the seat that minimises the distance-weighted cost, which is precisely
    the move the final VNS exploits. The blind swap is kept for diversification.
    """
    n_q, m_q = analyse["n"], analyse["m"]
    mutant = list(individu)
    if n_q < 2:
        return mutant

    ordre = analyse["ordre_virtuel"]
    tete = ordre[: max(1, n_q // 3)]

    for _ in range(rng.randint(1, 2)):
        occ = {mutant[k]: k for k in range(n_q)}

        if rng.random() < PROB_MUTATION_GUIDEE:
            i = rng.choice(tete)
            meilleur_q, meilleur_delta, meilleur_k = None, None, None
            for q in range(m_q):
                k = occ.get(q)
                if k == i:
                    continue
                if k is None:
                    delta = _delta_relocalisation(mutant, i, q, analyse)
                else:
                    delta = _delta_swap(mutant, i, k, analyse)
                if meilleur_delta is None or delta < meilleur_delta:
                    meilleur_delta, meilleur_q, meilleur_k = delta, q, k
            if meilleur_q is not None and meilleur_delta < 0:
                if meilleur_k is None:
                    mutant[i] = meilleur_q
                else:
                    mutant[i], mutant[meilleur_k] = mutant[meilleur_k], mutant[i]
                continue

        # Blind swap on a physical edge, for diversification
        aretes = [
            (u, v) for u, v in analyse["aretes_physiques"]
            if u in occ and v in occ
        ]
        if aretes:
            u, v = rng.choice(aretes)
            i, j = occ[u], occ[v]
            mutant[i], mutant[j] = mutant[j], mutant[i]
        else:
            i, j = rng.sample(range(n_q), 2)
            mutant[i], mutant[j] = mutant[j], mutant[i]
    return mutant


def generer_enfants_dedup(population, scores, analyse):
    """Produce children, rejecting anything already evaluated or already drawn."""
    enfants, vus = [], set()
    if len(population) < 2:
        return enfants
    essais = 0
    while len(enfants) < NB_ENFANTS and essais < NB_ENFANTS * 6:
        essais += 1
        p1 = selection_tournoi(population, scores)
        p2 = selection_tournoi(population, scores)
        enfant = croisement_ox(p1, p2, analyse["m"])
        if rng.random() < PROB_MUTATION:
            enfant = muter(enfant, analyse)
        cle = tuple(enfant)
        if cle in vus or cle in memo_fitness:
            continue
        vus.add(cle)
        enfants.append(enfant)
    return enfants


def _dedup_population(population, scores):
    """Collapse exact duplicates, keeping the lowest cost, best first."""
    meilleurs = {}
    for ind, cout in zip(population, scores):
        cle = tuple(ind)
        if cle not in meilleurs or cout < meilleurs[cle]:
            meilleurs[cle] = cout
    items = sorted(meilleurs.items(), key=lambda kv: kv[1])
    return [list(cle) for cle, _ in items], [cout for _, cout in items]


def _maj_bassins(bassins, individu, cout, hamming_min):
    """Maintain at most ELITES_BASSIN elites, one per distinct basin."""
    for i, (c, autre) in enumerate(bassins):
        if _distance_hamming(individu, autre) < hamming_min:
            if cout < c:
                bassins[i] = (cout, list(individu))
                bassins.sort(key=lambda x: x[0])
            return
    bassins.append((cout, list(individu)))
    bassins.sort(key=lambda x: x[0])
    del bassins[ELITES_BASSIN:]


def ag_exploration(analyse, elites_initiaux):
    """Run the exploration GA until the reserved budget is the only one left."""
    n_q, m_q = analyse["n"], analyse["m"]
    debut = _compteur_niveau3
    hamming_min = max(2, n_q // 4)
    population, scores, vus = [], [], set()

    def integrer(individu):
        cle = tuple(individu)
        if cle in vus:
            return False
        vus.add(cle)
        population.append(list(individu))
        scores.append(evaluer(individu))
        return True

    for ind in elites_initiaux:
        integrer(ind)

    essais = 0
    racines = _racines_ordonnees(analyse)
    while (
        len(population) < TAILLE_POP
        and essais < TAILLE_POP * 4
        and not budget_epuise(BUDGET_RESERVE)
    ):
        essais += 1
        integrer(encastrement_glouton(analyse, rng.choice(racines), bruit=0.25))
    essais_rand = 0
    while (
        len(population) < TAILLE_POP
        and essais_rand < TAILLE_POP * 10
        and not budget_epuise(BUDGET_RESERVE)
    ):
        essais_rand += 1
        integrer(rng.sample(range(m_q), n_q))
    if not population:
        return [], [], []

    meilleur_ind = list(population[0])
    meilleur_cout = scores[0]
    bassins = []
    for ind, cout in zip(population, scores):
        if cout < meilleur_cout:
            meilleur_cout, meilleur_ind = cout, list(ind)
        _maj_bassins(bassins, ind, cout, hamming_min)

    generation = 0
    stagnation = 0
    while (
        not budget_epuise(BUDGET_RESERVE)
        and (nb_evaluations() - debut) < MAX_EVALS_AG
        and generation < MAX_GENERATIONS
        and stagnation < PATIENCE_GEN
    ):
        generation += 1
        enfants = generer_enfants_dedup(population, scores, analyse)
        if not enfants:
            break

        nouveau_ind = [list(e) for e in elites_initiaux]
        nouveau_scores = [evaluer(e) for e in nouveau_ind]

        for enfant in enfants:
            if budget_epuise(BUDGET_RESERVE):
                break
            nouveau_ind.append(enfant)
            nouveau_scores.append(evaluer(enfant))

        for _ in range(NB_IMMIGRANTS):
            if budget_epuise(BUDGET_RESERVE):
                break
            immigrant = rng.sample(range(m_q), n_q)
            if tuple(immigrant) in memo_fitness:
                continue
            nouveau_ind.append(immigrant)
            nouveau_scores.append(evaluer(immigrant))

        population, scores = _dedup_population(nouveau_ind, nouveau_scores)

        essais_refill = 0
        while (
            len(population) < TAILLE_MIN_POP
            and essais_refill < TAILLE_MIN_POP * 5
            and not budget_epuise(BUDGET_RESERVE)
        ):
            essais_refill += 1
            integrer(rng.sample(range(m_q), n_q))

        idx = min(range(len(scores)), key=lambda i: scores[i])
        if scores[idx] < meilleur_cout:
            gain = meilleur_cout - scores[idx]
            meilleur_cout, meilleur_ind = scores[idx], list(population[idx])
            stagnation = 0 if gain >= DELTA_BRUIT else stagnation + 1
        else:
            stagnation += 1

        for ind, cout in zip(population, scores):
            _maj_bassins(bassins, ind, cout, hamming_min)

    if budget_epuise(BUDGET_RESERVE):
        arret = "budget d exploration epuise"
    elif (nb_evaluations() - debut) >= MAX_EVALS_AG:
        arret = f"plafond AG atteint ({MAX_EVALS_AG} evals)"
    elif generation >= MAX_GENERATIONS:
        arret = f"limite de {MAX_GENERATIONS} generations"
    else:
        arret = f"stagnation ({stagnation} generations sans gain >= {DELTA_BRUIT})"
    return population, scores, bassins, arret, generation


# ==============================================================================
# VNS WITH TABU ON MOVES
# ==============================================================================
def voisins_ordonnes(s, analyse):
    """Structural neighbours N1 and N2, sorted by an O(n) distance delta."""
    n_q, m_q = analyse["n"], analyse["m"]
    adj_p = analyse["adj_p"]
    occ = {s[i]: i for i in range(n_q)}
    libres = [p for p in range(m_q) if p not in occ]
    candidats = []
    vus = set()

    def ajouter(voisin, cle, delta):
        if cle in vus:
            return
        vus.add(cle)
        candidats.append((delta, voisin, cle))

    # N1: swap on a physical edge, or relocate onto the free end of an edge
    for u, v in analyse["aretes_physiques"]:
        i = occ.get(u)
        j = occ.get(v)
        if i is not None and j is not None:
            voisin = list(s)
            voisin[i], voisin[j] = voisin[j], voisin[i]
            ajouter(voisin, ("s", min(i, j), max(i, j)), _delta_swap(s, i, j, analyse))
        elif i is not None:
            voisin = list(s)
            voisin[i] = v
            ajouter(voisin, ("r", i, v), _delta_relocalisation(s, i, v, analyse))
        elif j is not None:
            voisin = list(s)
            voisin[j] = u
            ajouter(voisin, ("r", j, u), _delta_relocalisation(s, j, u, analyse))

    # N2: relocation of a critical virtual qubit to its best free seat
    if libres:
        for i in range(n_q):
            if not analyse["adj_v"][i]:
                continue
            meilleur = None
            meilleur_delta = None
            for q in libres:
                delta = _delta_relocalisation(s, i, q, analyse)
                if meilleur_delta is None or delta < meilleur_delta:
                    meilleur_delta, meilleur = delta, q
            if meilleur is not None:
                voisin = list(s)
                voisin[i] = meilleur
                ajouter(voisin, ("r", i, meilleur), meilleur_delta)

    candidats.sort(key=lambda x: x[0])
    return candidats


def secousse(s, k, analyse):
    """Shake: k = 1 adjacent move, k = 2 relocation, k >= 3 multi swaps."""
    n_q, m_q = analyse["n"], analyse["m"]
    voisin = list(s)
    if n_q < 2:
        return voisin

    occ = {voisin[i]: i for i in range(n_q)}
    libres = [p for p in range(m_q) if p not in occ]

    if k == 1:
        aretes = [
            (u, v)
            for u, v in analyse["aretes_physiques"]
            if u in occ and v in occ
        ]
        if aretes:
            u, v = rng.choice(aretes)
            i, j = occ[u], occ[v]
            voisin[i], voisin[j] = voisin[j], voisin[i]
        elif libres:
            i = rng.randrange(n_q)
            voisin[i] = rng.choice(libres)
        return voisin

    if k == 2:
        if libres:
            i = rng.randrange(n_q)
            voisin[i] = rng.choice(libres)
        else:
            i, j = rng.sample(range(n_q), 2)
            voisin[i], voisin[j] = voisin[j], voisin[i]
        return voisin

    for _ in range(max(2, k - 1)):
        i = rng.randrange(n_q)
        partenaires = [p for p in analyse["adj_v"][i] if p != i]
        if partenaires and rng.random() < PROB_CIBLE:
            j = rng.choice(partenaires)
        else:
            j = rng.randrange(n_q)
        if i != j:
            voisin[i], voisin[j] = voisin[j], voisin[i]
    return voisin


def descente_plateaux(s, cout, analyse, tabou, limite_evals):
    """First improvement descent accepting plateaus, with a tabu memory on moves."""
    courant, c_courant = list(s), cout
    meilleur, c_meilleur = list(s), cout
    plateaux = 0
    pas = 0

    while pas < LS_MAX_PAS and _compteur_niveau3 < limite_evals and not budget_epuise():
        candidats = voisins_ordonnes(courant, analyse)
        if not candidats:
            break
        meilleur_delta_non_tabu = candidats[0][0]
        choisi = None

        for delta, voisin, cle in candidats[:LS_MAX_VOISINS]:
            if _compteur_niveau3 >= limite_evals or budget_epuise():
                break
            # Do not pay for a tabu move unless its structure looks very good
            if cle in tabou and delta >= meilleur_delta_non_tabu:
                continue
            c_voisin = evaluer(voisin)
            # Aspiration: a tabu move is allowed if it beats the record clearly
            if cle in tabou and c_voisin >= c_meilleur - DELTA_BRUIT:
                continue
            if c_voisin <= c_courant:
                choisi = (voisin, c_voisin, cle)
                break

        if choisi is None:
            break

        voisin, c_voisin, cle = choisi
        tabou.append(cle)
        if c_voisin < c_meilleur:
            meilleur, c_meilleur = list(voisin), c_voisin
        if c_voisin < c_courant:
            plateaux = 0
        else:
            plateaux += 1
            if plateaux > MAX_PLATEAUX:
                break
        courant, c_courant = voisin, c_voisin
        pas += 1

    return meilleur, c_meilleur


def vns_tabou(s, cout, analyse, budget, k_max=K_MAX_VNS, patience=None):
    """VNS loop with stagnation stop; returns (mapping, cost, stop reason)."""
    if patience is None:
        patience = max(PATIENCE_VNS_MIN, int(budget * PATIENCE_VNS_RATIO))
    meilleur, c_meilleur = list(s), cout
    courant, c_courant = list(s), cout
    depart = _compteur_niveau3
    derniere_amelioration = depart
    cycles_sans_gain = 0
    tabou = deque(maxlen=TENURE_TABOU)
    k = 1

    while _compteur_niveau3 - depart < budget and not budget_epuise():
        candidat = secousse(courant, k, analyse)
        c_candidat = evaluer(candidat)
        if _compteur_niveau3 - depart >= budget or budget_epuise():
            break

        ind, c_ind = descente_plateaux(
            candidat, c_candidat, analyse, tabou, depart + budget
        )

        if c_ind < c_meilleur:
            gain = c_meilleur - c_ind
            meilleur, c_meilleur = list(ind), c_ind
            courant, c_courant = list(ind), c_ind
            if gain >= DELTA_BRUIT:
                derniere_amelioration = _compteur_niveau3
                cycles_sans_gain = 0
            else:
                cycles_sans_gain += 1
            k = 1 if gain >= DELTA_BRUIT else k + 1
        else:
            k = k % k_max + 1
            cycles_sans_gain += 1
            # Accept a sideways move within the noise amplitude
            if c_ind <= c_courant + DELTA_BRUIT - 1:
                courant, c_courant = list(ind), c_ind

        sans_gain = _compteur_niveau3 - derniere_amelioration
        if sans_gain >= patience or cycles_sans_gain >= MAX_CYCLES_SANS_GAIN:
            return meilleur, c_meilleur, (
                f"stagnation ({sans_gain} evals, {cycles_sans_gain} cycles "
                f"sans gain >= {DELTA_BRUIT})"
            )

    if budget_epuise():
        return meilleur, c_meilleur, "budget global epuise"
    return meilleur, c_meilleur, "budget alloue epuise"


# ==============================================================================
# FINALISTS AND VERIFICATION
# ==============================================================================
def selectionner_finalistes(population, scores, bassins, analyse, k=3):
    """Pick k finalists from distinct basins, keeping the best per basin."""
    n_q = analyse["n"]
    hamming_min = max(2, n_q // 4)
    candidats = {}
    for ind, cout in zip(population, scores):
        cle = tuple(ind)
        candidats[cle] = min(cout, candidats.get(cle, cout))
    for cout, ind in bassins:
        cle = tuple(ind)
        candidats[cle] = min(cout, candidats.get(cle, cout))

    ordonnes = sorted(candidats.items(), key=lambda kv: kv[1])
    finalistes = []
    for cle, _ in ordonnes:
        if all(_distance_hamming(cle, f) >= hamming_min for f in finalistes):
            finalistes.append(list(cle))
        if len(finalistes) >= k:
            break

    if len(finalistes) < k:
        for cle, _ in ordonnes:
            if list(cle) not in finalistes:
                finalistes.append(list(cle))
            if len(finalistes) >= k:
                break
    return finalistes


def verifier_finalistes(finalistes, repetitions=REPETITIONS_VERIF):
    """Re-measure finalists outside the main cache; return median, min, mapping, values."""
    global _compteur_niveau3
    resultats = []
    for cand in finalistes:
        cle = tuple(cand)
        valeurs = list(memo_verification.get(cle, []))
        while len(valeurs) < repetitions and not budget_epuise():
            valeurs.append(fitness(list(cand)))
            _compteur_niveau3 += 1
        memo_verification[cle] = valeurs
        if not valeurs:
            continue
        # Rank by mean: the grader measures the mapping once, so the criterion
        # that matters is the expected cost, not the best lucky draw.
        moyenne = sum(valeurs) / len(valeurs)
        resultats.append((moyenne, min(valeurs), list(cand), sorted(valeurs)))
    resultats.sort(key=lambda x: (x[0], x[1]))
    return resultats


# ==============================================================================
# ENTRY POINT
# ==============================================================================
def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None,
         circuit_obj=None, backend_obj=None):
    """Run the hybrid algorithm and return (nom, mapping, cout, duree, nb_evals)."""
    global fitness, circuit, backend, n, m
    global _compteur_niveau3, _compteur_niveau1
    global _cout_record, _eval_record, _mapping_record

    # --- Resolve the problem instance -------------------------------------
    module_main = sys.modules.get("__main__")

    def _depuis_main(attribut):
        if module_main is not None and hasattr(module_main, attribut):
            return getattr(module_main, attribut)
        raise RuntimeError(
            f"'{attribut}' doit etre fourni en argument ou defini dans __main__"
        )

    fitness = func_fitness if func_fitness is not None else _depuis_main("fitness")
    circuit = circuit_obj if circuit_obj is not None else _depuis_main("circuit")
    backend = backend_obj if backend_obj is not None else _depuis_main("backend")
    n = nb_q if nb_q is not None else circuit.num_qubits
    m = nb_phys if nb_phys is not None else backend.num_qubits

    # --- Reset the state ---------------------------------------------------
    rng.seed(SEED) if SEED is not None else rng.seed()
    memo_fitness.clear()
    memo_proxy.clear()
    memo_verification.clear()
    dernieres_metriques.clear()
    _compteur_niveau3 = 0
    _compteur_niveau1 = 0
    _cout_record = None
    _eval_record = 0
    _mapping_record = None

    debut = time.perf_counter()

    # --- 1. Static analysis ------------------------------------------------
    analyse = analyser_structure(circuit, backend, n, m)
    analyse["profil"] = classifier_profil(analyse)
    profil = analyse["profil"]
    if VERBOSE:
        _afficher_titre(
            [
                nom,
                f"{_nom_instance()} · structure {profil} · n={n} → m={m}",
            ]
        )

    # --- 2. Root pool ------------------------------------------------------
    pool = generer_pool_racines(analyse)
    elites_pool = selectionner_pool_evalues(pool)
    cout_pool = evaluer(elites_pool[0]) if elites_pool else None
    evals_pool = nb_evaluations()
    if elites_pool:
        _noter_record(cout_pool, elites_pool[0])
    if VERBOSE:
        _afficher_phase(
            "Pool",
            f"{len(pool)} encastrements · {_nombre(evals_pool)} évals · "
            f"départ {cout_pool}",
        )

    # --- 3. Exploration ----------------------------------------------------
    population, scores, bassins, arret_ag, generation = ag_exploration(
        analyse, elites_pool
    )
    evals_ag = nb_evaluations() - evals_pool
    if scores:
        idx_record = min(range(len(scores)), key=lambda i: scores[i])
        _noter_record(scores[idx_record], population[idx_record])
    if VERBOSE:
        _afficher_phase(
            "AG",
            f"{generation} gén. · {_nombre(evals_ag)} évals · "
            f"{cout_pool} → {min(scores) if scores else cout_pool} · "
            f"arrêt {_raison_courte(arret_ag)}",
        )

    # --- 4. Finalists ------------------------------------------------------
    finalistes = selectionner_finalistes(population, scores, bassins, analyse)
    restant = max(0, MAX_EVALS - nb_evaluations() - REPETITIONS_VERIF * 3)
    if finalistes:
        # One equal share per remaining basin, plus one share for the polish
        budget_final = max(BUDGET_VNS_FINAL, restant // (len(finalistes) + 1))
    else:
        budget_final = BUDGET_VNS_FINAL

    if VERBOSE and finalistes:
        departs = " / ".join(str(evaluer(c)) for c in finalistes)
        _afficher_phase("VNS", f"{len(finalistes)} bassins : {departs}")

    resultats = []
    finalistes_convergents = False
    for rang, cand in enumerate(finalistes, start=1):
        debut_finaliste = nb_evaluations()
        cout_depart = evaluer(cand)
        ind, cout, raison = vns_tabou(cand, cout_depart, analyse, budget_final)
        evals_finaliste = nb_evaluations() - debut_finaliste
        resultats.append((cout, ind))
        _noter_record(cout, ind)
        if VERBOSE:
            _afficher_phase(
                "",
                f"#{rang}   {cout_depart:>3} → {cout:<3} "
                f"{_nombre(evals_finaliste):>5} évals · {_raison_courte(raison)}",
            )
        # Basins converged: another finalist reached the same cost, stop paying
        if any(cout == cout_precedent for cout_precedent, _ in resultats[:-1]):
            finalistes_convergents = True
            if VERBOSE and rang < len(finalistes):
                _afficher_phase(
                    "",
                    f"#{rang + 1}-{len(finalistes)} convergence sur {cout} · "
                    f"non exécuté(s)",
                )
            break

    resultats.sort(key=lambda x: x[0])
    evals_finalistes = nb_evaluations() - evals_pool - evals_ag

    # --- 5. Final polish ---------------------------------------------------
    evals_polissage = 0
    arret_polissage = "non execute"
    if resultats:
        cout_m, ind_m = resultats[0]
        debut_polissage = nb_evaluations()
        ind_final, cout_final, arret_polissage = vns_tabou(
            ind_m, cout_m, analyse, budget_final
        )
        evals_polissage = nb_evaluations() - debut_polissage
        _noter_record(cout_final, ind_final)
        if VERBOSE:
            _afficher_phase(
                "",
                f"polissage {cout_m} → {cout_final}   "
                f"{_nombre(evals_polissage)} évals · "
                f"{_raison_courte(arret_polissage)}",
            )
    else:
        ind_final, cout_final = list(range(n)), evaluer(list(range(n)))

    # --- 6. Noise aware verification --------------------------------------
    # The record holder is verified first: a single lucky measurement must not
    # be lost just because another finalist looks better on its own samples.
    a_verifier = []
    for candidat in [_mapping_record, ind_final] + [ind for _, ind in resultats[:2]]:
        if candidat is not None and candidat not in a_verifier:
            a_verifier.append(candidat)
    a_verifier = a_verifier[:3]
    avant_verification = nb_evaluations()
    verifications = verifier_finalistes(a_verifier)
    evals_verification = nb_evaluations() - avant_verification

    if verifications:
        moyenne_retenue, best_min, best_mapping, _ = verifications[0]
        best_cost = int(round(moyenne_retenue))
    else:
        best_cost, best_min, best_mapping = cout_final, cout_final, ind_final
    if VERBOSE:
        if verifications:
            _afficher_phase(
                "Vérif.",
                f"moyenne {REPETITIONS_VERIF} mesures · "
                f"{moyenne_retenue:.1f} → {best_cost} retenu",
            )
        else:
            _afficher_phase("Vérif.", "aucune mesure disponible")

    dernieres_metriques.update(
        {
            "profil": profil,
            "n": n,
            "m": m,
            "cout_pool": cout_pool,
            "evals_pool": evals_pool,
            "evals_ag": evals_ag,
            "arret_ag": arret_ag,
            "evals_finalistes": evals_finalistes,
            "finalistes_convergents": finalistes_convergents,
            "evals_polissage": evals_polissage,
            "arret_polissage": arret_polissage,
            "evals_verification": evals_verification,
            "record_cout": _cout_record,
            "record_evals": _eval_record,
            "evals_niveau3": nb_evaluations(),
            "evals_niveau1": _compteur_niveau1,
            "cout_verifie": best_cost,
        }
    )

    duree = time.perf_counter() - debut
    if VERBOSE:
        par_evaluation = duree / max(1, nb_evaluations())
        _afficher_phase(
            "Total",
            f"{_nombre(nb_evaluations())} évals · {duree:.1f} s · "
            f"{par_evaluation:.3f} s/éval",
        )
        _afficher_phase(
            "",
            f"pool {evals_pool} · AG {evals_ag} · VNS {evals_finalistes} · "
            f"polissage {evals_polissage} · vérif {evals_verification}",
        )
    return nom, best_mapping, best_cost, duree, nb_evaluations()
