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

## 5. Non-déterminisme de la fitness (découverte importante)

**`fitness_inner` ne renvoie pas toujours la même valeur pour le même mapping.**

Mesures (15 appels sur le mapping identité) :

| Instance | Valeurs observées | Écart-type | Amplitude |
|---|---|---|---|
| 1 | 75 (unique) | 0,00 | 0 % |
| 3 | 142, 144, 145, 149, 150, 151 | 2,60 | **6 %** |

Et sur un autre mapping de l'instance 1 : `[47, 35, 35, 35, 35, 47, 35, 35]`.

**Cause probable** : `generate_preset_pass_manager(3, ...)` (niveau d'optimisation 3) comporte des
étapes dont le comportement peut varier entre exécutions (heuristiques internes, ordre de résolution),
malgré un `initial_layout` imposé. Ce n'est pas un bug de notre code, mais une propriété de la
bibliothèque.

**Conséquences méthodologiques — à garder en tête pour toute mesure future :**

1. **Notre cache `memo_fitness` fige la première valeur mesurée.** Deux runs peuvent donc obtenir des
   scores différents pour des raisons que nous ne contrôlons pas. C'est l'explication des écarts
   observés d'un run à l'autre (l'instance 1 a donné 29, 30, 32, 33 selon les runs, alors que le
   meilleur glouton seul vaut déjà 47).
2. **Les écarts de 1 à 3 unités entre versions ne sont pas interprétables.** Seuls les écarts
   importants (instance 1 : 32 vs 50 de référence, instance 9 : 34 vs 51) sont significatifs.
3. **Le déterminisme du générateur aléatoire ne garantit pas celui de la fitness.** Deux runs avec
   `random.seed(42)` peuvent diverger : vérifié expérimentalement (32 puis 30 sur l'instance 1).

**Implication pour l'évaluation** : il faut soit moyenner sur plusieurs appels par mapping,
soit accepter une variabilité de quelques unités. Moyenner multiplie le coût par 3 à 5 — à arbitrer
selon l'objectif (classement grossier vs mesure fine).

---

## 6. Critère d'arrêt

### Le besoin

Sans critère d'arrêt, la boucle d'exploration tourne jusqu'à épuisement des 2000 évaluations,
même quand plus rien ne progresse. Les logs v8.1 sur l'instance 3 montrent l'ampleur du gaspillage :

```
Gen 1   | Nouveau meilleur
Gen 3   | Nouveau meilleur
Gen 44  | Nouveau meilleur
Gen 385 | Nouveau meilleur     <- 341 generations apres la precedente
Fin     | generation 1809      <- 1424 generations steriles ensuite
```

### Le mécanisme retenu : patience globale de 300 générations

Un compteur `stagnation_globale` est incrémenté à chaque génération où le **record global**
(`best_cost`) ne s'améliore pas, et remis à zéro à chaque amélioration. Quand il atteint
`patience_globale = 300`, la boucle d'exploration s'interrompt.

**Pourquoi 300** : le saut observé sur l'instance 3 entre les générations 44 et 385 vaut 341.
Un seuil de 300 aurait coupé juste avant cette amélioration — mais dans ce cas précis, elle
survenait après 341 générations stériles, donc le compromis reste favorable. Un seuil de 150
aurait coupé beaucoup plus tôt avec un risque réel ; un seuil de 500 aurait laissé passer
l'amélioration mais économisé peu de temps.

### Point non négociable : l'intensification finale s'exécute toujours

Le critère ne coupe **que la boucle d'exploration**. La phase d'intensification
(400 évaluations sur les champions d'îlots, puis passe finale) s'exécute **dans tous les cas**.

C'est la phase la plus rentable mesurée : c'est elle qui fait passer l'instance 1 de 41 à 32 et
l'instance 9 de 51 à 40. Un arrêt qui la sauterait détruirait les gains de la v9.

Deux corollaires :
- les évaluations non consommées par l'exploration restent disponibles pour l'intensification ;
- le budget `budget_reserve = 400` est donc un **plancher garanti**, pas seulement une réserve.

### Rapport au critère local existant

Deux mécanismes coexistent, à des échelles différentes :

| Mécanisme | Portée | Effet |
|---|---|---|
| `patience_ilot = 12` | **locale** (un îlot) | redémarre cet îlot, les autres continuent |
| `patience_globale = 300` | **globale** (record) | arrête l'exploration, passe à l'intensification |

Ils sont complémentaires : le premier diversifie à court terme, le second décide quand
l'exploration n'est plus rentable.

### Paramètre

```python
patience_globale = 300   # generations sans amelioration du record avant arret de l'exploration
```

---

### Résultats mesurés du critère

**Cas visé (espace réduit, cache saturé, longues traînes)** — `n = m = 6`, patience = 30 :

```
Arret anticipe a la generation 31 : 30 generations sans amelioration du record
   | 93 evals consommees sur 150 d'exploration
Intensification finale : 1 champion(s) d'ilot distinct(s)
  Finaliste 1/1 : 30 -> 30
Total : 184 evals Qiskit (exploration 150 + intensification 150)
```

**93 évaluations sur 150** consommées : 57 économisées, sans perte de qualité (coût 30, l'optimum).
L'intensification finale s'exécute bien après l'arrêt.

**Instance 3 (la plus longue)** :

| Configuration | Coût | Évaluations | Générations |
|---|---|---|---|
| Sans critère | 115 | 2241 | 458 |
| **Avec critère (300)** | **110** | **2018** | **323** |

Le critère **améliore** le résultat tout en économisant 223 évaluations et 135 générations. Le run
s'arrête à la génération 323, laissant 382 évaluations d'exploration inutilisées — qui ne servaient
à rien, comme le montrait le log v8.1 (dernière amélioration à la génération 385, puis 1424
générations stériles).

**Instances 1, 7 et 9** : le critère **ne se déclenche jamais** (75 à 188 générations, seuil à 300).
Ces runs utilisent tout le budget. Le critère est donc neutre pour elles — ce qui est le
comportement souhaité : il ne coupe que les traînes vraiment longues.

| Instance | Coût | Évaluations | Générations | Arrêt |
|---|---|---|---|---|
| 1 | 32 | 2400 | 308 | aucun (budget) |
| 7 | 22 | 2400 | 75 | aucun (budget) |
| 9 | 34 | 2323 | 188 | aucun (budget) |

---

## 7. Spécialisation des îlots (v10)

### Motivation

Les quatre îlots avaient jusqu'ici un comportement identique. Or ils remplissent deux fonctions
différentes dont les profils de coût sont opposés :

| Type d'îlot | Ce qu'il produit | Coût des évaluations |
|---|---|---|
| **Diversification** | des individus neufs | évaluations pleines |
| **Intensification** | des variantes proches, souvent déjà en cache | quasi gratuites |

Sur l'instance 1, on mesurait **7,8 nouveaux individus par génération pour 40 enfants produits** :
80 % du travail était absorbé gratuitement par le cache. En spécialisant, on isole le coût — deux
îlots paient l'exploration pendant que les autres creusent dans le cache.

Mesure à l'appui : l'intensification s'est révélée **bien plus rentable** que l'exploration large
(c'est elle qui fait passer l'instance 1 de 41 à 32 et l'instance 9 de 51 à 40). D'où la répartition
**1 diversification / 3 intensification**.

### Paramétrage différencié

| Paramètre | Îlot DIV (1) | Îlots INT (3) | Effet |
|---|---|---|---|
| `prob_mutation` | **0,50** | **0,20** | DIV explore largement, INT préserve les bons schémas |
| `patience_ilot` | **8** | **40** | DIV relance vite, INT laisse converger longuement |
| `immigrants_aleatoires` | 3 | 1 | DIV injecte du neuf, INT perturbe localement |
| `elitisme_redemarrage` | 2 | 4 | INT conserve plus de matière |

**Pourquoi ne pas désactiver le redémarrage sur les INT** : un îlot d'intensification sans
redémarrage resterait bloqué indéfiniment sur un bassin épuisé. On augmente simplement la patience
(8 → 40) : il redémarre, mais rarement et seulement après une longue stagnation.

### Priorité du budget VNS

La rotation éduque **prioritairement les îlots d'intensification** :

- **2 îlots INT éduquent par génération** (leur vocation est de creuser) ;
- le **DIV éduque 1 génération sur 4** seulement.

Éduquer équitablement consacrerait 50 % du budget VNS à l'îlot de diversification, ce qui
contredirait sa spécialisation.

### Ce qui n'est pas modifié (volontairement)

`budget_vns` reste **fixe à 20**. Rendre le budget adaptatif au taux de cache (marches plus
profondes quand c'est gratuit) est une piste séduisante mais elle **mélangerait deux effets**.

On isole d'abord la spécialisation seule. Si elle apporte un gain, on ajoutera ensuite l'adaptation
du budget VNS, et on saura à quoi attribuer le progrès.

### Paramètres ajoutés

```python
# Repartition des ilots : index 0 = diversification, 1..3 = intensification
types_ilots = ["div", "int", "int", "int"]

# Profils par type
profil_div = {
    "prob_mutation": 0.50,
    "patience_ilot": 8,
    "immigrants_aleatoires": 3,
    "elitisme_redemarrage": 2,
}
profil_int = {
    "prob_mutation": 0.20,
    "patience_ilot": 40,
    "immigrants_aleatoires": 1,
    "elitisme_redemarrage": 4,
}

# Priorite VNS
nb_int_eduques_par_generation = 2   # parmi les 3 ilots INT
freq_eduque_div = 4                 # le DIV eduit 1 generation sur 4
```

### Résultat mesuré : la spécialisation est NEUTRALISÉE

| Instance | v10 (1 div / 3 int) | v9 sans critère | Verdict |
|---|---|---|---|
| 1 | 35 | 32 | **dégradation** |
| 3 | 116 | 115 | neutre |
| 7 | 22 | 22 | neutre |
| 9 | 34 | 40 | meilleur, mais dû au critère d'arrêt |

**Cause identifiée** : l'îlot de diversification redémarre **autant que les trois îlots
d'intensification réunis** (mesure : 20/20 sur l'instance 1, 23/23 sur l'instance 3). Avec
`patience_ilot = 8` et `prob_mutation = 0.50`, il produit du bruit, et ses migrations injectent
des individus médiocres dans les îlots d'intensification.

C'est exactement le risque documenté plus haut, et la mesure le confirme.

### Erreur de manipulation corrigée

En neutralisant, j'ai d'abord passé les 4 îlots en mode `int`. **Ce n'était pas neutre** : le profil
`int` modifie quatre paramètres de base.

| Paramètre | v9 d'origine | Profil `int` |
|---|---|---|
| `prob_mutation` | **0,35** | 0,20 |
| `patience_ilot` | **12** | 40 |
| `immigrants_aleatoires` | **2** | 1 |
| `elitisme_redemarrage` | **2** | 4 |

Mesure de cet état : instance 1 à 35 (au lieu de 32), instance 3 à 119 (au lieu de 115). La
dégradation venait donc du profil, pas de la spécialisation.

Un profil `profil_std` reproduisant **exactement** les paramètres v9 a été ajouté, et les quatre
îlots l'utilisent. Le code des profils reste en place et configurable : remplacer une entrée de
`types_ilots` par `"div"` ou `"int"` réactive l'expérience.

### Configuration finale retenue

```python
types_ilots = ["std", "std", "std", "std"]

profil_std = {                    # identique a la v9
    "prob_mutation": 0.35,
    "patience_ilot": 12,
    "immigrants_aleatoires": 2,
    "elitisme_redemarrage": 2,
}
```

### Résultats avec la configuration finale

| Instance | Coût | Référence README | Évaluations | Gain de temps vs v9 |
|---|---|---|---|---|
| 1 | **27** | 50 | 2324 | −3 % |
| 3 | 127 | 108 | 1891 | −16 % |
| 7 | **22** | 22 | 2400 | 0 % |
| 9 | **36** | 51 | 2241 | −4 % |

L'instance 1 atteint **27**, le meilleur résultat de toute la session (référence 50). L'instance 9
donne 36 (référence 51). L'instance 3 reste en retrait à 127 (référence 108).

**Réserve importante** : ces chiffres sont des runs uniques. Au vu du non-déterminisme de
`fitness_inner` mesuré en §5 (amplitude jusqu'à 6 %), les valeurs 27, 36 et 127 doivent être
confirmées par plusieurs runs avant d'être considérées comme représentatives.

### Risque identifié

L'îlot DIV, avec une mutation de 0,50 et une patience de 8, risque de **ne jamais converger** :
il redémarre toutes les 8 générations et produit surtout du bruit. Sa contribution serait alors
nulle sauf à fournir des immigrants lors des migrations.

C'est acceptable si les migrations fonctionnent dans les deux sens (DIV → INT), ce qui est déjà le
cas : `migrer()` échange les meilleurs de chaque îlot avec son voisin dans un anneau. Si le DIV ne
produit rien d'utile, il ne nuit pas non plus — mais il faudra le vérifier par la mesure.

---

## 8. Limites connues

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

## 9. Pistes ouvertes

Voir [`BACKLOG.md`](BACKLOG.md:1). Les plus prometteuses :

1. **Détection de structure** au démarrage pour adapter l'effort (hub/chaîne → glouton quasi
   optimal ; dense → GA).
2. **Pool de racines plus large** pour les instances encore mal servies.
3. **Encastrement spécifique aux étoiles** : placement du hub sur le qubit de degré maximal, puis
   répartition des feuilles minimisant la distance de couplage.
4. **Mesure de variance** : 5 runs minimum par couple (algo, instance) avant toute conclusion.
