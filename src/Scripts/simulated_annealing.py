# Recuit simulé : recherche locale qui accepte parfois un voisin pire

import math
import random
import statistics
import time

nom = "Recuit simule"
nom_groupe = "GroupeC"

budget         = 3000   # nombre total d'évaluations Qiskit autorisées
T_finale       = 0.05   # température d'arrêt
proba_initiale = 0.80   # fraction des dégradations acceptées au départ

memo_fitness = {}

def evaluer(mapping):
    cle = tuple(mapping)
    if cle not in memo_fitness:
        memo_fitness[cle] = fitness(mapping)
    return memo_fitness[cle]

def solution_aleatoire():
    return random.sample(range(m), n)

def voisin(solution):
    """Voisin aléatoire toujours admissible : échange ou déplacement vers un qubit libre."""
    nouvelle = list(solution)
    libres = list(set(range(m)) - set(nouvelle))
    if libres and (n < 2 or random.random() < 0.5):
        nouvelle[random.randrange(n)] = random.choice(libres)
    elif n >= 2:
        i, j = random.sample(range(n), 2)
        nouvelle[i], nouvelle[j] = nouvelle[j], nouvelle[i]
    return nouvelle

def temperature_initiale(courante, c_courant, essais=30):
    """T0 telle que ~proba_initiale des dégradations soient acceptées au début."""
    degradations = []
    for _ in range(essais):
        if len(memo_fitness) >= budget:
            break
        d = evaluer(voisin(courante)) - c_courant
        if d > 0:
            degradations.append(d)
    if not degradations:
        return 1.0
    return -statistics.mean(degradations) / math.log(proba_initiale)


def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
    else:
        from __main__ import fitness, n, m, instance_num
    memo_fitness.clear()

    debut = time.time()

    courante = solution_aleatoire()
    c_courant = evaluer(courante)
    best_mapping, best_cost = list(courante), c_courant
    print(f"[{nom}] Coût initial : {best_cost}")

    # Calcul de T0 (consomme ~30 évals)
    T = temperature_initiale(courante, c_courant)
    restants = max(1, budget - len(memo_fitness))
    alpha = (T_finale / T) ** (1.0 / restants) if T > T_finale else 1.0

    while len(memo_fitness) < budget:
        candidat = voisin(courante)
        c_candidat = evaluer(candidat)
        delta = c_candidat - c_courant

        # Critère de Metropolis
        if delta <= 0 or random.random() < math.exp(-delta / max(T, 1e-9)):
            courante, c_courant = candidat, c_candidat
            if c_courant < best_cost:
                best_mapping, best_cost = list(courante), c_courant
                print(f"[{nom}] Nouveau meilleur coût : {best_cost}  "
                      f"({len(memo_fitness)} évals, T={T:.4f}, {time.time()-debut:.1f}s)")

        T = max(T * alpha, 1e-9)

    duree = time.time() - debut
    return nom, best_mapping, best_cost, duree, len(memo_fitness)
