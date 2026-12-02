# BACKLOG — Qubit Allocation Problem

Pistes reportées au fil des révisions (voir [`plans/hybride_ga_v1_plan.md`](plans/hybride_ga_v1_plan.md:1)).

## Découverte majeure (v9)

**L'encastrement glouton du graphe virtuel sur le graphe physique bat la référence sur plusieurs
instances, avec ~6 à 12 évaluations Qiskit au lieu de 2400.**

Les fichiers `.qasm` contiennent une structure décisive, jamais exploitée pendant neuf versions :

| Instance | Structure |
|---|---|
| 4 | étoile : `h q[0]` puis `cx q[0],q[k]` pour k = 1..18 |
| 7 | chaîne : `cx q[19],q[18]` ... `cx q[1],q[0]` |
| 9 | chaîne de 25 qubits, même motif |
| 1 | hub : `q[11]` a un degré de 11 sur 11 |

Sur ces circuits, le problème est un **encastrement de graphe**, pas une recherche aveugle dans
10^13 permutations.

**Résultats v9 (graine 42, budget 2400)** :

| Instance | Init gloutonne | Final v9 | Référence | Verdict |
|---|---|---|---|---|
| 1 | 41 | **32** | 50 | -36 % |
| 7 | **22** | **22** | 22 | **OPTIMAL dès l'init** |
| 9 | 51 | **40** | 51 | -22 % |

**Détail critique** : énumérer seulement les 3 premières racines physiques est insuffisant. Sur
l'instance 7, les coûts des 6 premières valent `[28, 66, 61, 46, 22, 38]` — l'optimum est à la 5e.
Il faut donc un pool de ~12 racines évaluées puis sélectionnées.

**Limite structurelle** : le glouton échoue sur les étoiles non encastrables (instance 4 : `q[0]` a
18 voisins mais aucun qubit physique n'en a plus de 4) et sur les circuits denses bruités (2, 3, 6,
8), où l'ordre temporel des portes domine. Le GA reste indispensable sur ces instances.

## Mesures et diagnostics à conserver

**Proxy topologique invalidé.** Corrélation de rang avec la vraie fitness : +0,08 à +0,31 ;
recouvrement du vrai top 25 % : 2/6 à 3/6. Cause : la profondeur Qiskit dépend de l'ordre temporel
des portes, information absente des graphes.

**Qiskit niveau 1 = meilleur proxy cheap.** Corrélation +0,64 pour 0,027 s/appel, contre 0,096 s
pour la fitness réelle (niveau 3).

**Tabou de mappings préjudiciable en GA.** Interdit les doublons que le cache absorbait
gratuitement : 2784 évaluations sur 2785 attendues sans cache. Il neutralise la mémoïsation.

**Bug d'injection Lamarckienne (v6).** Le meilleur individu trouvé par la recherche locale était
stocké dans `best_cost` mais jamais réinjecté dans la population. Le porteur du record était perdu,
rendant la progression invisible et la population dégradée.

**Effondrement de population.** Instance 3 : 1164 évals / 121 générations = 9,6 nouvelles évals pour
23 enfants produits, soit ~58 % de doublons exacts. Le GA ne produisait plus de matériel neuf.

**Variance inter-runs élevée.** Le run à 28 sur l'instance 1 (obtenu une seule fois) illustre une
forte dépendance à la trajectoire initiale.

**Le coût par évaluation dépend du volume de portes, pas de n et m.** Mesures : 0,096 s/appel sur
l'instance 2 (n=16, m=16, 791 lignes QASM) contre 0,036 s sur l'instance 3 (n=10, m=16, 82 lignes).
L'instance 4 (n=19, m=20) n'a que 43 lignes et tourne vite, alors que l'instance 2, aux paramètres
plus modestes, est la plus lente du jeu. Causes cumulées : volume de portes (~27x plus de CNOT que
l'instance 1), structure QFT/QPE en couches successives, et n = m = 16 qui interdit tout choix de
sous-ensemble de qubits. Décision retenue : budget d'évaluations uniforme (2400), écarts de durée
assumés pour préserver la comparabilité.

## Pistes ouvertes prioritaires (après v9)

| # | Item | Contexte mesuré | Option recommandée |
|---|------|-----------------|--------------------|
| 1 | **Encastrement spécifique aux étoiles** | Instance 4 : `q[0]` a 18 voisins, aucun qubit physique du `Fake20QV1` n'en a plus de 4. Le BFS place le hub au mieux puis 14 feuilles tombent arbitrairement (51 au lieu de 35). | Placer le hub sur le qubit de degré maximal, puis répartir les feuilles en minimisant la distance de couplage cumulée. |
| 2 | **Détection de structure au démarrage** | Le glouton est quasi optimal sur hub/chaîne (1, 7, 9) et nettement moins bon sur les circuits denses (2, 3, 6, 8). | Classifier le circuit (degré max, nb d'arêtes, forme) et adapter la part de gloutons et l'effort d'exploration. |
| 3 | **Pool de racines plus large** | Pool de 12 racines actuellement. Sur l'instance 7, l'optimum est à la 5e racine : d'autres instances pourraient bénéficier d'un pool plus grand. | Tester un pool proportionnel à `m` (ex. toutes les racines de degré ≥ médiane). |
| 4 | **Mesure de variance** | Un run unique ne conclut rien. Le 28 obtenu une seule fois sur l'instance 1 montre que la variabilité inter-runs dépasse parfois l'écart entre algorithmes. | 5 runs minimum par couple (algo, instance), rapporter moyenne et écart-type. |

## Autres pistes

| # | Item | Contexte | Option recommandée |
|---|------|----------|--------------------|
| 5 | Seeding sur proxy Qiskit niveau 1 | Le proxy topologique a échoué, mais le niveau 1 corrèle à +0,64 pour 3,5x moins cher. | Remplacer le proxy topologique par la profondeur niveau 1 si un seeding est retenté. |
| 6 | Mutation multi-gènes | Mutation à un seul gène peu diversifiante. | Tester 2 à 4 gènes simultanément, en surveillant la destruction des bons schémas. |
| 7 | Quasi-doublons (seuil de Hamming) | Non implémenté. | Utile si l'effondrement de population persiste malgré les îlots. |
| 8 | Modèle de régression appris | Le proxy analytique échoue ; un modèle appris pourrait capturer l'ordre temporel. | Entraîner sur les évaluations passées (features du mapping + statistiques de circuit). |
| 9 | Réglage des hyperparamètres | `nb_ilots`, `taille_ilot`, `migration_intervalle`, `budget_vns` fixés analytiquement. | Tuning offline (optuna/irace) une fois l'architecture stabilisée. |
| 10 | Voisinage guidé par la structure | Resté black-box par choix. | Privilégier les swaps entre qubits physiquement adjacents dans `backend`. |
| 11 | H5 — GA + ACO | [`StudentCode.py`](src/StudentCode.py:49) appelle `run("aco")`, aucun module présent. | Fournir le module ACO puis hybrider (phéromones ⇄ population). |
| 12 | Budget pondéré par le coût du circuit | Budget uniforme de 2400 évals retenu, d'où des durées variant d'un facteur ~3 (230 s sur l'instance 2 contre 85 s sur l'instance 3). | Pondérer les évals par le nombre de portes à 2 qubits mesuré au démarrage, ou passer à un budget en temps, si les durées deviennent bloquantes. |
