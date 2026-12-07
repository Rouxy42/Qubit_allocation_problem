# -*- coding: utf-8 -*-
"""
Created on Tue Nov 14 11:08:40 2023

@author: Jérôme
"""

from source import instance_selector, fitness_inner

##-------------------------------------------------------
##     Definition de la fonction objetif à minimiser
##-------------------------------------------------------
def fitness(mapping):
    return fitness_inner(mapping, circuit, backend)

##-------------------------------------------------------
##     Pour choisir une instance: 
##     Modifier instance_num ET RIEN D'AUTRE   
##     La fonction instance_selector revoie n et m
##     ainsi que "backend" et "circuit" qui sont 
##     utiliser dans la fonction objectif (voir fitness) 
##-------------------------------------------------------
instance_num=3     #### Entre 1 et 9 inclue

backend,circuit,n,m = instance_selector(instance_num)

##-------------------------------------------------------
##     A vous de jouer !  
##-------------------------------------------------------

###### Votre code ici

###### A faire : un algorithme d'optimisation qui minimise la fonction fitness,
###### Cette fonction qui accepte en entrée :
###### une liste de n parmi m (n<=m) entiers deux à deux distincts
###### N'oubliez pas d'écrire la solution dans Groupe[numero_du_groupe]_Instance_[instance_num].txt

###### /!\ Attention /!\
###### Il est possible que la ligne 122 de code source.py : qasmfile=f".\Instances\{l.rstrip()}.qasm"
###### crée un problème à l'execution si le chemin n'est pas le bon,
###### en particulier sous Linux. Essayer de la remplacer par
###### qasmfile=f"./Instances/{l.rstrip()}.qasm". Cela devrait résoudre le problème.

from Scripts import *
import Scripts

import inspect
import os
import signal
import time


# -------------------------------------------------------
#     Sauvegarde paramétrable de la meilleure solution
# -------------------------------------------------------
def _formater_cout(cout):
    """Formate un coût sans décimale inutile."""
    valeur = float(cout)
    return str(int(valeur)) if valeur.is_integer() else str(valeur)


def _lire_solution_existante(chemin, nb_qubits):
    """Relit (mapping, coût) d'un fichier de sortie existant."""
    if not os.path.exists(chemin):
        return None, float("inf")
    with open(chemin, "r", encoding="utf-8") as fichier:
        jetons = fichier.read().strip().split()
    if len(jetons) != nb_qubits + 1:
        return None, float("inf")
    try:
        mapping = [int(x) for x in jetons[:-1]]
        cout = float(jetons[-1])
    except ValueError:
        return None, float("inf")
    return mapping, cout


def _ecrire_solution(chemin, mapping, cout):
    """Écrit une ligne ``<mapping> <coût>`` de façon atomique."""
    contenu = " ".join(str(x) for x in mapping) + f" {_formater_cout(cout)}\n"
    temporaire = chemin + ".tmp"
    with open(temporaire, "w", encoding="utf-8") as fichier:
        fichier.write(contenu)
    os.replace(temporaire, chemin)


def _handler_temps_max(signum, frame):
    raise TimeoutError("temps maximum par exécution atteint")


def run_et_sauvegarde(nb_runs=3, temps_max=300, algo="gg",
                      instance=None, dossier_output="output", verbose=True):
    
    global backend, circuit, n, m, instance_num

    if instance is not None and instance != instance_num:
        instance_num = instance
        backend, circuit, n, m = instance_selector(instance_num)
    numero = instance_num

    if not os.path.isabs(dossier_output):
        dossier_output = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), dossier_output
        )
    os.makedirs(dossier_output, exist_ok=True)
    chemin = os.path.join(dossier_output, f"Groupe3_Challenge_{numero}.txt")

    meilleur_mapping, meilleur_cout = _lire_solution_existante(chemin, n)

    if algo == "gg":
        fonction_main = gg
    else:
        fonction_main = getattr(Scripts, algo).main
    with_args = len(inspect.signature(fonction_main).parameters) >= 4

    alarme_disponible = (
        temps_max is not None
        and temps_max > 0
        and hasattr(signal, "setitimer")
        and hasattr(signal, "SIGALRM")
    )
    ancien_handler = (
        signal.getsignal(signal.SIGALRM) if alarme_disponible else None
    )

    try:
        for run in range(1, nb_runs + 1):
            debut = time.perf_counter()
            statut = "terminé"
            try:
                if alarme_disponible:
                    signal.signal(signal.SIGALRM, _handler_temps_max)
                    signal.setitimer(signal.ITIMER_REAL, float(temps_max))
                if with_args:
                    _, mapping, cout, duree, _ = fonction_main(
                        numero, fitness, n, m
                    )
                else:
                    _, mapping, cout, duree, _ = fonction_main()
            except TimeoutError:
                statut = f"temps max atteint ({temps_max:g}s)"
                mapping = None
                cout = None
                duree = time.perf_counter() - debut
            finally:
                if alarme_disponible:
                    signal.setitimer(signal.ITIMER_REAL, 0)

            if mapping is None or cout is None:
                if verbose:
                    print(f"[run {run}/{nb_runs}] {statut} — pas de solution")
                continue

            cout = float(cout)
            if verbose:
                print(
                    f"[run {run}/{nb_runs}] {statut} en {duree:.1f}s — "
                    f"coût {_formater_cout(cout)}"
                )

            if cout < meilleur_cout:
                meilleur_cout = cout
                meilleur_mapping = [int(x) for x in mapping]
                _ecrire_solution(chemin, meilleur_mapping, meilleur_cout)
                if verbose:
                    print(f"    meilleur record sauvegardé : {chemin}")
    finally:
        if alarme_disponible:
            signal.signal(signal.SIGALRM, ancien_handler)

    if meilleur_mapping is None:
        if verbose:
            print(f"Aucune solution enregistrée pour l'instance {numero}.")
        return None, float("inf"), chemin

    if verbose:
        print(
            f"Meilleure solution instance {numero} : "
            f"coût {_formater_cout(meilleur_cout)} — fichier {chemin}"
        )
        print("  " + " ".join(str(x) for x in meilleur_mapping))
    return meilleur_mapping, meilleur_cout, chemin


# ==============================================================================
#     gg : algorithme insulaire Mix VNS-Tabou (copie de Scripts/insulaire_mix.py)
# ==============================================================================
import multiprocessing as mp
import random
from collections import deque

from qiskit.transpiler import Layout
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager

os.environ["OMP_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

# Auto-adaptation CPU : M1 Pro (8-10 cœurs) -> 4 à 6 îles | M4 (10-14 cœurs) -> 6 à 8 îles
_CPU = os.cpu_count() or 4
nb_iles = min(8, max(4, _CPU - 2))

nom = f"Insulaire {nb_iles} Iles Mix VNS-Tabou"
nom_groupe = "GroupeC"
taille_ile = 12
nb_generations = 40          # 40 générations suffisent grâce au démarrage glouton L1->L3
freq_migration = 10
elitisme = 2
epsilon = 0.20
budget_vns_finaliste = 35
tenure_tabou = 7

# Variables worker initialisées une fois par processus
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
    reg = _w_circuit.qregs[0]
    layout = Layout({reg[i]: mapping[i] for i in range(len(mapping))})
    pm = generate_preset_pass_manager(1, _w_backend, initial_layout=layout)
    pm.layout.remove(1)
    pm.layout.remove(1)
    return pm.run(_w_circuit).depth()


# ==============================================================================
# 1. ANALYSE DU GRAPHE & DELTAS MARGINAUX O(n) (0 APPEL QISKIT)
# ==============================================================================
def analyser_graphes(circ, back, n_q, m_q):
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
# 2. INITIALISATION TOPOLOGIQUE + GLOUTON MULTI-RACINES
# ==============================================================================
def encastrement_glouton(st, racine_p, strategie="bfs"):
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
            choix = racine_p if rang == 0 else meilleur_libre([(u, adj_v[v][u]) for u in adj_v[v] if u in mapping])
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
                choix = max(libres_adj, key=lambda q: len(adj_p[q])) if libres_adj else meilleur_libre([(w, adj_v[u][w]) for w in adj_v[u] if w in mapping])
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


def generer_pool_glouton(st):
    racines = sorted(range(st["m"]), key=lambda p: -len(st["adj_p"][p]))
    pool, vus = [], set()
    for strat in ("bfs", "criticite"):
        for r in racines:
            cand = encastrement_glouton(st, r, strategie=strat)
            if tuple(cand) not in vus:
                vus.add(tuple(cand))
                pool.append(cand)
    return pool


# ==============================================================================
# 3. OPÉRATEURS DE TON INSULAIRE + MUTATION STRUCTURELLE GUIDÉE
# ==============================================================================
def croisement_ox(parent1, parent2, n_q, m_q):
    if n_q < 2:
        return parent1[:]
    a, b = sorted(random.sample(range(n_q + 1), 2))
    enfant = [None] * n_q
    enfant[a:b] = parent1[a:b]
    deja_presents = set(parent1[a:b])
    idx = 0
    for gene in parent2:
        if gene not in deja_presents:
            while idx < n_q and enfant[idx] is not None:
                idx += 1
            if idx < n_q:
                enfant[idx] = gene
                deja_presents.add(gene)
    if None in enfant:
        libres = [q for q in range(m_q) if q not in deja_presents]
        random.shuffle(libres)
        for i in range(n_q):
            if enfant[i] is None:
                enfant[i] = libres.pop()
    return enfant


def mutation_hybride(individu, scores_bras, st):
    n_q, m_q = st["n"], st["m"]
    mutant = individu[:]

    # 1) Mutation structurelle guidée par delta topologique (arme de ton pote)
    if n_q >= 2 and random.random() < 0.65:
        occ = {mutant[k]: k for k in range(n_q)}
        i = random.choice(st["ordre_v"][:max(1, n_q // 3)])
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
            return mutant, 0

    # 2) Sinon ton Bandit Manchot (epsilon-greedy) d'origine
    if n_q == m_q:
        bras = 0
    elif random.random() < epsilon:
        bras = random.choice([0, 1])
    else:
        bras = 0 if scores_bras[0] >= scores_bras[1] else 1

    if bras == 0 and n_q >= 2:
        i, j = random.sample(range(n_q), 2)
        mutant[i], mutant[j] = mutant[j], mutant[i]
    else:
        utilises = set(mutant)
        libres = [q for q in range(m_q) if q not in utilises]
        if libres:
            mutant[random.randrange(n_q)] = random.choice(libres)
        elif n_q >= 4:
            for _ in range(2):
                i, j = random.sample(range(n_q), 2)
                mutant[i], mutant[j] = mutant[j], mutant[i]
    return mutant, bras


def recherche_locale_worker(individu, cout_actuel, max_essais, scores_bras, st):
    courant = individu[:]
    meilleur_cout = cout_actuel
    for _ in range(max_essais):
        voisin, bras = mutation_hybride(courant, scores_bras, st)
        cout_voisin = _evaluer_worker(voisin)
        if cout_voisin < meilleur_cout:
            courant, meilleur_cout = voisin, cout_voisin
            recompense = 1.0
        else:
            recompense = 0.0
        if _w_n < _w_m:
            scores_bras[bras] += 0.1 * (recompense - scores_bras[bras])
    return courant, meilleur_cout


def _evoluer_ile_worker(args):
    pop, sc, cfg, st, nb_gen_bloc, best_global, cache_partage, seed_worker = args
    random.seed(seed_worker)
    _w_memo.update(cache_partage)

    if sc is None:
        sc = [_evaluer_worker(ind) for ind in pop]
        zipped = sorted(zip(sc, pop), key=lambda x: x[0])
        sc, pop = [s for s, _ in zipped], [ind for _, ind in zipped]
        for i in range(cfg["nb_eduques"]):
            pop[i], sc[i] = recherche_locale_worker(pop[i], sc[i], cfg["max_voisins"], cfg["bras"], st)

    for _ in range(nb_gen_bloc):
        zipped = sorted(zip(sc, pop), key=lambda x: x[0])
        sc_tries, pop_triee = [s for s, _ in zipped], [ind for _, ind in zipped]

        if sc_tries[0] < best_global:
            best_global = sc_tries[0]
            cfg["stagnation"] = 0
            cfg["prob_actuelle"] = cfg["prob_base"]
        else:
            cfg["stagnation"] += 1
            if cfg["stagnation"] == 6:
                cfg["prob_actuelle"] = min(0.75, cfg["prob_base"] + 0.20)
            elif cfg["stagnation"] >= 11:
                cfg["prob_actuelle"] = cfg["prob_base"]
                cfg["stagnation"] = 0

        nouvelle_pop = [ind[:] for ind in pop_triee[:elitisme]]
        nouveaux_sc = sc_tries[:elitisme]

        enfants = []
        while len(enfants) < (taille_ile - elitisme):
            p1 = pop[min(random.sample(range(len(pop)), 3), key=lambda i: sc[i])][:]
            p2 = pop[min(random.sample(range(len(pop)), 3), key=lambda i: sc[i])][:]
            enfant = croisement_ox(p1, p2, _w_n, _w_m)
            if random.random() < cfg["prob_actuelle"]:
                enfant, _ = mutation_hybride(enfant, cfg["bras"], st)
            enfants.append(enfant)

        sc_enfants = [_evaluer_worker(enf) for enf in enfants]
        zip_enf = sorted(zip(sc_enfants, enfants), key=lambda x: x[0])

        for i, (sc_e, enf_e) in enumerate(zip_enf):
            if i < cfg["nb_eduques"]:
                enf_ed, sc_ed = recherche_locale_worker(enf_e, sc_e, cfg["max_voisins"], cfg["bras"], st)
                nouvelle_pop.append(enf_ed)
                nouveaux_sc.append(sc_ed)
            else:
                nouvelle_pop.append(enf_e)
                nouveaux_sc.append(sc_e)

        pop, sc = nouvelle_pop, nouveaux_sc

    zipped = sorted(zip(sc, pop), key=lambda x: x[0])
    return [ind for _, ind in zipped], [s for s, _ in zipped], cfg, dict(_w_memo)


# ==============================================================================
# 4. VNS + TABOU EN PARALLÈLE SUR LES MEILLEURS BASSINS (ARME DE TON POTE)
# ==============================================================================
def _voisins_tabou(s, st):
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


def _vns_tabou_worker(args):
    depart, cout_dep, st, budget, cache, seed = args
    random.seed(seed)
    _w_memo.update(cache)

    meilleur, c_meilleur = list(depart), cout_dep
    courant, c_courant = list(depart), cout_dep
    tabou = deque(maxlen=tenure_tabou)
    evals_init = len(_w_memo)
    k = 1

    while (len(_w_memo) - evals_init) < budget:
        # Secousse VNS
        cand = list(courant)
        occ = {cand[i]: i for i in range(_w_n)}
        libres = [p for p in range(_w_m) if p not in occ]
        if k == 1:
            ar = [(u, v) for u, v in st["aretes_p"] if u in occ and v in occ]
            if ar:
                u, v = random.choice(ar)
                cand[occ[u]], cand[occ[v]] = cand[occ[v]], cand[occ[u]]
        elif k == 2 and libres:
            cand[random.randrange(_w_n)] = random.choice(libres)
        else:
            for _ in range(2):
                i, j = random.sample(range(_w_n), 2)
                cand[i], cand[j] = cand[j], cand[i]

        c_cand = _evaluer_worker(cand)
        if (len(_w_memo) - evals_init) >= budget:
            if c_cand < c_meilleur:
                meilleur, c_meilleur = cand, c_cand
            break

        # Descente Tabou First-Improvement
        loc, c_loc = list(cand), c_cand
        for _ in range(12):
            if (len(_w_memo) - evals_init) >= budget:
                break
            voisins = _voisins_tabou(loc, st)
            if not voisins:
                break
            best_d_non_tabu = voisins[0][0]
            choisi = None
            for delta, v_ind, cle in voisins[:8]:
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


# ==============================================================================
# 5. ORCHESTRATEUR PRINCIPAL : gg
# ==============================================================================
def gg(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num, circuit, backend
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
        backend, circuit, _, _ = instance_selector(inst)
    else:
        from __main__ import fitness, n, m, instance_num, circuit, backend

    debut = time.time()
    memo_global = {}
    st = analyser_graphes(circuit, backend, n, m)
    pool_brut = generer_pool_glouton(st)

    configs_iles = []
    for i in range(nb_iles):
        ratio = i / max(1, nb_iles - 1)
        prob_b = round(0.25 + 0.25 * ratio, 2)
        configs_iles.append({
            "prob_base": prob_b,
            "prob_actuelle": prob_b,
            "nb_eduques": 2 if ratio < 0.5 else 1,
            "max_voisins": 5 if ratio < 0.5 else 3,
            "stagnation": 0,
            "bras": [0.5, 0.5],
        })

    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=nb_iles, initializer=_init_worker, initargs=(instance_num,)) as pool:
        # 1. Pré-tri ultra-rapide Proxy L1 en parallèle -> évaluation L3 des 10 meilleurs
        scores_l1 = pool.map(_proxy_l1_worker, pool_brut)
        pool_trie = [c for _, c in sorted(zip(scores_l1, pool_brut), key=lambda x: x[0])]
        elites_l3 = []
        for cand in pool_trie:
            if all(_hamming(cand, e) >= 2 for e in elites_l3):
                elites_l3.append(cand)
            if len(elites_l3) >= 10:
                break

        couts_l3 = pool.map(_evaluer_worker, elites_l3)
        for c, val in zip(elites_l3, couts_l3):
            memo_global[tuple(c)] = val
        elites_l3 = [c for _, c in sorted(zip(couts_l3, elites_l3), key=lambda x: x[0])]

        best_mapping = list(elites_l3[0])
        best_cost = memo_global[tuple(best_mapping)]
        print(f"Pool Glouton L1->L3 | Départ : {best_cost} ({time.time() - debut:.1f}s)")

        # 2. Répartition des élites gloutons sur les îles + évolution parallèle
        iles_pop = []
        for idx_ile in range(nb_iles):
            pop = [random.sample(range(m), n) for _ in range(taille_ile)]
            pop[0] = list(elites_l3[0])
            if len(elites_l3) > 1:
                pop[1] = list(elites_l3[1 + (idx_ile % (len(elites_l3) - 1))])
            iles_pop.append(pop)

        iles_scores = [None] * nb_iles
        for bloc in range(nb_generations // freq_migration):
            taches = [
                (
                    iles_pop[i],
                    iles_scores[i],
                    configs_iles[i],
                    st,
                    freq_migration,
                    best_cost,
                    memo_global,
                    random.randint(1, 10**9),
                )
                for i in range(nb_iles)
            ]
            for i, (pop_i, sc_i, cfg_i, memo_i) in enumerate(pool.map(_evoluer_ile_worker, taches)):
                iles_pop[i], iles_scores[i], configs_iles[i] = pop_i, sc_i, cfg_i
                memo_global.update(memo_i)
                if sc_i[0] < best_cost:
                    best_cost, best_mapping = sc_i[0], list(pop_i[0])

            migrants = [(iles_pop[i][0][:], iles_scores[i][0]) for i in range(nb_iles)]
            for i in range(nb_iles):
                iles_pop[i][-1], iles_scores[i][-1] = migrants[(i - 1) % nb_iles]

            print(f"Génération {(bloc + 1) * freq_migration} ({nb_iles} îles) | Meilleur coût : {best_cost} ({time.time() - debut:.1f}s)")

        # 3. Tournoi final VNS + Tabou en parallèle sur les nb_iles meilleurs bassins distincts
        tous = [(best_cost, list(best_mapping))]
        for i in range(nb_iles):
            tous.extend(zip(iles_scores[i], iles_pop[i]))
        tous.sort(key=lambda x: x[0])

        finalistes = []
        for c_val, ind in tous:
            if all(_hamming(ind, f_ind) >= max(2, n // 4) for _, f_ind in finalistes):
                finalistes.append((c_val, list(ind)))
            if len(finalistes) >= nb_iles:
                break

        taches_vns = [
            (ind, c_val, st, budget_vns_finaliste, memo_global, random.randint(1, 10**9))
            for c_val, ind in finalistes
        ]
        for ind_vns, c_vns, memo_vns in pool.map(_vns_tabou_worker, taches_vns):
            memo_global.update(memo_vns)
            if c_vns < best_cost:
                best_cost, best_mapping = c_vns, list(ind_vns)

        print(f"VNS Tabou final ({len(finalistes)} bassins) | Final : {best_cost} ({time.time() - debut:.1f}s)")

    return nom, best_mapping, best_cost, time.time() - debut, len(memo_global)


# -------------------------------------------------------
#     Paramètres de préparation au challenge
# -------------------------------------------------------
ALGO = "gg"
NB_RUNS = 3              # Nombre d'exécutions indépendantes par instance
TEMPS_MAX = 300          # Temps maximum en secondes par exécution (None = illimité)
DOSSIER_OUTPUT = "output"


if __name__ == "__main__":
    run_et_sauvegarde(
        nb_runs=NB_RUNS,
        temps_max=TEMPS_MAX,
        algo=ALGO,
        dossier_output=DOSSIER_OUTPUT,
    )


    
