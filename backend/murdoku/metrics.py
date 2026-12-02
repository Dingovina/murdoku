"""Clue-set quality metrics (ideas.md v2, ARCHITECTURE §7).

Two numbers describe a kept clue set without any solution-counting probes:

**Diversity** — Pielou evenness of the kept set over a fixed family
taxonomy: Shannon entropy of the family shares, normalized by the entropy
of the uniform distribution over the families PRESENT in the set.  1.0 =
evenly spread across the present families, 0.0 = every clue from one
family (and for an empty/single-clue set).  Normalizing over present
families (not over the whole taxonomy) keeps the number comparable across
difficulties: a 6-person easy board cannot emit kinds like ``alone`` or
``only_*`` at all, and a fixed ``ln(#families)`` denominator would punish
it for that.

**Utility** — per-clue relative reduction of the candidate space the clue
achieves ON TOP of the other kept clues (the ideas.md «коэффициент
полезности»: how many candidate cells/places stop fitting the clue's
person).  The space is measured statically, reusing the solver's
``Prepared`` mask machinery, so a utility pass costs one ``Prepared``
build per clue and no search:

- cell-level families (A/B on/not_on/adjacent/not_adjacent,
  room_has/not_has_object, B3 adjacent_gender, B4 not_alone/alone, B5
  only_*): the affected persons' candidate-cell masks under the other
  kept clues (before) vs under the whole kept set (after);
  ``utility = 1 - |after| / |before|``.  Affected persons: the named
  ``person`` for A/B/B3/B4; ALL people for ``only_*`` (the premise
  restricts the named person, the uniqueness half forbids the predicate
  to everyone else); the ``person``+``person2`` pair for C kinds (the
  static C-clue bounds propagation folds the relation into both masks).
- ``room_count`` (D1) has no per-person static cell effect (the D1
  capacity applies dynamically during the search), so the documented
  proxy narrows the ROOM POPULATION space instead: the admissible
  population interval of the clue's room implied by the other kept
  D-clues (interval ends + ``ne`` holes) vs under the whole kept set;
  ``utility = 1 - |after| / |before|`` over admissible population
  values.  This answers the user's «не более 2 человек» case: next to a
  «не менее 2 человек» clue the space [2..N] collapses to {2} — high
  utility; without other D-clues on the room the space [0..N] shrinks to
  [0..2] — moderate utility.
- ``no_empty_rooms`` (D2) is a bundle of per-room lower bounds, so the
  proxy is the share of rooms whose admissible population lower bound it
  raises from 0 to 1 given the other kept clues (0.0 when every room is
  already forced to be occupied).

A clue that is informationally redundant given the kept set scores 0.0
(uniqueness is a global property — a clue kept only for the uniqueness
gate may still score 0).

Pure functions over ``Puzzle`` + clue dicts; deterministic; stdlib only.
"""

import math

from . import solver
from .model import Puzzle

# Family taxonomy: clue kinds grouped by deductive mechanism (ideas.md
# diversity coefficient).  Ten families; every catalogue kind maps to
# exactly one.  Order is stable and used by ``family_counts``.
FAMILY_OF: dict[str, str] = {
    "on": "on_object",
    "not_on": "on_object",
    "adjacent": "adjacent_object",
    "not_adjacent": "adjacent_object",
    "room_has_object": "room_object",
    "room_not_has_object": "room_object",
    "adjacent_gender": "adjacent_gender",
    "not_alone": "room_mates",
    "alone": "room_mates",
    "only_on": "only_bearer",
    "only_adjacent": "only_bearer",
    "only_room_has_object": "only_bearer",
    "south": "directional",
    "north": "directional",
    "east": "directional",
    "west": "directional",
    "same_room": "same_room",
    "not_same_room": "same_room",
    "room_count": "room_count",
    "no_empty_rooms": "no_empty_rooms",
}
FAMILIES: tuple[str, ...] = tuple(dict.fromkeys(FAMILY_OF.values()))

# kinds whose utility is the summed cell-mask reduction over person+person2
_PAIR_KINDS = frozenset({
    "south", "north", "east", "west", "same_room", "not_same_room",
})

# Diversity gate thresholds (ideas.md): an attempt whose kept-set diversity
# falls below the per-difficulty minimum is rejected by the generator (one
# outer attempt is lost — a full prune — so thresholds are calibrated
# conservatively on measured distributions; see
# scripts/bench_clue_metrics.py).  Values are the measured p05 quantiles of
# the pre-gate diversity distribution (40 seeds per difficulty, 2026-12-02:
# easy [0.809..0.977] med 0.929, medium [0.832..0.986] med 0.938,
# hard [0.847..0.976] med 0.929, expert [0.804..0.976] med 0.928), i.e. the
# gate rejects the worst ~5% of attempts per difficulty.  The generator-side
# on/off switch lives in generator.py (MURDOKU_NO_DIVERSITY_GATE).
DIVERSITY_MIN: dict[str, float] = {
    "easy": 0.838,
    "medium": 0.843,
    "hard": 0.877,
    "expert": 0.851,
}


def clue_family(clue: dict) -> str:
    """Family of a clue kind (taxonomy above)."""
    return FAMILY_OF[clue["kind"]]


def family_counts(clues: list[dict]) -> dict[str, int]:
    """Kept-set size per family, all families present (zeros included)."""
    counts = dict.fromkeys(FAMILIES, 0)
    for clue in clues:
        counts[FAMILY_OF[clue["kind"]]] += 1
    return counts


def shannon_diversity(clues: list[dict]) -> float:
    """Pielou evenness of the kept set over the family taxonomy.

    ``H = -sum(p_f * ln p_f)`` over the family shares, normalized by
    ``ln(k)`` where ``k`` is the number of DISTINCT families present.
    Empty and single-family sets return 0.0; a perfectly even spread
    over ``k >= 2`` families returns 1.0.
    """
    present = [c for c in family_counts(clues).values() if c > 0]
    k = len(present)
    if k <= 1:
        return 0.0
    n = sum(present)
    entropy = 0.0
    for c in present:
        p = c / n
        entropy -= p * math.log(p)
    return entropy / math.log(k)


def clue_utilities(puzzle: Puzzle, clues: list[dict]) -> list[float]:
    """Per-clue utility (same order as ``clues``), defined per family in
    the module docstring.  ``puzzle`` supplies the board; ``clues`` need
    not equal ``puzzle.clues`` (the full-set context is rebuilt from the
    list).  Costs one solver ``Prepared`` build per clue (shared
    ``Geometry``, no search) — no solution counting."""
    if not clues:
        return []
    geometry = solver.Geometry(puzzle)
    full = Puzzle(puzzle.width, puzzle.height, puzzle.rooms, puzzle.objects,
                  puzzle.people, tuple(clues))
    after = solver.Prepared(full, geometry).base
    n_people = len(puzzle.people)
    utils = []
    for i, clue in enumerate(clues):
        probe = Puzzle(puzzle.width, puzzle.height, puzzle.rooms,
                       puzzle.objects, puzzle.people,
                       tuple(clues[:i] + clues[i + 1:]))
        before = solver.Prepared(probe, geometry).base
        utils.append(_utility(clue, clues, before, after, puzzle, n_people))
    return utils


def utility_summary(utilities: list[float]) -> dict:
    """Mean/min/max of per-clue utilities (zeros for an empty list)."""
    if not utilities:
        return {"mean": 0.0, "min": 0.0, "max": 0.0}
    return {
        "mean": sum(utilities) / len(utilities),
        "min": min(utilities),
        "max": max(utilities),
    }


def compute_metrics(puzzle: Puzzle, clues: list[dict]) -> dict:
    """The metadata metrics block for a kept set: diversity, per-family
    counts, utility summary and per-clue utilities (all floats rounded
    to 4 decimals for stable metadata)."""
    utilities = clue_utilities(puzzle, clues)
    return {
        "diversity": round(shannon_diversity(clues), 4),
        "family_counts": family_counts(clues),
        "utility": {key: round(value, 4)
                    for key, value in utility_summary(utilities).items()},
        "utility_per_clue": [round(u, 4) for u in utilities],
    }


def passes_gate(diversity: float, difficulty: str) -> bool:
    """True when ``diversity`` clears the per-difficulty minimum."""
    return diversity >= DIVERSITY_MIN[difficulty]


# ----------------------------------------------------------------------
# per-family utility formulas
# ----------------------------------------------------------------------

def _utility(clue: dict, kept_clues: list[dict],
             before: list[int], after: list[int],
             puzzle: Puzzle, n_people: int) -> float:
    kind = clue["kind"]
    if kind == "room_count":
        room = clue["room"]
        before_size = _population_size(_other_clues(clue, kept_clues),
                                       room, n_people)
        after_size = _population_size(kept_clues, room, n_people)
        return _ratio(before_size, after_size)
    if kind == "no_empty_rooms":
        others = _other_clues(clue, kept_clues)
        free = sum(1 for room in puzzle.rooms
                   if _population_bounds(others, room.id, n_people)[0] == 0)
        total = len(puzzle.rooms)
        return free / total if total else 0.0
    indices = _affected_indices(clue, puzzle)
    if indices is None:
        return 0.0
    before_sum = sum(before[i].bit_count() for i in indices)
    after_sum = sum(after[i].bit_count() for i in indices)
    return _ratio(before_sum, after_sum)


def _other_clues(clue: dict, kept_clues: list[dict]) -> list[dict]:
    """The kept set minus one clue (by identity, falling back to equality
    — the same rule ``clues.prune_clues`` uses)."""
    for i, item in enumerate(kept_clues):
        if item is clue:
            return kept_clues[:i] + kept_clues[i + 1:]
    for i, item in enumerate(kept_clues):
        if item == clue:
            return kept_clues[:i] + kept_clues[i + 1:]
    return list(kept_clues)


def _affected_indices(clue: dict, puzzle: Puzzle) -> list[int] | None:
    """Candidate-mask positions the clue constrains statically, or None
    when the clue references nobody from ``puzzle.people``."""
    index = {pid: i for i, pid in enumerate(puzzle.people_ids())}
    kind = clue["kind"]
    if kind in ("only_on", "only_adjacent", "only_room_has_object"):
        return list(range(len(puzzle.people)))  # premise + full complement
    pids = ([clue["person"], clue["person2"]] if kind in _PAIR_KINDS
            else [clue["person"]])
    indices = [index[pid] for pid in pids if pid in index]
    return indices or None


def _ratio(before: int, after: int) -> float:
    """``1 - after / before`` with the empty-space guard (0.0)."""
    if before <= 0:
        return 0.0
    return 1.0 - after / before


# D1 admissible-population space: interval ends per op (SPEC §4 D1) plus
# the excluded point of ``ne`` ("no interval" — a hole inside [0, N]).

def _population_bounds(clue_list: tuple[dict, ...] | list[dict],
                       room_id: int, n_people: int) -> tuple[int, int, set]:
    """(lo, hi, holes): the admissible population of ``room_id`` implied by
    the room_count clues of that room and ``no_empty_rooms``."""
    lo, hi = 0, n_people
    holes: set[int] = set()
    for clue in clue_list:
        kind = clue.get("kind")
        if kind == "room_count" and clue.get("room") == room_id:
            op, k = clue.get("op"), clue.get("count")
            if op == "eq":
                lo, hi = max(lo, k), min(hi, k)
            elif op == "le":
                hi = min(hi, k)
            elif op == "lt":
                hi = min(hi, k - 1)
            elif op == "ge":
                lo = max(lo, k)
            elif op == "gt":
                lo = max(lo, k + 1)
            elif op == "ne":  # exclude exactly one population value
                holes.add(k)
        elif kind == "no_empty_rooms":
            lo = max(lo, 1)
    return lo, hi, holes


def _population_size(clue_list: tuple[dict, ...] | list[dict],
                     room_id: int, n_people: int) -> int:
    lo, hi, holes = _population_bounds(clue_list, room_id, n_people)
    if hi < lo:
        return 0
    return hi - lo + 1 - sum(1 for k in holes if lo <= k <= hi)
