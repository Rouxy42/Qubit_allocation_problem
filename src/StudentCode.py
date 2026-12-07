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
instance_num=2     #### Entre 1 et 9 inclue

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

# Meilleures solutions connues (README)
BEST_KNOWN = {1: 50, 2: 59, 3: 108, 4: 35, 5: 323, 6: 25, 7: 22, 8: 17, 9: 51}
nom_groupe = "GroupeC"

# --- Méthode à tester : "local_search" ou "simulated_annealing" ou "aco" ---
methode = "simulated_annealing"

print(f"=== Instance {instance_num} (n={n}, m={m}) ===")
print(f"Meilleur coût connu : {BEST_KNOWN.get(instance_num, '?')}\n")

nom, best_mapping, best_cost, duree, nb_evals = run(methode)

print(f"\n{'='*50}")
print(f"[{nom}] Instance {instance_num}")
print(f"  Coût trouvé    : {best_cost}")
print(f"  Meilleur connu : {BEST_KNOWN.get(instance_num, '?')}")
ecart = best_cost - BEST_KNOWN.get(instance_num, best_cost)
print(f"  Écart          : +{ecart}" if ecart >= 0 else f"  Écart          : {ecart} (record battu !)")
print(f"  Durée          : {duree:.2f}s")
print(f"  Évaluations    : {nb_evals}")
print(f"  Association    : {best_mapping}")

# Écriture du fichier de rendu
fichier = f"{nom_groupe}_Instance_{instance_num}.txt"
with open(fichier, "w") as f:
    f.write(" ".join(str(x) for x in best_mapping) + f" {best_cost}\n")
print(f"\nRésultat écrit dans : {fichier}")


    
