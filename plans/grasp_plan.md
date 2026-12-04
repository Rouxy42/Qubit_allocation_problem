# GRASP réactif pour le Qubit Allocation Problem — Bilan et plan v2

**Fichier d'implémentation v2 :** [`src/Scripts/graspv2.py`](src/Scripts/graspv2.py:1)
**Version de référence (v1) :** [`src/Scripts/grasp.py`](src/Scripts/grasp.py:1)
**Référence du projet :** [`README.md`](README.md:1), [`src/StudentCode.py`](src/StudentCode.py:1)

---

## 1. Ce que le GRASP fait déjà (v1, conservé dans `grasp.py`)

### Pipeline actuel

```mermaid
flowchart TD
    A[Lecture circuit + backend] --> B["Précalculs : distances du graphe bleu<br/>+ poids du graphe orange"]
    B --> C[Boucle réactive sur NB_ITERATIONS]
    C --> D["Tirage d'un alpha selon les probabilités"]
    D --> E["Construction gloutonne randomisée (RCL, alpha)"]
    E --> F["Recherche locale : swap + remplacement externe"]
    F --> G["Mise à jour best + apprentissage réactif"]
    G --> H["Polissage final du meilleur mapping"]
```

### Composants (v1)

| Composant | Fonction | Appels `fitness()` |
|---|---|---|
| Précalcul des distances | [`precalcul_distances()`](src/Scripts/grasp.py:98) | 0 |
| Précalcul des poids | [`precalcul_poids_circuit()`](src/Scripts/grasp.py:138) | 0 |
| Construction | [`construction_gloutonne()`](src/Scripts/grasp.py:197) | 0 |
| Recherche locale | [`recherche_locale()`](src/Scripts/grasp.py:293) | **le seul coûteux** |
| Mécanisme réactif | [`mettre_a_jour_probabilites()`](src/Scripts/grasp.py:333) | 0 |

### Ce qui fonctionne déjà

- **Construction guidée par la structure** : encastre le graphe d'interactions
  (orange) dans le graphe de connectivité (bleu), sans appeler `fitness()`.
- **Diversification contrôlée** : le paramètre α règle la taille de la RCL
  (0 = glouton pur, 1 = aléatoire pur).
- **Auto-adaptation** : le GRASP réactif ajuste en ligne la probabilité de
  chaque α selon la qualité (`1/coût`) des solutions qu'il produit.
- **Cache de mémoïsation** [`memo_fitness`](src/Scripts/grasp.py:80) : une
  solution déjà évaluée n'est jamais réévaluée.
- **Contrat commun** : `main()` retourne `(nom, mapping, coût, durée, nb_evals)`,
  comme les autres scripts, donc prêt pour l'hybridation.

### Résultats de référence (v1)

D'après [`src/benchmark/runs/2026-11-29_22h45m30_GRASP.csv`](src/benchmark/runs/2026-11-29_22h45m30_GRASP.csv:1)
(3 runs par instance) :

| Instance | Coût min obtenu | Référence README |
|---|---|---|
| 1 | **32** | 50 |
| 2 | **59** | 59* (exacte) |
| 3 | 118 | 108 |
| 4 | **31** | 35 |

### Limites identifiées (motivations de la v2)

1. **Score glouton approximatif** : `g(v,p) = Σ w[v][u] × dist[p][mapping[u]]`
   pondère par la distance, ce qui ne reflète pas le vrai coût (une profondeur de
   circuit). Il ignore la simultanéité des portes.
2. **Recherche locale myope** : descente stricte, petit voisinage échantillonné,
   aucune exploitation des bonnes solutions d'une itération à l'autre.
3. **Évaluations gaspillées** : les swaps sont tirés au hasard, y compris entre
   qubits qui n'interagissent pas.

---

## 2. Améliorations ajoutées dans la v2 (`graspv2.py`)

### Amélioration 1 — Score glouton couche par couche

**Avant** : somme pondérée des distances `Σ w[v][u] × dist`.

**Après** : [`precalcul_partenaires()`](src/Scripts/graspv2.py:206) répartit les
portes à 2 qubits en **couches** (ordonnancement glouton), puis
[`score_candidat()`](src/Scripts/graspv2.py:279) compte, occurrence par occurrence,
les portes entre `v` et un qubit déjà placé qui ne seraient **pas adjacentes**
(`dist > 1`).

**Pourquoi c'est mieux** : le vrai coût est une profondeur de circuit après
routing, qui dépend du **nombre d'arêtes non adjacentes par couche**, pas de la
distance multipliée par un poids global. Le score binaire par occurrence est plus
fidèle.

### Amélioration 3 — Path-relinking + ensemble d'élites

- [`ajouter_elite()`](src/Scripts/graspv2.py:462) conserve les `TAILLE_ELITE`
  meilleures solutions distinctes rencontrées.
- [`path_relinking()`](src/Scripts/graspv2.py:477) construit un chemin admissible
  d'une solution vers une élite (en rendant une position identique à chaque étape)
  et évalue les solutions intermédiaires.
- Dans [`main()`](src/Scripts/graspv2.py:563), un path-relinking est lancé toutes
  les `FREQ_PATH_RELINKING` itérations, puis une passe finale relie le meilleur
  mapping à chaque élite.

**Pourquoi c'est bien** : le GRASP classique « jette » chaque solution après sa
recherche locale. Le path-relinking exploite les bonnes solutions pour intensifier
autour d'elles.

### Amélioration 5 — Voisinage ciblé

- [`_position_cible()`](src/Scripts/graspv2.py:359) et [`_position_liee()`](src/Scripts/graspv2.py:372)
  biaisent le choix des positions d'un mouvement vers les qubits qui **interagissent**
  (`w[i][j] > 0`), avec une probabilité `PROB_CIBLE`.
- [`voisin_aleatoire()`](src/Scripts/graspv2.py:389) utilise ces deux fonctions.

**Pourquoi c'est bien** : moins d'évaluations inutiles sur des swaps sans effet,
donc plus de budget disponible pour des mouvements structurellement pertinents.

---

## 3. Paramètres

```python
# --- Recherche locale ---
NB_VOISINS_ETAPE = 5
MAX_IMPASSES = 2
NB_VOISINS_POLISSAGE = 30

# --- Mécanisme réactif ---
ALPHAS = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]
DELTA_REACTIF = 2.0
P_MIN = 0.02

# --- Amélioration 5 : voisinage ciblé ---
PROB_CIBLE = 0.7

# --- Amélioration 3 : path-relinking ---
ACTIVER_PATH_RELINKING = True
TAILLE_ELITE = 5
FREQ_PATH_RELINKING = 5
```

---

## 4. Points de vigilance

- **Non-déterminisme de `fitness_inner`** : voir [`plans/hybride_ga_v1_plan.md`](plans/hybride_ga_v1_plan.md:186)
  §5. Les écarts de 1 à 3 unités ne sont pas interprétables ; il faut plusieurs
  runs avant de conclure.
- **Coût du path-relinking** : chaque chemin évalue jusqu'à `n` solutions
  intermédiaires. Le cache amortit les solutions déjà vues, mais il faut surveiller
  le budget d'évaluations sur les instances denses.
- **Score binaire et égalités** : avec le score couche par couche, beaucoup de
  candidats peuvent avoir `g = 0` (déjà adjacents) ; α = 0 ne produit alors plus
  une solution unique (tirage aléatoire parmi les meilleurs ex æquo). C'est voulu.

---

## 5. Pistes suivantes (non incluses dans cette version)

Les améliorations 2 et 4 (voisinage plus riche + VNS ; recuit simulé / tabou)
ont été volontairement écartées pour l'instant : elles modifient toutes deux la
recherche locale et visent le même objectif (échapper aux optima locaux). Elles
seront introduites **une à la fois**, après mesure de l'impact de 1-3-5.

Voir aussi [`BACKLOG.md`](BACKLOG.md:1) pour les pistes transverses.
