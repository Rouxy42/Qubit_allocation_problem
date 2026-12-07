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

## Reportés depuis le plan `hybride_ag_vns_v1`

Voir [`plans/hybride_ag_vns_v1_plan.md`](plans/hybride_ag_vns_v1_plan.md:1) §6.

| # | Item | Contexte | Option recommandée |
|---|------|----------|--------------------|
| 13 | Cache canonique par symétries du circuit | Les circuits réels sont rarement symétriques ; un cache canonique risque des collisions logiques. | Ne pas implémenter, le gain attendu ne couvre pas le risque. |
| 14 | Cache LRU du proxy niveau 1 | Le pool de racines ne génère que ~16 appels de niveau 1. | Inutile ; réévaluer seulement si le screening est étendu. |
| 15 | Path-relinking entre finalistes | Complément naturel de la sélection par bassin, écarté pour mesurer les briques une à une. | Tester après stabilisation de `hybride_ag_vns_v1`. |
| 16 | Parallélisation multi-processus des évaluations | Qiskit est coûteux en mémoire et non trivial à paralléliser. | Explorer uniquement si le temps mural devient bloquant. |
| 17 | Classifieur de profil appris | Le profil actuel repose sur des règles relatives, sans apprentissage. | Modèle appris uniquement avec un holdout séparé. |
| 18 | Moyenne de 3 mesures sur toute la recherche | Fiabiliserait les comparaisons mais triplerait le coût. | Réservé à la vérification des finalistes. |

## Mesures de l'implémentation `hybride_ag_vns_v1`

Voir [`plans/hybride_ag_vns_v1_plan.md`](plans/hybride_ag_vns_v1_plan.md:1) §7.

- **Le bruit de fitness est plus fort que documenté** : sur l'instance 3, un même mapping donne
  `[113, 133, 133]` (18 % d'écart). Un record isolé n'est pas un résultat ; la médiane de 3 mesures
  sur les finalistes est indispensable.
- **La réserve de budget doit rester à 340 évals** : sur l'instance 3, le record tombe à 688 évals
  sur 700, donc pendant le polissage final, pas pendant l'exploration.
- **Chaîne synthétique 20q (n=16)** : le pool glouton atteint déjà 45, record à 569 évals sans
  amélioration ultérieure. Cohérent avec les instances 7 et 9 ; le VNS ne sert à rien sur ces
  structures, mais ne les dégrade pas.
- **Instance 4 à 1200 évals** : 35 vérifié, record 33. Comparable à la référence (35) mais au-dessus
  du GRASP v1 (31) : à confirmer sur la campagne complète à 2400 évals.
- **Diagnostic holdout 16q (1 seed, 800 évals)** : gain sur 8 circuits sur 10 face au pool glouton,
  jusqu'à +23 sur `hub_16q_n13` ; les deux chaînes atteignent leur résultat en 4 évaluations.
  Fichier : `src/benchmark/runs/diag_holdout_16q.csv`, détails dans le plan §8.
- **Biais de sélection des minima** : sur `qft`, record en cache 71 contre 82 en médiane vérifiée
  (6 à 15 % d'écart sur les circuits denses). Ne jamais rapporter un record isolé.
- **Budget 800 contraignant sur `hub_16q_n10`** : record à l'évaluation 788 sur 797. Le budget
  officiel de 2400 devrait encore progresser ; ne pas conclure depuis un budget réduit.
- **Arrêt anticipé + arrêt sur convergence (instance 2)** : 2396 évals / 218 s avant, 1028 à 1124
  évals / 97 à 106 s après, toujours 59. Détails dans le plan §9.
- **Gain résiduel** : un finaliste qui démarre au record dépense quand même ~110 évals, et le
  polissage repart du même optimum. Une règle conditionnelle (ne pas polir si aucune amélioration
  récente) reste à tester sur 5 seeds.
- **Patience VNS non validée sur les circuits denses** : `PATIENCE_VNS_MIN = 100` et
  `PATIENCE_VNS_RATIO = 0.25` sont calibrés sur l'instance 2 uniquement. À vérifier sur 3, 6, 8 et
  sur les holdouts `qft`.
- **v2 : tout progrès compte + recyclage du budget** (1 seed, 2400 évals) : instance 4 passe de
  32-34 à **30** (record 29), instance 2 reste à 59 pour 1558 évals (~146 s), instance 9 reste à
  39 en record et 42 en médiane malgré une reprise de 201 évals. Détails dans le plan §10.
- **Le minimum d'une série bruitée n'est pas un résultat** : instance 3, record 108 mais médiane
  de 5 mesures à 123 (14 % d'écart). `REPETITIONS_VERIF = 5` désormais.
- **Reprise forcée coûteuse sur circuits lents** : instance 2 passe de ~77 s à ~146 s. La première
  reprise est bornée à 300 évals ; à ajuster si le temps mural devient bloquant.
- **AG renforcé, instance 1 (3 seeds, 2400 évals)** : croisement protégeant le gène le plus
  critique + intensification lamarckienne toutes les 10 générations → 33 / 32 / 35 (médiane 33,
  IQR 3), contre 32 / 38 / 34 rapportés (médiane 34). Les records internes descendent à 27, 30 et
  33, mais ne se reproduisent pas en médiane de 5 mesures.
- **Échec de la variante « tout le pool évalué + éducation toutes les 6 générations »** : 30 / 34 /
  39 (médiane 34, IQR 9), soit pas de gain et une dispersion accrue. `FREQ_EDUCATION` remis à 10 ;
  l'évaluation réelle de tout le pool est conservée car son coût est négligeable.
- **Cause racine identifiée sur l'instance 1** : le meilleur coût du pool plafonne à 47 alors que la
  v9 obtenait 41. Le goulot est donc **l'encastrement glouton**, pas les opérateurs de l'AG.
- **Chemin mort confirmé** : les variantes bruitées du pool ne sont générées que si
  `len(pool) < nb_pool`, or les racines remplissent toujours le pool. Elles ne sont donc jamais
  produites.

## Retour à la v1 (décision)

- Les options 1 et 2 (compter tout progrès, recyclage du budget) et les expériences AG (croisement
  protégé, éducation lamarckienne, évaluation intégrale du pool) sont **annulées**. Retour aux
  réglages initiaux : `PATIENCE_GEN = 12`, patience VNS 100/0,25, 3 mesures de vérification,
  screening niveau 1 du pool, croisement OX standard.
- Vérification après retour : instance 6 → **25** en **1022 évaluations** et **17,9 s**, conforme
  aux mesures d'origine.
- **Question ouverte, bloquante pour la suite** : le classifieur de profil (`chaine`, `hub`,
  `dense`) exploite des features du circuit pour choisir l'ordre des racines et les stratégies de
  construction. Le PDF de l'énoncé ne l'interdit pas (seules contraintes : ne pas modifier
  `source.py`, ne toucher qu'à `instance_num` dans StudentCode, Qiskit 1.2.4). Conservé.
- **Mutations guidées + plafond AG à 300 évals + sélection par moyenne** : l'AG passe de 0 point de
  gain en 332 évals à 2-3 points en 306 (45 → 42). Instance 1 : 31 vérifié (30 observé, meilleur
  connu GRASP 31) en 1 073 évals / 14,6 s, contre 1 360 / 18,0 s avant. Instance 9 : 36, égal au
  meilleur connu, contre 42 avant. Instance 3 : 118 (record 114) contre 120-134 avant.
- **Régression assumée** : instance 4 à 34 alors qu'une version à budget plus large atteignait 30.
  Le plafond de 300 évals pour l'AG réduit l'exploration sur les circuits denses.
- **Écriture du fichier de rendu** : l'énoncé exige `GroupeC_Challenge_<instance>.txt` contenant
  `mapping coût` à la fin de l'exécution ; le script ne l'écrit pas encore. À implémenter.
