import random
import time
from source import instance_selector

# 1. Paramètres du Modèle Insulaire à 2 Îles Mémétiques Auto-Adaptatives
nom = "Insulaire 2 Iles Memetique Pro"
nom_groupe = "GroupeC"
nb_iles = 2
taille_ile = 14             # 2 x 14 = 28 individus au total (bon compromis exploration / temps)
nb_generations = 60         # Nombre de générations d'évolution
freq_migration = 10         # Échange des champions toutes les 10 générations
nb_migrants = 1             # Nombre d'individus migrés par échange
elitisme = 2                # Nombre des meilleurs individus conservés par île

# Paramètres du Bandit Manchot (epsilon-greedy)
epsilon = 0.20

# Cache global partagé entre les 2 îles (zéro appel Qiskit redondant !)
memo_fitness = {}


def evaluer(mapping):
    cle = tuple(mapping)
    if cle not in memo_fitness:
        memo_fitness[cle] = fitness(mapping)
    return memo_fitness[cle]


# ==============================================================================
# OUTILS TOPOLOGIQUES & DISTANCE (COÛT = 0 APPEL QISKIT)
# ==============================================================================
def preparer_topologie():
    """
    Extrait une seule fois au début (0 appel Qiskit) :
    1. Les paires de qubits virtuels (u, v) reliées par des portes à 2 qubits (CX) et leur poids.
    2. La matrice des distances physiques les plus courtes sur le processeur quantique.
    """
    poids_paires = {}
    for inst in circuit.data:
        if len(inst.qubits) == 2:
            u = circuit.find_bit(inst.qubits[0]).index
            v = circuit.find_bit(inst.qubits[1]).index
            if u != v:
                paire = (min(u, v), max(u, v))
                poids_paires[paire] = poids_paires.get(paire, 0) + 1

    # Liste des triplets (u, v, nb_portes_cx)
    aretes_cx = [(u, v, w) for (u, v), w in poids_paires.items()]
    dist_matrix = backend.coupling_map.distance_matrix
    return aretes_cx, dist_matrix


def score_proxy_distance(mapping, aretes_cx, dist_matrix):
    """
    Calcule en O(nb_aretes) la somme pondérée des distances physiques entre qubits virtuels
    qui doivent interagir (portes CX). Plus ce score est bas, moins Qiskit devra insérer de SWAPs.
    """
    total = 0
    for u, v, poids in aretes_cx:
        total += poids * dist_matrix[mapping[u]][mapping[v]]
    return total


def distance_hamming(ind1, ind2):
    """Compte le nombre de qubits virtuels placés sur des qubits physiques différents."""
    return sum(1 for a, b in zip(ind1, ind2) if a != b)


# ==============================================================================
# OPÉRATEURS GÉNÉTIQUES & MÉMÉTIQUES
# ==============================================================================
def creer_individu():
    return random.sample(range(m), n)


def creer_individu_topologique(bruit=False):
    """Place les qubits virtuels les plus actifs sur les qubits physiques les plus centraux (hubs)."""
    degres_virtuels = [0] * n
    for inst in circuit.data:
        if len(inst.qubits) == 2:
            for q in inst.qubits:
                idx = circuit.find_bit(q).index
                degres_virtuels[idx] += 1

    degres_physiques = [0] * m
    for u, v in backend.coupling_map.get_edges():
        degres_physiques[u] += 1
        degres_physiques[v] += 1

    if bruit:
        degres_virtuels = [d + random.uniform(-1.5, 1.5) for d in degres_virtuels]

    ordre_virtuel = sorted(range(n), key=lambda i: degres_virtuels[i], reverse=True)
    ordre_physique = sorted(range(m), key=lambda i: degres_physiques[i], reverse=True)

    mapping = [0] * n
    for k in range(n):
        mapping[ordre_virtuel[k]] = ordre_physique[k]
    return mapping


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
        # Bras 0 : Mutation interne (intensification par échange simple)
        if n >= 2:
            i, j = random.sample(range(n), 2)
            mutant[i], mutant[j] = mutant[j], mutant[i]
    else:
        # Bras 1 : Mutation externe (diversification via qubit libre, ou double swap si n == m)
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


def recherche_locale(individu, cout_actuel, max_essais, scores_bras, aretes_cx, dist_matrix):
    """
    MODIF 2 (Pré-filtrage topologique avant Qiskit) :
    Au lieu d'évaluer un voisin 100% au hasard avec Qiskit (coûteux), on génère 4 candidats
    et on ne lance Qiskit (evaluer) QUE sur celui qui rapproche le plus les portes CX
    selon la matrice des distances physiques du processeur (0 appel Qiskit pour filtrer !).
    """
    courant = individu[:]
    meilleur_cout = cout_actuel

    for _ in range(max_essais):
        # Génère 4 mouvements candidats gratuitement et garde le meilleur selon la distance physique CX
        meilleur_voisin = None
        meilleur_bras = 0
        meilleur_proxy = float("inf")

        for _ in range(4):
            cand, bras = mutation(courant, scores_bras)
            proxy = score_proxy_distance(cand, aretes_cx, dist_matrix)
            if proxy < meilleur_proxy:
                meilleur_proxy = proxy
                meilleur_voisin = cand
                meilleur_bras = bras

        # On ne paie l'appel Qiskit que pour le meilleur candidat topologique
        cout_voisin = evaluer(meilleur_voisin)

        if cout_voisin < meilleur_cout:
            courant = meilleur_voisin
            meilleur_cout = cout_voisin
            recompense = 1.0
        else:
            recompense = 0.0

        scores_bras[meilleur_bras] += 0.1 * (recompense - scores_bras[meilleur_bras])

    return courant, meilleur_cout


# ==============================================================================
# BOUCLE PRINCIPALE INSULAIRE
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

    # Pré-calcul statique des poids CX et distances physiques du processeur (0 appel Qiskit)
    aretes_cx, dist_matrix = preparer_topologie()

    # Configuration asymétrique des 2 îles :
    # Île 0 : Intensification (mutation basse 0.25, recherche locale plus poussée)
    # Île 1 : Exploration (mutation haute 0.45, recherche locale légère)
    configs_iles = [
        {"prob_base": 0.25, "prob_actuelle": 0.25, "nb_eduques": 2, "max_voisins": 6, "stagnation": 0, "bras": [0.5, 0.5]},
        {"prob_base": 0.45, "prob_actuelle": 0.45, "nb_eduques": 1, "max_voisins": 4, "stagnation": 0, "bras": [0.5, 0.5]},
    ]

    iles_pop = []
    iles_scores = []

    # Initialisation de chaque île (Génération 0)
    for idx_ile in range(nb_iles):
        pop = [creer_individu() for _ in range(taille_ile)]
        # Île 0 reçoit l'individu topologique pur ; Île 1 reçoit l'individu topologique bruité
        pop[0] = creer_individu_topologique(bruit=(idx_ile == 1))

        sc = [evaluer(ind) for ind in pop]
        pop_triee = [ind for _, ind in sorted(zip(sc, pop), key=lambda x: x[0])]
        sc_tries = sorted(sc)

        cfg = configs_iles[idx_ile]
        for i in range(cfg["nb_eduques"]):
            pop_triee[i], sc_tries[i] = recherche_locale(
                pop_triee[i], sc_tries[i], cfg["max_voisins"], cfg["bras"], aretes_cx, dist_matrix
            )

        iles_pop.append(pop_triee)
        iles_scores.append(sc_tries)

    # Meilleur individu global toutes îles confondues
    best_mapping = None
    best_cost = float("inf")
    for idx_ile in range(nb_iles):
        if iles_scores[idx_ile][0] < best_cost:
            best_cost = iles_scores[idx_ile][0]
            best_mapping = iles_pop[idx_ile][0][:]

    print(f"Génération 0 (2 îles) | Meilleur coût : {best_cost}")

    # Boucle principale d'évolution
    for gen in range(1, nb_generations + 1):
        for idx_ile in range(nb_iles):
            cfg = configs_iles[idx_ile]
            pop = iles_pop[idx_ile]
            sc = iles_scores[idx_ile]

            pop_triee = [ind for _, ind in sorted(zip(sc, pop), key=lambda x: x[0])]
            sc_tries = sorted(sc)

            # Mise à jour du record global et gestion de stagnation locale de l'île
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

            # MODIF 1 (Déduplication AVANT évaluation Qiskit) :
            # On évite de remplir la génération avec des clones déjà présents dans memo_fitness.
            # Si après 5 essais l'enfant existe déjà, on l'accepte pour ne jamais bloquer la boucle.
            enfants = []
            vus_gen = {tuple(ind) for ind in nouvelle_pop}
            nb_enfants_cibles = taille_ile - elitisme

            while len(enfants) < nb_enfants_cibles:
                enfant = None
                for _ in range(5):
                    p1 = selection_tournoi(pop, sc)
                    p2 = selection_tournoi(pop, sc)
                    cand = croisement_ox(p1, p2)
                    if random.random() < cfg["prob_actuelle"]:
                        cand, _ = mutation(cand, cfg["bras"])
                    enfant = cand
                    cle = tuple(cand)
                    if cle not in memo_fitness and cle not in vus_gen:
                        break
                vus_gen.add(tuple(enfant))
                enfants.append(enfant)

            sc_enfants = [evaluer(enf) for enf in enfants]
            enfants_tries = [enf for _, enf in sorted(zip(sc_enfants, enfants), key=lambda x: x[0])]
            sc_enfants_tries = sorted(sc_enfants)

            for i in range(len(enfants_tries)):
                if i < cfg["nb_eduques"]:
                    enf_ed, sc_ed = recherche_locale(
                        enfants_tries[i], sc_enfants_tries[i], cfg["max_voisins"], cfg["bras"], aretes_cx, dist_matrix
                    )
                    nouvelle_pop.append(enf_ed)
                    nouveaux_sc.append(sc_ed)
                else:
                    nouvelle_pop.append(enfants_tries[i])
                    nouveaux_sc.append(sc_enfants_tries[i])

            iles_pop[idx_ile] = nouvelle_pop
            iles_scores[idx_ile] = nouveaux_sc

        # --- MODIF 3 : MIGRATION PAR BASSIN (DISTANCE DE HAMMING MINIMALE) ---
        # Au lieu d'envoyer un clone ou un individu quasi-identique au champion de l'autre île,
        # on envoie le meilleur individu qui diffère sur au moins (n // 4) positions (bassin distinct).
        if gen % freq_migration == 0:
            for idx_ile in range(nb_iles):
                zipped = sorted(zip(iles_scores[idx_ile], iles_pop[idx_ile]), key=lambda x: x[0])
                iles_scores[idx_ile] = [s for s, _ in zipped]
                iles_pop[idx_ile] = [ind for _, ind in zipped]

            seuil_hamming = max(2, n // 4)

            # Cherche le meilleur migrant de l'Île 0 suffisamment éloigné du champion de l'Île 1
            migrant_0, score_0 = None, None
            for i in range(taille_ile):
                if distance_hamming(iles_pop[0][i], iles_pop[1][0]) >= seuil_hamming:
                    migrant_0 = iles_pop[0][i][:]
                    score_0 = iles_scores[0][i]
                    break

            # Cherche le meilleur migrant de l'Île 1 suffisamment éloigné du champion de l'Île 0
            migrant_1, score_1 = None, None
            for i in range(taille_ile):
                if distance_hamming(iles_pop[1][i], iles_pop[0][0]) >= seuil_hamming:
                    migrant_1 = iles_pop[1][i][:]
                    score_1 = iles_scores[1][i]
                    break

            # Remplace le pire individu ([-1]) de chaque île si un migrant d'un autre bassin existe
            if migrant_1 is not None:
                iles_pop[0][-1] = migrant_1
                iles_scores[0][-1] = score_1

            if migrant_0 is not None:
                iles_pop[1][-1] = migrant_0
                iles_scores[1][-1] = score_0

    # Polissage final sur le champion global
    best_mapping, best_cost = recherche_locale(
        best_mapping, best_cost, max_essais=20, scores_bras=configs_iles[0]["bras"],
        aretes_cx=aretes_cx, dist_matrix=dist_matrix
    )

    duree = time.time() - debut
    return nom, best_mapping, best_cost, duree, len(memo_fitness)