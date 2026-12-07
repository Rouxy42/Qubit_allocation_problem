# -*- coding: utf-8 -*-
"""Generate synthetic holdout circuits for generalization checks.

The nine provided instances must not be the only validation set: a heuristic
tuned on them can overfit. This script writes QASM 2.0 circuits with families
that stress different structures (star, chain, hub, dense layered QFT and
random), for the three backend sizes used by the project (16, 20 and 27
physical qubits).

File names carry the structure, the backend size and the virtual size:
``holdout_<kind>_<m>q_n<n>.qasm``. No Qiskit dependency is needed here, the
harness loads and validates the files with Qiskit.
"""

import argparse
import random
from pathlib import Path

TYPES = ("star", "chain", "hub", "qft", "random")

# Two virtual sizes per backend so that both n < m and n close to m are covered
DEFAULT_SIZES = {
    16: (10, 13),
    20: (12, 16),
    27: (14, 20),
}


def _gates_star(n_q):
    """One hub connected to every other qubit."""
    gates = ["h q[0];"]
    for k in range(1, n_q):
        gates.append(f"h q[{k}];")
        gates.append(f"cx q[0],q[{k}];")
    return gates


def _gates_chain(n_q):
    """Linear chain traversed in both directions."""
    gates = []
    for i in range(n_q - 1):
        gates.append(f"h q[{i}];")
        gates.append(f"cx q[{i}],q[{i + 1}];")
    for i in range(n_q - 1, 0, -1):
        gates.append(f"cx q[{i}],q[{i - 1}];")
    return gates


def _gates_hub(n_q, rng):
    """Hub plus a few leaf-to-leaf links: high degree without being a star."""
    gates = ["h q[0];"]
    for k in range(1, n_q):
        gates.append(f"cx q[0],q[{k}];")
    nb_liens = max(1, n_q // 4)
    for _ in range(nb_liens):
        a, b = rng.sample(range(1, n_q), 2)
        gates.append(f"cx q[{a}],q[{b}];")
    return gates


def _gates_qft(n_q):
    """Layered all-to-all pattern, close to a QFT / QPE interaction graph."""
    gates = []
    for i in range(n_q):
        gates.append(f"h q[{i}];")
        for j in range(i + 1, n_q):
            gates.append(f"cx q[{i}],q[{j}];")
    return gates


def _gates_random(n_q, rng, densite=0.15):
    """Random sparse interaction graph."""
    paires = [(a, b) for a in range(n_q) for b in range(a + 1, n_q)]
    nb_aretes = max(1, int(round(densite * len(paires))))
    gates = [f"h q[{i}];" for i in range(n_q)]
    for a, b in rng.sample(paires, min(nb_aretes, len(paires))):
        gates.append(f"cx q[{a}],q[{b}];")
    return gates


def generer_portes(kind, n_q, seed):
    """Return the QASM gate lines of a synthetic circuit."""
    rng = random.Random(seed)
    if kind == "star":
        return _gates_star(n_q)
    if kind == "chain":
        return _gates_chain(n_q)
    if kind == "hub":
        return _gates_hub(n_q, rng)
    if kind == "qft":
        return _gates_qft(n_q)
    if kind == "random":
        return _gates_random(n_q, rng)
    raise ValueError(f"Unknown circuit kind: {kind}")


def ecrire_qasm(path, n_q, portes):
    """Write a minimal but valid QASM 2.0 file."""
    lignes = [
        "OPENQASM 2.0;",
        'include "qelib1.inc";',
        f"qreg q[{n_q}];",
        f"creg c[{n_q}];",
    ]
    lignes.extend(portes)
    lignes.extend(f"measure q[{i}] -> c[{i}];" for i in range(n_q))
    path.write_text("\n".join(lignes) + "\n", encoding="utf-8")


def main(out_dir="holdout", seed=0):
    """Generate every structure for every backend size and return the paths."""
    sortie = Path(__file__).resolve().parent / out_dir
    sortie.mkdir(parents=True, exist_ok=True)

    chemins = []
    for m_q, tailles in DEFAULT_SIZES.items():
        for n_q in tailles:
            if n_q > m_q:
                continue
            for kind in TYPES:
                portes = generer_portes(kind, n_q, seed + n_q + m_q)
                chemin = sortie / f"holdout_{kind}_{m_q}q_n{n_q}.qasm"
                ecrire_qasm(chemin, n_q, portes)
                chemins.append(chemin)
    print(f"{len(chemins)} circuits ecrits dans {sortie}")
    return chemins


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default="holdout")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    main(args.out_dir, args.seed)
