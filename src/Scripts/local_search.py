# Recherche locale multi-départ (descente, premier améliorant)

import random
import time

nom = "Recherche locale"
nom_groupe = "GroupeC"

budget    = 3000   # nombre total d'évaluations Qiskit autorisées
patience  = 200    # essais ratés d'affilée avant de considérer qu'on est dans un optimum local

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

def descente(depart):
    """Descente depuis depart : on accepte seulement un voisin strictement meilleur."""
    courante = list(depart)
    c_courant = evaluer(courante)
    echecs = 0
    while echecs < patience and len(memo_fitness) < budget:
        candidat = voisin(courante)
        c_candidat = evaluer(candidat)
        if c_candidat < c_courant:
            courante, c_courant = candidat, c_candidat
            echecs = 0
        else:
            echecs += 1
    return courante, c_courant


def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None):
    global fitness, n, m, instance_num
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
    else:
        from __main__ import fitness, n, m, instance_num
    memo_fitness.clear()

    debut = time.time()
    best_mapping, best_cost = None, float("inf")

    while len(memo_fitness) < budget:
        depart = solution_aleatoire()
        sol, c = descente(depart)
        if c < best_cost:
            best_mapping, best_cost = list(sol), c
            print(f"[{nom}] Nouveau meilleur coût : {best_cost}  "
                  f"({len(memo_fitness)} évals, {time.time()-debut:.1f}s)")

    duree = time.time() - debut
    return nom, best_mapping, best_cost, duree, len(memo_fitness)
