"""hq2x, hq3x and hq4x: a NumPy port of Maxim Stepin's hqx.

Derived from hqx, Copyright (C) 2003 Maxim Stepin and (C) 2010 Cameron Zemek:
src/hq{2,3,4}x.c of github.com/grom358/hqx at b0f4dca54572dff3fb512f3a4a78e1e9e6610b07.
LGPL-2.1-or-later. This file is a derived work under the same license, kept
apart from the MIT scalers in ``pixel.py``.

Each C switch maps the 8-neighbor difference pattern to one Interp per output
subpixel, sometimes gated by a second Diff between two neighbors. The tables
are symmetric under rotation, so only the top-left quadrant is stored here;
the rest of the block is that quadrant turned 90, 180 and 270 degrees.

Input and output are HxWx4 RGBA integer arrays (0..255). Opaque frames match
the compiled C byte for byte. Alpha is an addition: the C code ignores it when
it compares pixels and mixes the color of transparent pixels into edges, which
leaves dark fringes on GIF sprites. Here an alpha gap counts as a difference,
two transparent pixels never differ, and color is mixed weighted by alpha.
"""

from __future__ import annotations

import numpy as np

# Diff() thresholds on the grom358 YUV table (BT.601, truncated toward zero).
_HQ_Y = 48
_HQ_U = 7
_HQ_V = 6
_YUV_THRESHOLDS = np.array([_HQ_Y, _HQ_U, _HQ_V], dtype=np.int64)
_ALPHA_THRESHOLD = _HQ_Y

# Neighbors are w1..w9 row by row, indexed 0..8. Pattern bit k is ring neighbor k.
_RING = (0, 1, 2, 3, 5, 6, 7, 8)
# Second-level Diff gates: Diff(w4, w2), Diff(w2, w6), Diff(w6, w8), Diff(w8, w4).
_GATES = ((3, 1), (1, 5), (5, 7), (7, 3))
_GATE_IDS = {"42": 0, "26": 1, "68": 2, "84": 3}
_UNGATED = len(_GATES)
# Turning the image clockwise: new neighbor q is old neighbor _TURN[q].
_TURN = (6, 3, 0, 7, 4, 1, 8, 5, 2)

# Each quadrant table is a recipe set and 256 rules, one per pattern, 16 per line.
# Recipes are the PIXELrc_* macros of the C file as sixteenths of w1..w9. A rule is
# a recipe name, or "42?a:b": recipe a when Diff(w4, w2), else b. Likewise 26, 68 and
# 84 gate on Diff(w2, w6), Diff(w6, w8) and Diff(w8, w4).
_HQ2X_00_RECIPES = {
    "0": {5: 16},
    "10": {5: 12, 1: 4},
    "11": {5: 12, 4: 4},
    "12": {5: 12, 2: 4},
    "20": {5: 8, 2: 4, 4: 4},
    "21": {5: 8, 1: 4, 2: 4},
    "22": {5: 8, 1: 4, 4: 4},
    "60": {5: 10, 2: 4, 4: 2},
    "61": {5: 10, 4: 4, 2: 2},
    "70": {5: 12, 2: 2, 4: 2},
    "90": {2: 6, 4: 6, 5: 4},
    "100": {5: 14, 2: 1, 4: 1},
}
_HQ2X_00_RULES = """
20 20 22 11 20 20 22 11 21 12 42?10:20 42?0:20 21 12 42?10:90 42?0:90
20 20 22 26?11:60 20 20 22 26?11:60 21 12 42?0:20 42?0:20 21 12 10 42?0:20
20 20 22 11 20 20 22 11 21 12 42?10:90 42?0:90 21 12 42?10:70 42?0:100
20 20 22 26?11:60 20 20 22 26?11:60 21 12 42?10:70 42?0:20 21 12 10 42?0:100
20 20 22 11 20 20 22 11 21 84?12:61 42?0:20 42?0:20 21 84?12:61 42?10:70 42?0:20
20 20 22 11 20 20 22 11 21 12 42?10:70 42?0:20 21 12 42?10:70 42?0:20
20 20 22 11 20 20 22 11 21 84?12:61 10 42?0:20 21 84?12:61 10 42?0:100
20 20 22 11 20 20 22 26?11:60 21 12 42?10:70 42?0:20 21 84?12:61 10 42?0:100
20 20 22 11 20 20 22 11 21 12 42?10:20 42?0:20 21 12 42?10:90 42?0:90
20 20 22 11 20 20 22 11 21 12 42?10:70 42?0:20 21 12 42?10:70 42?0:20
20 20 22 11 20 20 22 11 21 12 42?10:90 42?0:90 21 12 42?10:70 42?0:100
20 20 22 11 20 20 22 11 21 12 42?10:70 42?0:90 21 12 10 42?0:100
20 20 22 11 20 20 22 11 21 12 42?10:70 42?0:20 21 12 42?10:70 42?0:90
20 20 22 11 20 20 22 11 21 12 42?10:70 42?0:20 21 12 10 42?0:20
20 20 22 11 20 20 22 11 21 12 42?10:70 42?0:20 21 12 10 42?0:100
20 20 22 11 20 20 22 11 21 12 10 42?0:20 21 12 10 42?0:100
"""
_HQ3X_00_RECIPES = {
    "2": {5: 8, 2: 4, 4: 4},
    "4": {2: 7, 4: 7, 5: 2},
    "5": {2: 8, 4: 8},
    "C": {5: 16},
    "1L": {5: 12, 4: 4},
    "1M": {5: 12, 1: 4},
    "1U": {5: 12, 2: 4},
}
_HQ3X_00_RULES = """
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:4 42?C:4 1M 1U 42?1M:5 42?C:5
2 2 1M 26?1L:2 2 2 1M 26?1L:2 1M 1U 42?C:4 42?C:4 1M 1U 1M 42?C:4
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:5 42?C:5 1M 1U 42?1M:2 42?C:2
2 2 1M 26?1L:2 2 2 1M 26?1L:2 1M 1U 42?1M:2 42?C:4 1M 1U 1M 42?C:2
2 2 1M 1L 2 2 1M 1L 1M 84?1U:2 42?C:4 42?C:4 1M 84?1U:2 42?1M:2 42?C:4
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:2 42?C:4 1M 1U 42?1M:2 42?C:4
2 2 1M 1L 2 2 1M 1L 1M 84?1U:2 1M 42?C:4 1M 84?1U:2 1M 42?C:2
2 2 1M 1L 2 2 1M 26?1L:2 1M 1U 42?1M:2 42?C:4 1M 84?1U:2 1M 42?C:2
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:4 42?C:4 1M 1U 42?1M:5 42?C:5
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:2 42?C:4 1M 1U 42?1M:2 42?C:4
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:5 42?C:5 1M 1U 42?1M:2 42?C:2
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:2 42?C:5 1M 1U 1M 42?C:2
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:2 42?C:4 1M 1U 42?1M:2 42?C:5
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:2 42?C:4 1M 1U 1M 42?C:4
2 2 1M 1L 2 2 1M 1L 1M 1U 42?1M:2 42?C:4 1M 1U 1M 42?C:2
2 2 1M 1L 2 2 1M 1L 1M 1U 1M 42?C:4 1M 1U 1M 42?C:2
"""
_HQ3X_01_RECIPES = {"1": {5: 12, 2: 4}, "3": {5: 14, 2: 2}, "6": {2: 12, 5: 4}, "C": {5: 16}}
_HQ3X_01_RULES = """
1 1 C C 1 1 C C 1 1 42?C:3 42?C:3 1 1 42?C:6 42?C:6
1 1 26?C:3 26?C:6 1 1 26?C:3 26?C:6 1 1 C 42?C:3 1 1 26?C:3 C
1 1 C C 1 1 C C 1 1 42?C:1 42?C:1 1 1 C C
1 1 26?C:3 26?C:6 1 1 26?C:3 26?C:6 1 1 C 42?C:3 1 1 26?C:3 C
1 1 C C 1 1 C C 1 1 42?C:3 42?C:3 1 1 C 42?C:3
1 1 26?C:3 C 1 1 26?C:3 26?C:3 1 1 C 42?C:3 1 1 26?C:3 C
1 1 C C 1 1 C C 1 1 C 42?C:3 1 1 C C
1 1 C C 1 1 26?C:3 26?C:6 1 1 C 42?C:3 1 1 26?C:3 42?C:3
1 1 C C 1 1 C C 1 1 42?C:3 42?C:3 1 1 42?C:6 42?C:6
1 1 26?C:1 C 1 1 26?C:1 C 1 1 C 42?C:3 1 1 26?C:3 C
1 1 C C 1 1 C C 1 1 42?C:1 42?C:1 1 1 C C
1 1 26?C:1 C 1 1 26?C:1 C 1 1 C 42?C:1 1 1 26?C:1 C
1 1 C C 1 1 C C 1 1 C 42?C:3 1 1 C 42?C:6
1 1 C C 1 1 26?C:3 C 1 1 C 42?C:3 1 1 26?C:3 26?C:3
1 1 C C 1 1 C C 1 1 C 42?C:3 1 1 C C
1 1 C C 1 1 26?C:3 C 1 1 C 42?C:3 1 1 26?C:3 C
"""
_HQ4X_00_RECIPES = {
    "0": {5: 16},
    "11": {5: 12, 4: 4},
    "12": {5: 12, 2: 4},
    "20": {5: 8, 2: 4, 4: 4},
    "50": {2: 8, 4: 8},
    "80": {5: 10, 1: 6},
    "81": {5: 10, 4: 6},
    "82": {5: 10, 2: 6},
}
_HQ4X_00_RULES = """
20 20 80 81 20 20 80 81 80 82 42?80:50 42?0:50 80 82 42?80:50 42?0:50
20 20 80 26?81:12 20 20 80 26?81:12 80 82 42?0:50 42?0:50 80 82 80 42?0:50
20 20 80 81 20 20 80 81 80 82 42?80:50 42?0:50 80 82 42?80:20 42?0:20
20 20 80 26?81:12 20 20 80 26?81:12 80 82 42?80:20 42?0:50 80 82 80 42?0:20
20 20 80 81 20 20 80 81 80 84?82:11 42?0:50 42?0:50 80 84?82:11 42?80:20 42?0:50
20 20 80 81 20 20 80 81 80 82 42?80:20 42?0:50 80 82 42?80:20 42?0:50
20 20 80 81 20 20 80 81 80 84?82:11 80 42?0:50 80 84?82:11 80 42?0:20
20 20 80 81 20 20 80 26?81:12 80 82 42?80:20 42?0:50 80 84?82:11 80 42?0:20
20 20 80 81 20 20 80 81 80 82 42?80:50 42?0:50 80 82 42?80:50 42?0:50
20 20 80 81 20 20 80 81 80 82 42?80:20 42?0:50 80 82 42?80:20 42?0:50
20 20 80 81 20 20 80 81 80 82 42?80:50 42?0:50 80 82 42?80:20 42?0:20
20 20 80 81 20 20 80 81 80 82 42?80:20 42?0:50 80 82 80 42?0:20
20 20 80 81 20 20 80 81 80 82 42?80:20 42?0:50 80 82 42?80:20 42?0:50
20 20 80 81 20 20 80 81 80 82 42?80:20 42?0:50 80 82 80 42?0:50
20 20 80 81 20 20 80 81 80 82 42?80:20 42?0:50 80 82 80 42?0:20
20 20 80 81 20 20 80 81 80 82 80 42?0:50 80 82 80 42?0:20
"""
_HQ4X_01_RECIPES = {
    "0": {5: 16},
    "10": {5: 12, 1: 4},
    "12": {5: 12, 2: 4},
    "14": {2: 12, 5: 4},
    "21": {2: 8, 4: 4, 5: 4},
    "31": {5: 14, 4: 2},
    "50": {2: 8, 5: 8},
    "60": {5: 10, 2: 4, 4: 2},
    "61": {5: 10, 2: 4, 1: 2},
    "82": {5: 10, 2: 6},
    "83": {2: 10, 4: 6},
}
_HQ4X_01_RULES = """
60 60 10 31 60 60 10 31 61 82 42?10:50 42?0:50 61 82 42?10:83 42?0:83
60 60 10 26?31:14 60 60 10 26?31:14 61 82 42?0:50 42?0:50 61 82 10 42?0:50
60 60 10 31 60 60 10 31 61 82 42?10:21 42?0:21 61 82 42?10:12 0
60 60 10 26?31:14 60 60 10 26?31:14 61 82 42?10:12 42?0:50 61 82 10 0
60 60 10 31 60 60 10 31 61 82 42?0:50 42?0:50 61 82 42?10:12 42?0:50
60 60 10 31 60 60 10 31 61 82 42?10:12 42?0:50 61 82 42?10:12 42?0:50
60 60 10 31 60 60 10 31 61 82 10 42?0:50 61 82 10 0
60 60 10 31 60 60 10 26?31:14 61 82 42?10:12 42?0:50 61 82 10 0
60 60 10 31 60 60 10 31 61 82 42?10:50 42?0:50 61 82 42?10:83 42?0:83
60 60 10 31 60 60 10 31 61 82 42?10:12 42?0:50 61 82 42?10:12 42?0:50
60 60 10 31 60 60 10 31 61 82 42?10:21 42?0:21 61 82 42?10:12 0
60 60 10 31 60 60 10 31 61 82 42?10:12 42?0:21 61 82 10 0
60 60 10 31 60 60 10 31 61 82 42?10:12 42?0:50 61 82 42?10:12 42?0:83
60 60 10 31 60 60 10 31 61 82 42?10:12 42?0:50 61 82 10 42?0:50
60 60 10 31 60 60 10 31 61 82 42?10:12 42?0:50 61 82 10 0
60 60 10 31 60 60 10 31 61 82 10 42?0:50 61 82 10 0
"""
_HQ4X_10_RECIPES = {
    "0": {5: 16},
    "10": {5: 12, 1: 4},
    "11": {5: 12, 4: 4},
    "13": {4: 12, 5: 4},
    "21": {4: 8, 2: 4, 5: 4},
    "32": {5: 14, 2: 2},
    "50": {4: 8, 5: 8},
    "60": {5: 10, 4: 4, 2: 2},
    "61": {5: 10, 4: 4, 1: 2},
    "81": {5: 10, 4: 6},
    "83": {4: 10, 2: 6},
}
_HQ4X_10_RULES = """
60 60 61 81 60 60 61 81 10 32 42?10:50 42?0:50 10 32 42?10:21 42?0:21
60 60 61 81 60 60 61 81 10 32 42?0:50 42?0:50 10 32 10 42?0:50
60 60 61 81 60 60 61 81 10 32 42?10:83 42?0:83 10 32 42?10:11 0
60 60 61 81 60 60 61 81 10 32 42?10:11 42?0:50 10 32 10 0
60 60 61 81 60 60 61 81 10 84?32:13 42?0:50 42?0:50 10 84?32:13 42?10:11 42?0:50
60 60 61 81 60 60 61 81 10 32 42?10:11 42?0:50 10 32 42?10:11 42?0:50
60 60 61 81 60 60 61 81 10 84?32:13 10 42?0:50 10 84?32:13 10 0
60 60 61 81 60 60 61 81 10 32 42?10:11 42?0:50 10 84?32:13 10 0
60 60 61 81 60 60 61 81 10 32 42?10:50 42?0:50 10 32 42?10:21 42?0:21
60 60 61 81 60 60 61 81 10 32 42?10:11 42?0:50 10 32 42?10:11 42?0:50
60 60 61 81 60 60 61 81 10 32 42?10:83 42?0:83 10 32 42?10:11 0
60 60 61 81 60 60 61 81 10 32 42?10:11 42?0:83 10 32 10 0
60 60 61 81 60 60 61 81 10 32 42?10:11 42?0:50 10 32 42?10:11 42?0:21
60 60 61 81 60 60 61 81 10 32 42?10:11 42?0:50 10 32 10 42?0:50
60 60 61 81 60 60 61 81 10 32 42?10:11 42?0:50 10 32 10 0
60 60 61 81 60 60 61 81 10 32 10 42?0:50 10 32 10 0
"""
_HQ4X_11_RECIPES = {
    "0": {5: 16},
    "30": {5: 14, 1: 2},
    "31": {5: 14, 4: 2},
    "32": {5: 14, 2: 2},
    "70": {5: 12, 2: 2, 4: 2},
}
_HQ4X_11_RULES = """
70 70 30 31 70 70 30 31 30 32 42?30:0 0 30 32 42?30:70 42?0:70
70 70 30 31 70 70 30 31 30 32 0 0 30 32 30 0
70 70 30 31 70 70 30 31 30 32 42?30:70 42?0:70 30 32 42?30:0 0
70 70 30 31 70 70 30 31 30 32 42?30:0 0 30 32 30 0
70 70 30 31 70 70 30 31 30 32 0 0 30 32 42?30:0 0
70 70 30 31 70 70 30 31 30 32 42?30:0 0 30 32 42?30:0 0
70 70 30 31 70 70 30 31 30 32 30 0 30 32 30 0
70 70 30 31 70 70 30 31 30 32 42?30:0 0 30 32 30 0
70 70 30 31 70 70 30 31 30 32 42?30:0 0 30 32 42?30:70 42?0:70
70 70 30 31 70 70 30 31 30 32 42?30:0 0 30 32 42?30:0 0
70 70 30 31 70 70 30 31 30 32 42?30:70 42?0:70 30 32 42?30:0 0
70 70 30 31 70 70 30 31 30 32 42?30:0 42?0:70 30 32 30 0
70 70 30 31 70 70 30 31 30 32 42?30:0 0 30 32 42?30:0 42?0:70
70 70 30 31 70 70 30 31 30 32 42?30:0 0 30 32 30 0
70 70 30 31 70 70 30 31 30 32 42?30:0 0 30 32 30 0
70 70 30 31 70 70 30 31 30 32 30 0 30 32 30 0
"""
_HQ3X_11_RECIPES = {"C": {5: 16}}
_HQ3X_11_RULES = " ".join(["C"] * 256)

_QUADRANTS = {
    2: {(0, 0): (_HQ2X_00_RECIPES, _HQ2X_00_RULES)},
    3: {
        (0, 0): (_HQ3X_00_RECIPES, _HQ3X_00_RULES),
        (0, 1): (_HQ3X_01_RECIPES, _HQ3X_01_RULES),
        (1, 1): (_HQ3X_11_RECIPES, _HQ3X_11_RULES),
    },
    4: {
        (0, 0): (_HQ4X_00_RECIPES, _HQ4X_00_RULES),
        (0, 1): (_HQ4X_01_RECIPES, _HQ4X_01_RULES),
        (1, 0): (_HQ4X_10_RECIPES, _HQ4X_10_RULES),
        (1, 1): (_HQ4X_11_RECIPES, _HQ4X_11_RULES),
    },
}
SCALES = tuple(sorted(_QUADRANTS))

Table = tuple[np.ndarray, np.ndarray]


def _parse(recipes: dict[str, dict[int, int]], rules: str) -> Table:
    """Return (gate id per pattern, weights[pattern, 0 if gate else 1, neighbor])."""

    tokens = rules.split()
    if len(tokens) != 256:
        raise ValueError(f"hqx table has {len(tokens)} rules, expected 256")
    gates = np.full(256, _UNGATED, dtype=np.intp)
    weights = np.zeros((256, 2, 9), dtype=np.int64)
    for pattern, token in enumerate(tokens):
        if "?" in token:
            gate, branches = token.split("?")
            names = branches.split(":")
            gates[pattern] = _GATE_IDS[gate]
        else:
            names = [token, token]
        for branch, name in enumerate(names):
            for neighbor, weight in recipes[name].items():
                weights[pattern, branch, neighbor - 1] = weight
    return gates, weights


def _turn_patterns() -> np.ndarray:
    turned = np.zeros(256, dtype=np.intp)
    for pattern in range(256):
        for bit, neighbor in enumerate(_RING):
            if pattern >> _RING.index(_TURN[neighbor]) & 1:
                turned[pattern] |= 1 << bit
    return turned


_TURNED_PATTERN = _turn_patterns()
# Diff(w4, w2) on the old image is Diff(w2, w6) on the turned one, and so on.
_TURNED_GATE = np.array([1, 2, 3, 0, _UNGATED], dtype=np.intp)


def _turn(table: Table) -> Table:
    gates, weights = table
    turned_gates = np.empty_like(gates)
    turned_weights = np.empty_like(weights)
    turned_gates[_TURNED_PATTERN] = _TURNED_GATE[gates]
    turned_weights[_TURNED_PATTERN] = weights[:, :, list(_TURN)]
    return turned_gates, turned_weights


def _expand(factor: int) -> dict[tuple[int, int], Table]:
    tables: dict[tuple[int, int], Table] = {}
    for (row, col), (recipes, rules) in _QUADRANTS[factor].items():
        table = _parse(recipes, rules)
        for _ in range(4):
            tables.setdefault((row, col), table)
            table = _turn(table)
            row, col = col, factor - 1 - row
    if len(tables) != factor * factor:
        raise ValueError(f"hq{factor}x quadrant does not cover the block")
    return tables


_TABLES = {factor: _expand(factor) for factor in SCALES}


def _yuv(pixels: np.ndarray) -> np.ndarray:
    red, green, blue = (pixels[..., channel].astype(np.float64) for channel in range(3))
    y = np.trunc(0.299 * red + 0.587 * green + 0.114 * blue)
    u = np.trunc(-0.169 * red - 0.331 * green + 0.5 * blue)
    v = np.trunc(0.5 * red - 0.419 * green - 0.081 * blue)
    return np.stack([y, u, v], axis=-1).astype(np.int64)


def _neighbors(array: np.ndarray) -> np.ndarray:
    """Stack w1..w9 with edge clamping, as the C loop does at borders."""

    height, width = array.shape[:2]
    pad = np.pad(array, ((1, 1), (1, 1)) + ((0, 0),) * (array.ndim - 2), mode="edge")
    return np.stack([pad[row : row + height, col : col + width] for row in range(3) for col in range(3)])


def scale(rgba: np.ndarray, factor: int) -> np.ndarray:
    """Scale one HxWx4 0..255 RGBA frame by ``factor`` (2..4). Returns int64 RGBA."""

    if factor not in _TABLES:
        raise ValueError(f"hqx supports factors {SCALES}, not {factor}")
    src = np.asarray(rgba, dtype=np.int64)
    height, width = src.shape[:2]
    near = _neighbors(src)
    yuv = _neighbors(_yuv(src))
    alpha = near[..., 3]

    def differs(left: int, right: int) -> np.ndarray:
        yuv_gap = np.any(np.abs(yuv[left] - yuv[right]) > _YUV_THRESHOLDS, axis=-1)
        alpha_gap = np.abs(alpha[left] - alpha[right]) > _ALPHA_THRESHOLD
        return alpha_gap | (yuv_gap & (alpha[left] > 0) & (alpha[right] > 0))

    pattern = np.zeros((height, width), dtype=np.intp)
    for bit, neighbor in enumerate(_RING):
        pattern |= differs(4, neighbor).astype(np.intp) << bit
    open_gate = np.stack([differs(*pair) for pair in _GATES] + [np.ones((height, width), dtype=bool)])
    alpha_last = np.moveaxis(alpha, 0, -1)
    rgb_near = near[..., :3]

    out = np.empty((height, factor, width, factor, 4), dtype=np.int64)
    for (row, col), (gates, weights) in _TABLES[factor].items():
        gate = np.take_along_axis(open_gate, gates[pattern][None], axis=0)[0]
        mix = weights[pattern, (~gate).astype(np.intp)] * alpha_last
        alpha_sum = mix.sum(axis=-1)
        rgb = np.einsum("hwk,khwc->hwc", mix, rgb_near) // np.maximum(alpha_sum, 1)[..., None]
        rgb[alpha_sum == 0] = 0
        out[:, row, :, col, :3] = rgb
        # Opaque: (255 * sum) // (255 * 16) is the C ">> 4" on each channel.
        out[:, row, :, col, 3] = alpha_sum >> 4
    return out.reshape(height * factor, width * factor, 4)
