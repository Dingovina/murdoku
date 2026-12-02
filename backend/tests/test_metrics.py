"""Tests for murdoku.metrics: family taxonomy, Shannon diversity edge
cases, per-family utility formulas (hand-computed on tiny boards), the
diversity gate, and the generator metadata block.

Utility expectations are derived by hand from the solver's static mask
machinery (Prepared) on a 3x3 board with 8 allowed cells — see
metrics_scenario() below.
"""

import math

import pytest

from murdoku.clues import KIND_ORDER
from murdoku.generator import (
    DIVERSITY_GATE,
    GenerationError,
    generate,
)
from murdoku.metrics import (
    DIVERSITY_MIN,
    FAMILIES,
    FAMILY_OF,
    clue_family,
    clue_utilities,
    compute_metrics,
    family_counts,
    passes_gate,
    shannon_diversity,
    utility_summary,
)
from murdoku.model import ObjectInstance, Room
from test_solver import build, people_tuple

import murdoku.generator as generator_module
import murdoku.metrics as metrics_module


# ----------------------------------------------------------------------
# builders
# ----------------------------------------------------------------------

def metrics_rooms():
    """3x3: 2x2 block, a 2-cell room, a 3-cell row (ids by corner order)."""
    return (
        Room(1, frozenset({(0, 0), (0, 1), (1, 0), (1, 1)})),
        Room(2, frozenset({(0, 2), (1, 2)})),
        Room(3, frozenset({(2, 0), (2, 1), (2, 2)})),
    )


def metrics_scenario(clues=()):
    """Wardrobe (full) at (0,1) removes that cell; carpet (partial) sits
    at (2,2).  8 allowed cells: (0,0),(0,2),(1,0),(1,1),(1,2) (rooms 1-2)
    and (2,0),(2,1),(2,2) (room 3)."""
    objects = (
        ObjectInstance("obj_1", "wardrobe", frozenset({(0, 1)})),
        ObjectInstance("obj_2", "carpet", frozenset({(2, 2)})),
    )
    return build(3, 3, metrics_rooms(), objects, people_tuple(2), clues)


def on(person, otype):
    return {"kind": "on", "person": person, "object_type": otype}


def room_count(room, op, count):
    return {"kind": "room_count", "room": room, "op": op, "count": count}


# ----------------------------------------------------------------------
# family taxonomy
# ----------------------------------------------------------------------

def test_taxonomy_covers_every_catalogue_kind():
    assert set(FAMILY_OF) == set(KIND_ORDER)
    # exactly the ten families from the SPEC §6 metrics subsection
    assert FAMILIES == (
        "on_object", "adjacent_object", "room_object", "adjacent_gender",
        "room_mates", "only_bearer", "directional", "same_room",
        "room_count", "no_empty_rooms",
    )
    assert {clue_family({"kind": kind}) for kind in KIND_ORDER} == \
        set(FAMILIES)


def test_family_counts_include_zero_families():
    clues = [
        on("suspect_1", "carpet"),
        {"kind": "south", "person": "suspect_1", "person2": "suspect_2"},
        {"kind": "south", "person": "suspect_2", "person2": "victim"},
        {"kind": "alone", "person": "suspect_1"},
        room_count(1, "le", 2),
    ]
    counts = family_counts(clues)
    assert counts == {
        "on_object": 1, "adjacent_object": 0, "room_object": 0,
        "adjacent_gender": 0, "room_mates": 1, "only_bearer": 0,
        "directional": 2, "same_room": 0, "room_count": 1,
        "no_empty_rooms": 0,
    }


# ----------------------------------------------------------------------
# Shannon diversity (Pielou evenness)
# ----------------------------------------------------------------------

def test_diversity_empty_and_single_clue():
    assert shannon_diversity([]) == 0.0
    assert shannon_diversity([on("suspect_1", "carpet")]) == 0.0


def test_diversity_single_family_is_zero():
    clues = [on("suspect_1", "carpet"), on("suspect_2", "carpet"),
             {"kind": "not_on", "person": "victim", "object_type": "carpet"}]
    assert shannon_diversity(clues) == 0.0


def test_diversity_uniform_over_k_families_is_one():
    for k in (2, 3, 10):
        clues = [on("suspect_1", "carpet") for _ in range(k)]
        # one clue per distinct family: overwrite the kinds pairwise
        families = FAMILIES[:k]
        patched = [dict(clues[i], kind=next(
            kind for kind in KIND_ORDER if FAMILY_OF[kind] == families[i]))
            for i in range(k)]
        assert shannon_diversity(patched) == pytest.approx(1.0)


def test_diversity_skewed_set_matches_formula():
    # 3 on_object + 1 room_count: normalized Shannon entropy by hand
    clues = [on("suspect_1", "carpet"), on("suspect_2", "carpet"),
             {"kind": "not_on", "person": "victim", "object_type": "sofa"},
             room_count(1, "le", 2)]
    p3, p1 = 3 / 4, 1 / 4
    expected = -(p3 * math.log(p3) + p1 * math.log(p1)) / math.log(2)
    assert shannon_diversity(clues) == pytest.approx(expected)


# ----------------------------------------------------------------------
# utility: cell-level families (hand-computed masks)
# ----------------------------------------------------------------------

def test_utility_on_clue_with_and_without_other_clues():
    # allowed = 8 cells.  Given the south clue, suspect_1's static mask is
    # rows 1-2 (6 cells); adding «on carpet» pins it to {(2,2)}.
    south = {"kind": "south", "person": "suspect_1", "person2": "suspect_2"}
    utils = clue_utilities(metrics_scenario(), [on("suspect_1", "carpet"),
                                               south])
    assert utils[0] == pytest.approx(1.0 - 1.0 / 6.0)
    # alone in the set: before = the bare allowed mask (8 cells)
    utils = clue_utilities(metrics_scenario(), [on("suspect_1", "carpet")])
    assert utils == [pytest.approx(1.0 - 1.0 / 8.0)]


def test_utility_pair_kind_sums_both_endpoints():
    on_clue = on("suspect_1", "carpet")
    south = {"kind": "south", "person": "suspect_1", "person2": "suspect_2"}
    # before: s1 pinned by on (1) + s2 bare (8); after: the south clue's
    # bounds propagation additionally caps suspect_2 at rows <= 1 (5 cells)
    utils = clue_utilities(metrics_scenario(), [on_clue, south])
    assert utils[1] == pytest.approx(1.0 - 6.0 / 9.0)
    same = {"kind": "same_room", "person": "suspect_1",
            "person2": "suspect_2"}
    utils = clue_utilities(metrics_scenario(), [on_clue, same])
    # same_room confines suspect_2 to suspect_1's room 3: 3 candidate cells
    assert utils[1] == pytest.approx(1.0 - 4.0 / 9.0)


def test_utility_informationally_redundant_clue_is_zero():
    # the wardrobe cell (0,1) is a full object: already outside allowed,
    # so «not_on wardrobe» removes nothing beyond the on-clue
    clue = {"kind": "not_on", "person": "suspect_1", "object_type": "wardrobe"}
    utils = clue_utilities(metrics_scenario(),
                           [on("suspect_1", "carpet"), clue])
    assert utils[1] == 0.0


def test_utility_empty_before_space_guard():
    # contradictory on-clues on the shared person.  The wardrobe cell is
    # outside allowed, so given the first clue the mask is already empty:
    # the guard returns 0.0 instead of dividing by zero.  The second clue
    # empties the single carpet cell that remains -> full utility 1.0.
    utils = clue_utilities(metrics_scenario(),
                           [on("suspect_1", "carpet"),
                            on("suspect_1", "wardrobe")])
    assert utils == [0.0, 1.0]


def test_utility_only_bearer_sums_all_people():
    # premise pins suspect_1 to the carpet (1 cell); the uniqueness half
    # removes that cell from suspect_2 and the victim (7 each):
    # 1 - 15/24
    clue = {"kind": "only_on", "person": "suspect_1", "object_type": "carpet"}
    utils = clue_utilities(metrics_scenario(), [clue])
    assert utils == [pytest.approx(1.0 - 15.0 / 24.0)]


def test_utility_alone_uses_d1_lower_bound_prune():
    # «alone in room» needs a room that may hold a single person: with
    # room 3 required to hold >= 2 people, only the 5 allowed cells of
    # rooms 1-2 remain for suspect_1
    clue = {"kind": "alone", "person": "suspect_1"}
    d1 = room_count(3, "ge", 2)
    utils = clue_utilities(metrics_scenario(), [clue, d1])
    assert utils[0] == pytest.approx(1.0 - 5.0 / 8.0)
    # the room_count side of the same pair: population space of room 3
    # shrinks from [0..3] to [2..3]
    assert utils[1] == pytest.approx(1.0 - 2.0 / 4.0)


# ----------------------------------------------------------------------
# utility: room-population families (D1/D2 proxies)
# ----------------------------------------------------------------------

def test_utility_room_count_upper_bound_user_example():
    """The ideas.md question: «не более 2 человек» next to «не менее 2» —
    the admissible population space [2..3] collapses to {2}."""
    ge2 = room_count(1, "ge", 2)
    le2 = room_count(1, "le", 2)
    utils = clue_utilities(metrics_scenario(),
                           [ge2, le2])
    assert utils[1] == pytest.approx(1.0 - 1.0 / 2.0)   # le given ge
    assert utils[0] == pytest.approx(1.0 - 1.0 / 3.0)   # ge given le
    # on its own, «не более 2» merely trims [0..3] to [0..2]
    utils = clue_utilities(metrics_scenario(), [le2])
    assert utils == [pytest.approx(1.0 - 3.0 / 4.0)]


def test_utility_room_count_ne_hole():
    # «не 3 человека» inside [2..3] excludes one population value
    ge2 = room_count(1, "ge", 2)
    ne3 = room_count(1, "ne", 3)
    utils = clue_utilities(metrics_scenario(), [ge2, ne3])
    assert utils[1] == pytest.approx(1.0 - 1.0 / 2.0)


def test_utility_no_empty_rooms_share_of_free_rooms():
    # room 1 is already forced to be occupied by the kept room_count;
    # the global clue newly constrains rooms 2 and 3 out of 3
    clue = {"kind": "no_empty_rooms"}
    utils = clue_utilities(metrics_scenario(),
                           [room_count(1, "ge", 1), clue])
    assert utils[1] == pytest.approx(2.0 / 3.0)
    # and it subsumes the weak room_count on room 1
    assert utils[0] == 0.0


def test_utility_summary_and_empty_list():
    assert utility_summary([]) == {"mean": 0.0, "min": 0.0, "max": 0.0}
    summary = utility_summary([0.25, 0.5, 1.0])
    assert summary["mean"] == pytest.approx(0.5833333)
    assert summary["min"] == 0.25
    assert summary["max"] == 1.0


def test_compute_metrics_block_shape():
    puzzle = metrics_scenario([on("suspect_1", "carpet"),
                               room_count(1, "le", 2)])
    metrics = compute_metrics(puzzle, list(puzzle.clues))
    assert metrics["diversity"] == pytest.approx(
        shannon_diversity(list(puzzle.clues)))
    assert metrics["family_counts"] == family_counts(list(puzzle.clues))
    assert metrics["utility"]["min"] == \
        pytest.approx(min(metrics["utility_per_clue"]))
    assert len(metrics["utility_per_clue"]) == len(puzzle.clues)
    assert all(0.0 <= u <= 1.0 for u in metrics["utility_per_clue"])


# ----------------------------------------------------------------------
# diversity gate
# ----------------------------------------------------------------------

def test_passes_gate_bounds():
    assert passes_gate(DIVERSITY_MIN["easy"], "easy")
    assert not passes_gate(DIVERSITY_MIN["easy"] - 0.001, "easy")
    assert passes_gate(1.0, "expert")
    assert not passes_gate(-0.1, "easy")
    monkey_bounds = {"easy": 0.5}
    original = dict(metrics_module.DIVERSITY_MIN)
    metrics_module.DIVERSITY_MIN.clear()
    metrics_module.DIVERSITY_MIN.update(monkey_bounds)
    try:
        assert passes_gate(0.5, "easy")
        assert not passes_gate(0.49, "easy")
    finally:
        metrics_module.DIVERSITY_MIN.clear()
        metrics_module.DIVERSITY_MIN.update(original)


def test_gate_rejects_attempts_below_threshold():
    """A diversity minimum no set can reach must exhaust the outer
    attempts; disabling the flag bypasses the thresholds entirely."""
    original_min = dict(DIVERSITY_MIN)
    DIVERSITY_MIN.clear()
    DIVERSITY_MIN.update({d: 2.0 for d in original_min})
    original_attempts = generator_module.OUTER_ATTEMPTS
    generator_module.OUTER_ATTEMPTS = 2
    try:
        generator_module.DIVERSITY_GATE = True
        with pytest.raises(GenerationError):
            generate(1, "easy")
        generator_module.DIVERSITY_GATE = False
        result = generate(1, "easy")
        assert result.meta["clue_count"] >= 1
    finally:
        generator_module.OUTER_ATTEMPTS = original_attempts
        generator_module.DIVERSITY_GATE = DIVERSITY_GATE
        DIVERSITY_MIN.clear()
        DIVERSITY_MIN.update(original_min)


# ----------------------------------------------------------------------
# generator metadata
# ----------------------------------------------------------------------

def test_generation_meta_contains_metrics():
    result = generate(3, "easy")
    puzzle = result.puzzle
    metrics = result.meta["metrics"]
    assert metrics == compute_metrics(puzzle, list(puzzle.clues))
    assert metrics["diversity"] >= DIVERSITY_MIN["easy"]
    assert metrics["family_counts"] == family_counts(list(puzzle.clues))
    assert all(0.0 <= u <= 1.0 for u in metrics["utility_per_clue"])
    assert len(metrics["utility_per_clue"]) == result.meta["clue_count"]
    assert 0.0 <= metrics["utility"]["mean"] <= 1.0
    assert 0.0 <= metrics["utility"]["min"] <= metrics["utility"]["max"] <= 1.0


def test_generation_metrics_are_deterministic():
    a = generate(7, "medium").meta["metrics"]
    b = generate(7, "medium").meta["metrics"]
    assert a == b
