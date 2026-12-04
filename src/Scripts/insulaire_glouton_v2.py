import random
import time
from collections import deque
from source import instance_selector

# 1. Paramètres du Modèle Insulaire à 2 Îles Mémétiques + Glouton Multi-Racines + VNS
nom = "Insulaire 2 Iles Glouton Pro + VNS"
nom_groupe = "GroupeC"
nb_iles = 2
taille_ile = 12             # 2 x 12 = 24 individus au total
nb_generations = 60         # Nombre de générations d'évolution des îles
freq_migration = 10         # Échange des champions toutes les 10 générations
nb_migrants = 1             # Nombre d'individus migrés par échange
elitisme = 2                # Nombre des meilleurs individus conservés par île

# Paramètres du Bandit Manchot (epsilon-greedy) et du VNS final
epsilon = 0.20
budget_vns_par_finaliste = 30   # Appels Qiskit max par finaliste lors du tournoi VNS

# Cache global partagé entre les 2 îles et le VNS final (zéro appel Qiskit redondant !)
memo_fitness = {}


def evaluer(mapping):
    cle = tuple(mapping)
    if cle not in memo_fitness:
        memo_fitness[cle] = fitness(mapping)
    return memo_fitness[cle]


# ==============================================================================
# 1. OUTILS TOPOLOGIQUES & DISTANCE PONDÉRÉE CHRONOLOGIQUE (0 APPEL QISKIT)
# ==============================================================================
def analyser_topologie():
    """
    Extrait la structure du circuit avec pondération chronologique des portes CX
    (les portes au début du circuit pèsent jusqu'à 2x plus car elles impactent tout le routage).
    """
    portes_2q = []
    for inst in circuit.data:
        if len(inst.qubits) == 2:
            u = circuit.find_bit(inst.qubits[0]).index
            v = circuit.find_bit(inst.qubits[1]).index
            if u != v:
                portes_2q.append((u, v))

    adj_v = {v: {} for v in range(n)}
    criticite_v = [0.0] * n
    nb_portes = len(portes_2q)

    for rang, (u, v) in enumerate(portes_2q):
        poids = 1.0 + (nb_portes - rang) / max(1, nb_portes)
        adj_v[u][v] = adj_v[u].get(v, 0.0) + poids
        adj_v[v][u] = adj_v[v].get(u, 0.0) + poids
        criticite_v[u] += poids
        criticite_v[v] += poids

    adj_p = {p: [] for p in range(m)}
    aretes_phys = []
    vus_p = set()
    for u, v in backend.coupling_map.get_edges():
        if u != v and u < m and v < m:
            if v not in adj_p[u]:
                adj_p[u].append(v)
                adj_p[v].append(u)
            ar = (min(u, v), max(u, v))
            if ar not in vus_p:
                vus_p.add(ar)
                aretes_phys.append(ar)

    dist = backend.coupling_map.distance_matrix
    return adj_v, criticite_v, adj_p, aretes_phys, dist


def score_glouton_proxy(mapping, adj_v, dist):
    """Coût statique de distance physique pondérée CX (0 appel Qiskit)."""
    total = 0.0
    for u in range(n):
        pu = mapping[u]
        for v, poids in adj_v[u].items():
            if u < v:
                total += poids * dist[pu][mapping[v]]
    return total


def distance_hamming(ind1, ind2):
    """Nombre de positions où deux mappings diffèrent."""
    return sum(1 for a, b in zip(ind1, ind2) if a != b)


def delta_swap_distance(s, i, j, adj_v, dist):
    """Variation de distance physique pondérée CX si on échange s[i] et s[j] (O(n))."""
    si, sj = s[i], s[j]
    delta = 0.0
    for k, w in adj_v[i].items():
        if k != i and k != j:
            delta += w * (dist[sj][s[k]] - dist[si][s[k]])
    for k, w in adj_v[j].items():
        if k != i and k != j:
            delta += w * (dist[si][s[k]] - dist[sj][s[k]])
    return delta


# ==============================================================================
# 2. INITIALISATION GLOUTONNE MULTI-RACINES & DOUBLE STRATÉGIE (0 APPEL QISKIT)
# ==============================================================================
def creer_individu():
    return random.sample(range(m), n)


def creer_individu_topologique(criticite_v, adj_p, bruit=False):
    """Aligne les qubits virtuels les plus critiques sur les hubs physiques les plus centraux."""
    scores_v = [c + (random.uniform(-1.5, 1.5) if bruit else 0.0) for c in criticite_v]
    ordre_virtuel = sorted(range(n), key=lambda i: scores_v[i], reverse=True)
    ordre_physique = sorted(range(m), key=lambda p: len(adj_p[p]), reverse=True)

    mapping = [0] * n
    for k in range(n):
        mapping[ordre_virtuel[k]] = ordre_physique[k]
    return mapping


def encastrement_glouton(adj_v, criticite_v, adj_p, dist, racine_phys, strategie="bfs", alpha=0.0):
    """
    Construit un mapping complet depuis une racine physique donnée :
    - strategie='bfs' : propage en largeur depuis le qubit virtuel le plus critique
    - strategie='criticite' : place chaque qubit virtuel par criticité décroissante au barycentre
    """
    ordre_v = sorted(range(n), key=lambda v: criticite_v[v], reverse=True)
    depart = ordre_v[0]
    mapping = {depart: racine_phys}
    utilises = {racine_phys}

    def choisir_meilleur_libre(partenaires):
        libres = [q for q in range(m) if q not in utilises]
        if not libres:
            return None
        if not partenaires:
            return max(libres, key=lambda q: (len(adj_p[q]), -dist[q][racine_phys]))

        scores = []
        for q in libres:
            cout_dist = sum(poids * dist[q][mapping[w]] for w, poids in partenaires)
            # Bonus léger pour les qubits physiques bien connectés (degré élevé)
            score = cout_dist - 0.05 * len(adj_p[q])
            scores.append((score, q))
        scores.sort()

        if alpha > 0.0 and len(scores) > 1:
            c_min, c_max = scores[0][0], scores[-1][0]
            seuil = c_min + alpha * (c_max - c_min)
            rcl = [q for c, q in scores if c <= seuil]
            return random.choice(rcl)
        return scores[0][1]

    if strategie == "criticite":
        for v in ordre_v[1:]:
            partenaires = [(w, adj_v[v][w]) for w in adj_v[v] if w in mapping]
            choix = choisir_meilleur_libre(partenaires)
            if choix is not None:
                mapping[v] = choix
                utilises.add(choix)
    else:
        file = deque([depart])
        while file:
            v = file.popleft()
            p = mapping[v]
            voisins_v = sorted(
                [u for u in adj_v[v] if u not in mapping],
                key=lambda u: (adj_v[v][u], criticite_v[u]),
                reverse=True
            )
            for u in voisins_v:
                # Privilégie d'abord un voisin physique direct libre s'il est optimal
                libres_adj = [q for q in adj_p[p] if q not in utilises]
                partenaires = [(w, adj_v[u][w]) for w in adj_v[u] if w in mapping]
                if libres_adj and alpha == 0.0:
                    choix = min(
                        libres_adj,
                        key=lambda q: (sum(w * dist[q][mapping[z]] for z, w in partenaires), -len(adj_p[q]))
                    )
                else:
                    choix = choisir_meilleur_libre(partenaires)
                if choix is not None:
                    mapping[u] = choix
                    utilises.add(choix)
                    file.append(u)

    restants = [q for q in range(m) if q not in utilises]
    random.shuffle(restants)
    for v in range(n):
        if v not in mapping:
            mapping[v] = restants.pop()

    return [mapping[i] for i in range(n)]


def generer_elites_gloutons(adj_v, criticite_v, adj_p, dist, nb_retenus=6):
    """
    Génère un pool de candidats gloutons depuis tous les hubs physiques avec les 2 stratégies,
    les classe gratuitement par distance pondérée CX (0 appel Qiskit) et garde les nb_retenus meilleurs distincts.
    """
    hubs = sorted(range(m), key=lambda p: len(adj_p[p]), reverse=True)
    candidats = []
    vus = set()

    for strategie in ("bfs", "criticite"):
        for racine in hubs[:min(m, 8)]:
            cand = encastrement_glouton(adj_v, criticite_v, adj_p, dist, racine, strategie=strategie, alpha=0.0)
            cle = tuple(cand)
            if cle not in vus:
                vus.add(cle)
                candidats.append((score_glouton_proxy(cand, adj_v, dist), cand))

    # Ajoute quelques variantes GRASP randomisées (alpha=0.2) pour l'Île 1
    for _ in range(6):
        racine = random.choice(hubs[:max(1, min(6, m))])
        cand = encastrement_glouton(adj_v, criticite_v, adj_p, dist, racine, strategie="bfs", alpha=0.20)
        cle = tuple(cand)
        if cle not in vus:
            vus.add(cle)
            candidats.append((score_glouton_proxy(cand, adj_v, dist), cand))

    candidats.sort(key=lambda x: x[0])

    # Sélectionne les meilleurs encastrements distincts
    elites = []
    for _, cand in candidats:
        if all(distance_hamming(cand, e) >= 2 for e in elites):
            elites.append(cand)
        if len(elites) >= nb_retenus:
            break

    while len(elites) < nb_retenus:
        elites.append(creer_individu())

    return elites


# ==============================================================================
# 3. OPÉRATEURS ÉVOLUTIONNAIRES & RECHERCHE LOCALE DES ÎLES
# ==============================================================================
def selection_tournoi(population, scores, k=3):
    indices = random.sample(range(len(population)), min(k, len(population)))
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


def mutation(individu, scores_bras):
    mutant = individu[:]

    if random.random() < epsilon:
        bras = random.choice([0, 1])
    else:
        bras = 0 if scores_bras[0] >= scores_bras[1] else 1

    if bras == 0:
        if n >= 2:
            i, j = random.sample(range(n), 2)
            mutant[i], mutant[j] = mutant[j], mutant[i]
    else:
        utilises = set(mutant)
        libres = [q for q in range(m) if q not in utilises]
        if libres:
            idx = random.randrange(n)
            mutant[idx] = random.choice(libres)
        elif n >= 4:
            for _ in range(2):
                i, j = random.sample(range(n), 2)
                mutant[i], mutant[j] = mutant[j], mutant[i]

    return mutant, bras


def recherche_locale(individu, cout_actuel, max_essais, scores_bras):
    courant = individu[:]
    meilleur_cout = cout_actuel

    for _ in range(max_essais):
        voisin, bras = mutation(courant, scores_bras)
        cout_voisin = evaluer(voisin)

        if cout_voisin < meilleur_cout:
            courant = voisin
            meilleur_cout = cout_voisin
            recompense = 1.0
        else:
            recompense = 0.0

        scores_bras[bras] += 0.1 * (recompense - scores_bras[bras])

    return courant, meilleur_cout


# ==============================================================================
# 4. TOURNOI FINAL VNS (VARIABLE NEIGHBORHOOD SEARCH - 3 VOISINAGES)
# ==============================================================================
def secousse_vns(s, k, adj_v, aretes_phys):
    voisin = s[:]
    if n < 2:
        return voisin

    occ = {voisin[i]: i for i in range(n)}
    libres = [p for p in range(m) if p not in occ]

    if k == 1:
        ar_occ = [(u, v) for u, v in aretes_phys if u in occ and v in occ]
        if ar_occ:
            u, v = random.choice(ar_occ)
            i, j = occ[u], occ[v]
            voisin[i], voisin[j] = voisin[j], voisin[i]
        else:
            i, j = random.sample(range(n), 2)
            voisin[i], voisin[j] = voisin[j], voisin[i]
    elif k == 2:
        if libres:
            i = random.randrange(n)
            voisin[i] = random.choice(libres)
        elif n >= 4:
            for _ in range(2):
                i, j = random.sample(range(n), 2)
                voisin[i], voisin[j] = voisin[j], voisin[i]
    else:
        for _ in range(2):
            i = random.randrange(n)
            partenaires = list(adj_v[i].keys())
            j = random.choice(partenaires) if partenaires else random.randrange(n)
            if i != j:
                voisin[i], voisin[j] = voisin[j], voisin[i]

    return voisin


def descente_physique_vns(s, cout_actuel, adj_v, aretes_phys, dist, max_tests=5):
    courant = s[:]
    meilleur_cout = cout_actuel
    occ = {courant[i]: i for i in range(n)}

    candidats = []
    for u, v in aretes_phys:
        if u in occ and v in occ:
            i, j = occ[u], occ[v]
            delta = delta_swap_distance(courant, i, j, adj_v, dist)
            candidats.append((delta, i, j))

    candidats.sort(key=lambda x: x[0])

    for _, i, j in candidats[:max_tests]:
        voisin = courant[:]
        voisin[i], voisin[j] = voisin[j], voisin[i]
        c_voisin = evaluer(voisin)
        if c_voisin <= meilleur_cout:
            courant = voisin
            meilleur_cout = c_voisin
            break

    return courant, meilleur_cout


def vns_finaliste(depart, cout_depart, adj_v, aretes_phys, dist, budget_evals):
    meilleur = depart[:]
    c_meilleur = cout_depart
    courant = depart[:]
    c_courant = cout_depart

    evals_debut = len(memo_fitness)
    k = 1
    k_max = 3

    while (len(memo_fitness) - evals_debut) < budget_evals:
        s_secoue = secousse_vns(courant, k, adj_v, aretes_phys)
        c_secoue = evaluer(s_secoue)

        if (len(memo_fitness) - evals_debut) >= budget_evals:
            if c_secoue < c_meilleur:
                meilleur, c_meilleur = s_secoue[:], c_secoue
            break

        s_local, c_local = descente_physique_vns(s_secoue, c_secoue, adj_v, aretes_phys, dist, max_tests=5)

        if c_local < c_meilleur:
            meilleur, c_meilleur = s_local[:], c_local
            courant, c_courant = s_local[:], c_local
            k = 1
        elif c_local <= c_courant:
            courant, c_courant = s_local[:], c_local
            k = (k % k_max) + 1
        else:
            k = (k % k_max) + 1

    return meilleur, c_meilleur


# ==============================================================================
# 5. BOUCLE PRINCIPALE INSULAIRE + TOURNOI FINAL VNS
# ==============================================================================
def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num, circuit, backend
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
        backend, circuit, _, _ = instance_selector(inst)
    else:
        from __main__ import fitness, n, m, instance_num, circuit, backend

    memo_fitness.clear()
    debut = time.time()

    # Pré-calcul statique avec pondération chronologique des CX (0 appel Qiskit)
    adj_v, criticite_v, adj_p, aretes_phys, dist = analyser_topologie()

    # Génère les 6 meilleurs encastrements gloutons (multi-racines + BFS/criticité) en 0 appel Qiskit
    elites_gloutons = generer_elites_gloutons(adj_v, criticite_v, adj_p, dist, nb_retenus=6)

    configs_iles = [
        {"prob_base": 0.25, "prob_actuelle": 0.25, "nb_eduques": 2, "max_voisins": 6, "stagnation": 0, "bras": [0.5, 0.5]},
        {"prob_base": 0.45, "prob_actuelle": 0.45, "nb_eduques": 1, "max_voisins": 4, "stagnation": 0, "bras": [0.5, 0.5]},
    ]

    iles_pop = []
    iles_scores = []

    # Initialisation de chaque île (Génération 0) : 1 topologique + 3 gloutons multi-racines + aléatoire
    for idx_ile in range(nb_iles):
        pop = [creer_individu() for _ in range(taille_ile)]
        pop[0] = creer_individu_topologique(criticite_v, adj_p, bruit=(idx_ile == 1))
        pop[1] = elites_gloutons[idx_ile * 3]
        pop[2] = elites_gloutons[idx_ile * 3 + 1]
        pop[3] = elites_gloutons[idx_ile * 3 + 2]

        sc = [evaluer(ind) for ind in pop]
        pop_triee = [ind for _, ind in sorted(zip(sc, pop), key=lambda x: x[0])]
        sc_tries = sorted(sc)

        cfg = configs_iles[idx_ile]
        for i in range(cfg["nb_eduques"]):
            pop_triee[i], sc_tries[i] = recherche_locale(
                pop_triee[i], sc_tries[i], cfg["max_voisins"], cfg["bras"]
            )

        iles_pop.append(pop_triee)
        iles_scores.append(sc_tries)

    best_mapping = None
    best_cost = float("inf")
    for idx_ile in range(nb_iles):
        if iles_scores[idx_ile][0] < best_cost:
            best_cost = iles_scores[idx_ile][0]
            best_mapping = iles_pop[idx_ile][0][:]

    print(f"Génération 0 (2 îles glouton multi-racines) | Meilleur coût : {best_cost}")

    # Boucle principale d'évolution des 2 îles
    for gen in range(1, nb_generations + 1):
        for idx_ile in range(nb_iles):
            cfg = configs_iles[idx_ile]
            pop = iles_pop[idx_ile]
            sc = iles_scores[idx_ile]

            pop_triee = [ind for _, ind in sorted(zip(sc, pop), key=lambda x: x[0])]
            sc_tries = sorted(sc)

            if sc_tries[0] < best_cost:
                best_cost = sc_tries[0]
                best_mapping = pop_triee[0][:]
                cfg["stagnation"] = 0
                cfg["prob_actuelle"] = cfg["prob_base"]
                print(f"Génération {gen} [Île {idx_ile}] | Nouveau meilleur coût : {best_cost} ({time.time() - debut:.1f}s)")
            else:
                cfg["stagnation"] += 1
                if cfg["stagnation"] == 8:
                    cfg["prob_actuelle"] = min(0.65, cfg["prob_base"] + 0.20)
                elif cfg["stagnation"] >= 13:
                    cfg["prob_actuelle"] = cfg["prob_base"]
                    cfg["stagnation"] = 0

            nouvelle_pop = [ind[:] for ind in pop_triee[:elitisme]]
            nouveaux_sc = sc_tries[:elitisme]

            enfants = []
            while len(enfants) < (taille_ile - elitisme):
                p1 = selection_tournoi(pop, sc)
                p2 = selection_tournoi(pop, sc)
                enfant = croisement_ox(p1, p2)
                if random.random() < cfg["prob_actuelle"]:
                    enfant, _ = mutation(enfant, cfg["bras"])
                enfants.append(enfant)

            sc_enfants = [evaluer(enf) for enf in enfants]
            enfants_tries = [enf for _, enf in sorted(zip(sc_enfants, enfants), key=lambda x: x[0])]
            sc_enfants_tries = sorted(sc_enfants)

            for i in range(len(enfants_tries)):
                if i < cfg["nb_eduques"]:
                    enf_ed, sc_ed = recherche_locale(
                        enfants_tries[i], sc_enfants_tries[i], cfg["max_voisins"], cfg["bras"]
                    )
                    nouvelle_pop.append(enf_ed)
                    nouveaux_sc.append(sc_ed)
                else:
                    nouvelle_pop.append(enfants_tries[i])
                    nouveaux_sc.append(sc_enfants_tries[i])

            iles_pop[idx_ile] = nouvelle_pop
            iles_scores[idx_ile] = nouveaux_sc

        # Migration en anneau bidirectionnel toutes les freq_migration générations
        if gen % freq_migration == 0:
            for idx_ile in range(nb_iles):
                zipped = sorted(zip(iles_scores[idx_ile], iles_pop[idx_ile]), key=lambda x: x[0])
                iles_scores[idx_ile] = [s for s, _ in zipped]
                iles_pop[idx_ile] = [ind for _, ind in zipped]

            migrant_0 = iles_pop[0][0][:]
            score_0 = iles_scores[0][0]
            migrant_1 = iles_pop[1][0][:]
            score_1 = iles_scores[1][0]

            iles_pop[0][-1] = migrant_1
            iles_scores[0][-1] = score_1
            iles_pop[1][-1] = migrant_0
            iles_scores[1][-1] = score_0

    # --- TOURNOI FINAL VNS SUR LES MEILLEURS BASSINS DISTINCTS ---
    tous_candidats = [(best_cost, best_mapping[:])]
    for idx_ile in range(nb_iles):
        for sc_ind, ind in zip(iles_scores[idx_ile], iles_pop[idx_ile]):
            tous_candidats.append((sc_ind, ind[:]))
    tous_candidats.sort(key=lambda x: x[0])

    seuil_hamming = max(2, n // 4)
    finalistes = []
    for c_cand, ind_cand in tous_candidats:
        if all(distance_hamming(ind_cand, f_ind) >= seuil_hamming for _, f_ind in finalistes):
            finalistes.append((c_cand, ind_cand))
        if len(finalistes) >= 2:
            break

    for rang, (c_dep, ind_dep) in enumerate(finalistes, start=1):
        ind_vns, c_vns = vns_finaliste(
            ind_dep, c_dep, adj_v, aretes_phys, dist, budget_evals=budget_vns_par_finaliste
        )
        if c_vns < best_cost:
            best_cost = c_vns
            best_mapping = ind_vns[:]
            print(f"Tournoi VNS [Finaliste {rang}] | Nouveau record : {best_cost} ({time.time() - debut:.1f}s)")

    duree = time.time() - debut
    return nom, best_mapping, best_cost, duree, len(memo_fitness)




