import multiprocessing as mp
import os
import random
import sys
import time
from collections import deque
from qiskit.transpiler import Layout
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager
from source import instance_selector, fitness_inner

os.environ["OMP_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

# Auto-adaptatif : 4 à 6 îles sur M1, 8 îles sur M4
_CPU = os.cpu_count() or 4
NB_ILES = min(8, max(4, _CPU - 2))

nom = f"Insulaire {NB_ILES} Iles + Proxy L1 + VNS Tabou"
nom_groupe = "GroupeC"

TAILLE_ILE = 14
NB_GENERATIONS = 60
FREQ_MIGRATION = 12
ELITISME = 2
BUDGET_POOL_L3 = 12
BUDGET_VNS_PAR_FINALISTE = 45
TENURE_TABOU = 7
REPETITIONS_VERIF = 3

# État local à chaque processus worker
_w_circuit = None
_w_backend = None
_w_n = 0
_w_m = 0
_w_memo = {}


def _init_worker(inst):
    global _w_circuit, _w_backend, _w_n, _w_m, _w_memo
    _w_backend, _w_circuit, _w_n, _w_m = instance_selector(inst)
    _w_memo = {}


def _evaluer_worker(mapping):
    cle = tuple(mapping)
    if cle not in _w_memo:
        _w_memo[cle] = fitness_inner(mapping, _w_circuit, _w_backend)
    return _w_memo[cle]


def _proxy_l1_worker(mapping):
    """Évaluation rapide niveau 1 pour pré-trier le pool sans gaspiller de L3."""
    reg = _w_circuit.qregs[0]
    layout = Layout({reg[i]: mapping[i] for i in range(len(mapping))})
    pm = generate_preset_pass_manager(1, _w_backend, initial_layout=layout)
    pm.layout.remove(1)
    pm.layout.remove(1)
    return pm.run(_w_circuit).depth()


# ==============================================================================
# 1. ANALYSE TOPOLOGIQUE & CALCULS MARGINAUX O(n) (0 APPEL QISKIT)
# ==============================================================================
def analyser_structure(circ, back, n_q, m_q):
    portes_2q = []
    for inst in circ.data:
        if len(inst.qubits) == 2:
            u = circ.find_bit(inst.qubits[0]).index
            v = circ.find_bit(inst.qubits[1]).index
            if u != v:
                portes_2q.append((u, v))

    adj_v = {v: {} for v in range(n_q)}
    criticite = [0.0] * n_q
    nb_p = len(portes_2q)
    for rang, (u, v) in enumerate(portes_2q):
        poids = 1.0 + (nb_p - rang) / max(1, nb_p)
        adj_v[u][v] = adj_v[u].get(v, 0.0) + poids
        adj_v[v][u] = adj_v[v].get(u, 0.0) + poids
        criticite[u] += poids
        criticite[v] += poids

    adj_p = {p: [] for p in range(m_q)}
    aretes_p = set()
    for u, v in back.coupling_map.get_edges():
        if u != v and u < m_q and v < m_q:
            ar = (min(u, v), max(u, v))
            if ar not in aretes_p:
                aretes_p.add(ar)
                adj_p[u].append(v)
                adj_p[v].append(u)

    ordre_v = sorted(range(n_q), key=lambda v: (-criticite[v], -len(adj_v[v]), v))
    return {
        "n": n_q, "m": m_q, "adj_v": adj_v, "adj_p": adj_p,
        "aretes_p": sorted(aretes_p), "criticite": criticite,
        "dist": back.coupling_map.distance_matrix, "ordre_v": ordre_v,
    }


def _hamming(a, b):
    return sum(1 for x, y in zip(a, b) if x != y)


def _delta_reloc(s, i, q, st):
    p, dist = s[i], st["dist"]
    return sum(w * (dist[q][s[k]] - dist[p][s[k]]) for k, w in st["adj_v"][i].items() if k != i)


def _delta_swap(s, i, j, st):
    si, sj, dist = s[i], s[j], st["dist"]
    d = sum(w * (dist[sj][s[k]] - dist[si][s[k]]) for k, w in st["adj_v"][i].items() if k != i and k != j)
    d += sum(w * (dist[si][s[k]] - dist[sj][s[k]]) for k, w in st["adj_v"][j].items() if k != i and k != j)
    return d


# ==============================================================================
# 2. ENCASTREMENTS GLOUTONS MULTI-RACINES
# ==============================================================================
def encastrement_glouton(st, racine_p, bruit=0.0, strategie="bfs"):
    n_q, m_q, adj_v, adj_p, dist = st["n"], st["m"], st["adj_v"], st["adj_p"], st["dist"]
    mapping, utilises = {}, set()

    def meilleur_libre(partenaires):
        libres = [p for p in range(m_q) if p not in utilises]
        if not libres:
            return None
        if partenaires:
            return min(libres, key=lambda c: (sum(w * dist[c][mapping[u]] for u, w in partenaires), -len(adj_p[c])))
        return max(libres, key=lambda c: (len(adj_p[c]), -dist[c][racine_p]))

    if strategie == "criticite":
        for rang, v in enumerate(st["ordre_v"]):
            if rang == 0:
                choix = racine_p
            else:
                libres = [p for p in range(m_q) if p not in utilises]
                if bruit > 0 and libres and random.random() < bruit:
                    choix = random.choice(libres)
                else:
                    choix = meilleur_libre([(u, adj_v[v][u]) for u in adj_v[v] if u in mapping])
            if choix is not None:
                mapping[v] = choix
                utilises.add(choix)
    else:
        depart = st["ordre_v"][0]
        mapping[depart] = racine_p
        utilises.add(racine_p)
        file = deque([depart])
        while file:
            v = file.popleft()
            p = mapping[v]
            voisins = sorted([u for u in adj_v[v] if u not in mapping], key=lambda u: (-len(adj_v[u]), -adj_v[v][u]))
            for u in voisins:
                libres_adj = [q for q in adj_p[p] if q not in utilises]
                if libres_adj:
                    choix = random.choice(libres_adj) if (bruit > 0 and random.random() < bruit) else max(libres_adj, key=lambda q: len(adj_p[q]))
                else:
                    choix = meilleur_libre([(w, adj_v[u][w]) for w in adj_v[u] if w in mapping])
                if choix is not None:
                    mapping[u] = choix
                    utilises.add(choix)
                    file.append(u)

    restants = [p for p in range(m_q) if p not in utilises]
    random.shuffle(restants)
    for v in range(n_q):
        if v not in mapping:
            mapping[v] = restants.pop()
    return [mapping[i] for i in range(n_q)]


def generer_pool_candidats(st):
    m_q = st["m"]
    racines = sorted(range(m_q), key=lambda p: -len(st["adj_p"][p]))
    pool, vus = [], set()
    for strat in ("bfs", "criticite"):
        for r in racines:
            cand = encastrement_glouton(st, r, strategie=strat)
            if tuple(cand) not in vus:
                vus.add(tuple(cand))
                pool.append(cand)
    return pool


# ==============================================================================
# 3. ALGORITHME GÉNÉTIQUE À MUTATION STRUCTURELLE GUIDÉE
# ==============================================================================
def croisement_ox(p1, p2, m_q):
    n_q = len(p1)
    if n_q < 2:
        return list(p1)
    a, b = sorted(random.sample(range(n_q + 1), 2))
    enfant = [None] * n_q
    enfant[a:b] = p1[a:b]
    presents = set(p1[a:b])
    idx = 0
    for g in p2:
        if g not in presents:
            while idx < n_q and enfant[idx] is not None:
                idx += 1
            if idx < n_q:
                enfant[idx] = g
                presents.add(g)
    if None in enfant:
        libres = [q for q in range(m_q) if q not in presents]
        random.shuffle(libres)
        for i in range(n_q):
            if enfant[i] is None:
                enfant[i] = libres.pop()
    return enfant


def muter_structurel(ind, st, prob_guidee):
    n_q, m_q = st["n"], st["m"]
    mutant = list(ind)
    if n_q < 2:
        return mutant
    tete = st["ordre_v"][:max(1, n_q // 3)]

    for _ in range(random.randint(1, 2)):
        occ = {mutant[k]: k for k in range(n_q)}
        if random.random() < prob_guidee:
            i = random.choice(tete)
            best_q, best_d, best_k = None, 0.0, None
            for q in range(m_q):
                k = occ.get(q)
                if k == i:
                    continue
                d = _delta_reloc(mutant, i, q, st) if k is None else _delta_swap(mutant, i, k, st)
                if d < best_d:
                    best_d, best_q, best_k = d, q, k
            if best_q is not None:
                if best_k is None:
                    mutant[i] = best_q
                else:
                    mutant[i], mutant[best_k] = mutant[best_k], mutant[i]
                continue

        aretes = [(u, v) for u, v in st["aretes_p"] if u in occ and v in occ]
        if aretes:
            u, v = random.choice(aretes)
            i, j = occ[u], occ[v]
            mutant[i], mutant[j] = mutant[j], mutant[i]
        else:
            i, j = random.sample(range(n_q), 2)
            mutant[i], mutant[j] = mutant[j], mutant[i]
    return mutant


def _evoluer_ile_worker(args):
    pop, sc, cfg, st, nb_gen, cache, seed = args
    random.seed(seed)
    _w_memo.update(cache)

    if sc is None:
        sc = [_evaluer_worker(ind) for ind in pop]

    for _ in range(nb_gen):
        ordre = sorted(range(len(pop)), key=lambda i: sc[i])
        pop = [pop[i] for i in ordre]
        sc = [sc[i] for i in ordre]

        nouv_pop = [list(ind) for ind in pop[:ELITISME]]
        nouv_sc = list(sc[:ELITISME])
        vus = {tuple(ind) for ind in nouv_pop}

        while len(nouv_pop) < TAILLE_ILE - cfg["immigrants"]:
            k = min(cfg["tournoi_k"], len(pop))
            p1 = pop[min(random.sample(range(len(pop)), k), key=lambda i: sc[i])]
            p2 = pop[min(random.sample(range(len(pop)), k), key=lambda i: sc[i])]
            enf = croisement_ox(p1, p2, st["m"])
            if random.random() < cfg["prob_mut"]:
                enf = muter_structurel(enf, st, cfg["prob_guidee"])
            if tuple(enf) not in vus:
                vus.add(tuple(enf))
                nouv_pop.append(enf)
                nouv_sc.append(_evaluer_worker(enf))

        while len(nouv_pop) < TAILLE_ILE:
            imm = random.sample(range(st["m"]), st["n"])
            if tuple(imm) not in vus:
                vus.add(tuple(imm))
                nouv_pop.append(imm)
                nouv_sc.append(_evaluer_worker(imm))

        pop, sc = nouv_pop, nouv_sc

    ordre = sorted(range(len(pop)), key=lambda i: sc[i])
    return [pop[i] for i in ordre], [sc[i] for i in ordre], dict(_w_memo)


# ==============================================================================
# 4. VNS + MÉMOIRE TABOU SUR LES MOUVEMENTS (INTENSIFICATION FINALE)
# ==============================================================================
def _voisins_ordonnes(s, st):
    n_q, m_q = st["n"], st["m"]
    occ = {s[i]: i for i in range(n_q)}
    libres = [p for p in range(m_q) if p not in occ]
    cands, vus = [], set()

    for u, v in st["aretes_p"]:
        i, j = occ.get(u), occ.get(v)
        if i is not None and j is not None:
            cle = ("s", min(i, j), max(i, j))
            if cle not in vus:
                vus.add(cle)
                voisin = list(s)
                voisin[i], voisin[j] = voisin[j], voisin[i]
                cands.append((_delta_swap(s, i, j, st), voisin, cle))
        elif i is not None and ("r", i, v) not in vus:
            vus.add(("r", i, v))
            voisin = list(s)
            voisin[i] = v
            cands.append((_delta_reloc(s, i, v, st), voisin, ("r", i, v)))
        elif j is not None and ("r", j, u) not in vus:
            vus.add(("r", j, u))
            voisin = list(s)
            voisin[j] = u
            cands.append((_delta_reloc(s, j, u, st), voisin, ("r", j, u)))

    if libres:
        for i in range(n_q):
            if st["adj_v"][i]:
                best_q = min(libres, key=lambda q: _delta_reloc(s, i, q, st))
                cle = ("r", i, best_q)
                if cle not in vus:
                    vus.add(cle)
                    voisin = list(s)
                    voisin[i] = best_q
                    cands.append((_delta_reloc(s, i, best_q, st), voisin, cle))

    cands.sort(key=lambda x: x[0])
    return cands


def _secousse_vns(s, k, st):
    n_q, m_q = st["n"], st["m"]
    voisin = list(s)
    occ = {voisin[i]: i for i in range(n_q)}
    libres = [p for p in range(m_q) if p not in occ]

    if k == 1:
        ar = [(u, v) for u, v in st["aretes_p"] if u in occ and v in occ]
        if ar:
            u, v = random.choice(ar)
            i, j = occ[u], occ[v]
            voisin[i], voisin[j] = voisin[j], voisin[i]
    elif k == 2 and libres:
        voisin[random.randrange(n_q)] = random.choice(libres)
    else:
        for _ in range(2):
            i = random.randrange(n_q)
            part = [p for p in st["adj_v"][i] if p != i]
            j = random.choice(part) if part else random.randrange(n_q)
            if i != j:
                voisin[i], voisin[j] = voisin[j], voisin[i]
    return voisin


def _vns_tabou_worker(args):
    depart, cout_dep, st, budget, cache, seed = args
    random.seed(seed)
    _w_memo.update(cache)

    meilleur, c_meilleur = list(depart), cout_dep
    courant, c_courant = list(depart), cout_dep
    tabou = deque(maxlen=TENURE_TABOU)
    evals_init = len(_w_memo)
    k = 1

    while (len(_w_memo) - evals_init) < budget:
        cand = _secousse_vns(courant, k, st)
        c_cand = _evaluer_worker(cand)
        if (len(_w_memo) - evals_init) >= budget:
            if c_cand < c_meilleur:
                meilleur, c_meilleur = cand, c_cand
            break

        # Descente First-Improvement avec mémoire Tabou
        loc, c_loc = list(cand), c_cand
        for _ in range(15):
            if (len(_w_memo) - evals_init) >= budget:
                break
            voisins = _voisins_ordonnes(loc, st)
            if not voisins:
                break
            best_d_non_tabu = voisins[0][0]
            choisi = None
            for delta, v_ind, cle in voisins[:10]:
                if (len(_w_memo) - evals_init) >= budget:
                    break
                if cle in tabou and delta >= best_d_non_tabu:
                    continue
                cv = _evaluer_worker(v_ind)
                if cle in tabou and cv >= c_meilleur - 1:
                    continue
                if cv <= c_loc:
                    choisi = (v_ind, cv, cle)
                    break
            if choisi is None:
                break
            loc, c_loc, cle = choisi
            tabou.append(cle)

        if c_loc < c_meilleur:
            meilleur, c_meilleur = list(loc), c_loc
            courant, c_courant = list(loc), c_loc
            k = 1
        elif c_loc <= c_courant + 1:
            courant, c_courant = list(loc), c_loc
            k = (k % 3) + 1
        else:
            k = (k % 3) + 1

    return meilleur, c_meilleur, dict(_w_memo)


def _verifier_bruit_worker(mapping):
    """Re-mesure hors cache pour éviter de garder un tirage Qiskit chanceux."""
    vals = [fitness_inner(list(mapping), _w_circuit, _w_backend) for _ in range(REPETITIONS_VERIF)]
    return sum(vals) / len(vals), list(mapping)


# ==============================================================================
# 5. ORCHESTRATEUR PRINCIPAL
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
    st = analyser_structure(circuit, backend, n, m)
    pool_brut = generer_pool_candidats(st)

    # Profils d'îles : moitié exploratrices, moitié intensives (mutation guidée)
    profils = [
        {"prob_mut": 0.92, "prob_guidee": 0.35, "tournoi_k": 2, "immigrants": 3},
        {"prob_mut": 0.88, "prob_guidee": 0.55, "tournoi_k": 3, "immigrants": 2},
        {"prob_mut": 0.85, "prob_guidee": 0.75, "tournoi_k": 3, "immigrants": 2},
        {"prob_mut": 0.80, "prob_guidee": 0.90, "tournoi_k": 4, "immigrants": 1},
        {"prob_mut": 0.75, "prob_guidee": 0.96, "tournoi_k": 5, "immigrants": 1},
        {"prob_mut": 0.70, "prob_guidee": 1.00, "tournoi_k": 6, "immigrants": 0},
    ]

    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=NB_ILES, initializer=_init_worker, initargs=(instance_num,)) as pool:
        # 1. Filtrage rapide Proxy L1 en parallèle, puis évaluation L3 sur les 12 meilleurs distincts
        scores_l1 = pool.map(_proxy_l1_worker, pool_brut)
        pool_trie = [c for _, c in sorted(zip(scores_l1, pool_brut), key=lambda x: x[0])]
        elites_l3 = []
        for cand in pool_trie:
            if all(_hamming(cand, e) >= 2 for e in elites_l3):
                elites_l3.append(cand)
            if len(elites_l3) >= BUDGET_POOL_L3:
                break

        couts_l3 = pool.map(_evaluer_worker, elites_l3)
        for c, val in zip(elites_l3, couts_l3):
            memo_global[tuple(c)] = val
        elites_l3 = [c for _, c in sorted(zip(couts_l3, elites_l3), key=lambda x: x[0])]

        best_mapping = list(elites_l3[0])
        best_cost = memo_global[tuple(best_mapping)]
        print(f"Pool L1->L3 ({len(pool_brut)}->{len(elites_l3)}) | Départ : {best_cost}")

        # 2. Initialisation des îles et évolution parallèle avec migration
        iles_pop = []
        for i in range(NB_ILES):
            p = [list(elites_l3[0]), list(elites_l3[1 + (i % max(1, len(elites_l3) - 1))])]
            while len(p) < TAILLE_ILE:
                p.append(random.sample(range(m), n))
            iles_pop.append(p)
        iles_sc = [None] * NB_ILES

        for bloc in range(NB_GENERATIONS // FREQ_MIGRATION):
            taches = [
                (iles_pop[i], iles_sc[i], profils[i % len(profils)], st, FREQ_MIGRATION, memo_global, random.randint(1, 10**9))
                for i in range(NB_ILES)
            ]
            for i, (p_i, s_i, m_i) in enumerate(pool.map(_evoluer_ile_worker, taches)):
                iles_pop[i], iles_sc[i] = p_i, s_i
                memo_global.update(m_i)
                if s_i[0] < best_cost:
                    best_cost, best_mapping = s_i[0], list(p_i[0])

            # Migration en anneau
            migrants = [(list(iles_pop[i][0]), iles_sc[i][0]) for i in range(NB_ILES)]
            for i in range(NB_ILES):
                iles_pop[i][-1], iles_sc[i][-1] = migrants[(i - 1) % NB_ILES]

            print(f"Génération {(bloc + 1) * FREQ_MIGRATION} | Meilleur coût : {best_cost} ({time.time() - debut:.1f}s)")

        # 3. Tournoi final VNS + Tabou en parallèle sur NB_ILES bassins distincts
        tous = [(best_cost, list(best_mapping))]
        for i in range(NB_ILES):
            tous.extend(zip(iles_sc[i], iles_pop[i]))
        tous.sort(key=lambda x: x[0])

        finalistes = []
        for c_val, ind in tous:
            if all(_hamming(ind, f_ind) >= max(2, n // 4) for _, f_ind in finalistes):
                finalistes.append((c_val, list(ind)))
            if len(finalistes) >= NB_ILES:
                break

        taches_vns = [
            (ind, c_val, st, BUDGET_VNS_PAR_FINALISTE, memo_global, random.randint(1, 10**9))
            for c_val, ind in finalistes
        ]
        candidats_verif = [list(best_mapping)]
        for ind_vns, c_vns, m_vns in pool.map(_vns_tabou_worker, taches_vns):
            memo_global.update(m_vns)
            candidats_verif.append(ind_vns)
            if c_vns < best_cost:
                best_cost, best_mapping = c_vns, list(ind_vns)

        # 4. Vérification anti-bruit Qiskit sur les 3 meilleurs distincts
        uniques = []
        for c in candidats_verif:
            if c not in uniques:
                uniques.append(c)
        res_verif = pool.map(_verifier_bruit_worker, uniques[:3])
        res_verif.sort(key=lambda x: x[0])
        moyenne_retenue, best_mapping = res_verif[0]
        best_cost = int(round(moyenne_retenue))
        print(f"VNS Tabou + Vérif anti-bruit | Final retenu : {best_cost} (moyenne {moyenne_retenue:.1f}) en {time.time() - debut:.1f}s")

    return nom, best_mapping, best_cost, time.time() - debut, len(memo_global) + len(uniques[:3]) * REPETITIONS_VERIF