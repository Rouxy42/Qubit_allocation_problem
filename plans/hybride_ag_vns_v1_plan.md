# Plan d'implémentation — `hybride_ag_vns_v1`

**Fichier cible :** [`src/Scripts/hybride_ag_vns_v1.py`](src/Scripts/hybride_ag_vns_v1.py:1) — script **autonome**, aucune
réutilisation des briques des autres scripts (inspiration ponctuelle de
[`genetique_hybride_v1.py`](src/Scripts/genetique_hybride_v1.py:1) et [`graspv2.py`](src/Scripts/graspv2.py:1)).
**Branchement :** [`src/StudentCode.py`](src/StudentCode.py:49) via `run("hybride_ag_vns_v1")`.
**Contrat de sortie :** `main()` retourne `(nom, best_mapping, best_cost, duree, nb_evals)`, comme
[`vns.py`](src/Scripts/vns.py:447) et [`tabou.py`](src/Scripts/tabou.py:344).

---

## 1. Objectifs et arbitrages retenus

| Objectif | Décision |
|---|---|
| Réduire les appels Qiskit coûteux | Budget **2400 évaluations niveau 3**, mais mesure secondaire du **nombre d'évals pour atteindre le meilleur final** |
| Initialisation gloutonne | **Pool de racines élargi**, proportionnel à `m`, évalué puis sélectionné |
| Fin de recherche | **VNS** sur des **finalistes issus de bassins distincts** |
| Tabou | **Sur les mouvements**, jamais sur les mappings (mesure : [`BACKLOG.md`](BACKLOG.md:47)) |
| Cache fitness | Cache exact déjà optimal en coût d'accès ; le levier réel est la **déduplication avant évaluation** |
| Screening bon marché | **Profondeur niveau 1** autorisée **uniquement** sur le pool de racines et les finalistes, jamais dans la boucle VNS |
| Généralisation | Features et seuils **relatifs** (`/n`, `/m`, quantiles), **aucune** référence à `instance_num`, aucune table d'hyperparamètres par instance |

Interdiction explicite : tout branchement du type `if instance_num == 7` ou seuil absolu calibré sur
les instances 1–9 est proscrit, car [`instance_selector()`](src/source.py:106) prévoit des instances
11–13 (circuits inconnus, backends 16/20/27).

---

## 2. Architecture du module

```mermaid
flowchart TD
    A[Entree : circuit backend n m] --> B[analyse_structure : 0 appel Qiskit]
    B --> C[classifier_profil : hub chaine dense generique]
    B --> D[generer_pool_racines : nb_pool proportionnel a m]
    D --> E[proxy_niveau1 sur le pool]
    E --> F[selectionner_pool_evalues : 3 candidats distants]
    F --> G[AG exploration avec dedup avant evaluation]
    G --> H[selectionner_finalistes par bassin]
    H --> I[VNS tabou sur mouvements avec plateaux acceptes]
    I --> J[verification mediane 3x]
    J --> K[meilleur mapping et compteurs]
```

### 2.1 Couche 0 — configuration et comptabilité

Constantes regroupées en tête de fichier, toutes documentées avec leur justification mesurée :

```python
MAX_EVALS          = 2400   # evaluations niveau 3, ressource rare
BUDGET_RESERVE     = 320    # finalistes + verification finale
BUDGET_POOL        = 4      # evals niveau 3 sur les candidats du pool
TAILLE_POP         = 24
NB_ENFANTS         = 24
NB_IMMIGRANTS      = 2
PATIENCE_GEN       = 12     # generations sans record
NB_POOL_MIN        = 12
POOL_RATIO         = 0.6    # nb_pool = min m, max NB_POOL_MIN, round POOL_RATIO x m
DELTA_BRUIT        = 2      # seuil d amelioration significative
TENURE_TABOU       = 7
K_MAX_VNS          = 3
BUDGET_VNS_FINAL   = 80
REPETITIONS_VERIF  = 3
```

Deux compteurs séparés, exposés en fin de run :
`memo_fitness` (niveau 3) et `memo_proxy` (niveau 1). Le 5-uplet retourne **uniquement** les évals
niveau 3, pour rester comparable au benchmark ; le total d'appels Qiskit (niveau 1 inclus) est affiché.

Cache : `dict[tuple, int]` **non borné par une LRU** — inutile ici, le budget plafonne le cache à 2400
entrées (~quelques centaines de Ko). Justification chiffrée : dict ≈ 0,1 µs contre 36–96 ms par appel
([`BACKLOG.md`](BACKLOG.md:60)), soit un facteur 10⁵ ; la structure de stockage n'est jamais le goulot.

### 2.2 Couche 1 — analyse statique (zéro appel Qiskit)

`analyser_structure(circuit, backend, n, m) -> dict` calcule une fois :

- `portes_2q` : liste `(u, v)` avec index temporel ;
- `adj_v`, `deg_v`, `criticite` (poids chronologique décroissant) ;
- `adj_p`, `deg_p`, `dist` depuis `backend.coupling_map.distance_matrix` ;
- `couches` : répartition gloutonne des portes 2q en couches parallèles (idée de
  [`precalcul_partenaires()`](src/Scripts/graspv2.py:206)) ;
- `features` : `n`, `m`, `n/m`, densité du graphe virtuel, `deg_max_v/m`, `deg_max_p`,
  nombre de portes 2q, profondeur brute `circuit.depth()` (propriété locale, pas de transpilation),
  taille moyenne des couches.

`classifier_profil(analyse) -> str` retourne `hub`, `chaine`, `dense` ou `generique` avec des règles
**relatives** : par exemple `hub` si `deg_max_v >= 0.5 * n` et `deg_max_p < deg_max_v / 2` ; `chaine`
si la fraction d'arêtes de degré ≤ 2 dépasse 0,8 ; `dense` si la densité virtuelle dépasse la densité
physique. Le profil ne sert qu'à **ordonner la génération** de candidats, jamais à modifier un budget.

`score_non_adjacence(candidat, analyse) -> int` compte les occurrences de portes 2q non adjacentes,
couche par couche. Il sert à **trier** les voisins et les candidats du pool, jamais à **rejeter** une
solution : le proxy topologique est mesuré à r = +0,08 à +0,31 ([`BACKLOG.md`](BACKLOG.md:40)).

### 2.3 Couche 2 — pool de racines

```python
def encastrement_glouton(analyse, racine_p, bruit=0.0) -> list[int]
def generer_pool_racines(analyse) -> list[list[int]]
def proxy_niveau1(mapping) -> int                 # transpilation niveau 1, compteur memo_proxy
def selectionner_pool_evalues(pool, nb_gardes=BUDGET_POOL) -> list[list[int]]
```

- Taille du pool : `nb_pool = min(m, max(12, round(0.6 * m)))` → 12 (m=16), 12 (m=20), 16 (m=27).
- Racines : tous les qubits physiques de degré ≥ médiane, puis repli sur les plus centraux ;
  ordre de parcours du glouton adapté au profil (`hub` : plus fort degré d'abord ; `chaine` :
  parcours des extrémités ; `dense` : ordre de criticité).
- Déduplication par `tuple`, puis variantes bruitées `bruit=0.2` (repli) comme dans
  [`generer_gloutons()`](src/Scripts/genetique_hybride_v1.py:295).
- **Screening niveau 1** sur tout le pool (~0,027 s/appel, r = +0,64, [`BACKLOG.md`](BACKLOG.md:44)),
  puis évaluations **niveau 3** limitées aux `BUDGET_POOL` meilleurs, avec contrainte de distance de
  Hamming ≥ 2 entre eux.

Coût : ~0,4 s de niveau 1 et 4 évals niveau 3, soit < 0,2 % du budget.

### 2.4 Couche 3 — AG d'exploration

```python
def creer_individu() -> list[int]
def croisement_ox(p1, p2) -> list[int]
def muter(individu, nb_genes) -> list[int]
def selection_tournoi(pop, scores, k=3) -> list[int]
def generer_enfants_dedup(pop, scores, analyse, cible) -> list[tuple]
def ag_exploration(analyse, elites_initiaux, budget) -> tuple[list, list, list]
```

- Population initiale : les `BUDGET_POOL` élites du pool **protégées** (jamais mutées hors de la
  population), complétées par des gloutons bruités et des individus aléatoires.
- Remplacement générationnel avec élitisme ; `NB_IMMIGRANTS` aléatoires par génération pour éviter
  l'effondrement mesuré (58 % de doublons exacts, [`BACKLOG.md`](BACKLOG.md:56)).
- **Levier principal anti-doublons** : les enfants sont construits dans un `set` de tuples avant tout
  appel `evaluer`, avec un plafond d'essais ; on ne consomme d'évals que sur du matériel neuf.
- Mutation de 1 à 3 gènes, avec biais vers les positions de qubits qui interagissent
  (`adj_v[i][j] > 0`), sans jamais tirer de swap entre qubits indépendants.
- Arrêt sur `PATIENCE_GEN` générations sans record ou budget d'exploration épuisé.
- Alimentation continue d'un ensemble d'élites par bassin (voir 2.6).

### 2.5 Couche 4 — VNS avec tabou sur mouvements

```python
def voisins_niveau(s, niveau, analyse) -> Iterator[list[int]]
def descente_plateaux(s, cout, budget, tabou) -> tuple[list[int], int]
def vns_tabou(s, cout, budget, k_max=K_MAX_VNS) -> tuple[list[int], int]
def cle_mouvement(avant, apres) -> tuple
```

- Voisinages : N1 = swap de deux qubits **physiquement adjacents** ; N2 = relocalisation d'un qubit
  vers une chaise libre ; N3 = `k-1` swaps simultanés.
- `descente_plateaux` accepte les plateaux (Δ ≤ 0) — indispensable sur une topologie « plateau à trous
  fins » ([`plans/hybride_ga_v1_plan.md`](plans/hybride_ga_v1_plan.md:179)) — avec une limite de pas.
- `tabou` : `deque` de **clés de mouvement** `(i, j)` ou `(i, chaise)`, jamais de clés de solution.
  Tenure `TENURE_TABOU` + tirage aléatoire modéré.
- Aspiration : un mouvement tabou est accepté s'il bat le record de `DELTA_BRUIT` au moins.
- Bruit : une amélioration de 1 n'incrémente pas le compteur d'améliorations (fitness non
  déterministe ±6 %, [`plans/hybride_ga_v1_plan.md`](plans/hybride_ga_v1_plan.md:186)), mais met
  quand même à jour le record courant.

### 2.6 Couche 5 — finalistes et vérification

```python
def distance_hamming(a, b) -> int
def selectionner_finalistes(pop, scores, k=3, hamming_min=None) -> list[list[int]]
def verifier_finalistes(finalistes, repetitions=REPETITIONS_VERIF) -> list[tuple[int, list[int]]]
```

- `hamming_min = max(2, n // 4)` : les finalistes proviennent de **bassins distincts**, pas d'îlots
  arbitraires. Justification mesurée : le finaliste 2 (37) remontait à 35
  ([`plans/hybride_ga_v1_plan.md`](plans/hybride_ga_v1_plan.md:180)).
- Chaque finaliste reçoit `BUDGET_VNS_FINAL` évals, puis le meilleur reçoit une passe finale.
- Vérification : `REPETITIONS_VERIF` mesures niveau 3 par finaliste, **médiane** retenue, dans un cache
  séparé pour ne pas fausser les comparaisons de la recherche. Coût ≈ 9 évals, pris sur
  `BUDGET_RESERVE`.

### 2.7 Couche 6 — `main()`

```python
def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None,
         circuit_obj=None, backend_obj=None) -> tuple[str, list[int], int, float, int]
```

- Résolution des globals : arguments explicites, sinon `from __main__ import fitness, n, m, circuit, backend`
  (même convention que [`vns.py`](src/Scripts/vns.py:403)). `circuit_obj` / `backend_obj` permettent
  d'injecter un circuit de holdout sans passer par `instance_selector`.
- Garde-fou global `budget_epuise(marge=0)` consulté dans **toutes** les boucles.
- Sortie console : profil détecté, coût du pool, évals pour atteindre le record, total niveau 3,
  total niveau 1, coût vérifié final.

---

## 3. Flux de données et budget

| Phase | Budget niveau 3 | Budget niveau 1 |
|---|---|---|
| Pool de racines | 4 | ~12–16 |
| AG exploration | 2080 (jusqu'à épuisement) | 0 |
| VNS finalistes (3 × 80) | 240 | 0 |
| Passe finale | 40 | 0 |
| Vérification médiane (3 × 3) | ~9 | 0 |
| **Total plafond** | **2400** | ~16 |

Ordre de grandeur : ~20 nouvelles évals par génération après déduplication, soit ~100 générations
possibles ; le record est enregistré avec son numéro d'évaluation pour la mesure secondaire.

---

## 4. Protocole anti-overfitting et validation

1. **Aucun branchement sur `instance_num`**, aucun seuil absolu : uniquement des ratios et des
   quantiles calculés à l'exécution sur `n`, `m`, les degrés et les couches.
2. **Leave-one-instance-out** : réglage des rares constantes sur 8 instances, vérification sur la 9ᵉ,
   en rotation ; toute constante dont le meilleur réglage change de signe selon le pli est supprimée.
3. **Holdout synthétique** : générateur [`src/benchmark/gen_holdout_circuits.py`](src/benchmark/gen_holdout_circuits.py:1)
   produisant des circuits inédits pour les backends 16, 20 et 27 — étoile, chaîne, hub, QFT en
   couches, circuit aléatoire à densité variable — écrits en `.qasm`.
4. **5 seeds minimum** par couple (algorithme, instance), rapport **médiane + IQR**, et non un run
   unique (variance inter-runs mesurée, [`BACKLOG.md`](BACKLOG.md:57)).
5. **Critères d'acceptation** : aucun holdout dégradé de plus de 10 % par rapport au v9, et médiane
   meilleure ou égale sur au moins 5 des 9 instances.
6. Le niveau 1 n'est **jamais** utilisé comme décisionnaire final : uniquement pour ordonner le pool.

---

## 5. Risques identifiés

| Risque | Parade |
|---|---|
| Le pool absorbe le budget sur circuits denses | Plafond `BUDGET_POOL` et repli sur population aléatoire |
| Le tabou sur mouvements crée encore des cycles | Tenure tirée aléatoirement + aspiration + détection de répétition de clé |
| Le bruit fausse la sélection des finalistes | Vérification médiane 3× et seuil `DELTA_BRUIT` |
| Le profil de structure se trompe | Le profil n'ordonne que la génération, les budgets restent identiques |
| Régression sur circuits inconnus | Protocole LOO + holdout synthétique, critère de non-régression 10 % |
| Le cache fige une mesure aberrante | Vérification finale hors cache principal |

---

## 6. Points reportés (Backlog)

| # | Item | Contexte | Option recommandée |
|---|---|---|---|
| 1 | Cache canonique par symétries du circuit | Gain attendu faible (circuits rarement symétriques) | Ne pas implémenter ; risques de collision logique |
| 2 | Cache LRU du proxy niveau 1 | Le pool est petit (~16 appels) | Inutile à ce stade |
| 3 | Path-relinking entre finalistes | Complément naturel de la sélection par bassin | À tester après stabilisation, une brique à la fois |
| 4 | Pondération du budget par volume de portes | Coût 36–96 ms selon le circuit, [`BACKLOG.md`](BACKLOG.md:60) | Budget en évals conservé pour la comparabilité |
| 5 | Parallélisation multi-processus des évals | Qiskit n'est pas thread-safe facilement | Explorer seulement si le temps mural devient bloquant |
| 6 | Apprentissage du classifieur de profil | Règles relatives suffisantes pour l'instant | Modèle appris uniquement avec holdout séparé |
| 7 | Moyenne 3× sur toute la recherche | Coût ×3, incompatible avec 2400 évals | Réservé à la vérification des finalistes |

---

## 7. Résultats de fumée (implémentation réelle)

Tests exécutés avec [`src/benchmark/validation_hybride.py`](src/benchmark/validation_hybride.py:1), Qiskit 1.2.4.

| Circuit | Budget | Coût vérifié | Record | Évals au record |
|---|---|---|---|---|
| Instance 3 | 600 | 115 puis 130 puis 134 (même seed) | 123 / 114 | 342 |
| Instance 3 | 700 | 124 | 113 | 688 |
| Instance 4 | 1200 | **35** | 33 | 762 |
| Chaîne synthétique 20q, n=16 | 1200 | **45** | 45 | 569 |

**Constat majeur, mesuré** : sur l'instance 3, un même mapping donne `[113, 133, 133]` et un
autre `[122, 124, 127]`. L'écart atteint 18 %, bien au-delà des ±3 % estimés auparavant, et un
record isolé à 113 ne se reproduit pas. La vérification médiane n'est donc pas une précaution
théorique : sans elle, le résultat retourné est un tirage chanceux.

**Conséquence opérationnelle** : le record de l'instance 3 tombe à 688 évals sur 700, c'est-à-dire
pendant le polissage final. Un budget entièrement consommé par l'exploration aurait rendu cette
amélioration impossible : la réserve de 340 évals est correctement dimensionnée, elle ne doit pas
être réduite.

**Généralisation** : sur la chaîne synthétique 20q, le pool glouton atteint déjà 45 (record à 569
évals, aucune amélioration ensuite), ce qui reproduit le comportement observé sur les instances 7
et 9 du [`BACKLOG.md`](BACKLOG.md:26). Le profil `dense` est correctement détecté sur l'instance 3.

**Reste à faire** : campagne 5 seeds sur les instances 1–9 et les 30 circuits holdout, puis
comparaison au v9 avec le critère de non-régression de 10 %.

---

## 8. Diagnostic holdout, backend 16 qubits (1 seed, budget 800)

Commande : `python3 src/benchmark/validation_hybride.py --instances "" --holdout <16q> --seeds 1 --budget 800`
Sortie : `src/benchmark/runs/diag_holdout_16q.csv`. « pool » est le meilleur coût du pool glouton,
« record » le meilleur coût mesuré pendant la recherche, « final » le coût vérifié (médiane de 3).

| Circuit | Pool | Record | Final | Gain |
|---|---|---|---|---|
| chain_16q_n10 | 45 | 45 @ 4 | 45 | 0 |
| chain_16q_n13 | 60 | 60 @ 4 | 60 | 0 |
| hub_16q_n10 | 27 | 16 @ 788 | 16 | **+11** |
| hub_16q_n13 | 48 | 25 @ 449 | 25 | **+23** |
| qft_16q_n10 | 88 | 71 @ 706 | 82 | +6 |
| qft_16q_n13 | 125 | 106 @ 706 | 112 | +13 |
| random_16q_n10 | 8 | 6 @ 562 | 6 | +2 |
| random_16q_n13 | 14 | 9 @ 449 | 9 | +5 |
| star_16q_n10 | 18 | 16 @ 449 | 17 | +1 |
| star_16q_n13 | 28 | 20 @ 449 | 20 | +8 |

**Lecture** :

1. **La recherche apporte un gain sur 8 circuits sur 10.** Les deux seules exceptions sont les
   chaînes, où le pool atteint le résultat en **4 évaluations** (record `@4`) et où rien ne bouge
   ensuite. C'est le comportement attendu d'une structure encastrable, identique aux instances 7
   et 9 : le pool de racines est l'essentiel du travail, la VNS ne dégrade pas.
2. **Les plus gros gains sont sur `hub` (+11 et +23) et `star` n=13 (+8)** : structures à hub que
   le glouton ne peut pas encastrer, et où l'AG + VNS font réellement le travail.
3. **Le budget de 800 est contraignant** : sur `hub_16q_n10`, le record tombe à l'évaluation 788
   sur 797. Le budget officiel étant de 2400, ces circuits devraient encore progresser. Cela
   indique aussi que l'algorithme consomme son budget sans stagnation prématurée.
4. **Biais de sélection des minima** : sur `qft`, le record mis en cache vaut 71 mais la médiane
   vérifiée vaut 82 (et 106 contre 112 pour n=13). Garder le minimum d'une série de mesures
   bruitées est optimiste de 6 à 15 % sur les circuits denses ; la vérification médiane corrige
   ce biais et c'est elle qu'il faut retenir.

**Limites explicites** : un seul seed, aucun optimum ni référence externe sur ces circuits, et
backend 16 uniquement. Ce diagnostic prouve que la recherche apporte quelque chose face à son
propre pool, pas que l'algorithme est bon dans l'absolu. Les familles `hub` et `qft` sur 20 et
27 qubits restent non testées.

---

## 9. Lisibilité du journal et arrêt anticipé

### Affichage par phase

Le journal affiche désormais, dans l'ordre : analyse (`portes 2q`, `couches paralleles`,
`aretes distinctes`, degrés max, profil), pool (candidats, screenings niveau 1, évaluations
réelles, meilleur départ), AG (générations, évaluations, meilleur, **raison d'arrêt**), chaque
finaliste (`départ -> arrivée`, évaluations, raison d'arrêt), convergence éventuelle, polissage,
vérification (coût retenu et les trois mesures), puis un total avec **répartition par phase** et
coût par évaluation.

### Arrêt anticipé

Deux mécanismes ajoutés :

1. **Par passage VNS** (`vns_tabou`) : arrêt si aucune amélioration ≥ `DELTA_BRUIT` pendant
   `max(PATIENCE_VNS_MIN, PATIENCE_VNS_RATIO × budget)` évaluations. Deux garde-fous : plancher
   de 100 évaluations, et arrêt anti-gel après 60 cycles sans gain si tous les voisins sont déjà
   en cache.
2. **Sur convergence des finalistes** : dès qu'un finaliste atteint un coût déjà obtenu par un
   autre bassin, les finalistes restants ne sont pas exécutés.

### Mesures sur l'instance 2 (optimum 59)

| Version | Évals niveau 3 | Temps | Coût vérifié |
|---|---|---|---|
| Avant (budget consommé intégralement) | 2396 | 217,9 s | 59 |
| Arrêt anticipé, ratio 0,4 | 1028 | 96,8 s | 59 |
| Arrêt anticipé, ratio 0,25 | 1124 | 106,0 s | 59 |

La qualité est préservée et le temps est divisé par ~2,1 sur cette instance. La différence entre
les deux ratios vient surtout de la trajectoire de l'AG (332 puis 748 évaluations selon le run)
et du bruit de la fitness, pas du réglage : les 59 sont trouvés par chaque finaliste en ~125
évaluations. Réglage retenu : `PATIENCE_VNS_MIN = 100`, `PATIENCE_VNS_RATIO = 0.25`.

**Gain résiduel identifié** : un finaliste qui démarre déjà au record consomme tout de même
~110 évaluations avant de s'arrêter, et le polissage final repart du même optimum. Supprimer ces
deux passages nécessiterait une règle conditionnelle, volontairement non implémentée ici.

---

## 10. Compter tout progrès et recycler le budget (v2)

Constat de départ : l'arrêt anticipé coupait parfois une recherche encore productive, parce que
seul un gain ≥ `DELTA_BRUIT` réinitialisait l'horloge de stagnation. Une descente par pas de 1
était donc traitée comme un arrêt.

### Changements

1. **Tout progrès compte** : dans l'AG et dans la VNS, toute amélioration stricte réinitialise
   l'horloge. `DELTA_BRUIT = 2` ne sert plus qu'à qualifier un record significatif pour l'affichage.
2. **Patience élargie** : `PATIENCE_VNS_MIN = 200` et `PATIENCE_VNS_RATIO = 0.5`, `PATIENCE_GEN`
   passe de 12 à 20.
3. **Recyclage du budget** : après le polissage, une première reprise est toujours tentée si le
   budget restant le permet, bornée à `min(300, reste)` évaluations. Les reprises suivantes ne
   sont lancées que si la précédente a strictement amélioré le coût, avec `max(200, reste/2)`
   évaluations et un plafond de 4 reprises.
4. **Vérification plus fiable** : `REPETITIONS_VERIF` passe de 3 à 5, coût négligeable
   (10 à 15 évaluations) et médiane bien moins instable.

### Mesures (1 seed, budget 2400)

| Instance | Avant (v1) | Après (v2) | Évals v2 | Référence connue |
|---|---|---|---|---|
| 2 | 59 | **59** | 1558 | optimum 59 |
| 3 | 120 à 134 selon le run | 123 (record 108 à 1449 évals) | 2352 | 108 |
| 4 | 32 à 34 | **30** (record 29) | 2134 | 35 référence, 31 GRASP |
| 9 | record 39, médiane 42 | record 39, médiane 42 | 1518 | 40 en v9, 37 annoncé |

**Effet net** : l'instance 4 gagne 2 à 4 points et passe sous le GRASP (31). Le temps augmente là
où la recherche continue de progresser : instance 2 de ~77 s à ~146 s, instance 4 de ~85 s à
~213 s. Sur l'instance 9, une reprise de 201 évaluations n'apporte rien : le gain est nul après 39,
et la médiane vérifiée reste 42 alors que le minimum observé est 39.

**Diagnostic instance 3** : le record en cache vaut 108 (à 1449 évaluations) mais la médiane de 5
mesures du même mapping vaut 123. L'écart de 14 % est du même ordre que le bruit mesuré sur ce
circuit ; il n'y a donc pas de preuve que 10 points soient accessibles, seulement que le minimum
d'une série bruitée est trompeur. La valeur à publier est la médiane.

**Limite** : ces chiffres restent des runs uniques (seed 0). L'instance 1 donnant 35 puis 38 selon
le run, toute conclusion fine exige 5 seeds par instance.

---

## 11. Mutations guidées et sélection par moyenne

### Constat

Sur l'instance 1, l'AG dépensait 332 évaluations pour un gain **nul** (43 → 43), alors que la VNS
des finalistes faisait 43 → 34 avec les mêmes types d'évaluations. Un échange aléatoire entre
feuilles d'une étoile ne change presque rien : seul le déplacement **structural** du qubit critique
compte.

### Changements

1. **Mutation guidée** : 70 % du temps on relocalise un qubit virtuel parmi le tiers le plus
   critique vers la chaise qui minimise la distance pondérée (réutilisation de
   [`_delta_relocalisation()`](src/Scripts/hybride_ag_vns_v1.py:474) et
   [`_delta_swap()`](src/Scripts/hybride_ag_vns_v1.py:490)), 30 % on garde un échange aveugle sur
   une arête physique pour la diversification. Aucune évaluation supplémentaire par enfant.
2. **Plafond de l'AG** : `MAX_EVALS_AG = 300`. La phase s'arrête sur « plafond AG atteint » au lieu
   de consommer au-delà.
3. **Sélection finale par moyenne** au lieu de la médiane, sur les mêmes 3 mesures par candidat
   (donc toujours 9 appels). Justification : le correcteur évalue un mapping **une fois**, donc le
   critère pertinent est l'espérance. Retenir le minimum observé est un estimateur biaisé vers le
   bas ; sur l'instance 1, les trois candidats donnaient `[35,35,38]`, `[31,36,40]`, `[33,36,37]`,
   de moyennes 36,0 / 35,7 / 35,3 : la moyenne choisit le troisième, la médiane choisissait le
   premier.

### Mesures

| Instance | Pool | AG (306 évals) | Finalistes | Polissage | Vérifié | Meilleur connu (GRASP) |
|---|---|---|---|---|---|---|
| 1 | 45 | 42 | 30 | 30 | **31** (30,31,31) | 31 |
| 9 | 45 | 42 | 39 | 36 | **36** | 36 |
| 3 | 121 | — | — | — | **118** (record 114) | 113 |
| 4 | 38 | — | — | — | **34** (record 33) | 30 |
| 6 | 51 | 38 | 25 | 25 | **25** | 25 |

- L'AG produit désormais **2 à 3 points de gain en 300 évaluations** (45 → 42 sur 1 et 9), contre
  0 point en 332 évaluations auparavant. La phase reste minoritaire dans le gain total, mais elle
  n'est plus du gaspillage.
- Instance 1 : 1 073 évaluations et 14,6 s, contre 1 360 et 18,0 s avant, pour un meilleur résultat.
- Instance 1 sur 3 seeds : 34 / 35 / **31**, médiane 34, IQR 4. Le 31 égale le meilleur connu.
- Instance 9 : 36, égal au meilleur connu, contre 42 avant.
- Instance 3 : 118 vérifié (record 114) contre 120-134 avant, pour 1 317 évaluations.

**Risque assumé** : l'instance 4 est à 34 alors qu'une version antérieure avait atteint 30 avec un
budget plus large. Le plafond de 300 évaluations pour l'AG réduit l'exploration sur les circuits
denses, c'est le prix du gain de temps.

---

## 12. Multiprocessing des finalistes : tentative et abandon

### Ce qui a été tenté

Un `multiprocessing.Pool` en contexte `fork`, trois workers, un par finaliste, avec cache hérité et
compteur d'évaluations isolé par processus, puis fusion du cache et du compteur dans le parent. Le
budget par finaliste restait inchangé, donc le plafond global de 2400 était respecté.

### Symptôme

L'exécution s'arrête juste après l'affichage « 3 bassins en parallèle · 3 processus », puis plus
rien. Les processus restent bloqués et doivent être tués (`pkill -f StudentCode.py`). Le `try/except`
de repli ne se déclenche pas : le blocage survient à l'intérieur du `Pool`, pas au pickling.

### Cause

`fork` d'un processus qui a déjà chargé Qiskit et ses bibliothèques de calcul : les fils d'exécution
internes (OpenBLAS, NumPy) peuvent laisser des verrous hérités, et l'enfant se bloque dessus. Python
3.12+ déconseille d'ailleurs `fork` dans un processus multi-threadé, et macOS est la plateforme la
plus exposée. Le contexte `spawn` n'est pas une issue : `StudentCode.py` n'a pas de garde
`if __name__ == "__main__":`, donc chaque enfant rejouerait tout le script, y compris le lancement
de l'algorithme, et on obtiendrait une arborescence de processus infinie.

### Décision

Retour intégral au mode séquentiel : import, constantes, worker et branche parallèle supprimés.
Vérification après retour : instance 1 terminée en 15,9 s et 1178 évaluations, aucun blocage.

Pour retenter un jour, il faudrait deux conditions : une garde `if __name__ == "__main__":` dans
`StudentCode.py`, et un contexte `spawn` avec reconstruction de l'instance dans un initialiseur de
worker (`instance_selector`), au prix de 2 à 4 s d'import Qiskit par worker. La parallélisation
externe des runs reste la voie sûre et sans effet sur le résultat d'un run.

### Correction d'affichage associée

Quand le dernier bassin convergé, la ligne affichait « #4-3 convergence » : elle n'est maintenant
imprimée que s'il reste effectivement des finalistes non exécutés.
