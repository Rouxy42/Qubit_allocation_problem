# -*- coding: utf-8 -*-
"""
Initialisation par ENCASTREMENT DE GRAPHE — test isole.

Objectif experimental
---------------------
Ce module est volontairement identique a genetique.py (memes parametres, memes
operateurs, meme budget) a UNE SEULE difference pres : la population initiale
n'est pas tiree au hasard, elle est construite en exploitant la structure du
circuit et le graphe de couplage du backend.

But : mesurer l'apport ISOLE de la connaissance topologique. Les neuf versions
precedentes empilaient plusieurs mecanismes sans jamais tester cette piste seule.

Pourquoi cette piste
--------------------
La lecture des fichiers .qasm montre que plusieurs instances ont des structures
triviales a decrire :

    Instance 4 : ETOILE   h q[0] puis cx q[0],q[k] pour k = 1..18
    Instance 7 : CHAINE   cx q[19],q[18] ... cx q[1],q[0]
    Instance 9 : CHAINE   meme motif, 25 qubits
    Instance 1 : HUB      q[11] a un degre de 11 sur 11

Sur ces instances, le probleme n'est pas une recherche aveugle dans 10^13
permutations, mais un ENCASTREMENT DE GRAPHE : placer les qubits virtuels les
plus connectes sur les qubits physiques les mieux connectes, en respectant les
adjacences.

Principe : parcours en largeur glouton (BFS)
--------------------------------------------
1. Le qubit virtuel de plus haut degre est place sur le qubit physique de plus
   haut degre.
2. On parcourt ensuite le graphe virtuel en largeur : pour chaque voisin non
   place d'un qubit deja place, on choisit parmi les voisins PHYSIQUES libres
   celui de plus haut degre.
3. Si aucun voisin physique n'est libre, on prend n'importe quel qubit physique
   libre (repli).

Sur une chaine (instance 7), le BFS suit le chemin et place les qubits le long
d'un chemin physique : cela revient a chercher un chemin hamiltonien. Sur une
etoile (instance 4), le hub est ancre au centre.
"""

import random
import sys
import time
from collections import deque

# --- Parametres STRICTEMENT identiques a genetique.py ---
nom = "Init gloutonne (encastrement) + GA"
nom_groupe = "GroupeC"

pop_size = 25
nb_generations = 120
prob_mutation = 0.35
elitisme = 2

# Nombre d'individus gloutons distincts dans la population initiale.
# 1 = un seul encastrement, le reste aleatoire.
# >1 = plusieurs variantes (rotations / permutations des ex-aequo).
nb_gloutons = 5

memo_fitness = {}


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------
def evaluer(mapping):
    cle = tuple(mapping)
    if cle not in memo_fitness:
        memo_fitness[cle] = fitness(mapping)
    return memo_fitness[cle]


# ---------------------------------------------------------------------------
# Extraction des graphes
# ---------------------------------------------------------------------------
def graphe_virtuel(circuit_obj, n):
    """Graphe d'interaction des qubits virtuels, pondere par le nombre de portes a 2 qubits."""
    adj = {i: {} for i in range(n)}
    if circuit_obj is None:
        return adj
    try:
        for instruction in circuit_obj.data:
            qubits = instruction.qubits
            if len(qubits) == 2:
                u = circuit_obj.find_bit(qubits[0]).index
                v = circuit_obj.find_bit(qubits[1]).index
                if u == v or u >= n or v >= n:
                    continue
                adj[u][v] = adj[u].get(v, 0) + 1
                adj[v][u] = adj[v].get(u, 0) + 1
    except Exception:
        pass
    return adj


def graphe_physique(backend_obj, m):
    """Graphe de couplage du backend (non oriente)."""
    adj = {i: set() for i in range(m)}
    if backend_obj is None:
        return adj
    try:
        for u, v in backend_obj.coupling_map.get_edges():
            if 0 <= u < m and 0 <= v < m and u != v:
                adj[u].add(v)
                adj[v].add(u)
    except Exception:
        pass
    return adj


# ---------------------------------------------------------------------------
# Encastrement glouton (BFS)
# ---------------------------------------------------------------------------
def encastrement_glouton(adj_v, adj_p, n, m, bruit=0.0, racine_p=None):
    """Construit un mapping par parcours en largeur glouton du graphe virtuel.

    `bruit`     : probabilite de choisir un voisin physique au hasard plutot que
                  le mieux connecte. Permet de generer des encastrements distincts.
    `racine_p`  : qubit physique d'ancrage impose. Si None, on prend le mieux connecte.

    IMPORTANT (mesure) : le choix de la racine physique fait chuter le cout de 89 a
    22 sur l'instance 7 (chaine). Le nombre de qubits de degre maximal est souvent
    superieur a 1, donc tirer la racine au hasard produit une enorme variance.
    On impose donc la racine dans le test systematique.
    """
    # Degre pondere de chaque qubit virtuel (nb d'interactions)
    deg_v = {i: sum(adj_v[i].values()) for i in range(n)}
    # Degre de chaque qubit physique
    deg_p = {i: len(adj_p[i]) for i in range(m)}

    # 1. Ancrage : qubit virtuel le plus connecte -> qubit physique choisi
    racine_v = max(range(n), key=lambda q: (deg_v[q], random.random()))
    if racine_p is None:
        candidats_p = sorted(range(m), key=lambda q: (-deg_p[q], random.random()))
        racine_p = candidats_p[0]

    mapping = {racine_v: racine_p}
    utilises = {racine_p}

    # 2. Parcours en largeur du graphe virtuel
    file = deque([racine_v])
    while file:
        v = file.popleft()
        p = mapping[v]

        # Voisins virtuels non places, les plus contraints d'abord
        voisins_v = [u for u in adj_v[v] if u not in mapping]
        voisins_v.sort(key=lambda u: (-deg_v[u], random.random()))

        for u in voisins_v:
            # Voisins physiques libres de p
            libres = [q for q in adj_p[p] if q not in utilises]
            if libres:
                if bruit > 0 and random.random() < bruit:
                    choix = random.choice(libres)
                else:
                    # Prendre le voisin physique le mieux connecte, pondere par
                    # l'intensite de l'interaction virtuelle
                    poids = adj_v[v].get(u, 1)
                    choix = max(libres, key=lambda q: (deg_p[q] * 1.0 + poids * 0.1, random.random()))
            else:
                restants = [q for q in range(m) if q not in utilises]
                if not restants:
                    break
                choix = random.choice(restants)

            mapping[u] = choix
            utilises.add(choix)
            file.append(u)

    # 3. Repli : tout qubit virtuel non place recoit un qubit physique libre
    restants = [q for q in range(m) if q not in utilises]
    random.shuffle(restants)
    for v in range(n):
        if v not in mapping:
            mapping[v] = restants.pop() if restants else 0

    return [mapping[i] for i in range(n)]


# ---------------------------------------------------------------------------
# Operateurs GA — copie fidele de genetique.py
# ---------------------------------------------------------------------------
def creer_individu():
    return random.sample(range(m), n)


def selection_tournoi(population, scores, k=3):
    indices = random.sample(range(len(population)), k)
    meilleur_idx = min(indices, key=lambda i: scores[i])
    return population[meilleur_idx][:]


def croisement_ox(parent1, parent2):
    if n < 2:
        return parent1[:]
    a, b = sorted(random.sample(range(n + 1), 2))
    enfant = [None] * n
    enfant[a:b] = parent1[a:b]
    deja_presents = set(parent1[a:b])

    idx_enfant = 0
    for gene in parent2:
        if gene not in deja_presents:
            while idx_enfant < n and enfant[idx_enfant] is not None:
                idx_enfant += 1
            if idx_enfant < n:
                enfant[idx_enfant] = gene
                deja_presents.add(gene)

    if None in enfant:
        libres = [q for q in range(m) if q not in deja_presents]
        random.shuffle(libres)
        for i in range(n):
            if enfant[i] is None:
                enfant[i] = libres.pop()
    return enfant


def mutation(individu):
    mutant = individu[:]
    if n == m or random.random() < 0.5:
        if n >= 2:
            i, j = random.sample(range(n), 2)
            mutant[i], mutant[j] = mutant[j], mutant[i]
    else:
        utilises = set(mutant)
        libres = [q for q in range(m) if q not in utilises]
        if libres:
            idx = random.randrange(n)
            mutant[idx] = random.choice(libres)
    return mutant


# ---------------------------------------------------------------------------
# Boucle principale
# ---------------------------------------------------------------------------
def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
    else:
        from __main__ import fitness, n, m, instance_num

    memo_fitness.clear()
    debut = time.time()

    # --- Extraction de la structure (uniquement pour l'initialisation) ---
    module = sys.modules.get("__main__")
    circuit_obj = getattr(module, "circuit", None)
    backend_obj = getattr(module, "backend", None)

    adj_v = graphe_virtuel(circuit_obj, n)
    adj_p = graphe_physique(backend_obj, m)

    # --- Population initiale : encastrements gloutons + aleatoire ---
    population = []
    vus = set()

    # Degre physique, pour enumerer les racines candidates
    deg_p = {i: len(adj_p[i]) for i in range(m)}
    racines_candidates = sorted(range(m), key=lambda q: -deg_p[q])

    # SYSTEMATIQUE : un encastrement deterministe par racine physique candidate.
    # Corrige la variance observee (instance 7 : couts de 22 a 89 selon la racine).
    for racine in racines_candidates:
        if len(population) >= min(nb_gloutons, pop_size):
            break
        cand = encastrement_glouton(adj_v, adj_p, n, m, bruit=0.0, racine_p=racine)
        cle = tuple(cand)
        if cle not in vus:
            vus.add(cle)
            population.append(cand)

    # Variantes bruitees pour completer la diversite
    essais = 0
    while len(population) < min(nb_gloutons, pop_size) and essais < 200:
        essais += 1
        cand = encastrement_glouton(adj_v, adj_p, n, m, bruit=0.15)
        if tuple(cand) not in vus:
            vus.add(tuple(cand))
            population.append(cand)

    # Complement aleatoire (comme genetique.py)
    while len(population) < pop_size:
        population.append(creer_individu())

    scores = [evaluer(ind) for ind in population]

    meilleur_idx = min(range(pop_size), key=lambda i: scores[i])
    best_mapping = population[meilleur_idx][:]
    best_cost = scores[meilleur_idx]

    print(
        f"Gen 0 | Init gloutonne ({len(vus)} encastrement(s)) | "
        f"Meilleur cout : {best_cost}"
    )

    # --- Boucle GA identique a genetique.py ---
    for gen in range(1, nb_generations + 1):
        population_triee = [ind for _, ind in sorted(zip(scores, population), key=lambda x: x[0])]
        scores_tries = sorted(scores)

        if scores_tries[0] < best_cost:
            best_cost = scores_tries[0]
            best_mapping = population_triee[0][:]
            print(f"Gen {gen} | Nouveau meilleur : {best_cost} ({time.time() - debut:.1f}s)")

        nouvelle_population = [ind[:] for ind in population_triee[:elitisme]]

        while len(nouvelle_population) < pop_size:
            p1 = selection_tournoi(population, scores)
            p2 = selection_tournoi(population, scores)

            enfant = croisement_ox(p1, p2)
            if random.random() < prob_mutation:
                enfant = mutation(enfant)

            nouvelle_population.append(enfant)

        population = nouvelle_population
        scores = [evaluer(ind) for ind in population]

    for ind, sc in zip(population, scores):
        if sc < best_cost:
            best_cost = sc
            best_mapping = ind[:]

    duree = time.time() - debut
    return nom, best_mapping, best_cost, duree, len(memo_fitness)
