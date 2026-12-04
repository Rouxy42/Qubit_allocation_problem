import multiprocessing as mp
import os
import random
import time
from collections import deque
from source import instance_selector, fitness_inner

# Évite que Qiskit/OpenBLAS ne crée plusieurs threads par processus (1 processus = 1 cœur)
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

# 1. Paramètres du Modèle Insulaire Parallèle (4 Îles sur 4 Cœurs CPU)
nom = "Insulaire 4 Iles Multicoeur + Glouton + VNS"
nom_groupe = "GroupeC"
nb_iles = 4                 # 1 île par cœur Performance du MacBook Pro M1
taille_ile = 12             # 4 x 12 = 48 individus explorés en parallèle !
nb_generations = 60         # 6 blocs de 10 générations parallèles
freq_migration = 10         # Synchronisation et migration toutes les 10 générations
elitisme = 2
epsilon = 0.20
budget_vns_par_finaliste = 30

# Variables locales à chaque processus worker (1 par cœur)
_w_circuit = None
_w_backend = None
_w_n = 0
_w_m = 0
_w_memo = {}


def _init_worker(inst):
    """Initialise chaque cœur CPU une seule fois avec l'instance quantique."""
    global _w_circuit, _w_backend, _w_n, _w_m, _w_memo
    _w_backend, _w_circuit, _w_n, _w_m = instance_selector(inst)
    _w_memo = {}


def _evaluer_worker(mapping):
    cle = tuple(mapping)
    if cle not in _w_memo:
        _w_memo[cle] = fitness_inner(mapping, _w_circuit, _w_backend)
    return _w_memo[cle]


# ==============================================================================
# 1. OUTILS TOPOLOGIQUES & DISTANCE PONDÉRÉE CHRONOLOGIQUE (0 APPEL QISKIT)
# ==============================================================================
def analyser_topologie(circ, back, n_q, m_q):
    portes_2q = []
    for inst in circ.data:
        if len(inst.qubits) == 2:
            u = circ.find_bit(inst.qubits[0]).index
            v = circ.find_bit(inst.qubits[1]).index
            if u != v:
                portes_2q.append((u, v))

    adj_v = {v: {} for v in range(n_q)}
    criticite_v = [0.0] * n_q
    nb_portes = len(portes_2q)

    for rang, (u, v) in enumerate(portes_2q):
        poids = 1.0 + (nb_portes - rang) / max(1, nb_portes)
        adj_v[u][v] = adj_v[u].get(v, 0.0) + poids
        adj_v[v][u] = adj_v[v].get(u, 0.0) + poids
        criticite_v[u] += poids
        criticite_v[v] += poids

    adj_p = {p: [] for p in range(m_q)}
    aretes_phys = []
    vus_p = set()
    for u, v in back.coupling_map.get_edges():
        if u != v and u < m_q and v < m_q:
            if v not in adj_p[u]:
                adj_p[u].append(v)
                adj_p[v].append(u)
            ar = (min(u, v), max(u, v))
            if ar not in vus_p:
                vus_p.add(ar)
                aretes_phys.append(ar)

    dist = back.coupling_map.distance_matrix
    return adj_v, criticite_v, adj_p, aretes_phys, dist


def score_glouton_proxy(mapping, adj_v, dist, n_q):
    total = 0.0
    for u in range(n_q):
        pu = mapping[u]
        for v, poids in adj_v[u].items():
            if u < v:
                total += poids * dist[pu][mapping[v]]
    return total


def distance_hamming(ind1, ind2):
    return sum(1 for a, b in zip(ind1, ind2) if a != b)


def delta_swap_distance(s, i, j, adj_v, dist):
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
# 2. INITIALISATION GLOUTONNE MULTI-RACINES (0 APPEL QISKIT)
# ==============================================================================
def creer_individu_topologique(criticite_v, adj_p, n_q, m_q, bruit=False):
    scores_v = [c + (random.uniform(-1.5, 1.5) if bruit else 0.0) for c in criticite_v]
    ordre_virtuel = sorted(range(n_q), key=lambda i: scores_v[i], reverse=True)
    ordre_physique = sorted(range(m_q), key=lambda p: len(adj_p[p]), reverse=True)

    mapping = [0] * n_q
    for k in range(n_q):
        mapping[ordre_virtuel[k]] = ordre_physique[k]
    return mapping


def encastrement_glouton(adj_v, criticite_v, adj_p, dist, n_q, m_q, racine_phys, strategie="bfs", alpha=0.0):
    ordre_v = sorted(range(n_q), key=lambda v: criticite_v[v], reverse=True)
    depart = ordre_v[0]
    mapping = {depart: racine_phys}
    utilises = {racine_phys}

    def choisir_meilleur_libre(partenaires):
        libres = [q for q in range(m_q) if q not in utilises]
        if not libres:
            return None
        if not partenaires:
            return max(libres, key=lambda q: (len(adj_p[q]), -dist[q][racine_phys]))

        scores = []
        for q in libres:
            cout_dist = sum(poids * dist[q][mapping[w]] for w, poids in partenaires)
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

    restants = [q for q in range(m_q) if q not in utilises]
    random.shuffle(restants)
    for v in range(n_q):
        if v not in mapping:
            mapping[v] = restants.pop()

    return [mapping[i] for i in range(n_q)]


def generer_elites_gloutons(adj_v, criticite_v, adj_p, dist, n_q, m_q, nb_retenus=12):
    hubs = sorted(range(m_q), key=lambda p: len(adj_p[p]), reverse=True)
    candidats = []
    vus = set()

    for strategie in ("bfs", "criticite"):
        for racine in hubs[:min(m_q, 10)]:
            cand = encastrement_glouton(adj_v, criticite_v, adj_p, dist, n_q, m_q, racine, strategie=strategie, alpha=0.0)
            cle = tuple(cand)
            if cle not in vus:
                vus.add(cle)
                candidats.append((score_glouton_proxy(cand, adj_v, dist, n_q), cand))

    for _ in range(10):
        racine = random.choice(hubs[:max(1, min(6, m_q))])
        cand = encastrement_glouton(adj_v, criticite_v, adj_p, dist, n_q, m_q, racine, strategie="bfs", alpha=0.20)
        cle = tuple(cand)
        if cle not in vus:
            vus.add(cle)
            candidats.append((score_glouton_proxy(cand, adj_v, dist, n_q), cand))

    candidats.sort(key=lambda x: x[0])

    elites = []
    for _, cand in candidats:
        if all(distance_hamming(cand, e) >= 2 for e in elites):
            elites.append(cand)
        if len(elites) >= nb_retenus:
            break

    while len(elites) < nb_retenus:
        elites.append(random.sample(range(m_q), n_q))

    return elites


# ==============================================================================
# 3. OPÉRATEURS ÉVOLUTIONNAIRES & EXÉCUTION D'UNE ÎLE SUR UN CŒUR DÉDIÉ
# ==============================================================================
def selection_tournoi(population, scores, k=3):
    indices = random.sample(range(len(population)), min(k, len(population)))
    meilleur_idx = min(indices, key=lambda i: scores[i])
    return population[meilleur_idx][:]


def croisement_ox(parent1, parent2, n_q, m_q):
    if n_q < 2:
        return parent1[:]

    a, b = sorted(random.sample(range(n_q + 1), 2))
    enfant = [None] * n_q
    enfant[a:b] = parent1[a:b]
    deja_presents = set(parent1[a:b])

    idx_enfant = 0
    for gene in parent2:
        if gene not in deja_presents:
            while idx_enfant < n_q and enfant[idx_enfant] is not None:
                idx_enfant += 1
            if idx_enfant < n_q:
                enfant[idx_enfant] = gene
                deja_presents.add(gene)

    if None in enfant:
        libres = [q for q in range(m_q) if q not in deja_presents]
        random.shuffle(libres)
        for i in range(n_q):
            if enfant[i] is None:
                enfant[i] = libres.pop()

    return enfant


def mutation(individu, scores_bras, n_q, m_q):
    mutant = individu[:]

    if random.random() < epsilon:
        bras = random.choice([0, 1])
    else:
        bras = 0 if scores_bras[0] >= scores_bras[1] else 1

    if bras == 0:
        if n_q >= 2:
            i, j = random.sample(range(n_q), 2)
            mutant[i], mutant[j] = mutant[j], mutant[i]
    else:
        utilises = set(mutant)
        libres = [q for q in range(m_q) if q not in utilises]
        if libres:
            idx = random.randrange(n_q)
            mutant[idx] = random.choice(libres)
        elif n_q >= 4:
            for _ in range(2):
                i, j = random.sample(range(n_q), 2)
                mutant[i], mutant[j] = mutant[j], mutant[i]

    return mutant, bras


def recherche_locale_worker(individu, cout_actuel, max_essais, scores_bras):
    courant = individu[:]
    meilleur_cout = cout_actuel

    for _ in range(max_essais):
        voisin, bras = mutation(courant, scores_bras, _w_n, _w_m)
        cout_voisin = _evaluer_worker(voisin)

        if cout_voisin < meilleur_cout:
            courant = voisin
            meilleur_cout = cout_voisin
            recompense = 1.0
        else:
            recompense = 0.0

        scores_bras[bras] += 0.1 * (recompense - scores_bras[bras])

    return courant, meilleur_cout


def _evoluer_ile_worker(args):
    """
    Exécutée sur 1 cœur CPU dédié : fait évoluer une île pendant `nb_gen_bloc` générations
    sans aucun verrou mémoire, puis renvoie la population, les scores et le cache mis à jour.
    """
    pop, sc, cfg, nb_gen_bloc, best_global, cache_partage, seed_worker = args
    random.seed(seed_worker)
    _w_memo.update(cache_partage)

    # Première évaluation si sc est None (Génération 0)
    if sc is None:
        sc = [_evaluer_worker(ind) for ind in pop]
        pop_triee = [ind for _, ind in sorted(zip(sc, pop), key=lambda x: x[0])]
        sc_tries = sorted(sc)
        for i in range(cfg["nb_eduques"]):
            pop_triee[i], sc_tries[i] = recherche_locale_worker(
                pop_triee[i], sc_tries[i], cfg["max_voisins"], cfg["bras"]
            )
        pop, sc = pop_triee, sc_tries

    for _ in range(nb_gen_bloc):
        pop_triee = [ind for _, ind in sorted(zip(sc, pop), key=lambda x: x[0])]
        sc_tries = sorted(sc)

        if sc_tries[0] < best_global:
            best_global = sc_tries[0]
            cfg["stagnation"] = 0
            cfg["prob_actuelle"] = cfg["prob_base"]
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
            enfant = croisement_ox(p1, p2, _w_n, _w_m)
            if random.random() < cfg["prob_actuelle"]:
                enfant, _ = mutation(enfant, cfg["bras"], _w_n, _w_m)
            enfants.append(enfant)

        sc_enfants = [_evaluer_worker(enf) for enf in enfants]
        enfants_tries = [enf for _, enf in sorted(zip(sc_enfants, enfants), key=lambda x: x[0])]
        sc_enfants_tries = sorted(sc_enfants)

        for i in range(len(enfants_tries)):
            if i < cfg["nb_eduques"]:
                enf_ed, sc_ed = recherche_locale_worker(
                    enfants_tries[i], sc_enfants_tries[i], cfg["max_voisins"], cfg["bras"]
                )
                nouvelle_pop.append(enf_ed)
                nouveaux_sc.append(sc_ed)
            else:
                nouvelle_pop.append(enfants_tries[i])
                nouveaux_sc.append(sc_enfants_tries[i])

        pop, sc = nouvelle_pop, nouveaux_sc

    # Tri final du bloc avant migration
    zipped = sorted(zip(sc, pop), key=lambda x: x[0])
    sc = [s for s, _ in zipped]
    pop = [ind for _, ind in zipped]
    return pop, sc, cfg, dict(_w_memo)


# ==============================================================================
# 4. TOURNOI FINAL VNS PARALLÈLE (1 FINALISTE PAR CŒUR !)
# ==============================================================================
def secousse_vns(s, k, adj_v, aretes_phys, n_q, m_q):
    voisin = s[:]
    if n_q < 2:
        return voisin

    occ = {voisin[i]: i for i in range(n_q)}
    libres = [p for p in range(m_q) if p not in occ]

    if k == 1:
        ar_occ = [(u, v) for u, v in aretes_phys if u in occ and v in occ]
        if ar_occ:
            u, v = random.choice(ar_occ)
            i, j = occ[u], occ[v]
            voisin[i], voisin[j] = voisin[j], voisin[i]
        else:
            i, j = random.sample(range(n_q), 2)
            voisin[i], voisin[j] = voisin[j], voisin[i]
    elif k == 2:
        if libres:
            i = random.randrange(n_q)
            voisin[i] = random.choice(libres)
        elif n_q >= 4:
            for _ in range(2):
                i, j = random.sample(range(n_q), 2)
                voisin[i], voisin[j] = voisin[j], voisin[i]
    else:
        for _ in range(2):
            i = random.randrange(n_q)
            partenaires = list(adj_v[i].keys())
            j = random.choice(partenaires) if partenaires else random.randrange(n_q)
            if i != j:
                voisin[i], voisin[j] = voisin[j], voisin[i]

    return voisin


def descente_physique_vns(s, cout_actuel, adj_v, aretes_phys, dist, max_tests=5):
    courant = s[:]
    meilleur_cout = cout_actuel
    occ = {courant[i]: i for i in range(_w_n)}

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
        c_voisin = _evaluer_worker(voisin)
        if c_voisin <= meilleur_cout:
            courant = voisin
            meilleur_cout = c_voisin
            break

    return courant, meilleur_cout


def _vns_finaliste_worker(args):
    """Chaque cœur raffine simultanément un finaliste distinct via VNS."""
    depart, cout_depart, adj_v, aretes_phys, dist, budget_evals, cache_partage, seed_worker = args
    random.seed(seed_worker)
    _w_memo.update(cache_partage)

    meilleur = depart[:]
    c_meilleur = cout_depart
    courant = depart[:]
    c_courant = cout_depart

    evals_debut = len(_w_memo)
    k = 1
    k_max = 3

    while (len(_w_memo) - evals_debut) < budget_evals:
        s_secoue = secousse_vns(courant, k, adj_v, aretes_phys, _w_n, _w_m)
        c_secoue = _evaluer_worker(s_secoue)

        if (len(_w_memo) - evals_debut) >= budget_evals:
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

    return meilleur, c_meilleur, dict(_w_memo)


# ==============================================================================
# 5. ORCHESTRATEUR PRINCIPAL (4 ÎLES EN PARALLÈLE + TOURNOI VNS PARALLÈLE)
# ==============================================================================
def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num, circuit, backend
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
        backend, circuit, _, _ = instance_selector(inst)
    else:
        from __main__ import fitness, n, m, instance_num, circuit, backend

    debut = time.time()
    memo_global = {}

    adj_v, criticite_v, adj_p, aretes_phys, dist = analyser_topologie(circuit, backend, n, m)
    elites_gloutons = generer_elites_gloutons(adj_v, criticite_v, adj_p, dist, n, m, nb_retenus=nb_iles * 3)

    # 4 îles spécialisées (2 intensives + 2 exploratrices) réparties sur 4 cœurs
    configs_iles = [
        {"prob_base": 0.25, "prob_actuelle": 0.25, "nb_eduques": 2, "max_voisins": 6, "stagnation": 0, "bras": [0.5, 0.5]},
        {"prob_base": 0.45, "prob_actuelle": 0.45, "nb_eduques": 1, "max_voisins": 4, "stagnation": 0, "bras": [0.5, 0.5]},
        {"prob_base": 0.30, "prob_actuelle": 0.30, "nb_eduques": 2, "max_voisins": 5, "stagnation": 0, "bras": [0.5, 0.5]},
        {"prob_base": 0.55, "prob_actuelle": 0.55, "nb_eduques": 1, "max_voisins": 4, "stagnation": 0, "bras": [0.5, 0.5]},
    ]

    iles_pop = []
    for idx_ile in range(nb_iles):
        pop = [random.sample(range(m), n) for _ in range(taille_ile)]
        pop[0] = creer_individu_topologique(criticite_v, adj_p, n, m, bruit=(idx_ile % 2 == 1))
        pop[1] = elites_gloutons[idx_ile * 3]
        pop[2] = elites_gloutons[idx_ile * 3 + 1]
        pop[3] = elites_gloutons[idx_ile * 3 + 2]
        iles_pop.append(pop)

    iles_scores = [None] * nb_iles
    best_mapping = None
    best_cost = float("inf")

    # Démarrage du pool de 4 processus (1 par cœur CPU)
    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=nb_iles, initializer=_init_worker, initargs=(instance_num,)) as pool:
        nb_blocs = nb_generations // freq_migration

        for bloc in range(nb_blocs):
            # Lance les 4 îles SIMULTANÉMENT sur les 4 cœurs pendant `freq_migration` générations
            taches = [
                (
                    iles_pop[i],
                    iles_scores[i],
                    configs_iles[i],
                    freq_migration,
                    best_cost,
                    memo_global,
                    random.randint(1, 10**9),
                )
                for i in range(nb_iles)
            ]
            resultats_iles = pool.map(_evoluer_ile_worker, taches)

            for i, (pop_i, sc_i, cfg_i, memo_i) in enumerate(resultats_iles):
                iles_pop[i] = pop_i
                iles_scores[i] = sc_i
                configs_iles[i] = cfg_i
                memo_global.update(memo_i)
                if sc_i[0] < best_cost:
                    best_cost = sc_i[0]
                    best_mapping = pop_i[0][:]

            gen_courante = (bloc + 1) * freq_migration
            print(f"Génération {gen_courante} (4 îles parallèles) | Meilleur coût : {best_cost} ({time.time() - debut:.1f}s)")

            # Migration en anneau unidirectionnel entre les 4 îles (0 -> 1 -> 2 -> 3 -> 0)
            migrants = [(iles_pop[i][0][:], iles_scores[i][0]) for i in range(nb_iles)]
            for i in range(nb_iles):
                source_idx = (i - 1) % nb_iles
                iles_pop[i][-1] = migrants[source_idx][0]
                iles_scores[i][-1] = migrants[source_idx][1]

        # --- TOURNOI FINAL VNS PARALLÈLE (4 BASSINS DISTINCTS SUR 4 CŒURS SIMULTANÉMENT) ---
        tous_candidats = [(best_cost, best_mapping[:])]
        for i in range(nb_iles):
            for sc_ind, ind in zip(iles_scores[i], iles_pop[i]):
                tous_candidats.append((sc_ind, ind[:]))
        tous_candidats.sort(key=lambda x: x[0])

        seuil_hamming = max(2, n // 4)
        finalistes = []
        for c_cand, ind_cand in tous_candidats:
            if all(distance_hamming(ind_cand, f_ind) >= seuil_hamming for _, f_ind in finalistes):
                finalistes.append((c_cand, ind_cand))
            if len(finalistes) >= nb_iles:
                break

        taches_vns = [
            (
                ind_dep,
                c_dep,
                adj_v,
                aretes_phys,
                dist,
                budget_vns_par_finaliste,
                memo_global,
                random.randint(1, 10**9),
            )
            for c_dep, ind_dep in finalistes
        ]
        resultats_vns = pool.map(_vns_finaliste_worker, taches_vns)

        for rang, (ind_vns, c_vns, memo_vns) in enumerate(resultats_vns, start=1):
            memo_global.update(memo_vns)
            if c_vns < best_cost:
                best_cost = c_vns
                best_mapping = ind_vns[:]
                print(f"Tournoi VNS Parallèle [Finaliste {rang}] | Nouveau record : {best_cost} ({time.time() - debut:.1f}s)")

    duree = time.time() - debut
    return nom, best_mapping, best_cost, duree, len(memo_global)