# Recuit simulé : recherche locale qui accepte parfois un voisin pire

import math
import random
import statistics
import time

nom = "Recuit simule"
nom_groupe = "GroupeC"

budget         = 2000   # nombre total d'évaluations Qiskit autorisées
T_finale       = 0.05   # température d'arrêt
proba_initiale = 0.80   # fraction des dégradations acceptées au départ

ITER_FACTOR  = 20   # garde-fou dur : nb max d'itérations = ITER_FACTOR * budget
STALL_FACTOR = 10   # itérations mortes tolérées = STALL_FACTOR * budget avant arrêt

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

def temperature_initiale(courante, c_courant, essais=30, proba=None):
    """T0 telle que ~proba des dégradations soient acceptées au début."""
    p = proba if proba is not None else proba_initiale
    degradations = []
    for _ in range(essais):
        if len(memo_fitness) >= budget:
            break
        d = evaluer(voisin(courante)) - c_courant
        if d > 0:
            degradations.append(d)
    if not degradations:
        return 1.0
    return -statistics.mean(degradations) / math.log(p)


def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None,
         bud=None, t_fin=None, p_init=None, graine=None, verbose=True):
    global fitness, n, m, instance_num
    if func_fitness is not None:
        instance_num, fitness, n, m = inst, func_fitness, nb_q, nb_phys
    else:
        from __main__ import fitness, n, m, instance_num
    memo_fitness.clear()

    # Paramètres : priorité aux arguments, sinon valeurs globales
    _budget  = bud   if bud   is not None else budget
    _T_fin   = t_fin if t_fin is not None else T_finale
    _p_init  = p_init if p_init is not None else proba_initiale

    if graine is not None:
        random.seed(graine)

    debut = time.time()

    courante = solution_aleatoire()
    c_courant = evaluer(courante)
    best_mapping, best_cost = list(courante), c_courant
    if verbose:
        print(f"[{nom}] Coût initial : {best_cost}")

    T0 = temperature_initiale(courante, c_courant, proba=_p_init)
    T = T0
    # Le refroidissement doit être indexé sur les itérations réelles, pas sur le nombre
    # d'états inédits : sinon T s'effondre avant d'avoir consommé le budget et la chaîne
    # se fige en revisitant toujours le même voisinage (cache qui plafonne -> boucle infinie).
    nb_iter_max = ITER_FACTOR * _budget
    stall_max = STALL_FACTOR * _budget
    progress_every = max(1, nb_iter_max // 10)
    alpha = (_T_fin / T0) ** (1.0 / nb_iter_max) if T0 > _T_fin else 1.0

    stall = 0  # itérations consécutives sans nouvel état découvert
    for step in range(nb_iter_max):
        if len(memo_fitness) >= _budget:
            break

        avant = len(memo_fitness)
        candidat = voisin(courante)
        c_candidat = evaluer(candidat)
        delta = c_candidat - c_courant

        if delta <= 0 or random.random() < math.exp(-delta / max(T, 1e-9)):
            courante, c_courant = candidat, c_candidat
            if c_courant < best_cost:
                best_mapping, best_cost = list(courante), c_courant
                if verbose:
                    print(f"[{nom}] Nouveau meilleur coût : {best_cost}  "
                          f"({len(memo_fitness)} évals, T={T:.4f}, {time.time()-debut:.1f}s)")

        T = max(T * alpha, 1e-9)

        # Anti-gel : si le cache n'avance plus, la chaîne tourne dans un voisinage épuisé.
        if len(memo_fitness) == avant:
            stall += 1
            if stall >= stall_max:
                if verbose:
                    print(f"[{nom}] Arrêt sur stagnation : {len(memo_fitness)}/{_budget} évals, "
                          f"T={T:.6f}, {time.time()-debut:.1f}s")
                break
        else:
            stall = 0

        if verbose and (step + 1) % progress_every == 0:
            print(f"[{nom}] iter {step + 1}/{nb_iter_max} | évals {len(memo_fitness)}/{_budget} | "
                  f"T={T:.6f} | {time.time()-debut:.1f}s", flush=True)

    duree = time.time() - debut
    return nom, best_mapping, best_cost, duree, len(memo_fitness)
