import multiprocessing as mp
import os
import random
import time
from source import instance_selector, fitness_inner

# 1 processus = 1 cœur dédié (évite que Qiskit/OpenBLAS ne saturent tous les cœurs par processus)
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

# Détection automatique de la machine :
# - MacBook M1 Pro (8 ou 10 cœurs) -> 6 îles en parallèle
# - MacBook M4 / M4 Pro (10 à 14 cœurs) -> 8 îles en parallèle
_CPU_TOTAL = os.cpu_count() or 4
nb_iles = min(8, max(2, _CPU_TOTAL - 2))

nom = f"Insulaire {nb_iles} Iles Memetique MP"
nom_groupe = "GroupeC"
taille_ile = 12             # 12 individus par île
nb_generations = 60         # Nombre total de générations d'évolution
freq_migration = 10         # Échange des champions en anneau toutes les 10 générations
elitisme = 2                # Nombre des meilleurs individus conservés par île
epsilon = 0.20              # Taux d'exploration du Bandit Manchot

# Variables locales à chaque processus worker (initialisées 1 fois par cœur)
_w_circuit = None
_w_backend = None
_w_n = 0
_w_m = 0
_w_memo = {}


def _init_worker(inst):
    """Charge l'instance une seule fois dans chaque processus worker."""
    global _w_circuit, _w_backend, _w_n, _w_m, _w_memo
    _w_backend, _w_circuit, _w_n, _w_m = instance_selector(inst)
    _w_memo = {}


def _evaluer_worker(mapping):
    """Évalue un mapping avec cache local au processus."""
    cle = tuple(mapping)
    if cle not in _w_memo:
        _w_memo[cle] = fitness_inner(mapping, _w_circuit, _w_backend)
    return _w_memo[cle]


def creer_individu(n_q, m_q):
    return random.sample(range(m_q), n_q)


def creer_individu_topologique(circ, back, n_q, m_q, bruit=False):
    """Place les qubits virtuels les plus actifs sur les qubits physiques les plus centraux (hubs)."""
    degres_virtuels = [0] * n_q
    for inst in circ.data:
        if len(inst.qubits) == 2:
            for q in inst.qubits:
                idx = circ.find_bit(q).index
                degres_virtuels[idx] += 1

    degres_physiques = [0] * m_q
    for u, v in back.coupling_map.get_edges():
        degres_physiques[u] += 1
        degres_physiques[v] += 1

    if bruit:
        degres_virtuels = [d + random.uniform(-1.5, 1.5) for d in degres_virtuels]

    ordre_virtuel = sorted(range(n_q), key=lambda i: degres_virtuels[i], reverse=True)
    ordre_physique = sorted(range(m_q), key=lambda i: degres_physiques[i], reverse=True)

    mapping = [0] * n_q
    for k in range(n_q):
        mapping[ordre_virtuel[k]] = ordre_physique[k]
    return mapping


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

    if n_q == m_q:
        bras = 0
    elif random.random() < epsilon:
        bras = random.choice([0, 1])
    else:
        bras = 0 if scores_bras[0] >= scores_bras[1] else 1

    if bras == 0:
        # Mutation interne (intensification)
        if n_q >= 2:
            i, j = random.sample(range(n_q), 2)
            mutant[i], mutant[j] = mutant[j], mutant[i]
    else:
        # Mutation externe (diversification)
        utilises = set(mutant)
        libres = [q for q in range(m_q) if q not in utilises]
        if libres:
            idx = random.randrange(n_q)
            mutant[idx] = random.choice(libres)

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

        if _w_n < _w_m:
            scores_bras[bras] += 0.1 * (recompense - scores_bras[bras])

    return courant, meilleur_cout


def _evoluer_ile_worker(args):
    """Fait évoluer une île sur un cœur dédié pendant nb_gen_bloc générations."""
    pop, sc, cfg, nb_gen_bloc, best_global, cache_partage, seed_worker = args
    random.seed(seed_worker)
    _w_memo.update(cache_partage)

    # Évaluation initiale à la génération 0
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

    zipped = sorted(zip(sc, pop), key=lambda x: x[0])
    sc = [s for s, _ in zipped]
    pop = [ind for _, ind in zipped]
    return pop, sc, cfg, dict(_w_memo)


def _polissage_final_worker(args):
    mapping, cout, max_essais, bras, cache_partage, seed_worker = args
    random.seed(seed_worker)
    _w_memo.update(cache_partage)
    best_m, best_c = recherche_locale_worker(mapping, cout, max_essais, bras)
    return best_m, best_c, dict(_w_memo)


def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num, circuit, backend
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
        backend, circuit, _, _ = instance_selector(inst)
    else:
        from __main__ import fitness, n, m, instance_num, circuit, backend

    debut = time.time()
    memo_global = {}

    # Génère dynamiquement nb_iles profils asymétriques (de l'intensification vers l'exploration)
    configs_iles = []
    for i in range(nb_iles):
        ratio = i / max(1, nb_iles - 1)
        prob_b = round(0.25 + 0.25 * ratio, 2)
        configs_iles.append({
            "prob_base": prob_b,
            "prob_actuelle": prob_b,
            "nb_eduques": 2 if ratio < 0.5 else 1,
            "max_voisins": 6 if ratio < 0.5 else 4,
            "stagnation": 0,
            "bras": [0.5, 0.5],
        })

    iles_pop = []
    for idx_ile in range(nb_iles):
        pop = [creer_individu(n, m) for _ in range(taille_ile)]
        pop[0] = creer_individu_topologique(circuit, backend, n, m, bruit=(idx_ile > 0))
        iles_pop.append(pop)

    iles_scores = [None] * nb_iles
    best_mapping = None
    best_cost = float("inf")

    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=nb_iles, initializer=_init_worker, initargs=(instance_num,)) as pool:
        nb_blocs = nb_generations // freq_migration

        for bloc in range(nb_blocs):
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

            for i, (pop_i, sc_i, cfg_i, memo_i) in enumerate(pool.map(_evoluer_ile_worker, taches)):
                iles_pop[i] = pop_i
                iles_scores[i] = sc_i
                configs_iles[i] = cfg_i
                memo_global.update(memo_i)

                if sc_i[0] < best_cost:
                    best_cost = sc_i[0]
                    best_mapping = pop_i[0][:]

            gen_courante = (bloc + 1) * freq_migration
            print(f"Génération {gen_courante} ({nb_iles} îles / {_CPU_TOTAL} cœurs) | Meilleur coût : {best_cost} ({time.time() - debut:.1f}s)")

            # Migration en anneau : le champion de l'île i-1 remplace le pire de l'île i
            migrants = [(iles_pop[i][0][:], iles_scores[i][0]) for i in range(nb_iles)]
            for i in range(nb_iles):
                source = (i - 1) % nb_iles
                iles_pop[i][-1] = migrants[source][0]
                iles_scores[i][-1] = migrants[source][1]

        # Polissage final sur le champion global
        best_mapping, best_cost, memo_fin = _polissage_final_worker(
            (best_mapping, best_cost, 25, configs_iles[0]["bras"], memo_global, random.randint(1, 10**9))
        )
        memo_global.update(memo_fin)

    duree = time.time() - debut
    return nom, best_mapping, best_cost, duree, len(memo_global)