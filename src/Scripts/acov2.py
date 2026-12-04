# -*- coding: utf-8 -*-
"""
ACO insulaire v2 pour le Qubit Allocation Problem.

Principe général (voir plans/aco_insulaire_v1_plan.md) :
  - plusieurs COLONIES de fourmis indépendantes, chacune avec sa propre matrice
    de phéromones `tau` (mémoire collective propre) ;
  - des profils asymétriques (intensification / exploration / glouton) ;
  - une construction INFORMÉE : les qubits virtuels sont placés par degré
    décroissant (et non dans l'ordre d'index), avec une heuristique qui combine
    degré physique et couplage arrière ;
  - une RECHERCHE LOCALE (VNS-lite avec acceptation des plateaux + tabou) sur les
    meilleures fourmis de chaque colonie — c'est le levier qui manquait à l'ACO
    v1 (construction seule) ;
  - un WARM START glouton : le meilleur encastrement de graphe sert de point de
    départ aux phéromones ;
  - du MMAS : bornes tau_min/tau_max et réinitialisation sur stagnation ;
  - une migration des champions en anneau, par dépôt de phéromone "étrangère".

Contrat : identique aux autres scripts (retourne le 5-uplet
(nom, best_mapping, best_cost, duree, nb_evals)), compatible StudentCode.py et
benchmark.py.
"""

import random
import sys
import time
from collections import deque

# ---------------------------------------------------------------------------
# 1. Paramètres
# ---------------------------------------------------------------------------
nom = "ACO insulaire"
nom_groupe = "GroupeC"

nb_colonies = 3
nb_fourmis = 6               # fourmis construites par colonie et par itération
nb_iterations = 30
freq_migration = 10          # échange des champions toutes les K itérations

alpha = 1.0                  # poids de la phéromone (partagé)
q_depot = 10.0               # intensité du dépôt de phéromone
facteur_elite = 2.0          # bonus élitiste pour la meilleure solution globale
tau0 = 1.0                   # phéromone initiale sur chaque arc

nb_eduques = 1               # nombre de meilleures fourmis améliorées par VNS, par colonie/iteration
patience_colonie = 5         # itérations sans amélioration avant réinitialisation des phéromones
poid_deg_physique = 0.5      # poids du degré physique dans l'heuristique

# VNS (recherche locale complète, portée depuis genetique_hybride_v1)
niveaux_vns = 4              # 1-swap, 2-swaps, échange externe, 3-cycle
horizon_tabou = 12           # longueur du tabou anti-cycle

# Profils asymétriques des colonies (inspirés du modèle insulaire).
# "ls" = budget d'évaluations alloué au VNS de la fourmi éduquée de la colonie.
profils = [
    {"nom": "intensification", "q0": 0.90, "beta": 3.0, "rho": 0.10, "ls": 20},
    {"nom": "exploration",     "q0": 0.50, "beta": 2.0, "rho": 0.20, "ls": 12},
    {"nom": "gloutonne",       "q0": 0.70, "beta": 2.5, "rho": 0.15, "ls": 16},
]

# Warm start glouton : nombre d'encastrements énumérés puis évalués.
nb_gloutons_pool = 8

# Budget en évaluations Qiskit
max_evals = 2400
budget_ls_champion = 80      # VNS par champion de colonie (intensification finale)
budget_ls_finale = 160       # VNS sur le meilleur des champions

# Cache partagé entre toutes les colonies (zéro appel Qiskit redondant).
memo_fitness = {}


# ---------------------------------------------------------------------------
# 2. Évaluation et budget
# ---------------------------------------------------------------------------
def evaluer(mapping):
    """Évalue un mapping en passant par le cache partagé."""
    cle = tuple(mapping)
    if cle not in memo_fitness:
        memo_fitness[cle] = fitness(mapping)
    return memo_fitness[cle]


def nb_evaluations():
    return len(memo_fitness)


def budget_epuise():
    return nb_evaluations() >= max_evals


# ---------------------------------------------------------------------------
# 3. Extraction des graphes
# ---------------------------------------------------------------------------
def _aretes_couplage(backend_obj, m_q):
    """Arêtes du graphe de couplage physique, avec repli linéaire."""
    if backend_obj is not None:
        try:
            cm = backend_obj.target.build_coupling_map()
            aretes = list(cm.get_edges())
            if aretes:
                return [(a, b) for a, b in aretes if 0 <= a < m_q and 0 <= b < m_q]
        except Exception:
            pass
        try:
            cm = backend_obj.coupling_map
            aretes = list(cm.get_edges())
            if aretes:
                return [(a, b) for a, b in aretes if 0 <= a < m_q and 0 <= b < m_q]
        except Exception:
            pass
    return [(i, i + 1) for i in range(m_q - 1)]


def _distances(m_q, aretes):
    """Matrice des plus courtes distances entre qubits physiques (BFS par sommet)."""
    adj = [[] for _ in range(m_q)]
    for a, b in aretes:
        if 0 <= a < m_q and 0 <= b < m_q:
            adj[a].append(b)
            adj[b].append(a)

    dist = [[10 ** 9] * m_q for _ in range(m_q)]
    for depart in range(m_q):
        dist[depart][depart] = 0
        file = [depart]
        tete = 0
        while tete < len(file):
            u = file[tete]
            tete += 1
            for v in adj[u]:
                if dist[depart][v] == 10 ** 9:
                    dist[depart][v] = dist[depart][u] + 1
                    file.append(v)
    return dist


def _interactions(circuit_obj, n_q):
    """Interactions pondérées entre qubits virtuels, avec poids chronologique.

    Les portes situées en début de circuit reçoivent un poids plus fort
    (~2.0 au début, ~1.0 à la fin), car la profondeur Qiskit dépend de l'ordre
    temporel des portes — information absente d'un simple comptage de degré.
    """
    interactions = [[0.0] * n_q for _ in range(n_q)]
    if circuit_obj is None:
        return interactions

    portes = []
    for instruction in circuit_obj.data:
        qubits = getattr(instruction, "qubits", ())
        if len(qubits) != 2:
            continue
        nom_op = getattr(getattr(instruction, "operation", None), "name", "")
        if nom_op == "barrier":
            continue
        try:
            a = circuit_obj.find_bit(qubits[0]).index
            b = circuit_obj.find_bit(qubits[1]).index
        except Exception:
            continue
        if 0 <= a < n_q and 0 <= b < n_q and a != b:
            portes.append((a, b))

    nb = len(portes)
    for rang, (a, b) in enumerate(portes):
        poids = 1.0 + (nb - rang) / max(1, nb)
        interactions[a][b] += poids
        interactions[b][a] += poids
    return interactions


# ---------------------------------------------------------------------------
# 4. Encastrement glouton (warm start)
# ---------------------------------------------------------------------------
def encastrement_glouton(adj_v, adj_p, n_q, m_q, racine_p=None):
    """Mapping par parcours en largeur glouton du graphe virtuel.

    Le qubit virtuel le plus connecté est ancré sur un qubit physique choisi,
    puis chaque voisin non placé prend le voisin physique libre le mieux
    connecté. L'énumération des racines physiques est décisive (mesure GA v9).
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


def generer_meilleur_glouton(adj_v, adj_p):
    """Énumère des encastrements sur plusieurs racines physiques et garde le meilleur."""
    deg_p_loc = {i: len(adj_p[i]) for i in range(m)}
    racines = sorted(range(m), key=lambda q: -deg_p_loc[q])

    best = None
    best_c = float("inf")
    vus = set()
    for racine in racines:
        if len(vus) >= nb_gloutons_pool or budget_epuise():
            break
        cand = encastrement_glouton(adj_v, adj_p, n, m, racine_p=racine)
        cle = tuple(cand)
        if cle in vus:
            continue
        vus.add(cle)
        c = evaluer(cand)
        if c < best_c:
            best_c = c
            best = cand[:]

    if best is None:
        best = random.sample(range(m), n)
        best_c = evaluer(best)
    return best, best_c


# ---------------------------------------------------------------------------
# 5. Construction informée d'une fourmi
# ---------------------------------------------------------------------------
def _roulette(poids, candidats):
    total = sum(poids)
    if total <= 0:
        return random.choice(candidats)
    r = random.random() * total
    cumul = 0.0
    for p, j in zip(poids, candidats):
        cumul += p
        if r <= cumul:
            return j
    return candidats[-1]


def construire_mapping(tau, beta, q0, ordre, interactions, dist, deg_p):
    """Construit une permutation admissible, qubits virtuels par degré décroissant.

    Probabilité de choisir le qubit physique j pour le virtuel i :
        tau[i][j]^alpha * eta[i][j]^beta
    avec eta[i][j] = (1 + poid_deg_physique * deg_p[j]) / (1 + acc[i][j]),
    où acc[i][j] pénalise l'éloignement des qubits virtuels déjà placés.
    La règle pseudorandom q0 force parfois le meilleur choix (exploitation).
    """
    mapping = [None] * n
    libres = list(range(m))
    acc = [[0.0] * m for _ in range(n)]

    for i in ordre:
        poids_liste = []
        meilleur_j = None
        meilleur_poids = -1.0

        for j in libres:
            deg_prior = 1.0 + poid_deg_physique * deg_p[j]
            eta = deg_prior / (1.0 + acc[i][j])
            p = (tau[i][j] ** alpha) * (eta ** beta)
            poids_liste.append(p)
            if p > meilleur_poids:
                meilleur_poids = p
                meilleur_j = j

        if q0 > 0 and random.random() < q0:
            choisi = meilleur_j
        else:
            choisi = _roulette(poids_liste, libres)

        mapping[i] = choisi
        libres.remove(choisi)

        # Mise à jour de l'heuristique pour les qubits virtuels restants.
        for i2 in ordre:
            if mapping[i2] is not None:
                continue
            w = interactions[i2][i]
            if w == 0:
                continue
            for j in libres:
                acc[i2][j] += w / (1.0 + dist[j][choisi])

    return mapping


# ---------------------------------------------------------------------------
# 6. Phéromones (MMAS)
# ---------------------------------------------------------------------------
def deposer(tau, mapping, delta):
    for i, j in enumerate(mapping):
        tau[i][j] += delta


def bornes_tau(rho, best_cost):
    tau_max = q_depot / (rho * best_cost) if best_cost > 0 else q_depot
    tau_min = tau_max / (2.0 * max(n, 1))
    return tau_min, tau_max


def clamp_tau(tau, tau_min, tau_max):
    for i in range(n):
        for j in range(m):
            if tau[i][j] > tau_max:
                tau[i][j] = tau_max
            elif tau[i][j] < tau_min:
                tau[i][j] = tau_min


def reinitialiser_tau(tau, tau_max):
    for i in range(n):
        for j in range(m):
            tau[i][j] = tau_max


def migrer(colonies, best_cost):
    """Migration en anneau : chaque colonie dépose la phéromone du champion voisin.

    On ne mélange JAMAIS les matrices tau (cela détruirait l'identité de chaque
    colonie) : on dépose uniquement la meilleure solution de la colonie voisine,
    comme un « élitiste étranger ».
    """
    for k, col in enumerate(colonies):
        voisine = colonies[(k + 1) % nb_colonies]
        if voisine["best_mapping"] is None:
            continue
        deposer(col["tau"], voisine["best_mapping"], q_depot / max(voisine["best_cost"], 1))
        tmin, tmax = bornes_tau(col["rho"], best_cost)
        clamp_tau(col["tau"], tmin, tmax)


# ---------------------------------------------------------------------------
# 7. Recherche locale — VNS complet (porté depuis genetique_hybride_v1)
# ---------------------------------------------------------------------------
def voisins_niveau(ind, niveau):
    """Génère les voisins du niveau demandé :
    1 = 1-swap, 2 = 2-swaps, 3 = échange externe, 4 = 3-cycle."""
    if niveau == 1:
        paires = [(i, j) for i in range(n) for j in range(i + 1, n)]
        random.shuffle(paires)
        for i, j in paires:
            v = ind[:]
            v[i], v[j] = v[j], v[i]
            yield v
    elif niveau == 2:
        if n < 4:
            return
        for _ in range(max(10, n * n)):
            i, j, k, l = random.sample(range(n), 4)
            v = ind[:]
            v[i], v[j] = v[j], v[i]
            v[k], v[l] = v[l], v[k]
            yield v
    elif niveau == 3:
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
        if n < 3:
            return
        for _ in range(max(10, n * n)):
            i, j, k = random.sample(range(n), 3)
            v = ind[:]
            v[i], v[j], v[k] = v[j], v[k], v[i]
            yield v


def descente(ind, cout, budget, tabou):
    """Descente avec acceptation des plateaux (<=) et tabou anti-cycle.

    Retourne (meilleur_ind, meilleur_cout)."""
    courant = ind[:]
    cout_courant = cout
    meilleur_ind = ind[:]
    meilleur_cout = cout
    evals = 0

    for niveau in range(1, niveaux_vns + 1):
        for voisin in voisins_niveau(courant, niveau):
            if evals >= budget or budget_epuise():
                return meilleur_ind, meilleur_cout

            cle = tuple(voisin)
            if cle in tabou:
                continue

            cout_voisin = evaluer(voisin)
            evals += 1

            if cout_voisin <= cout_courant:      # PLATEAUX ACCEPTÉS
                tabou.append(tuple(courant))
                courant = voisin
                cout_courant = cout_voisin
                if cout_voisin < meilleur_cout:
                    meilleur_ind = voisin[:]
                    meilleur_cout = cout_voisin
                break                            # first-improvement par niveau

    return meilleur_ind, meilleur_cout


def vns(ind, cout, budget):
    """VNS : élargit le voisinage tant que ça n'améliore pas, revient à k=1 sinon."""
    solution = ind[:]
    cout_solution = cout
    tabou = deque(maxlen=horizon_tabou)
    evals_restants = budget

    niveau = 1
    while niveau <= niveaux_vns and evals_restants > 0 and not budget_epuise():
        avant = nb_evaluations()

        candidats = []
        for secousse in voisins_niveau(solution, niveau):
            candidats.append(secousse)
            if len(candidats) >= 6:
                break

        ameliore = False
        for candidat in candidats:
            if evals_restants <= 0 or budget_epuise():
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
            niveau = 1
        else:
            niveau += 1

    return solution, cout_solution


# ---------------------------------------------------------------------------
# 8. Boucle principale
# ---------------------------------------------------------------------------
def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
    else:
        from __main__ import fitness, n, m, instance_num

    memo_fitness.clear()
    debut = time.time()

    module = sys.modules.get("__main__")
    circuit_obj = getattr(module, "circuit", None)
    backend_obj = getattr(module, "backend", None)

    aretes = _aretes_couplage(backend_obj, m)
    dist = _distances(m, aretes)
    interactions = _interactions(circuit_obj, n)

    deg_p = [0] * m
    for a, b in aretes:
        deg_p[a] += 1
        deg_p[b] += 1

    adj_p = {i: set() for i in range(m)}
    for a, b in aretes:
        adj_p[a].add(b)
        adj_p[b].add(a)

    adj_v = {i: {} for i in range(n)}
    for i in range(n):
        for j in range(n):
            if interactions[i][j] > 0:
                adj_v[i][j] = interactions[i][j]

    deg_v = [sum(adj_v[i].values()) for i in range(n)]
    ordre = sorted(range(n), key=lambda i: (-deg_v[i], i))

    # Warm start glouton : point de départ commun de bonne qualité.
    best_mapping, best_cost = generer_meilleur_glouton(adj_v, adj_p)
    print(f"Warm start glouton : {best_cost} ({nb_evaluations()} evals)")

    # Initialisation des colonies avec leur propre matrice de phéromones.
    colonies = []
    for profil in profils:
        colonie = {
            "tau": [[tau0] * m for _ in range(n)],
            "q0": profil["q0"],
            "beta": profil["beta"],
            "rho": profil["rho"],
            "ls": profil["ls"],
            "nom": profil["nom"],
            "best_mapping": best_mapping[:],
            "best_cost": best_cost,
            "stagnation": 0,
        }
        deposer(colonie["tau"], best_mapping, 3.0 * q_depot / max(best_cost, 1))
        colonies.append(colonie)

    for col in colonies:
        tmin, tmax = bornes_tau(col["rho"], best_cost)
        clamp_tau(col["tau"], tmin, tmax)

    # Boucle principale des colonies.
    for it in range(1, nb_iterations + 1):
        if budget_epuise():
            break

        for col in colonies:
            if budget_epuise():
                break
            avant = col["best_cost"]

            # 1) Construction des fourmis.
            solutions = []
            couts = []
            for _ in range(nb_fourmis):
                if budget_epuise():
                    break
                mp = construire_mapping(
                    col["tau"], col["beta"], col["q0"], ordre, interactions, dist, deg_p
                )
                c = evaluer(mp)
                solutions.append(mp)
                couts.append(c)
                if c < col["best_cost"]:
                    col["best_cost"] = c
                    col["best_mapping"] = mp[:]
                if c < best_cost:
                    best_cost = c
                    best_mapping = mp[:]

            # 2) Recherche locale sur les meilleures fourmis de la colonie.
            if solutions:
                tri = sorted(range(len(solutions)), key=lambda i: couts[i])
                for idx in tri[:nb_eduques]:
                    if budget_epuise():
                        break
                    mp, c = vns(solutions[idx], couts[idx], col["ls"])
                    if c < col["best_cost"]:
                        col["best_cost"] = c
                        col["best_mapping"] = mp[:]
                    if c < best_cost:
                        best_cost = c
                        best_mapping = mp[:]

            # 3) Évaporation.
            for i in range(n):
                for j in range(m):
                    col["tau"][i][j] *= (1.0 - col["rho"])

            # 4) Dépôt : meilleure fourmi de l'itération + élite globale.
            if solutions:
                bi = tri[0]
                deposer(col["tau"], solutions[bi], q_depot / max(couts[bi], 1))
            deposer(col["tau"], best_mapping, facteur_elite * q_depot / max(best_cost, 1))

            # 5) Bornes MMAS.
            tmin, tmax = bornes_tau(col["rho"], best_cost)
            clamp_tau(col["tau"], tmin, tmax)

            # 6) Stagnation locale -> réinitialisation des phéromones.
            if col["best_cost"] < avant:
                col["stagnation"] = 0
            else:
                col["stagnation"] += 1
            if col["stagnation"] >= patience_colonie:
                reinitialiser_tau(col["tau"], tmax)
                col["stagnation"] = 0

        # 7) Migration périodique des champions (anneau).
        if it % freq_migration == 0:
            migrer(colonies, best_cost)

        print(
            f"It {it}/{nb_iterations} | meilleur {best_cost} | "
            f"{nb_evaluations()} evals ({time.time() - debut:.1f}s)"
        )

    # Intensification finale : VNS sur les champions de colonies distincts,
    # puis passe sur le meilleur d'entre eux. Les colonies représentent des
    # bassins distincts (comme les îlots du GA v8.3) : on creuse chacun.
    if not budget_epuise():
        champions = []
        vus = set()
        for col in colonies:
            if col["best_mapping"] is None:
                continue
            cle = tuple(col["best_mapping"])
            if cle not in vus:
                vus.add(cle)
                champions.append((col["best_cost"], col["best_mapping"][:]))
        champions.sort(key=lambda x: x[0])

        nb_finalistes = min(3, len(champions))
        print(f"Intensification finale : {nb_finalistes} champion(s) de colonie distinct(s)")

        resultats = []
        for rang, (cout_c, ind_c) in enumerate(champions[:nb_finalistes]):
            if budget_epuise():
                break
            ind_opt, cout_opt = vns(ind_c, cout_c, budget_ls_champion)
            resultats.append((cout_opt, ind_opt))
            print(f"  Finaliste {rang + 1}/{nb_finalistes} : {cout_c} -> {cout_opt}")
            if cout_opt < best_cost:
                best_cost = cout_opt
                best_mapping = ind_opt[:]

        if resultats and not budget_epuise():
            resultats.sort(key=lambda x: x[0])
            cout_m, ind_m = resultats[0]
            ind_final, cout_final = vns(ind_m, cout_m, budget_ls_finale)
            print(f"  Passe finale sur le meilleur ({cout_m} -> {cout_final})")
            if cout_final < best_cost:
                best_cost = cout_final
                best_mapping = ind_final[:]

    duree = time.time() - debut
    print(f"Évaluations Qiskit réelles : {nb_evaluations()}")
    print(f"Meilleure association : {best_mapping}")
    print(f"Coût final : {best_cost}")

    return nom, best_mapping, best_cost, duree, nb_evaluations()
