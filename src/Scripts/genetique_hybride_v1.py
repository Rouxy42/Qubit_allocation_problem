# -*- coding: utf-8 -*-
"""
GA hybride v9 — Initialisation gloutonne + Ilots + VNS + Intensification.

DECOUVERTE DECISIVE (mesuree)
-----------------------------
L'encastrement glouton du graphe virtuel sur le graphe physique, SANS aucune
iteration de GA, bat la reference sur trois instances :

    Instance 1 : 47  vs 50  (reference)   -> meilleur
    Instance 7 : 22  vs 22  (exacte)      -> OPTIMAL
    Instance 9 : 48  vs 51  (reference)   -> meilleur

...pour un cout de ~6 evaluations Qiskit, contre 2400 pour la version precedente
et 2785 pour genetique.py.

Les neuf versions precedentes cherchaient a ameliorer le MOTEUR DE RECHERCHE
(recuit, VNS, tabou, ilots, redemarrages). Le gain principal venait en realite de
la CONNAISSANCE DE LA STRUCTURE du probleme : sur un circuit en chaine ou en hub,
la bonne solution est un encastrement de graphe, pas un optimum trouve par
recherche aveugle dans 10^13 permutations.

v9 conserve tout l'acquis de la v8.3 et ajoute UNIQUEMENT l'initialisation
informee : 3 encastrements gloutons par ilot, racines physiques differentes, et
protection du meilleur comme invariant hors population.

Rappel des corrections v7/v8 conservees
---------------------------------------
1. Le meilleur individu trouve par la recherche locale est REINJECTE dans l'ilot
   (bug v6 : il restait dans best_cost sans jamais entrer dans la population).
2. Ilots isoles + migration : corrige l'effondrement de population (en v6, ~58 %
   des enfants etaient des doublons exacts).
3. VNS a voisinages croissants, acceptation des plateaux, tabou anti-cycle.
4. Redemarrage hybride : 2 elites + 2 immigrants aleatoires + perturbations.
5. Intensification sur l'elite des ilots (3 champions puis le meilleur).
6. Correctif de `migrer()` : indexation sur len(scores_ilots[k]) et non taille_ilot.

Budget : uniquement des evaluations Qiskit (plus de budget de generations).
"""

import math
import random
import sys
import time
from collections import deque

# ---------------------------------------------------------------------------
# 1. Parametres
# ---------------------------------------------------------------------------
nom = "Glouton + Ilots + VNS"
nom_groupe = "GroupeC"

# --- Initialisation gloutonne (v9) ---
nb_gloutons_par_ilot = 3      # sur taille_ilot = 12 : compromis capitalisation/diversite
proteger_meilleur_glouton = True

# --- Ilots ---
nb_ilots = 4
taille_ilot = 12
migration_intervalle = 15
nb_migrants = 2

# --- GA (operateurs identiques a genetique.py) ---
prob_mutation = 0.35
elitisme = 2

# --- VNS (reequilibre en v8) ---
niveaux_vns = 4
budget_vns = 20           # marches plus courtes qu'en v7 (30)
horizon_tabou = 12
nb_eduques = 2            # nb d'ILOTS qui eduquent, par generation (rotation)
enfants_eduques = 1       # nb d'enfants eduques par ilot selectionne

# --- Specialisation des ilots (v10) : EXPERIENCE TESTEE PUIS NEUTRALISEE ---
#
# MOTIVATION INITIALE : les ilots produisent deux types de travail dont les couts
# sont opposes.
#   - diversification : individus neufs -> evaluations Qiskit PLEINES
#   - intensification : variantes proches, souvent deja en cache -> quasi GRATUITES
# Sur l'instance 1 : 7,8 nouveaux individus par generation pour 40 enfants produits,
# soit 80 % du travail absorbe gratuitement par le cache.
#
# RESULTAT MESURE de la repartition 1 div / 3 int : ELLE NE TIENT PAS SES PROMESSES.
#   - instance 1 : 35 au lieu de 32 (degradation)
#   - instance 3 : 116 au lieu de 115 (neutre)
#   - instance 9 : 34 au lieu de 40 (mais ce gain vient du critere d'arret, pas d'ici)
#
# CAUSE IDENTIFIEE : l'ilot de diversification redemarre AUTANT que les trois ilots
# d'intensification reunis (mesure : 20/20 sur l'instance 1, 23/23 sur l'instance 3).
# Avec patience 8 et mutation 0.50, il produit du bruit et ses migrations injectent
# des individus mediocres dans les ilots d'intensification.
#


# DECISION : specialisation NEUTRALISEE -> tous les ilots utilisent `profil_std`,
# qui reproduit EXACTEMENT les parametres de la v9 (mutation 0.35, patience 12,
# 2 immigrants, 2 elites).
#
# ATTENTION (erreur corrigee) : passer les ilots en "int" n'etait PAS neutre, car
# le profil int modifie 4 parametres de base (mutation 0.20, patience 40, 1 immigrant,
# 4 elites). Mesure : instance 1 a 35 au lieu de 32, instance 3 a 119 au lieu de 115.
# Le profil reellement neutre est celui ci-dessous.
types_ilots = ["std", "std", "std", "std"]

profil_std = {
    "prob_mutation": 0.35,        # valeur v9
    "patience_ilot": 12,          # valeur v9
    "immigrants_aleatoires": 2,   # valeur v9
    "elitisme_redemarrage": 2,    # valeur v9
}
profil_div = {
    "prob_mutation": 0.50,        # explore largement
    "patience_ilot": 8,           # relance vite
    "immigrants_aleatoires": 3,   # injecte du materiel neuf
    "elitisme_redemarrage": 2,
}
profil_int = {
    "prob_mutation": 0.20,        # preserve les bons schemas
    "patience_ilot": 40,          # laisse converger longuement
    "immigrants_aleatoires": 1,
    "elitisme_redemarrage": 4,
}

nb_int_eduques_par_generation = 2   # parmi les ilots INT
freq_eduque_div = 4                 # le DIV n'eduit qu'une generation sur 4

# Plafond GLISSANT : un redemarrage ancien expire apres `fenetre_rearmement` generations.
fenetre_rearmement = 30           # profondeur de la fenetre glissante
max_redemarrages_fenetre = 2      # redemarrages autorises DANS la fenetre


def profil(k):
    """Renvoie le profil de parametres de l'ilot k."""
    t = types_ilots[k]
    if t == "div":
        return profil_div
    if t == "int":
        return profil_int
    return profil_std

# --- Critere d'arret global ---
# Sans ce critere, la boucle d'exploration tourne jusqu'a epuisement des
# `budget_exploration` evaluations, meme quand plus rien ne progresse.
# Mesure v8.1 (instance 3) : derniere amelioration a la generation 385, puis
# 1424 generations steriles jusqu'a la fin (generation 1809).
#
# 300 = compromis : le saut observe entre les gen. 44 et 385 (instance 3) vaut 341,
# donc un seuil plus bas couperait avant l'amelioration ; un seuil plus haut (500)
# laisserait passer mais economiserait peu de temps.
#
# IMPORTANT : ce critere ne coupe QUE la boucle d'exploration. La phase
# d'intensification finale (400 evals sur les champions d'ilots) s'execute
# TOUJOURS : c'est la phase la plus rentable mesuree (instance 1 : 41 -> 32,
# instance 9 : 51 -> 40). Un arret qui la sauterait detruirait les gains de v9.
patience_globale = 300            # generations sans amelioration du record avant arret

# --- Intensification finale (v8.3 : sur l'elite des ilots) ---
# Observation decisive : la LS finale ameliore encore le cout APRES les evaluations d'evolution.
# La topologie est un plateau a trous fins : l'exploration large est peu rentable,
# l'intensification locale est tres rentable. D'ou le reequilibrage ci-dessous.
budget_ls_champion = 80           # par champion d'ilot (3 champions intensifies)
budget_ls_finale = 160            # sur le meilleur des trois
budget_reserve = 400              # = 3 x 80 + 160  (etait 80 : 3 % -> 17 % du budget)

# --- Note budget (dimensionnement critique) ---
# Depense par generation ≈ GA (40 evals) + VNS (nb_eduques x enfants_eduques x budget_vns)
#                             = 40 + 2 x 1 x 20 = 80 evals.
# Pour que le redemarrage d'ilot puisse se declencher, il faut :
#     patience_ilot x 80 <= budget_exploration   ->  12 x 80 = 960 <= 2000  OK
# Avec nb_eduques = 3 enfants PAR ILOT, on obtenait 4 x 3 x 20 = 240 evals/generation :
# le budget tombait en 7-10 generations et le redemarrage devenait du code mort.

# --- Budget global (evaluations Qiskit uniquement) ---
max_evals = 2400
budget_exploration = 2000         # = max_evals - budget_reserve
budget_redemarrages = 400         # plafond dedie : borne la depense de redemarrage
                                  # (30 redemarrages observes = 360 evals sans plafond)

# Cache partage entre tous les ilots (indispensable : sinon on paie plusieurs fois)
memo_fitness = {}


# ---------------------------------------------------------------------------
# 2. Evaluation
# ---------------------------------------------------------------------------
def evaluer(mapping):
    cle = tuple(mapping)
    if cle not in memo_fitness:
        memo_fitness[cle] = fitness(mapping)
    return memo_fitness[cle]


def nb_evaluations():
    return len(memo_fitness)


def budget_epuise():
    return nb_evaluations() >= max_evals


def budget_epuise_pour_recherche():
    """Budget de la boucle principale : on garde une reserve pour l'intensification."""
    return nb_evaluations() >= budget_exploration


# ---------------------------------------------------------------------------
# 2 bis. Encastrement glouton (v9) — uniquement pour l'initialisation
# ---------------------------------------------------------------------------
def graphe_virtuel(circuit_obj, n_q):
    """Graphe d'interaction des qubits virtuels, pondere par le nb de portes a 2 qubits."""
    adj = {i: {} for i in range(n_q)}
    if circuit_obj is None:
        return adj
    try:
        for instruction in circuit_obj.data:
            qubits = instruction.qubits
            if len(qubits) == 2:
                u = circuit_obj.find_bit(qubits[0]).index
                v = circuit_obj.find_bit(qubits[1]).index
                if u == v or u >= n_q or v >= n_q:
                    continue
                adj[u][v] = adj[u].get(v, 0) + 1
                adj[v][u] = adj[v].get(u, 0) + 1
    except Exception:
        pass
    return adj


def graphe_physique(backend_obj, m_q):
    """Graphe de couplage du backend (non oriente)."""
    adj = {i: set() for i in range(m_q)}
    if backend_obj is None:
        return adj
    try:
        for u, v in backend_obj.coupling_map.get_edges():
            if 0 <= u < m_q and 0 <= v < m_q and u != v:
                adj[u].add(v)
                adj[v].add(u)
    except Exception:
        pass
    return adj


def encastrement_glouton(adj_v, adj_p, n_q, m_q, racine_p=None, bruit=0.0):
    """Mapping construit par parcours en largeur glouton du graphe virtuel.

    MESURE (instance 7, chaine de 20 qubits) : selon le qubit physique d'ancrage,
    le cout varie de 22 (optimum) a 89. Le nombre de qubits de degre maximal etant
    souvent superieur a 1, il faut donc ENUMERER les racines plutot que tirer au hasard.
    """
    deg_v = {i: sum(adj_v[i].values()) for i in range(n_q)}
    deg_p = {i: len(adj_p[i]) for i in range(m_q)}

    racine_v = max(range(n_q), key=lambda q: (deg_v[q], random.random()))
    if racine_p is None:
        racine_p = max(range(m_q), key=lambda q: (deg_p[q], random.random()))

    mapping = {racine_v: racine_p}
    utilises = {racine_p}

    file = deque([racine_v])
    while file:
        v = file.popleft()
        p = mapping[v]

        voisins_v = [u for u in adj_v[v] if u not in mapping]
        voisins_v.sort(key=lambda u: (-deg_v[u], random.random()))

        for u in voisins_v:
            libres = [q for q in adj_p[p] if q not in utilises]
            if libres:
                if bruit > 0 and random.random() < bruit:
                    choix = random.choice(libres)
                else:
                    poids = adj_v[v].get(u, 1)
                    choix = max(libres, key=lambda q: (deg_p[q] + poids * 0.1, random.random()))
            else:
                restants = [q for q in range(m_q) if q not in utilises]
                if not restants:
                    break
                choix = random.choice(restants)
            mapping[u] = choix
            utilises.add(choix)
            file.append(u)

    restants = [q for q in range(m_q) if q not in utilises]
    random.shuffle(restants)
    for v in range(n_q):
        if v not in mapping:
            mapping[v] = restants.pop() if restants else 0

    return [mapping[i] for i in range(n_q)]


def generer_gloutons(circuit_obj, backend_obj, nb_voulu, nb_pool=12):
    """Genere puis SELECTIONNE les `nb_voulu` meilleurs encastrements distincts.

    POURQUOI UN POOL (mesure) : se limiter aux premieres racines est insuffisant.
    Sur l'instance 7 (chaine de 20 qubits), les couts des 6 premieres racines valent
    [28, 66, 61, 46, 22, 38] : l'OPTIMUM 22 se trouve a la 5e racine seulement.
    Avec 3 gloutons sans elargissement, on n'obtenait que 28.

    On enumere donc un pool plus large (nb_pool = 12), on evalue reellement chaque
    candidat (~12 evaluations, soit 0,5 % du budget de 2400) et on ne garde que les
    meilleurs. Ce cout est negligeable au regard du gain.
    """
    adj_v = graphe_virtuel(circuit_obj, n)
    adj_p = graphe_physique(backend_obj, m)

    deg_p = {i: len(adj_p[i]) for i in range(m)}
    racines = sorted(range(m), key=lambda q: -deg_p[q])   # plus connectees d'abord

    pool = []
    vus = set()
    for racine in racines:
        if len(pool) >= nb_pool:
            break
        cand = encastrement_glouton(adj_v, adj_p, n, m, racine_p=racine)
        cle = tuple(cand)
        if cle not in vus:
            vus.add(cle)
            pool.append(cand)

    # Repli : variantes bruitees si l'enumeration n'a pas suffi
    essais = 0
    while len(pool) < nb_pool and essais < 100:
        essais += 1
        cand = encastrement_glouton(adj_v, adj_p, n, m, bruit=0.2)
        cle = tuple(cand)
        if cle not in vus:
            vus.add(cle)
            pool.append(cand)

    # Selection par evaluation reelle : peu couteux, decisif pour la qualite du depart
    evalues = sorted(((evaluer(c), c) for c in pool), key=lambda x: x[0])
    return [c for _, c in evalues[:nb_voulu]]


# ---------------------------------------------------------------------------
# 3. Operateurs GA — copie fidele de genetique.py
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


def perturber(individu, nb_perturbations):
    """Applique `nb_perturbations` mutations successives."""
    res = individu[:]
    for _ in range(nb_perturbations):
        res = mutation(res)
    return res


# ---------------------------------------------------------------------------
# 4. VNS — voisinages de taille croissante
# ---------------------------------------------------------------------------
def cle_voisin(voisin):
    """Cle de normalisation d'un voisin (pour le tabou anti-cycle)."""
    return tuple(voisin)


def voisins_niveau(ind, niveau):
    """Genere des voisins au niveau `niveau` (1=1-swap, 2=2-swaps, 3=echange externe, 4=3-cycle)."""
    if niveau == 1:
        # 1-swap
        paires = [(i, j) for i in range(n) for j in range(i + 1, n)]
        random.shuffle(paires)
        for i, j in paires:
            v = ind[:]
            v[i], v[j] = v[j], v[i]
            yield v

    elif niveau == 2:
        # 2-swaps composes (deux echanges independants)
        if n < 4:
            return
        for _ in range(max(10, n * n)):
            i, j, k, l = random.sample(range(n), 4)
            v = ind[:]
            v[i], v[j] = v[j], v[i]
            v[k], v[l] = v[l], v[k]
            yield v

    elif niveau == 3:
        # Echange externe : remplacer un qubit utilise par un qubit libre
        if n >= m:
            return
        utilises = set(ind)
        libres = [q for q in range(m) if q not in utilises]
        random.shuffle(libres)
        positions = list(range(n))
        random.shuffle(positions)
        for p in positions:
            for q in libres:
                v = ind[:]
                v[p] = q
                yield v

    elif niveau == 4:
        # 3-cycle : rotation de trois positions
        if n < 3:
            return
        for _ in range(max(10, n * n)):
            i, j, k = random.sample(range(n), 3)
            v = ind[:]
            v[i], v[j], v[k] = v[j], v[k], v[i]
            yield v


def descente(ind, cout, budget, tabou):
    """Descente avec acceptation des plateaux (delta <= 0) et tabou anti-cycle.

    Retourne (meilleur_ind, meilleur_cout).
    """
    courant = ind[:]
    cout_courant = cout
    meilleur_ind = ind[:]
    meilleur_cout = cout
    evals = 0

    for niveau in range(1, niveaux_vns + 1):
        for voisin in voisins_niveau(courant, niveau):
            if evals >= budget or budget_epuise():
                return meilleur_ind, meilleur_cout

            cle = cle_voisin(voisin)
            # Tabou anti-cycle : evite les oscillations sur plateau
            if cle in tabou:
                continue

            cout_voisin = evaluer(voisin)
            evals += 1

            if cout_voisin <= cout_courant:      # PLATEAUX ACCEPTES (<=)
                tabou.append(tuple(courant))     # interdit le retour arriere
                courant = voisin
                cout_courant = cout_voisin
                if cout_voisin < meilleur_cout:
                    meilleur_ind = voisin[:]
                    meilleur_cout = cout_voisin
                break                            # first-improvement par niveau

    return meilleur_ind, meilleur_cout


def vns(ind, cout, budget=budget_vns):
    """Boucle VNS : elargit le voisinage tant qu'on n'ameliore pas, revient a k=1 sinon."""
    solution = ind[:]
    cout_solution = cout
    tabou = deque(maxlen=horizon_tabou)
    evals_restants = budget

    niveau = 1
    while niveau <= niveaux_vns and evals_restants > 0 and nb_evaluations() < max_evals:
        avant = nb_evaluations()

        candidats = []
        for secousse in voisins_niveau(solution, niveau):
            candidats.append(secousse)
            if len(candidats) >= 6:      # taille de la secousse
                break

        ameliore = False
        for candidat in candidats:
            if evals_restants <= 0 or nb_evaluations() >= max_evals:
                break
            sous_budget = min(evals_restants, 12)
            nouvelle, nouveau_cout = descente(candidat, evaluer(candidat), sous_budget, tabou)
            evals_restants -= (nb_evaluations() - avant)
            avant = nb_evaluations()

            if nouveau_cout < cout_solution:
                solution = nouvelle
                cout_solution = nouveau_cout
                ameliore = True
                break

        if ameliore:
            niveau = 1                   # retour au plus petit voisinage
        else:
            niveau += 1                  # elargir

    return solution, cout_solution


# ---------------------------------------------------------------------------
# 5. Ilots
# ---------------------------------------------------------------------------
def initialiser_ilots():
    return [[creer_individu() for _ in range(taille_ilot)] for _ in range(nb_ilots)]


def migrer(ilots, scores_ilots):
    """Echange les meilleurs individus entre ilots (anneau) pour diffuser les bonnes solutions.

    ATTENTION : on utilise `len(scores_ilots[k])` et non `taille_ilot`. Quand le budget
    d'evaluations s'epuise au milieu d'une generation, un ilot peut contenir moins de
    `taille_ilot` individus (il est construit par ajouts successifs dans une boucle
    `while len(nouveau) < taille_ilot`). Utiliser `taille_ilot` provoquait un IndexError.
    """
    meilleurs = []
    for k in range(nb_ilots):
        n_k = len(scores_ilots[k])
        if n_k == 0:
            meilleurs.append([])
            continue
        ordre = sorted(range(n_k), key=lambda i: scores_ilots[k][i])
        meilleurs.append([ilots[k][i][:] for i in ordre[:nb_migrants]])

    for k in range(nb_ilots):
        source = meilleurs[(k + 1) % nb_ilots]
        n_k = len(scores_ilots[k])
        if n_k == 0 or not source:
            continue
        ordre = sorted(range(n_k), key=lambda i: scores_ilots[k][i])
        # Remplace les nb_migrants PIRES individus par les meilleurs de l'ilot voisin
        for m_idx, migrant in enumerate(source):
            if m_idx >= n_k:
                break      # ilot plus petit que nb_migrants
            pire = ordre[-(m_idx + 1)]
            ilots[k][pire] = migrant[:]
            scores_ilots[k][pire] = evaluer(migrant)


def redemarrer_ilot(ilot, scores, champion_local, nb_redemarrages_recents, profil_ilot=None):
    """Reinitialise un ilot sur stagnation locale — compromis hybride (v8.3).

    HISTORIQUE DES REGLAGES (les trois ont ete mesures) :

      v8.1 : 2 elites + 4-5 immigrants ALEATOIRES + perturbations
             -> sur l'instance 1, un individu aleatoire coute ~48 contre ~30 pour le
                champion. La population etait saturee d'individus catastrophiques,
                elle ne pouvait plus converger, la stagnation revenait, et le
                redemarrage se re-declenchait : CYCLE INFERNAL.

      v8.2 : 6 elites + 0 aleatoire + perturbations
             -> plus de destruction, mais les perturbations ramenent toujours dans
                le MEME bassin deja epuise. 20 a 30 redemarrages consecutifs sans
                aucune amelioration sur les instances 3 et 4 : DIVERSIFICATION PERDUE.

      v8.3 : 2 elites + 2 immigrants aleatoires + perturbations  (ce code)
             -> deux immigrants suffisent a deplacer la recherche vers une autre
                region de l'espace, sans les 4-5 qui detruisaient le bassin.

    On perturbe, on re-optimise, on compare : c'est de l'ILS hybride.

    Contrairement au redemarrage global de la v3 (mesure inefficace), on ne touche
    qu'a UN ilot : les autres continuent de progresser.
    """
    if profil_ilot is None:
        profil_ilot = profil_int
    gardes_cfg = profil_ilot["elitisme_redemarrage"]
    immigrants_cfg = profil_ilot["immigrants_aleatoires"]

    ordre = sorted(range(len(ilot)), key=lambda i: scores[i])
    gardes = min(gardes_cfg, len(ilot))
    nouveau = [ilot[i][:] for i in ordre[:gardes]]
    nouveaux_scores = [scores[i] for i in ordre[:gardes]]

    # Un PEU d'aleatoire, pour changer de bassin (v8.3).
    nb_immigrants = min(immigrants_cfg, taille_ilot - len(nouveau))
    for _ in range(max(0, nb_immigrants)):
        ind = creer_individu()
        nouveau.append(ind)
        nouveaux_scores.append(evaluer(ind))

    # Le reste : perturbations du champion local (Iterated Local Search),
    # d'intensite croissante avec le nombre de redemarrages RECENTS.
    intensite = max(2, n // 4) * nb_redemarrages_recents
    while len(nouveau) < taille_ilot:
        ind = perturber(champion_local, intensite)
        nouveau.append(ind)
        nouveaux_scores.append(evaluer(ind))

    return nouveau, nouveaux_scores


# ---------------------------------------------------------------------------
# 6. Boucle principale
# ---------------------------------------------------------------------------
def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
    else:
        from __main__ import fitness, n, m, instance_num

    memo_fitness.clear()
    debut = time.time()

    # --- v9 : initialisation informee par encastrement glouton ---
    module = sys.modules.get("__main__")
    circuit_obj = getattr(module, "circuit", None)
    backend_obj = getattr(module, "backend", None)

    gloutons = generer_gloutons(circuit_obj, backend_obj, nb_gloutons_par_ilot)

    # Repartition : chaque ilot recoit les gloutons ROTATIVEMENT (racines differentes),
    # le reste etant aleatoire comme avant.
    ilots = []
    for k in range(nb_ilots):
        ilot = []
        for r in range(nb_gloutons_par_ilot):
            # rotation : l'ilot k commence au glouton k, puis k+1, k+2...
            ilot.append(gloutons[(k + r) % len(gloutons)][:] if gloutons else creer_individu())
        while len(ilot) < taille_ilot:
            ilot.append(creer_individu())
        ilots.append(ilot)

    scores_ilots = [[evaluer(ind) for ind in ilot] for ilot in ilots]

    # --- Protection du meilleur glouton : invariant hors population ---
    # Sur l'instance 7, le glouton atteint l'OPTIMUM (22). Dans une population de 12,
    # les croisements OX le degradent des la premiere generation et il peut disparaitre.
    # On le conserve donc a part et on le reinjecte a chaque elitisme.
    meilleur_glouton = None
    if gloutons and proteger_meilleur_glouton:
        evalues = [(evaluer(g), g[:]) for g in gloutons]
        evalues.sort(key=lambda x: x[0])
        meilleur_glouton = evalues[0]

    # Champion global
    best_mapping = None
    best_cost = float("inf")
    for k in range(nb_ilots):
        idx = min(range(taille_ilot), key=lambda i: scores_ilots[k][i])
        if scores_ilots[k][idx] < best_cost:
            best_cost = scores_ilots[k][idx]
            best_mapping = ilots[k][idx][:]

    # Le glouton protege peut deja etre le champion
    if meilleur_glouton is not None and meilleur_glouton[0] < best_cost:
        best_cost = meilleur_glouton[0]
        best_mapping = meilleur_glouton[1][:]

    print(
        f"Gen 0 | {len(gloutons)} encastrement(s) glouton(s) | "
        f"Meilleur cout initial : {best_cost}"
    )

    # Suivi de la stagnation LOCALE de chaque ilot (v8)
    champion_ilot = []
    for k in range(nb_ilots):
        idx = min(range(taille_ilot), key=lambda i: scores_ilots[k][i])
        champion_ilot.append(ilots[k][idx][:])
    stagnation_ilot = [0] * nb_ilots
    # Historique des generations de redemarrage, par ilot (fenetre glissante)
    historique_redemarrages = [[] for _ in range(nb_ilots)]
    nb_redemarrages_ilot = [0] * nb_ilots   # compteur cumule, pour le log uniquement
    evals_redemarrages = 0                  # depense reelle, pour le plafond dedie (v8.3)

    # Critere d'arret global : compteur de generations sans amelioration du RECORD.
    # Distinct de `stagnation_ilot` (local a un ilot).
    stagnation_globale = 0
    arret_anticipe = False

    gen = 0
    while not budget_epuise_pour_recherche():
        gen += 1

        # On memorise le record avant la generation pour detecter une amelioration
        best_cost_avant_generation = best_cost

        for k in range(nb_ilots):
            ilot = ilots[k]
            scores = scores_ilots[k]
            meilleur_avant = min(scores)
            prof = profil(k)              # v10 : parametres propres au type d'ilot
            type_ilot = types_ilots[k]

            ordre = sorted(range(taille_ilot), key=lambda i: scores[i])
            ilot_trie = [ilot[i] for i in ordre]
            scores_tries = [scores[i] for i in ordre]

            # Elitisme (les meilleurs conserves tels quels)
            nouveau = [ind[:] for ind in ilot_trie[:elitisme]]
            nouveaux_scores = scores_tries[:elitisme]

            # v9 : on reinjecte le meilleur glouton protege (invariant hors population),
            # en remplacant le dernier elitiste s'il fait moins bien.
            # NB : meilleur_glouton est un tuple (cout, mapping) -> ordre important.
            if meilleur_glouton is not None:
                cout_g, ind_g = meilleur_glouton
                if cout_g < max(nouveaux_scores):
                    pire = nouveaux_scores.index(max(nouveaux_scores))
                    nouveau[pire] = ind_g[:]
                    nouveaux_scores[pire] = cout_g

            # Enfants (v10 : taux de mutation propre au type d'ilot)
            while len(nouveau) < taille_ilot and not budget_epuise_pour_recherche():
                p1 = selection_tournoi(ilot, scores)
                p2 = selection_tournoi(ilot, scores)

                enfant = croisement_ox(p1, p2)
                if random.random() < prof["prob_mutation"]:
                    enfant = mutation(enfant)

                nouveau.append(enfant)
                nouveaux_scores.append(evaluer(enfant))

            # VNS : repartition selon le type d'ilot.
            #   - "std" (configuration par defaut) : rotation equitable de la v9,
            #     `nb_eduques` ilots eduquent par generation ;
            #   - "int" : eduquent en priorite (nb_int_eduques_par_generation) ;
            #   - "div" : n'eduit qu'une generation sur freq_eduque_div.
            if type_ilot == "int":
                ilots_int = [j for j in range(nb_ilots) if types_ilots[j] == "int"]
                rang_int = ilots_int.index(k)
                eduquer_cet_ilot = ((gen + rang_int) % len(ilots_int)) < nb_int_eduques_par_generation
            elif type_ilot == "div":
                eduquer_cet_ilot = (gen % freq_eduque_div) == 0
            else:
                eduquer_cet_ilot = ((gen + k) % nb_ilots) < nb_eduques

            if eduquer_cet_ilot and not budget_epuise_pour_recherche():
                ordre_nouveau = sorted(range(len(nouveau)), key=lambda i: nouveaux_scores[i])
                for r in range(min(enfants_eduques, len(nouveau))):
                    pos = ordre_nouveau[r]
                    if pos < elitisme:
                        continue      # on n'eduque pas les elites (deja bons)
                    cand = nouveau[pos]
                    c_cand = nouveaux_scores[pos]
                    amel, c_amel = vns(cand, c_cand)

                    # CORRECTION v6 : on injecte le MEILLEUR trouve, pas l'etat final
                    nouveau[pos] = amel
                    nouveaux_scores[pos] = c_amel

                    if c_amel < best_cost:
                        best_cost = c_amel
                        best_mapping = amel[:]
                        print(f"Gen {gen} | Ilot {k} | Nouveau meilleur : {best_cost} ({time.time() - debut:.1f}s)")

                    if budget_epuise_pour_recherche():
                        break

            ilots[k] = nouveau
            scores_ilots[k] = nouveaux_scores

            # Mise a jour du champion par les elites de l'ilot
            for ind, sc in zip(nouveau, nouveaux_scores):
                if sc < best_cost:
                    best_cost = sc
                    best_mapping = ind[:]

            # --- Suivi de la progression LOCALE de l'ilot ---
            meilleur_apres = min(nouveaux_scores)
            if meilleur_apres < meilleur_avant:
                stagnation_ilot[k] = 0
            else:
                stagnation_ilot[k] += 1

            # Rafraichit le champion local de l'ilot
            idx_meilleur = min(range(len(nouveaux_scores)), key=lambda i: nouveaux_scores[i])
            champion_ilot[k] = nouveau[idx_meilleur][:]

            # --- Redemarrage de CET ilot sur stagnation locale ---
            # Plafond GLISSANT : on ne compte que les redemarrages recents.
            # Purge des entrees sorties de la fenetre (evite une croissance illimitee
            # de l'historique sur les runs a 1500+ generations).
            historique_redemarrages[k] = [
                g for g in historique_redemarrages[k]
                if gen - g < fenetre_rearmement
            ]
            redemarrages_recents = len(historique_redemarrages[k])
            # Plafond dedie aux redemarrages (v8.3) : 30 redemarrages observes sur les
            # instances 3 et 4 = 360 evals depensees sans amelioration. On borne cette
            # depense a `budget_redemarrages` evaluations tout en gardant le mecanisme.
            if (stagnation_ilot[k] >= prof["patience_ilot"]
                    and redemarrages_recents < max_redemarrages_fenetre
                    and evals_redemarrages < budget_redemarrages
                    and not budget_epuise_pour_recherche()):
                nb_redemarrages_ilot[k] += 1
                historique_redemarrages[k].append(gen)
                print(
                    f"Gen {gen} | Ilot {k} [{type_ilot}] | Stagnation locale "
                    f"({stagnation_ilot[k]} gens) -> Redemarrage #{nb_redemarrages_ilot[k]} "
                    f"({redemarrages_recents + 1}/{max_redemarrages_fenetre} dans la fenetre)"
                )
                # L'intensite de perturbation croit avec le nb de redemarrages RECENTS
                avant_redem = nb_evaluations()
                ilots[k], scores_ilots[k] = redemarrer_ilot(
                    ilots[k], scores_ilots[k], champion_ilot[k], redemarrages_recents + 1,
                    profil_ilot=prof
                )
                # Comptabilise la depense reelle du redemarrage pour le plafond dedie
                evals_redemarrages += nb_evaluations() - avant_redem
                stagnation_ilot[k] = 0
                idx = min(range(taille_ilot), key=lambda i: scores_ilots[k][i])
                champion_ilot[k] = ilots[k][idx][:]

        # Migration periodique
        if gen % migration_intervalle == 0:
            migrer(ilots, scores_ilots)

        # --- Critere d'arret global ---
        # On compare le record avant/apres la generation. Le VNS et les
        # redemarrages peuvent ameliorer best_cost en cours de generation,
        # d'ou la mesure sur l'ensemble de la generation.
        if best_cost < best_cost_avant_generation:
            stagnation_globale = 0
        else:
            stagnation_globale += 1

        if stagnation_globale >= patience_globale:
            arret_anticipe = True
            print(
                f"Arret anticipe a la generation {gen} : "
                f"{stagnation_globale} generations sans amelioration du record "
                f"(patience_globale={patience_globale}) | "
                f"{nb_evaluations()} evals consommees sur {budget_exploration} d'exploration"
            )
            break

    # ---------------------------------------------------------------------
    # PHASE FINALE v8.3 : intensification sur l'ELITE DES ILOTS
    # ---------------------------------------------------------------------
    # Observation decisive : la LS finale ameliore encore le cout apres les
    # evaluations d'evolution. La topologie est un plateau a trous fins :
    # l'intensification locale est la phase la plus rentable.
    #
    # Les ilots ont evolue isolement, donc leurs champions representent
    # potentiellement des bassins DISTINCTS. On intensifie les 3 meilleurs,
    # puis on fait une seconde passe sur le meilleur des trois.
    if best_mapping is not None:
        # Recuperation des champions d'ilots (un par ilot)
        champions = []
        for k in range(nb_ilots):
            if not scores_ilots[k]:
                continue
            idx = min(range(len(scores_ilots[k])), key=lambda i: scores_ilots[k][i])
            champions.append((scores_ilots[k][idx], ilots[k][idx][:]))

        # On dedoublonne (deux ilots peuvent avoir convergé vers le meme individu)
        vus = set()
        champions_uniques = []
        for cout, ind in sorted(champions):
            cle = tuple(ind)
            if cle not in vus:
                vus.add(cle)
                champions_uniques.append((cout, ind))

        nb_finalistes = min(3, len(champions_uniques))
        print(f"Intensification finale : {nb_finalistes} champion(s) d'ilot distinct(s)")

        # PASSE 1 : intensification de chaque finaliste
        resultats = []
        for rang, (cout_c, ind_c) in enumerate(champions_uniques[:nb_finalistes]):
            ind_opt, cout_opt = vns(ind_c, cout_c, budget=budget_ls_champion)
            resultats.append((cout_opt, ind_opt))
            print(
                f"  Finaliste {rang + 1}/{nb_finalistes} : {cout_c} -> {cout_opt} "
                f"({nb_evaluations()} evals)"
            )
            if cout_opt < best_cost:
                best_cost = cout_opt
                best_mapping = ind_opt[:]

        # PASSE 2 : intensification du meilleur des trois
        resultats.sort(key=lambda x: x[0])
        cout_m, ind_m = resultats[0]
        ind_final, cout_final = vns(ind_m, cout_m, budget=budget_ls_finale)
        print(f"  Passe finale sur le meilleur ({cout_m} -> {cout_final})")
        if cout_final < best_cost:
            best_cost = cout_final
            best_mapping = ind_final[:]

    duree = time.time() - debut
    motif = (
        f"patience globale ({patience_globale} gen. sans amelioration)"
        if arret_anticipe
        else "budget d'exploration epuise"
    )
    print(
        f"Arret de l'exploration : {motif} | {gen} generations | {nb_ilots} ilots"
    )
    print(
        f"Total : {nb_evaluations()} evals Qiskit (exploration {budget_exploration} "
        f"+ intensification {budget_reserve})"
    )

    return nom, best_mapping, best_cost, duree, len(memo_fitness)
