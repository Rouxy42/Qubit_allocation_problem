# GA hybride pour le Qubit Allocation Problem — Bilan et version actuelle

**Fichier d'implémentation :** [`src/Scripts/genetique_hybride_v1.py`](src/Scripts/genetique_hybride_v1.py:1)
**Référence de comparaison :** [`src/Scripts/genetique.py`](src/Scripts/genetique.py:1) (GA simple)

---

## 1. Synthèse des versions

| Version | Approche testée | Verdict mesuré |
|---|---|---|
| v1 | GA + surrogate k-NN + warm-start + mémétique | Stagnation précoce |
| v2 | Surrogate et warm-start retirés, recuit + redémarrage | Redémarrages stériles |
| v3 | + init gloutonne, voisinage élargi, tabou de mouvements | Toujours < GA simple |
| v4 | Seeding par recuit simulé topologique | **Proxy invalidé** : corrélation Spearman de +0,08 à +0,31 seulement |
| v5 | GA de référence + tabou de mappings | **Régression** : neutralise le cache (2784 évals pour 2785 attendues) |
| v6 | GA + recuit sur enfants + LS finale + arrêt | **Bug** : le meilleur trouvé n'était jamais réinjecté dans la population |
| v7 | Îlots + VNS (plateaux + tabou) + budget en évals | Gain sur l'instance 3, parité ailleurs |
| v8 à v8.2 | Redémarrage d'îlot : plafond absolu, puis fenêtre glissante, puis sans aléatoire | Cycle infernal, puis diversification perdue |
| **v9** | **Initialisation gloutonne + Îlots + VNS + Intensification** | **Gain net sur 3 instances** |

**Leçon centrale** : pendant huit versions, l'effort a porté sur le **moteur de recherche**
(recuit, VNS, tabou, îlots, redémarrages). Le gain réel venait d'ailleurs — de la
**connaissance de la structure du problème**.

---

## 2. La découverte qui a tout changé

Les fichiers `.qasm` décrivent des circuits dont la structure est décisive :

| Instance | Structure réelle |
|---|---|
| 1 | **hub** : `q[11]` a un degré de 11 sur 11 |
| 4 | **étoile** : `h q[0]` puis `cx q[0],q[k]` pour k = 1..18 |
| 7 | **chaîne** : `cx q[19],q[18]` … `cx q[1],q[0]` |
| 9 | **chaîne** de 25 qubits, même motif |

Sur ces circuits, le problème n'est pas une recherche aveugle dans `10^13` permutations, mais un
**encastrement de graphe** : placer les qubits virtuels les plus connectés sur les qubits
physiques les mieux connectés, en respectant les adjacences.

**Mesure de l'encastrement seul, sans aucune itération de GA :**

| Instance | Glouton seul | Référence README |
|---|---|---|
| 1 | **47** | 50 |
| 7 | **22** | 22 (exacte) |
| 9 | **48** | 51 |

Pour un coût de **~6 évaluations Qiskit**, contre 2785 pour `genetique.py`.

---

## 3. La version actuelle (v9)

### Pipeline

```mermaid
flowchart TD
    A[Lecture circuit et backend] --> B[Enumerer 12 encastrements gloutons]
    B --> C[Selectionner les 3 meilleurs]
    C --> D[Injecter en rotation dans 4 ilots]
    D --> E[Evolution en ilots + migration]
    E --> F[VNS en rotation avec plateaux et tabou]
    F --> G[LS sur les 3 champions d ilots]
    G --> H[LS finale sur le meilleur]
```

### Résultats mesurés (graine 42, budget 2400)

| Instance | n | m | Coût initial | Coût final | Référence | Verdict |
|---|---|---|---|---|---|---|
| 1 | 12 | 16 | 41 | **32** | 50 | **−36 %** |
| 7 | 20 | 27 | **22** | **22** | 22 | **OPTIMAL dès l'init** |
| 9 | 25 | 27 | 51 | **40** | 51 | **−22 %** |

### Les quatre étages

**Étage 1 — Initialisation gloutonne (`generer_gloutons`)**

Parcours en largeur du graphe virtuel : le qubit virtuel le plus connecté est ancré sur un qubit
physique choisi, puis chaque voisin virtuel non placé prend le voisin physique libre le mieux
connecté.

Point critique : **il faut énumérer un pool de 12 racines physiques, puis sélectionner les 3
meilleures par évaluation réelle** (~12 évaluations, soit 0,5 % du budget). Se limiter aux 3
premières racines était insuffisant : sur l'instance 7, les coûts des 6 premières valent
`[28, 66, 61, 46, 22, 38]` — l'optimum est à la 5e.

Le meilleur glouton est **protégé comme invariant hors population** : sur l'instance 7 il vaut
l'optimum 22, et les croisements OX l'auraient dégradé dès la première génération.

**Étage 2 — Îlots**

4 sous-populations de 12 individus évoluant isolément, avec migration des 2 meilleurs toutes les
15 générations. Corrige l'effondrement de diversité observé en v6 (58 % de doublons exacts).

Chaque îlot reçoit les gloutons en rotation (l'îlot `k` prend les gloutons `k`, `k+1`, `k+2`),
donc chaque îlot démarre sur une racine physique différente.

**Étage 3 — VNS en rotation**

Voisinages de taille croissante : 1-swap → 2-swaps → échange externe → 3-cycle. Acceptation des
**mouvements à coût égal** (indispensable pour traverser les plateaux) couplée à un **tabou
anti-cycle** (sans lui, accepter les égalités produit des oscillations infinies).

Rotation : 2 îlots sur 4 éduquent par génération, 1 enfant chacun, marches de 20 évaluations.
Dépense : `40 (GA) + 2 × 1 × 20 = 80 évals/génération`.

**Étage 4 — Intensification sur l'élite**

Les îlots ayant évolué isolément, leurs champions représentent potentiellement des **bassins
distincts**. On intensifie les 3 champions distincts (80 évals chacun), puis on fait une seconde
passe sur le meilleur des trois (160 évals).

Justification mesurée : la LS finale améliore encore le coût **après** 2400 évaluations d'évolution.
La topologie est un **plateau à trous fins** — l'exploration large est peu rentable,
l'intensification locale l'est beaucoup.

### Budget

| Poste | Évals | Part |
|---|---|---|
| Exploration (GA + VNS) | 2000 | 83 % |
| dont plafond redémarrages | *400* | *20 % de l'exploration* |
| LS sur les 3 champions d'îlots | 240 | 10 % |
| LS finale | 160 | 7 % |
| **Total** | **2400** | 100 % |

### Paramètres

```python
# Initialisation gloutonne
nb_gloutons_par_ilot = 3          # sur taille_ilot = 12
proteger_meilleur_glouton = True

# Îlots
nb_ilots = 4
taille_ilot = 12
migration_intervalle = 15
nb_migrants = 2
elitisme = 2

# VNS
niveaux_vns = 4
budget_vns = 20
horizon_tabou = 12
nb_eduques = 2                    # îlots éduquant par génération (rotation)
enfants_eduques = 1

# Redémarrage d'îlot
patience_ilot = 12
elitisme_redemarrage = 2
immigrants_aleatoires = 2
fenetre_rearmement = 30
max_redemarrages_fenetre = 2
budget_redemarrages = 400

# Budget
max_evals = 2400
budget_exploration = 2000
budget_reserve = 400
budget_ls_champion = 80
budget_ls_finale = 160
```

---

## 4. Choix de conception et alternatives écartées

| Choix retenu | Alternative écartée | Raison |
|---|---|---|
| Glouton en **initialisation** | Glouton remplaçant le GA | Le glouton échoue sur les circuits denses (4, 2, 3, 6, 8) ; le GA reste nécessaire |
| Pool de **12 racines évaluées** | 3 premières racines seulement | L'optimum de l'instance 7 est à la 5e racine |
| **3 gloutons** sur 12 par îlot | 6 gloutons | Étouffe la diversité sur les instances où le glouton est mauvais |
| Glouton **protégé hors population** | Simple injection initiale | OX dégrade l'optimum dès la 1re génération |
| **Budget uniforme 2400** | Budget adaptatif selon la structure | Préserve la comparabilité entre instances |
| **Plateaux acceptés + tabou** | Descente stricte | La topologie est un plateau à trous fins : la descente stricte s'arrête sur les plateaux |
| **Intensification sur 3 champions** | Champion global unique | Les îlots représentent des bassins distincts ; le finaliste 2 (37) remontait à 35 |
| **Immigrants aléatoires (2)** | 0 (v8.2) ou 4-5 (v8.1) | 4-5 détruisent le bassin (cycle) ; 0 ne change jamais de bassin |
| Budget en **évaluations Qiskit** | Budget en générations | Les durées varient d'un facteur ~3 selon les instances ; les évals sont la vraie ressource |

---

## 5. Limites connues

**Le glouton est structurellement inadapté aux étoiles non encastrables.** Sur l'instance 4,
`q[0]` a 18 voisins mais aucun qubit physique du `Fake20QV1` n'en a plus de 4 : le BFS place le
hub au mieux, puis 14 feuilles tombent arbitrairement (51 au lieu de 35).

**Les circuits denses bruités** (2, 3, 6, 8) restent difficiles : l'ordre temporel des portes
domine, aucune heuristique de degré ne suffit.

**Le coût par évaluation dépend du volume de portes, pas de `n` et `m`** : 0,096 s/appel sur
l'instance 2 (791 lignes) contre 0,036 s sur l'instance 3 (82 lignes). À budget égal, un run sur
l'instance 2 prend ~230 s contre ~85 s sur l'instance 3.

**Bugs latents corrigés en cours de route** (à ne pas réintroduire) :
- `migrer()` indexait sur `taille_ilot` alors qu'un îlot peut être tronqué par le budget
  (`IndexError`) ;
- le tuple `meilleur_glouton` est `(coût, mapping)` — l'ordre de dépaquetage est significatif ;
- le record trouvé par la recherche locale doit être **réinjecté** dans la population, pas seulement
  stocké dans `best_cost`.

---

## 6. Pistes ouvertes

Voir [`BACKLOG.md`](BACKLOG.md:1). Les plus prometteuses :

1. **Détection de structure** au démarrage pour adapter l'effort (hub/chaîne → glouton quasi
   optimal ; dense → GA).
2. **Pool de racines plus large** pour les instances encore mal servies.
3. **Encastrement spécifique aux étoiles** : placement du hub sur le qubit de degré maximal, puis
   répartition des feuilles minimisant la distance de couplage.
4. **Mesure de variance** : 5 runs minimum par couple (algo, instance) avant toute conclusion.
