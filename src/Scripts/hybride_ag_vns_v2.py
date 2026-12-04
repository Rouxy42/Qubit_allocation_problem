# -*- coding: utf-8 -*-
"""
Hybrid Genetic Algorithm + Variable Neighborhood Search + tabu search, v2.

Same search as ``hybride_ag_vns_v1``; the only new ingredient is process level
parallelism on the two phases that accept it:

1. Exploration: ``NB_ILES`` GA islands evolve simultaneously, one process each.
   All of them write into a shared level 3 cache, so an embedding measured by
   one island is never paid twice by another one.
2. Intensification: the finalists are improved by independent VNS + tabu runs,
   one process each.

Fine grained batches (level 1 screening of the root pool, level 3 evaluation of
the screened roots, noise aware verification of the finalists) are spread over
the same worker pool, which is forked once at start-up and reused until the end.

The level 3 budget stays the scarce resource: parallelism buys wall clock time,
not extra Qiskit calls. When processes are not usable (no ``fork`` start method,
single core, ``PARALLELE = False``) every phase falls back to an in process run
with exactly the same logic and the same budget accounting.

Integration contract: ``main()`` returns ``(nom, best_mapping, best_cost,
duree, nb_evals)`` like the other scripts and reads ``fitness``, ``circuit``,
``backend``, ``n`` and ``m`` from ``__main__`` unless they are injected.
"""

import multiprocessing
import os
import random
import sys
import time
import traceback
import types
from collections import deque

from qiskit.transpiler import Layout
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager


# ==============================================================================
# CONFIGURATION
# ==============================================================================
nom = "AG + VNS tabou v2"
nom_groupe = "GroupeC"

SEED = None                  # Deterministic random stream when set
VERBOSE = True

# --- Budget (level 3 evaluations are the scarce resource) ---
MAX_EVALS = 2400
BUDGET_RESERVE = 340         # Finalists + final polish + verification
BUDGET_POOL = 12             # Level 3 evaluations spent on pool candidates
BUDGET_VNS_FINAL = 120       # Minimum budget per finalist and per final polish
REPETITIONS_VERIF = 3        # Measurements used to verify a finalist
REPETITIONS_SELECTION = 2    # Measurements used to rank the finalists before polish

# --- Parallelism ---
PARALLELE = True
MODE_DEMARRAGE = "fork"      # Fork inherits fitness/circuit/backend, no pickling
MAX_PROCESSUS = 8            # Upper bound on simultaneous worker processes
NB_ILES = 6                  # Parallel GA populations (3 of them intensification)
NB_FINALISTES = 4            # Parallel VNS + tabu runs

# --- Genetic algorithm ---
TAILLE_POP = 24
NB_ENFANTS = 24
NB_IMMIGRANTS = 2
TAILLE_MIN_POP = 8
ELITES_COURANT = 8           # Best measured individuals kept across generations
MAX_GENERATIONS = 250
PATIENCE_GEN = 12            # Generations without a significant record
PROB_MUTATION = 0.85
MAX_EVALS_AG = 150           # Per island: NB_ILES * 150 = 900 for the whole AG phase
PROB_MUTATION_GUIDEE = 0.7   # Share of structural moves inside the mutation

# --- Root pool ---
NB_POOL_MIN = 12
POOL_RATIO = 0.6             # nb_pool = min(m, max(NB_POOL_MIN, round(POOL_RATIO * m)))

# --- VNS + tabu ---
K_MAX_VNS = 3
TENURE_TABOU = 7
LS_MAX_PAS = 20
MAX_PLATEAUX = 4
LS_MAX_VOISINS = 12
PROB_CIBLE = 0.7
MAX_SECOUSSES_VIDES = 3      # Shakes that cannot move the solution before stopping
MAX_PLATEAUX_SECS = 2        # Shake + descent cycles that improve nothing

# --- Early stopping of a VNS run ---
PATIENCE_VNS_MIN = 100       # Evaluations without significant gain before stopping
PATIENCE_VNS_RATIO = 0.25    # ... or this share of the allocated budget, whichever is larger
PATIENCE_VNS_MAX = 120       # ... but never more than this, whatever the budget
MAX_CYCLES_SANS_GAIN = 60    # Hard anti-freeze when every neighbour is already cached

# --- Basin elites ---
ELITES_BASSIN = 5
DELTA_BRUIT = 2              # Improvement threshold used to reset stagnation

# --- Island profiles: the same operators driven with different pressures ---
PARAMS_DEFAUT = {
    "mutation": PROB_MUTATION,
    "mutation_guidee": PROB_MUTATION_GUIDEE,
    "tournoi_k": 3,
    "immigrants": NB_IMMIGRANTS,
}

# Half of the islands dive straight into the local optima (strong selection
# pressure, structural mutation only), the other half keep exploration alive.
PROFILS_ILES = (
    {"nom": "equilibre", "mutation": PROB_MUTATION,
     "mutation_guidee": PROB_MUTATION_GUIDEE, "tournoi_k": 3,
     "immigrants": NB_IMMIGRANTS},
    {"nom": "diversite", "mutation": 0.95,
     "mutation_guidee": 0.35, "tournoi_k": 2, "immigrants": 4},
    {"nom": "exploration", "mutation": 0.90,
     "mutation_guidee": 0.55, "tournoi_k": 3, "immigrants": 6},
    {"nom": "intensif", "mutation": 0.80,
     "mutation_guidee": 0.92, "tournoi_k": 4, "immigrants": 1},
    {"nom": "intensif+", "mutation": 0.75,
     "mutation_guidee": 0.98, "tournoi_k": 6, "immigrants": 1},
    {"nom": "intensif++", "mutation": 0.70,
     "mutation_guidee": 1.00, "tournoi_k": 8, "immigrants": 0},
)


# ==============================================================================
# STATE
# ==============================================================================
fitness = None
circuit = None
backend = None
n = 0
m = 0

rng = random.Random()

# Level 3 cache and counters. In parallel mode ``memo_fitness`` is a Manager
# dict shared by every worker; each worker owns a private counter and reports
# what it spent, so the parent stays the single owner of the budget.
memo_fitness = {}
_compteur_niveau3 = 0
_compteur_local = 0
_est_worker = False
_memo_partage = None
_manager = None
_ctx = None
_pool_parallele = None
_parallele_actif = False     # True only while the workers serve the current call
_memo_contexte = None        # instance handed to the workers (circuit, backend)
_jeton_contexte = 0          # incremented each time a new instance is published
_jeton_local = 0             # worker side: instance already adopted
_contexte_pool = None        # (fitness, circuit, backend) currently served
_parallele_indisponible = False
_serie_signale = False
_pool_signale = False

# Level 1 proxy cache and counter (reported separately, never mixed with the
# real evaluation budget)
memo_proxy = {}
_compteur_niveau1 = 0

# Verification cache, deliberately kept outside the main cache so that the
# search comparisons stay untouched
memo_verification = {}

# Genetic parameters of the running island (mutated inside each process)
_PARAMS = dict(PARAMS_DEFAUT)

# Metrics exposed to the validation harness (never used by the search itself)
dernieres_metriques = {}
_cout_record = None
_eval_record = 0
_mapping_record = None


# ==============================================================================
# PARALLEL RUNTIME
# ==============================================================================
def _nb_processus():
    """Number of usable worker processes on this machine."""
    return max(1, min(MAX_PROCESSUS, os.cpu_count() or 1))


def _contexte_evaluation():
    """Evaluation context a worker needs: what it may call and on what."""
    return (fitness, circuit, backend)


def _cellule(valeur):
    """Build the closure cell that holds ``valeur``."""
    def _enveloppe():
        return valeur
    return _enveloppe.__closure__[0]


def _contexte_partageable(objectif):
    """True when a worker can rebuild this objective for another instance.

    Only two shapes are accepted, and both are proven from the function itself:
    a closure over ``circuit`` and ``backend`` (benchmark style), or a plain
    function reading them from ``__main__`` (StudentCode style). Anything else
    is refused, so the caller falls back to a single process run instead of
    evaluating with a stale circuit.
    """
    noms = tuple(getattr(getattr(objectif, "__code__", None), "co_freevars", ()))
    if "circuit" in noms and "backend" in noms:
        return True
    module_main = sys.modules.get("__main__")
    dictionnaire = getattr(module_main, "__dict__", None)
    return (
        dictionnaire is not None
        and getattr(objectif, "__globals__", None) is dictionnaire
        and "circuit" in dictionnaire
        and "backend" in dictionnaire
    )


def _relier_objectif(circuit_dist, backend_dist):
    """Rebind the objective of this process to a newly received instance."""
    global fitness, circuit, backend
    modele = fitness
    noms = tuple(getattr(getattr(modele, "__code__", None), "co_freevars", ()))
    cellules = getattr(modele, "__closure__", None) or ()
    if "circuit" in noms and "backend" in noms:
        nouvelles = tuple(
            _cellule(circuit_dist) if nom == "circuit"
            else _cellule(backend_dist) if nom == "backend"
            else cellule
            for nom, cellule in zip(noms, cellules)
        )
        fitness = types.FunctionType(
            modele.__code__, modele.__globals__, modele.__name__,
            modele.__defaults__, nouvelles,
        )
    module_main = sys.modules.get("__main__")
    if module_main is not None:
        if "circuit" in vars(module_main):
            module_main.circuit = circuit_dist
        if "backend" in vars(module_main):
            module_main.backend = backend_dist
    circuit, backend = circuit_dist, backend_dist
    memo_proxy.clear()
    return True


def _adopter_contexte():
    """Worker side: adopt the instance published by the parent, once per jeton."""
    global _jeton_local
    if _memo_contexte is None:
        return True
    if multiprocessing.parent_process() is None:
        # The parent owns the real objective: it must never rebind itself
        return True
    try:
        jeton = _memo_contexte.get("jeton")
        if jeton is None or jeton == _jeton_local:
            return True
        circuit_dist = _memo_contexte["circuit"]
        backend_dist = _memo_contexte["backend"]
    except Exception:
        return True
    try:
        _relier_objectif(circuit_dist, backend_dist)
    except Exception:
        return False
    _jeton_local = jeton
    return True


def _signaler_serie(raison):
    """Report once why the current call runs in a single process."""
    global _serie_signale
    if _serie_signale:
        return
    _serie_signale = True
    if VERBOSE:
        _afficher_phase("Parallèle", f"{raison} · exécution en série")


def _preparer_parallele():
    """Bind this call to the worker pool, forking it on the first call only.

    A ``fork`` performed after the first Qiskit transpilation produces a child
    that never returns (native threads are inherited in a broken state), so the
    workers are forked once, before any Qiskit call. A later instance is served
    by publishing its circuit and backend to the shared cache: each worker
    rebuilds its objective from them. When that rebuild cannot be proven, the
    call runs in a single process.
    """
    global _ctx, _manager, _memo_partage, _memo_contexte, memo_fitness
    global _pool_parallele, _contexte_pool, _jeton_contexte
    global _parallele_indisponible, _parallele_actif
    contexte = _contexte_evaluation()
    _parallele_actif = False

    if _pool_parallele is not None:
        if _contexte_pool is not None and all(
            lie is courant for lie, courant in zip(_contexte_pool, contexte)
        ):
            try:
                _memo_partage.clear()
                memo_fitness = _memo_partage
                _parallele_actif = True
                return True
            except Exception as exc:
                _parallele_indisponible = True
                _signaler_serie(f"cache partage perdu ({type(exc).__name__})")
                memo_fitness = {}
                return False
        if _contexte_partageable(fitness):
            try:
                _memo_partage.clear()
                _jeton_contexte += 1
                _memo_contexte["circuit"] = circuit
                _memo_contexte["backend"] = backend
                _memo_contexte["jeton"] = _jeton_contexte
            except Exception as exc:
                _parallele_indisponible = True
                _signaler_serie(f"contexte non transmissible ({type(exc).__name__})")
                memo_fitness = {}
                return False
            _contexte_pool = contexte
            memo_fitness = _memo_partage
            _parallele_actif = True
            return True
        _signaler_serie("objectif non transmissible")
        memo_fitness = {}
        return False

    if _parallele_indisponible or not PARALLELE or _nb_processus() < 2:
        memo_fitness = {}
        return False
    if MODE_DEMARRAGE not in multiprocessing.get_all_start_methods():
        _parallele_indisponible = True
        _signaler_serie("pas de fork disponible")
        memo_fitness = {}
        return False

    try:
        _ctx = multiprocessing.get_context(MODE_DEMARRAGE)
        _manager = _ctx.Manager()
        _memo_partage = _manager.dict()
        _memo_contexte = _manager.dict()
        # The cache must be in place BEFORE the fork: the workers inherit the
        # module globals at creation time, and an assignment done afterwards
        # would leave them with a private dict (no shared deduplication, and
        # costs re-measured, hence the departure of a finalist did not match
        # the value printed just before).
        memo_fitness = _memo_partage
        _pool_parallele = _ctx.Pool(processes=_nb_processus())
    except Exception as exc:
        _parallele_indisponible = True
        _ctx = None
        _manager = None
        _memo_partage = None
        _memo_contexte = None
        _pool_parallele = None
        memo_fitness = {}
        _signaler_serie(f"pool indisponible ({type(exc).__name__})")
        return False

    # Strong references: they also prove the context identity on later calls
    _contexte_pool = contexte
    memo_fitness = _memo_partage
    _parallele_actif = True
    return True


def _signaler_pool(erreur):
    """Report once that the process pool is unusable (verbose mode only)."""
    global _pool_signale
    if _pool_signale:
        return
    _pool_signale = True
    if VERBOSE:
        _afficher_phase(
            "Parallèle",
            f"pool indisponible ({type(erreur).__name__}) · exécution en série",
        )


def _executer_en_processus(fonction, taches, chunksize=1):
    """Run a module level function over tasks on the shared worker pool.

    ``fork`` copies the module globals (fitness, circuit, backend, shared
    cache), so the tasks only carry plain data. A pool failure, or a pool whose
    workers all died, falls back to an in process run, the logic being strictly
    the same.
    """
    if not taches:
        return []
    if not _parallele_actif or _pool_parallele is None or len(taches) < 2:
        return [fonction(tache) for tache in taches]
    try:
        attente = _pool_parallele.map_async(fonction, taches, chunksize=chunksize)
    except Exception as exc:
        _signaler_pool(exc)
        return [fonction(tache) for tache in taches]
    while True:
        try:
            return attente.get(timeout=5.0)
        except (TimeoutError, multiprocessing.TimeoutError):
            # A worker killed by the system would leave the pool waiting forever
            ouvriers = getattr(_pool_parallele, "_pool", None)
            if ouvriers and not any(proc.is_alive() for proc in ouvriers):
                _signaler_pool(RuntimeError("workers perdus"))
                return [fonction(tache) for tache in taches]
        except Exception as exc:
            _signaler_pool(exc)
            return [fonction(tache) for tache in taches]


# ==============================================================================
# CACHE AND BUDGET
# ==============================================================================
def evaluer(mapping):
    """Return the fitness of a mapping, hitting the exact cache when possible."""
    global _compteur_local, _compteur_niveau3
    cle = tuple(mapping)
    if cle in memo_fitness:
        return memo_fitness[cle]
    cout = fitness(list(mapping))
    memo_fitness[cle] = cout
    _compteur_local += 1
    if not _est_worker:
        _compteur_niveau3 += 1
    return cout


def _isoler_compteur(fonction, *args):
    """Run a task with a private counter and report what it really spent.

    Each island and each finalist owns its quota: a worker never touches the
    parent counter, so concurrent searches cannot steal each other's budget.
    """
    global _est_worker, _compteur_local
    ancien_mode, ancien_compteur = _est_worker, _compteur_local
    _est_worker, _compteur_local = True, 0
    try:
        resultat = fonction(*args)
        depense = _compteur_local
    finally:
        _est_worker, _compteur_local = ancien_mode, ancien_compteur
    return resultat, depense


def _ajouter_evaluations(nb):
    """Add the evaluations reported by a finished worker to the total."""
    global _compteur_niveau3
    _compteur_niveau3 += nb


def _compter_proxy(nb=1):
    """Count level 1 transpilations (cheap proxy, own budget)."""
    global _compteur_niveau1
    _compteur_niveau1 += nb


def evaluations():
    """Real level 3 calls made by this process (worker), or by the run (parent)."""
    return _compteur_local if _est_worker else _compteur_niveau3


def nb_evaluations():
    """Real level 3 calls made by the whole run (authoritative in the parent)."""
    return _compteur_niveau3


def budget_epuise(marge=0):
    """True when the global envelope, minus the given margin, is consumed."""
    if _est_worker:
        # A worker is bounded by its own quota, already carved out of the total
        return False
    return _compteur_niveau3 >= MAX_EVALS - marge


def _noter_record(cout, mapping=None):
    """Track the cheapest cost seen, its evaluations and its mapping."""
    global _cout_record, _eval_record, _mapping_record
    if _cout_record is None or cout < _cout_record:
        _cout_record = cout
        _eval_record = nb_evaluations()
        if mapping is not None:
            _mapping_record = list(mapping)


def evaluer_lot(candidats):
    """Return the fitness of every candidate, spread over the worker processes."""
    if not candidats:
        return []
    brut = _executer_en_processus(
        _tache_evaluation, [list(cand) for cand in candidats], chunksize=1
    )
    resultat = []
    for cand, (cout, depense) in zip(candidats, brut):
        _ajouter_evaluations(depense)
        if cout is None:
            cout = evaluer(cand)
        resultat.append(cout)
    return resultat


def _tache_evaluation(mapping):
    """Pool task: level 3 evaluation of one mapping."""
    if not _adopter_contexte():
        return (None, 0)
    return _isoler_compteur(_evaluer_protege, mapping)


def _evaluer_protege(mapping):
    """Level 3 evaluation that never raises, for a worker process."""
    try:
        return evaluer(mapping)
    except Exception:
        return None


# ==============================================================================
# COMPACT DISPLAY
# ==============================================================================
def _nombre(valeur):
    """Thousands separator that stays readable in a terminal."""
    return f"{int(valeur):,}".replace(",", " ")


def _nom_instance():
    """Instance number when the caller provides it, otherwise a generic label."""
    module_main = sys.modules.get("__main__")
    numero = getattr(module_main, "instance_num", None)
    return f"Instance {numero}" if numero is not None else "Instance"


def _afficher_titre(lignes):
    """Draw a small box around the header lines."""
    largeur = max(len(ligne) for ligne in lignes) + 4
    print(f"\n╭{'─' * largeur}╮")
    for ligne in lignes:
        print(f"│  {ligne:<{largeur - 2}}│")
    print(f"╰{'─' * largeur}╯")


def _afficher_phase(label, texte):
    """One aligned line per phase, no internal detail."""
    print(f"  {label:<9} {texte}")


def _raison_courte(raison):
    """Keep the stop cause, drop the measured counters."""
    return raison.split(" (")[0]


def _transpiler(mapping, optimization_level):
    """Transpile the circuit with a fixed initial layout at a given level."""
    registre = circuit.qregs[0]
    layout = Layout({registre[i]: mapping[i] for i in range(len(mapping))})
    pm = generate_preset_pass_manager(
        optimization_level, backend, initial_layout=layout
    )
    pm.layout.remove(1)
    pm.layout.remove(1)
    return pm.run(circuit).depth()


def proxy_niveau1(mapping):
    """Cheap optimization level 1 depth, used only to rank the root pool."""
    cle = tuple(mapping)
    if cle not in memo_proxy:
        memo_proxy[cle] = _transpiler(mapping, 1)
    return memo_proxy[cle]


def _tache_proxy(mapping):
    """Pool task: level 1 depth of one candidate."""
    if not _adopter_contexte():
        return (None, 0)
    return _isoler_compteur(_proxy_protege, mapping)


def _proxy_protege(mapping):
    """Level 1 depth that never raises, for a worker process."""
    try:
        return proxy_niveau1(mapping)
    except Exception:
        return None


def proxy_lot(candidats):
    """Level 1 depth of every candidate, spread over the worker processes."""
    manquants = []
    for cand in candidats:
        cle = tuple(cand)
        if cle not in memo_proxy and cle not in manquants:
            manquants.append(cle)
    if manquants:
        brut = _executer_en_processus(
            _tache_proxy, [list(cle) for cle in manquants], chunksize=1
        )
        for cle, (valeur, _) in zip(manquants, brut):
            if valeur is None:
                valeur = _transpiler(list(cle), 1)
            memo_proxy[cle] = valeur
        _compter_proxy(len(manquants))
    return [memo_proxy[tuple(cand)] for cand in candidats]


# ==============================================================================
# STATIC ANALYSIS (ZERO QISKIT CALL)
# ==============================================================================
def _couches_portes_2q(portes_2q):
    """Split two-qubit gates into parallel layers with a greedy list schedule."""
    couches = []
    occupes = []
    for a, b in portes_2q:
        place = False
        for i, couche in enumerate(couches):
            if a not in occupes[i] and b not in occupes[i]:
                couche.append((a, b))
                occupes[i].add(a)
                occupes[i].add(b)
                place = True
                break
        if not place:
            couches.append([(a, b)])
            occupes.append({a, b})
    return couches


def analyser_structure(circuit_obj, backend_obj, n_q, m_q):
    """Build every static table needed by the search, without transpiling."""
    portes_2q = []
    for instruction in circuit_obj.data:
        if len(instruction.qubits) == 2:
            a = circuit_obj.find_bit(instruction.qubits[0]).index
            b = circuit_obj.find_bit(instruction.qubits[1]).index
            if a != b:
                portes_2q.append((a, b))

    adj_v = {v: {} for v in range(n_q)}
    criticite = [0.0] * n_q
    nb_portes = len(portes_2q)
    for rang, (a, b) in enumerate(portes_2q):
        # Chronological weight: about 2.0 at the beginning, 1.0 at the end
        poids = 1.0 + (nb_portes - rang) / max(1, nb_portes)
        criticite[a] += poids
        criticite[b] += poids
        adj_v[a][b] = adj_v[a].get(b, 0.0) + poids
        adj_v[b][a] = adj_v[b].get(a, 0.0) + poids

    aretes_v = {tuple(sorted((a, b))) for a, b in portes_2q}
    deg_v = {v: len(adj_v[v]) for v in range(n_q)}

    adj_p = {p: [] for p in range(m_q)}
    aretes_p = set()
    for u, v in backend_obj.coupling_map.get_edges():
        if u == v or u >= m_q or v >= m_q:
            continue
        arete = (min(u, v), max(u, v))
        if arete in aretes_p:
            continue
        aretes_p.add(arete)
        adj_p[u].append(v)
        adj_p[v].append(u)
    deg_p = {p: len(adj_p[p]) for p in range(m_q)}

    couches = _couches_portes_2q(portes_2q)

    densite_v = (
        2.0 * len(aretes_v) / (n_q * (n_q - 1)) if n_q > 1 else 0.0
    )
    paires_p = m_q * (m_q - 1) / 2.0
    densite_p = len(aretes_p) / paires_p if paires_p else 0.0
    nb_faibles = sum(1 for v in range(n_q) if deg_v[v] <= 2)

    ordre_virtuel = sorted(
        range(n_q), key=lambda v: (-criticite[v], -deg_v[v], v)
    )

    features = {
        "n": n_q,
        "m": m_q,
        "ratio_nm": n_q / m_q if m_q else 0.0,
        "densite_v": densite_v,
        "densite_p": densite_p,
        "deg_max_v": max(deg_v.values()) if deg_v else 0,
        "deg_max_p": max(deg_p.values()) if deg_p else 0,
        "nb_aretes_v": len(aretes_v),
        "nb_portes_2q": nb_portes,
        "profondeur_brute": circuit_obj.depth(),
        "nb_couches": len(couches),
        "fraction_degre_faible": nb_faibles / n_q if n_q else 0.0,
    }

    return {
        "n": n_q,
        "m": m_q,
        "portes_2q": portes_2q,
        "couches": couches,
        "adj_v": adj_v,
        "adj_p": adj_p,
        "aretes_v": aretes_v,
        "aretes_physiques": sorted(aretes_p),
        "deg_v": deg_v,
        "deg_p": deg_p,
        "criticite": criticite,
        "dist": backend_obj.coupling_map.distance_matrix,
        "ordre_virtuel": ordre_virtuel,
        "features": features,
    }


def classifier_profil(analyse):
    """Classify the circuit with relative rules only (no instance number)."""
    f = analyse["features"]
    if f["n"] == 0:
        return "generique"
    if f["densite_v"] >= 0.5:
        return "dense"
    # A star or hub has n - 1 edges for n vertices and no dense structure
    if f["deg_max_v"] >= 0.5 * f["n"] and f["nb_aretes_v"] <= f["n"] + 1:
        return "hub"
    if f["fraction_degre_faible"] >= 0.8 and f["nb_couches"] >= max(2, f["n"] // 3):
        return "chaine"
    return "generique"


# ==============================================================================
# GREEDY EMBEDDINGS AND ROOT POOL
# ==============================================================================
def _distance_hamming(a, b):
    return sum(1 for x, y in zip(a, b) if x != y)


def _delta_relocalisation(s, i, q, analyse):
    """Variation of the distance-weighted cost when virtual qubit i moves to q."""
    adj_v = analyse["adj_v"]
    dist = analyse["dist"]
    p = s[i]
    delta = 0.0
    for k, w in adj_v[i].items():
        if k == i:
            continue
        delta += w * (dist[q][s[k]] - dist[p][s[k]])
    return delta


def _delta_swap(s, i, j, analyse):
    """Variation of the distance-weighted cost when positions i and j are swapped."""
    adj_v = analyse["adj_v"]
    dist = analyse["dist"]
    si, sj = s[i], s[j]
    delta = 0.0
    for k, w in adj_v[i].items():
        if k == i or k == j:
            continue
        delta += w * (dist[sj][s[k]] - dist[si][s[k]])
    for k, w in adj_v[j].items():
        if k == i or k == j:
            continue
        delta += w * (dist[si][s[k]] - dist[sj][s[k]])
    return delta


def encastrement_glouton(analyse, racine_p, bruit=0.0, strategie="bfs"):
    """Embed the interaction graph on the coupling graph from one physical root."""
    n_q, m_q = analyse["n"], analyse["m"]
    adj_v, adj_p = analyse["adj_v"], analyse["adj_p"]
    dist, deg_p = analyse["dist"], analyse["deg_p"]
    mapping = {}
    utilises = set()

    def meilleur_libre(partenaires):
        libres = [p for p in range(m_q) if p not in utilises]
        if not libres:
            return None
        if partenaires:
            return min(
                libres,
                key=lambda c: (
                    sum(w * dist[c][mapping[u]] for u, w in partenaires),
                    -deg_p[c],
                    rng.random(),
                ),
            )
        return max(
            libres,
            key=lambda c: (deg_p[c], -dist[c][racine_p], rng.random()),
        )

    if strategie == "criticite":
        # Place virtual qubits by decreasing criticality, no breadth first walk
        for rang, v in enumerate(analyse["ordre_virtuel"]):
            if rang == 0:
                choix = racine_p
            else:
                partenaires = [(u, adj_v[v][u]) for u in adj_v[v] if u in mapping]
                libres = [p for p in range(m_q) if p not in utilises]
                if bruit > 0 and libres and rng.random() < bruit:
                    choix = rng.choice(libres)
                else:
                    choix = meilleur_libre(partenaires)
            if choix is None:
                break
            mapping[v] = choix
            utilises.add(choix)
    else:
        depart = analyse["ordre_virtuel"][0]
        mapping[depart] = racine_p
        utilises.add(racine_p)
        file = deque([depart])
        while file:
            v = file.popleft()
            p = mapping[v]
            voisins = [u for u in adj_v[v] if u not in mapping]
            voisins.sort(key=lambda u: (-len(adj_v[u]), -adj_v[v][u], u))
            for u in voisins:
                libres_adj = [q for q in adj_p[p] if q not in utilises]
                if libres_adj:
                    if bruit > 0 and rng.random() < bruit:
                        choix = rng.choice(libres_adj)
                    else:
                        choix = max(
                            libres_adj,
                            key=lambda q: (deg_p[q], -dist[p][q], rng.random()),
                        )
                else:
                    partenaires = [(w, adj_v[u][w]) for w in adj_v[u] if w in mapping]
                    choix = meilleur_libre(partenaires)
                if choix is None:
                    break
                mapping[u] = choix
                utilises.add(choix)
                file.append(u)

    restants = [p for p in range(m_q) if p not in utilises]
    rng.shuffle(restants)
    for v in range(n_q):
        if v not in mapping:
            mapping[v] = restants.pop() if restants else 0
    return [mapping[i] for i in range(n_q)]


def _racines_ordonnees(analyse):
    """Order physical roots; a chain like circuit starts from low degree qubits."""
    m_q, deg_p = analyse["m"], analyse["deg_p"]
    racines = sorted(range(m_q), key=lambda p: (-deg_p[p], p))
    if analyse.get("profil") == "chaine":
        extremites = sorted(range(m_q), key=lambda p: (deg_p[p], p))[:2]
        racines = extremites + [p for p in racines if p not in extremites]
    return racines


def generer_pool_racines(analyse):
    """Enumerate embeddings from many roots, sized proportionally to m."""
    n_q, m_q = analyse["n"], analyse["m"]
    nb_pool = min(m_q, max(NB_POOL_MIN, int(round(POOL_RATIO * m_q))))
    profil = analyse.get("profil", "generique")
    strategies = ["bfs"]
    if profil == "dense":
        strategies = ["criticite", "bfs"]
    elif profil == "hub":
        strategies = ["bfs", "criticite"]

    racines = _racines_ordonnees(analyse)
    pool, vus = [], set()
    for strategie in strategies:
        for racine in racines:
            if len(pool) >= nb_pool:
                break
            cand = encastrement_glouton(analyse, racine, strategie=strategie)
            cle = tuple(cand)
            if cle not in vus:
                vus.add(cle)
                pool.append(cand)

    essais = 0
    while len(pool) < nb_pool and essais < 100:
        essais += 1
        cand = encastrement_glouton(analyse, rng.choice(racines), bruit=0.2)
        cle = tuple(cand)
        if cle not in vus:
            vus.add(cle)
            pool.append(cand)
    return pool


def selectionner_pool_evalues(pool):
    """Screen the pool at level 1 then evaluate a few diverse candidates for real."""
    mesures = list(zip(proxy_lot(pool), pool))
    mesures.sort(key=lambda x: x[0])

    gardes = []
    for _, cand in mesures:
        if all(_distance_hamming(cand, g) >= 2 for g in gardes):
            gardes.append(cand)
        if len(gardes) >= BUDGET_POOL:
            break
    if not gardes and pool:
        gardes = [pool[0]]
    couts = evaluer_lot(gardes)
    ordre = sorted(range(len(gardes)), key=lambda i: couts[i])
    return [gardes[i] for i in ordre]


# ==============================================================================
# GENETIC ALGORITHM (EXPLORATION)
# ==============================================================================
def selection_tournoi(population, scores, k=3):
    """Pick the best of k random individuals."""
    k = min(k, len(population))
    indices = rng.sample(range(len(population)), k)
    return list(population[min(indices, key=lambda i: scores[i])])


def croisement_ox(p1, p2, m_q):
    """Order crossover adapted to a partial permutation of size n among m."""
    n_q = len(p1)
    if n_q < 2:
        return list(p1)
    a, b = sorted(rng.sample(range(n_q + 1), 2))
    enfant = [None] * n_q
    enfant[a:b] = p1[a:b]
    presents = set(p1[a:b])
    idx = 0
    for gene in p2:
        if gene in presents:
            continue
        while idx < n_q and enfant[idx] is not None:
            idx += 1
        if idx >= n_q:
            break
        enfant[idx] = gene
        presents.add(gene)
    if None in enfant:
        libres = [q for q in range(m_q) if q not in presents]
        rng.shuffle(libres)
        for i in range(n_q):
            if enfant[i] is None:
                enfant[i] = libres.pop() if libres else 0
    return enfant


def muter(individu, analyse):
    """Structural mutation: move a critical qubit where it costs the least.

    A random swap on a star only permutes leaves, whose position has almost no
    effect. The guided move relocates one of the most critical virtual qubits
    to the seat that minimises the distance-weighted cost, which is precisely
    the move the final VNS exploits. The blind swap is kept for diversification.
    """
    n_q, m_q = analyse["n"], analyse["m"]
    mutant = list(individu)
    if n_q < 2:
        return mutant

    ordre = analyse["ordre_virtuel"]
    tete = ordre[: max(1, n_q // 3)]

    for _ in range(rng.randint(1, 2)):
        occ = {mutant[k]: k for k in range(n_q)}

        if rng.random() < _PARAMS["mutation_guidee"]:
            i = rng.choice(tete)
            meilleur_q, meilleur_delta, meilleur_k = None, None, None
            for q in range(m_q):
                k = occ.get(q)
                if k == i:
                    continue
                if k is None:
                    delta = _delta_relocalisation(mutant, i, q, analyse)
                else:
                    delta = _delta_swap(mutant, i, k, analyse)
                if meilleur_delta is None or delta < meilleur_delta:
                    meilleur_delta, meilleur_q, meilleur_k = delta, q, k
            if meilleur_q is not None and meilleur_delta < 0:
                if meilleur_k is None:
                    mutant[i] = meilleur_q
                else:
                    mutant[i], mutant[meilleur_k] = mutant[meilleur_k], mutant[i]
                continue

        # Blind swap on a physical edge, for diversification
        aretes = [
            (u, v) for u, v in analyse["aretes_physiques"]
            if u in occ and v in occ
        ]
        if aretes:
            u, v = rng.choice(aretes)
            i, j = occ[u], occ[v]
            mutant[i], mutant[j] = mutant[j], mutant[i]
        else:
            i, j = rng.sample(range(n_q), 2)
            mutant[i], mutant[j] = mutant[j], mutant[i]
    return mutant


def generer_enfants_dedup(population, scores, analyse):
    """Produce children, rejecting anything already evaluated or already drawn."""
    enfants, vus = [], set()
    if len(population) < 2:
        return enfants
    essais = 0
    while len(enfants) < NB_ENFANTS and essais < NB_ENFANTS * 6:
        essais += 1
        p1 = selection_tournoi(population, scores, k=_PARAMS["tournoi_k"])
        p2 = selection_tournoi(population, scores, k=_PARAMS["tournoi_k"])
        enfant = croisement_ox(p1, p2, analyse["m"])
        if rng.random() < _PARAMS["mutation"]:
            enfant = muter(enfant, analyse)
        cle = tuple(enfant)
        if cle in vus or cle in memo_fitness:
            continue
        vus.add(cle)
        enfants.append(enfant)
    return enfants


def _dedup_population(population, scores):
    """Collapse exact duplicates, keeping the lowest cost, best first."""
    meilleurs = {}
    for ind, cout in zip(population, scores):
        cle = tuple(ind)
        if cle not in meilleurs or cout < meilleurs[cle]:
            meilleurs[cle] = cout
    items = sorted(meilleurs.items(), key=lambda kv: kv[1])
    return [list(cle) for cle, _ in items], [cout for _, cout in items]


def _maj_bassins(bassins, individu, cout, hamming_min):
    """Maintain at most ELITES_BASSIN elites, one per distinct basin."""
    for i, (c, autre) in enumerate(bassins):
        if _distance_hamming(individu, autre) < hamming_min:
            if cout < c:
                bassins[i] = (cout, list(individu))
                bassins.sort(key=lambda x: x[0])
            return
    bassins.append((cout, list(individu)))
    bassins.sort(key=lambda x: x[0])
    del bassins[ELITES_BASSIN:]


def ag_exploration(analyse, elites_initiaux, budget=None):
    """Run one island until its own budget (or the shared reserve) is reached.

    Returns ``(population, scores, bassins, stop_reason, generations)``.
    """
    n_q, m_q = analyse["n"], analyse["m"]
    debut = evaluations()
    hamming_min = max(2, n_q // 4)
    population, scores, vus = [], [], set()

    def arret():
        if budget is not None and evaluations() - debut >= budget:
            return True
        return budget_epuise(BUDGET_RESERVE)

    def integrer(individu):
        cle = tuple(individu)
        if cle in vus:
            return False
        vus.add(cle)
        population.append(list(individu))
        scores.append(evaluer(individu))
        return True

    for ind in elites_initiaux:
        integrer(ind)

    essais = 0
    racines = _racines_ordonnees(analyse)
    while len(population) < TAILLE_POP and essais < TAILLE_POP * 4 and not arret():
        essais += 1
        integrer(encastrement_glouton(analyse, rng.choice(racines), bruit=0.25))
    essais_rand = 0
    while (
        len(population) < TAILLE_POP
        and essais_rand < TAILLE_POP * 10
        and not arret()
    ):
        essais_rand += 1
        integrer(rng.sample(range(m_q), n_q))
    if not population:
        return [], [], [], "aucun individu evaluable", 0

    meilleur_ind = list(population[0])
    meilleur_cout = scores[0]
    bassins = []
    for ind, cout in zip(population, scores):
        if cout < meilleur_cout:
            meilleur_cout, meilleur_ind = cout, list(ind)
        _maj_bassins(bassins, ind, cout, hamming_min)

    generation = 0
    stagnation = 0
    while (
        not arret()
        and generation < MAX_GENERATIONS
        and stagnation < PATIENCE_GEN
    ):
        generation += 1
        enfants = generer_enfants_dedup(population, scores, analyse)
        if not enfants:
            break

        # Elitism: the best individuals already measured stay in the population,
        # otherwise a lucky find can never be used as a parent by the next round.
        meilleurs = sorted(range(len(scores)), key=lambda i: scores[i])[:ELITES_COURANT]
        nouveau_ind = [list(population[i]) for i in meilleurs]
        nouveau_ind += [list(e) for e in elites_initiaux]
        nouveau_scores = [evaluer(e) for e in nouveau_ind]

        for enfant in enfants:
            if arret():
                break
            nouveau_ind.append(enfant)
            nouveau_scores.append(evaluer(enfant))

        for _ in range(_PARAMS["immigrants"]):
            if arret():
                break
            immigrant = rng.sample(range(m_q), n_q)
            if tuple(immigrant) in memo_fitness:
                continue
            nouveau_ind.append(immigrant)
            nouveau_scores.append(evaluer(immigrant))

        population, scores = _dedup_population(nouveau_ind, nouveau_scores)

        essais_refill = 0
        while (
            len(population) < TAILLE_MIN_POP
            and essais_refill < TAILLE_MIN_POP * 5
            and not arret()
        ):
            essais_refill += 1
            integrer(rng.sample(range(m_q), n_q))

        idx = min(range(len(scores)), key=lambda i: scores[i])
        if scores[idx] < meilleur_cout:
            gain = meilleur_cout - scores[idx]
            meilleur_cout, meilleur_ind = scores[idx], list(population[idx])
            stagnation = 0 if gain >= DELTA_BRUIT else stagnation + 1
        else:
            stagnation += 1

        for ind, cout in zip(population, scores):
            _maj_bassins(bassins, ind, cout, hamming_min)

    if budget is not None and evaluations() - debut >= budget:
        arret_txt = f"budget de l ile epuise ({budget} evals)"
    elif budget_epuise(BUDGET_RESERVE):
        arret_txt = "budget global d exploration epuise"
    elif generation >= MAX_GENERATIONS:
        arret_txt = f"limite de {MAX_GENERATIONS} generations"
    else:
        arret_txt = f"stagnation ({stagnation} generations sans gain >= {DELTA_BRUIT})"
    return population, scores, bassins, arret_txt, generation


def _executer_ile(tache):
    """Run one GA island and return its final state (never raises)."""
    identifiant = tache["id"]
    debut = evaluations()
    try:
        rng.seed(tache["graine"])
        _PARAMS.update(tache["profil"])
        population, scores, bassins, arret_txt, generation = ag_exploration(
            tache["analyse"], tache["elites"], budget=tache["budget"]
        )
        return {
            "id": identifiant,
            "profil": tache["profil"]["nom"],
            "population": population,
            "scores": scores,
            "bassins": bassins,
            "arret": arret_txt,
            "generation": generation,
            "evals": evaluations() - debut,
        }
    except Exception:
        return {"id": identifiant, "erreur": traceback.format_exc()}


def _tache_ile(tache):
    """Pool task: one GA island, reported with its own evaluation count."""
    if not _adopter_contexte():
        return ({"id": tache["id"], "erreur": "contexte non adoptable"}, 0)
    return _isoler_compteur(_executer_ile, tache)


# ==============================================================================
# VNS WITH TABU ON MOVES
# ==============================================================================
def voisins_ordonnes(s, analyse):
    """Structural neighbours N1 and N2, sorted by an O(n) distance delta."""
    n_q, m_q = analyse["n"], analyse["m"]
    adj_p = analyse["adj_p"]
    occ = {s[i]: i for i in range(n_q)}
    libres = [p for p in range(m_q) if p not in occ]
    candidats = []
    vus = set()

    def ajouter(voisin, cle, delta):
        if cle in vus:
            return
        vus.add(cle)
        candidats.append((delta, voisin, cle))

    # N1: swap on a physical edge, or relocate onto the free end of an edge
    for u, v in analyse["aretes_physiques"]:
        i = occ.get(u)
        j = occ.get(v)
        if i is not None and j is not None:
            voisin = list(s)
            voisin[i], voisin[j] = voisin[j], voisin[i]
            ajouter(voisin, ("s", min(i, j), max(i, j)), _delta_swap(s, i, j, analyse))
        elif i is not None:
            voisin = list(s)
            voisin[i] = v
            ajouter(voisin, ("r", i, v), _delta_relocalisation(s, i, v, analyse))
        elif j is not None:
            voisin = list(s)
            voisin[j] = u
            ajouter(voisin, ("r", j, u), _delta_relocalisation(s, j, u, analyse))

    # N2: relocation of a critical virtual qubit to its best free seat
    if libres:
        for i in range(n_q):
            if not analyse["adj_v"][i]:
                continue
            meilleur = None
            meilleur_delta = None
            for q in libres:
                delta = _delta_relocalisation(s, i, q, analyse)
                if meilleur_delta is None or delta < meilleur_delta:
                    meilleur_delta, meilleur = delta, q
            if meilleur is not None:
                voisin = list(s)
                voisin[i] = meilleur
                ajouter(voisin, ("r", i, meilleur), meilleur_delta)

    candidats.sort(key=lambda x: x[0])
    return candidats


def secousse(s, k, analyse):
    """Shake: k = 1 adjacent move, k = 2 relocation, k >= 3 multi swaps."""
    n_q, m_q = analyse["n"], analyse["m"]
    voisin = list(s)
    if n_q < 2:
        return voisin

    occ = {voisin[i]: i for i in range(n_q)}
    libres = [p for p in range(m_q) if p not in occ]

    if k == 1:
        aretes = [
            (u, v)
            for u, v in analyse["aretes_physiques"]
            if u in occ and v in occ
        ]
        if aretes:
            u, v = rng.choice(aretes)
            i, j = occ[u], occ[v]
            voisin[i], voisin[j] = voisin[j], voisin[i]
        elif libres:
            i = rng.randrange(n_q)
            voisin[i] = rng.choice(libres)
        return voisin

    if k == 2:
        if libres:
            i = rng.randrange(n_q)
            voisin[i] = rng.choice(libres)
        else:
            i, j = rng.sample(range(n_q), 2)
            voisin[i], voisin[j] = voisin[j], voisin[i]
        return voisin

    for _ in range(max(2, k - 1)):
        i = rng.randrange(n_q)
        partenaires = [p for p in analyse["adj_v"][i] if p != i]
        if partenaires and rng.random() < PROB_CIBLE:
            j = rng.choice(partenaires)
        else:
            j = rng.randrange(n_q)
        if i != j:
            voisin[i], voisin[j] = voisin[j], voisin[i]
    return voisin


def descente_plateaux(s, cout, analyse, tabou, limite_evals):
    """First improvement descent accepting plateaus, with a tabu memory on moves."""
    courant, c_courant = list(s), cout
    meilleur, c_meilleur = list(s), cout
    plateaux = 0
    pas = 0

    while pas < LS_MAX_PAS and evaluations() < limite_evals and not budget_epuise():
        candidats = voisins_ordonnes(courant, analyse)
        if not candidats:
            break
        meilleur_delta_non_tabu = candidats[0][0]
        choisi = None

        for delta, voisin, cle in candidats[:LS_MAX_VOISINS]:
            if evaluations() >= limite_evals or budget_epuise():
                break
            # Do not pay for a tabu move unless its structure looks very good
            if cle in tabou and delta >= meilleur_delta_non_tabu:
                continue
            c_voisin = evaluer(voisin)
            # Aspiration: a tabu move is allowed if it beats the record clearly
            if cle in tabou and c_voisin >= c_meilleur - DELTA_BRUIT:
                continue
            if c_voisin <= c_courant:
                choisi = (voisin, c_voisin, cle)
                break

        if choisi is None:
            break

        voisin, c_voisin, cle = choisi
        tabou.append(cle)
        if c_voisin < c_meilleur:
            meilleur, c_meilleur = list(voisin), c_voisin
        if c_voisin < c_courant:
            plateaux = 0
        else:
            plateaux += 1
            if plateaux > MAX_PLATEAUX:
                break
        courant, c_courant = voisin, c_voisin
        pas += 1

    return meilleur, c_meilleur


def vns_tabou(s, cout, analyse, budget, k_max=K_MAX_VNS, patience=None):
    """VNS loop with stagnation stop; returns (mapping, cost, stop reason)."""
    if patience is None:
        # The polish receives the whole unspent envelope: a budget proportional
        # window would waste hundreds of evaluations on a dead basin.
        patience = max(
            PATIENCE_VNS_MIN,
            min(PATIENCE_VNS_MAX, int(budget * PATIENCE_VNS_RATIO)),
        )
    meilleur, c_meilleur = list(s), cout
    courant, c_courant = list(s), cout
    depart = evaluations()
    derniere_amelioration = depart
    cycles_sans_gain = 0
    secousses_vides = 0
    plateaux_secs = 0
    tabou = deque(maxlen=TENURE_TABOU)
    k = 1

    while evaluations() - depart < budget and not budget_epuise():
        candidat = secousse(courant, k, analyse)
        if candidat == courant:
            # The shake could not move: the basin is saturated, stop paying
            secousses_vides += 1
            if secousses_vides >= MAX_SECOUSSES_VIDES:
                return meilleur, c_meilleur, (
                    f"plateau ({secousses_vides} secousses sans mouvement)"
                )
            k = k % k_max + 1
            continue
        secousses_vides = 0
        c_candidat = evaluer(candidat)
        if evaluations() - depart >= budget or budget_epuise():
            break

        ind, c_ind = descente_plateaux(
            candidat, c_candidat, analyse, tabou, depart + budget
        )

        if ind == candidat and c_ind >= c_courant:
            # The shake led nowhere and the descent could not exploit it
            plateaux_secs += 1
            if plateaux_secs >= MAX_PLATEAUX_SECS:
                return meilleur, c_meilleur, (
                    f"plateau ({plateaux_secs} descentes immobiles)"
                )
        else:
            plateaux_secs = 0

        if c_ind < c_meilleur:
            gain = c_meilleur - c_ind
            meilleur, c_meilleur = list(ind), c_ind
            courant, c_courant = list(ind), c_ind
            if gain >= DELTA_BRUIT:
                derniere_amelioration = evaluations()
                cycles_sans_gain = 0
            else:
                cycles_sans_gain += 1
            k = 1 if gain >= DELTA_BRUIT else k + 1
        else:
            k = k % k_max + 1
            cycles_sans_gain += 1
            # Accept a sideways move within the noise amplitude
            if c_ind <= c_courant + DELTA_BRUIT - 1:
                courant, c_courant = list(ind), c_ind

        sans_gain = evaluations() - derniere_amelioration
        if sans_gain >= patience or cycles_sans_gain >= MAX_CYCLES_SANS_GAIN:
            return meilleur, c_meilleur, (
                f"stagnation ({sans_gain} evals, {cycles_sans_gain} cycles "
                f"sans gain >= {DELTA_BRUIT})"
            )

    if budget_epuise():
        return meilleur, c_meilleur, "budget global epuise"
    return meilleur, c_meilleur, "budget alloue epuise"


def _executer_finaliste(tache):
    """Run one finalist VNS + tabu and return its result (never raises)."""
    identifiant = tache["id"]
    debut = evaluations()
    try:
        rng.seed(tache["graine"])
        cand = tache["candidat"]
        cout_depart = evaluer(cand)
        mapping, cout, raison = vns_tabou(
            cand, cout_depart, tache["analyse"], tache["budget"]
        )
        return {
            "id": identifiant,
            "cout_depart": cout_depart,
            "cout": cout,
            "mapping": mapping,
            "raison": raison,
            "evals": evaluations() - debut,
        }
    except Exception:
        return {"id": identifiant, "erreur": traceback.format_exc()}


def _tache_finaliste(tache):
    """Pool task: one finalist VNS + tabu, with its own evaluation count."""
    if not _adopter_contexte():
        return ({"id": tache["id"], "erreur": "contexte non adoptable"}, 0)
    return _isoler_compteur(_executer_finaliste, tache)


# ==============================================================================
# FINALISTS AND VERIFICATION
# ==============================================================================
def selectionner_finalistes(population, scores, bassins, analyse, k=3):
    """Pick k finalists from distinct basins, keeping the best per basin."""
    n_q = analyse["n"]
    hamming_min = max(2, n_q // 4)
    candidats = {}
    for ind, cout in zip(population, scores):
        cle = tuple(ind)
        candidats[cle] = min(cout, candidats.get(cle, cout))
    for cout, ind in bassins:
        cle = tuple(ind)
        candidats[cle] = min(cout, candidats.get(cle, cout))

    ordonnes = sorted(candidats.items(), key=lambda kv: kv[1])
    finalistes = []
    for cle, _ in ordonnes:
        if all(_distance_hamming(cle, f) >= hamming_min for f in finalistes):
            finalistes.append(list(cle))
        if len(finalistes) >= k:
            break

    if len(finalistes) < k:
        for cle, _ in ordonnes:
            if list(cle) not in finalistes:
                finalistes.append(list(cle))
            if len(finalistes) >= k:
                break
    return finalistes


def _tache_verification(tache):
    """Pool task: re-measure one candidate several times."""
    if not _adopter_contexte():
        return ([], 0)
    return _isoler_compteur(_mesurer_protege, tache)


def _mesurer_protege(tache):
    """Measurements outside the main cache, never raising."""
    global _compteur_local
    mapping, repetitions = tache
    valeurs = []
    try:
        for _ in range(repetitions):
            valeurs.append(fitness(list(mapping)))
            _compteur_local += 1
    except Exception:
        pass
    return valeurs


def verifier_finalistes(finalistes, repetitions=REPETITIONS_VERIF):
    """Re-measure finalists outside the main cache; return median, min, mapping, values."""
    taches, attendus = [], {}
    for cand in finalistes:
        cle = tuple(cand)
        valeurs = list(memo_verification.get(cle, []))
        reste = max(0, repetitions - len(valeurs))
        if reste:
            taches.append((cand, reste))
            attendus[cle] = reste

    if taches:
        brut = _executer_en_processus(_tache_verification, taches, chunksize=1)
        for (cand, _), (valeurs, depense) in zip(taches, brut):
            cle = tuple(cand)
            memo_verification.setdefault(cle, []).extend(valeurs)
            _ajouter_evaluations(depense)

    resultats = []
    for cand in finalistes:
        valeurs = memo_verification.get(tuple(cand), [])
        if not valeurs:
            continue
        # Rank by mean: the grader measures the mapping once, so the criterion
        # that matters is the expected cost, not the best lucky draw.
        moyenne = sum(valeurs) / len(valeurs)
        resultats.append((moyenne, min(valeurs), list(cand), sorted(valeurs)))
    resultats.sort(key=lambda x: (x[0], x[1]))
    return resultats


# ==============================================================================
# ENTRY POINT
# ==============================================================================
def _elites_ile(rang, elites):
    """Give every island the global best plus one distinct runner up."""
    if not elites:
        return []
    depart = [elites[0]]
    if len(elites) > 1:
        depart.append(elites[1 + (rang % (len(elites) - 1))])
    return depart


def _fusionner_iles(sorties):
    """Union of every island population, score and basin list."""
    population, scores, bassins = [], [], []
    for sortie in sorties:
        if "erreur" in sortie:
            continue
        population.extend(sortie["population"])
        scores.extend(sortie["scores"])
        bassins.extend(sortie["bassins"])
    return population, scores, bassins


def main(inst=None, func_fitness=None, nb_q=None, nb_phys=None,
         circuit_obj=None, backend_obj=None):
    """Run the hybrid algorithm and return (nom, mapping, cout, duree, nb_evals)."""
    global fitness, circuit, backend, n, m
    global _cout_record, _eval_record, _mapping_record, _PARAMS
    global _compteur_niveau3, _compteur_niveau1, _compteur_local
    global _est_worker, _pool_signale

    # --- Resolve the problem instance -------------------------------------
    module_main = sys.modules.get("__main__")

    def _depuis_main(attribut):
        if module_main is not None and hasattr(module_main, attribut):
            return getattr(module_main, attribut)
        raise RuntimeError(
            f"'{attribut}' doit etre fourni en argument ou defini dans __main__"
        )

    fitness = func_fitness if func_fitness is not None else _depuis_main("fitness")
    circuit = circuit_obj if circuit_obj is not None else _depuis_main("circuit")
    backend = backend_obj if backend_obj is not None else _depuis_main("backend")
    n = nb_q if nb_q is not None else circuit.num_qubits
    m = nb_phys if nb_phys is not None else backend.num_qubits

    # --- Reset the state ---------------------------------------------------
    rng.seed(SEED) if SEED is not None else rng.seed()
    memo_proxy.clear()
    memo_verification.clear()
    dernieres_metriques.clear()
    _PARAMS = dict(PARAMS_DEFAUT)
    _cout_record = None
    _eval_record = 0
    _mapping_record = None
    _compteur_niveau3 = 0
    _compteur_niveau1 = 0
    _compteur_local = 0
    _est_worker = False
    _pool_signale = False

    parallele = _preparer_parallele()
    # The requested number of populations is always honoured; the pool simply
    # queues the islands if the machine has fewer cores than islands.
    nb_iles = NB_ILES if parallele else 1
    graine_base = SEED if SEED is not None else random.randrange(1, 10 ** 6)

    debut = time.perf_counter()

    # --- 1. Static analysis ------------------------------------------------
    analyse = analyser_structure(circuit, backend, n, m)
    analyse["profil"] = classifier_profil(analyse)
    profil = analyse["profil"]

    # --- 2. Root pool ------------------------------------------------------
    pool = generer_pool_racines(analyse)
    elites_pool = selectionner_pool_evalues(pool)
    cout_pool = evaluer(elites_pool[0]) if elites_pool else None
    evals_pool = nb_evaluations()
    if elites_pool:
        _noter_record(cout_pool, elites_pool[0])
    # Every island receives its own quota, carved out of the same envelope
    reste_ag = max(0, MAX_EVALS - BUDGET_RESERVE - evals_pool)
    if parallele:
        budget_ile = max(1, min(MAX_EVALS_AG, reste_ag // nb_iles))
    else:
        # A single population gets the whole exploration envelope, capped
        enveloppe_ag = MAX_EVALS_AG * NB_ILES
        budget_ile = max(1, min(enveloppe_ag, max(MAX_EVALS_AG, reste_ag // 3)))

    if VERBOSE:
        _afficher_titre(
            [
                nom,
                f"{_nom_instance()} · structure {profil} · n={n} → m={m}",
                f"{nb_iles} île(s) · "
                f"{_nb_processus() if parallele else 1} processus · "
                f"{budget_ile} évals/île",
            ]
        )
        _afficher_phase(
            "Pool",
            f"{len(pool)} encastrements · {_nombre(evals_pool)} évals · "
            f"départ {cout_pool}",
        )

    # --- 3. Parallel exploration ------------------------------------------
    taches_iles = []
    for rang in range(nb_iles):
        taches_iles.append(
            {
                "id": rang + 1,
                "analyse": analyse,
                "elites": _elites_ile(rang, elites_pool),
                "budget": budget_ile,
                "graine": graine_base * 1000 + rang,
                "profil": PROFILS_ILES[rang % len(PROFILS_ILES)],
            }
        )
    brut_iles = _executer_en_processus(_tache_ile, taches_iles, chunksize=1)
    sorties = []
    for resultat, depense in brut_iles:
        _ajouter_evaluations(depense)
        sorties.append(resultat)

    population, scores, bassins = _fusionner_iles(sorties)
    if not scores:
        # Every island failed: rerun a single one in this process
        resultat, depense = _isoler_compteur(_executer_ile, dict(taches_iles[0], id=1))
        _ajouter_evaluations(depense)
        sorties = [resultat]
        population, scores, bassins = _fusionner_iles(sorties)

    if scores:
        idx_record = min(range(len(scores)), key=lambda i: scores[i])
        _noter_record(scores[idx_record], population[idx_record])
    evals_ag = nb_evaluations() - evals_pool
    arrets = [
        sortie["arret"] for sortie in sorties
        if "erreur" not in sortie and sortie.get("arret")
    ]
    arret_ag = " | ".join(sorted(set(_raison_courte(a) for a in arrets))) or "aucune ile"

    if VERBOSE:
        _afficher_phase(
            "AG",
            f"{len(sorties)} île(s) · {_nombre(evals_ag)} évals · "
            f"{cout_pool} → {min(scores) if scores else cout_pool}",
        )
        for sortie in sorties:
            if "erreur" in sortie:
                detail = sortie["erreur"].strip().splitlines()[-1]
                _afficher_phase("", f"île {sortie['id']} en échec : {detail}")
                continue
            _afficher_phase(
                "",
                f"île {sortie['id']} {sortie['profil']:<11} "
                f"{sortie['generation']:>3} gén. · "
                f"{_nombre(sortie['evals']):>5} évals · "
                f"{min(sortie['scores']) if sortie['scores'] else '-'} · "
                f"{_raison_courte(sortie['arret'])}",
            )

    # --- 4. Finalists ------------------------------------------------------
    finalistes = selectionner_finalistes(
        population, scores, bassins, analyse, k=NB_FINALISTES
    )
    # The verification reserve is never spent by the finalists nor the polish
    restant = max(0, MAX_EVALS - nb_evaluations() - REPETITIONS_VERIF * 3)
    if finalistes:
        # One equal share per finalist, plus one share for the final polish
        part = restant // (len(finalistes) + 1)
        minimum = BUDGET_VNS_FINAL * (len(finalistes) + 1)
        budget_final = max(BUDGET_VNS_FINAL, part) if restant >= minimum else part
    else:
        budget_final = BUDGET_VNS_FINAL

    if VERBOSE and finalistes:
        departs = " / ".join(str(evaluer(c)) for c in finalistes)
        _afficher_phase(
            "VNS", f"{len(finalistes)} bassins en parallèle : {departs}"
        )

    taches_finalistes = []
    for rang, cand in enumerate(finalistes):
        taches_finalistes.append(
            {
                "id": rang + 1,
                "analyse": analyse,
                "candidat": cand,
                "budget": budget_final,
                "graine": graine_base * 1000 + 100 + rang,
            }
        )
    brut_finalistes = _executer_en_processus(
        _tache_finaliste, taches_finalistes, chunksize=1
    )
    sorties_finalistes = []
    for resultat, depense in brut_finalistes:
        _ajouter_evaluations(depense)
        sorties_finalistes.append(resultat)

    resultats = []
    finalistes_convergents = False
    for sortie in sorties_finalistes:
        if "erreur" in sortie:
            if VERBOSE:
                detail = sortie["erreur"].strip().splitlines()[-1]
                _afficher_phase("", f"#{sortie['id']} en échec : {detail}")
            continue
        resultats.append((sortie["cout"], sortie["mapping"]))
        _noter_record(sortie["cout"], sortie["mapping"])
        if VERBOSE:
            _afficher_phase(
                "",
                f"#{sortie['id']}   {sortie['cout_depart']:>3} → "
                f"{sortie['cout']:<3} {_nombre(sortie['evals']):>5} évals · "
                f"{_raison_courte(sortie['raison'])}",
            )
    if not resultats and finalistes:
        # Every finalist process failed: rerun them here, one after the other
        for rang, cand in enumerate(finalistes, start=1):
            tache = {
                "id": rang,
                "analyse": analyse,
                "candidat": cand,
                "budget": budget_final,
                "graine": graine_base * 1000 + 100 + rang,
            }
            resultat, depense = _isoler_compteur(_executer_finaliste, tache)
            _ajouter_evaluations(depense)
            if "erreur" in resultat:
                continue
            resultats.append((resultat["cout"], resultat["mapping"]))
            _noter_record(resultat["cout"], resultat["mapping"])
            if VERBOSE:
                _afficher_phase(
                    "",
                    f"#{rang}   {resultat['cout_depart']:>3} → "
                    f"{resultat['cout']:<3} {_nombre(resultat['evals']):>5} évals · "
                    f"{_raison_courte(resultat['raison'])}",
                )
    # Basins converged when two finalists stop on the same cost
    if len(resultats) > 1:
        couts = [cout for cout, _ in resultats]
        finalistes_convergents = len(set(couts)) < len(couts)

    resultats.sort(key=lambda x: x[0])
    evals_finalistes = nb_evaluations() - evals_pool - evals_ag

    # --- 4b. Re-measure the finalists before choosing the polish seed ------
    # A finalist cost comes from one cached measurement, which is a single draw
    # of a noisy transpiler: the seed must be the best in expectation, not the
    # luckiest draw. Two extra measurements per basin cost almost nothing and
    # are reused by the final verification.
    evals_selection = 0
    if len(resultats) > 1:
        candidats = [ind for _, ind in resultats]
        debut_selection = nb_evaluations()
        mesures = verifier_finalistes(candidats, repetitions=REPETITIONS_SELECTION)
        evals_selection = nb_evaluations() - debut_selection
        if mesures:
            moyenne_seed, _, mapping_seed, _ = mesures[0]
            resultats = [(moyenne_seed, mapping_seed)] + [
                (cout, ind) for cout, ind in resultats if ind != mapping_seed
            ]
            if VERBOSE:
                _afficher_phase(
                    "Sélection",
                    f"{len(candidats)} finalistes re-mesurés · "
                    f"{moyenne_seed:.1f} retenu pour le polissage",
                )

    # --- 5. Final polish ---------------------------------------------------
    evals_polissage = 0
    arret_polissage = "non execute"
    if resultats:
        cout_m, ind_m = resultats[0]
        # Whatever the finalists left unspent (they stop on plateaus) is reused
        reste_conv = max(0, MAX_EVALS - nb_evaluations() - REPETITIONS_VERIF * 3)
        budget_polissage = max(budget_final, reste_conv)
        debut_polissage = nb_evaluations()
        ind_final, cout_final, arret_polissage = vns_tabou(
            ind_m, cout_m, analyse, budget_polissage
        )
        evals_polissage = nb_evaluations() - debut_polissage
        _noter_record(cout_final, ind_final)
        if VERBOSE:
            _afficher_phase(
                "",
                f"polissage {cout_m} → {cout_final}   "
                f"{_nombre(evals_polissage)} évals · "
                f"{_raison_courte(arret_polissage)}",
            )
    else:
        ind_final, cout_final = list(range(n)), evaluer(list(range(n)))

    # --- 6. Noise aware verification --------------------------------------
    # The record holder is verified first: a single lucky measurement must not
    # be lost just because another finalist looks better on its own samples.
    a_verifier = []
    for candidat in [_mapping_record, ind_final] + [ind for _, ind in resultats[:2]]:
        if candidat is not None and candidat not in a_verifier:
            a_verifier.append(candidat)
    a_verifier = a_verifier[:3]
    dispo = max(0, MAX_EVALS - nb_evaluations())
    rep_verif = min(REPETITIONS_VERIF, dispo // max(1, len(a_verifier)))
    avant_verification = nb_evaluations()
    verifications = verifier_finalistes(a_verifier, repetitions=max(0, rep_verif))
    evals_verification = nb_evaluations() - avant_verification

    if verifications:
        moyenne_retenue, best_min, best_mapping, _ = verifications[0]
        best_cost = int(round(moyenne_retenue))
    else:
        best_cost, best_min, best_mapping = cout_final, cout_final, ind_final
    if VERBOSE:
        if verifications:
            _afficher_phase(
                "Vérif.",
                f"moyenne {len(memo_verification[tuple(best_mapping)])} mesures · "
                f"{moyenne_retenue:.1f} → {best_cost} retenu",
            )
        else:
            _afficher_phase("Vérif.", "aucune mesure disponible")

    total_evaluations = nb_evaluations()
    dernieres_metriques.update(
        {
            "profil": profil,
            "n": n,
            "m": m,
            "nb_iles": len(sorties),
            "budget_ile": budget_ile,
            "cout_pool": cout_pool,
            "evals_pool": evals_pool,
            "evals_ag": evals_ag,
            "arret_ag": arret_ag,
            "evals_finalistes": evals_finalistes,
            "evals_selection": evals_selection,
            "finalistes_convergents": finalistes_convergents,
            "evals_polissage": evals_polissage,
            "arret_polissage": arret_polissage,
            "evals_verification": evals_verification,
            "record_cout": _cout_record,
            "record_evals": _eval_record,
            "evals_niveau3": total_evaluations,
            "evals_niveau1": _compteur_niveau1,
            "cout_verifie": best_cost,
            "parallele": parallele,
        }
    )

    duree = time.perf_counter() - debut
    if VERBOSE:
        par_evaluation = duree / max(1, total_evaluations)
        _afficher_phase(
            "Total",
            f"{_nombre(total_evaluations)} évals · {duree:.1f} s · "
            f"{par_evaluation:.3f} s/éval",
        )
        _afficher_phase(
            "",
            f"pool {evals_pool} · AG {evals_ag} · VNS {evals_finalistes} · "
            f"sélection {evals_selection} · polissage {evals_polissage} · "
            f"vérif {evals_verification}",
        )

    return nom, best_mapping, best_cost, duree, total_evaluations
