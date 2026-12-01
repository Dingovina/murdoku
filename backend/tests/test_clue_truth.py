"""Tests for murdoku.clue_truth: the canonical placement evaluator.

Cross-checked against the independent direct-semantics evaluator in
test_clues on generated puzzles (kept clues AND mutated placements), plus
unit coverage of the SPEC §3 rule checks and the alternative-win helpers.
"""

from itertools import permutations

from murdoku.clue_truth import (
    TruthContext,
    placement_satisfies,
    unique_killer,
)
from murdoku.generator import generate
from murdoku.model import ObjectInstance, Person, Puzzle, Room
from murdoku.solver import solutions
from test_clues import clue_is_true, scenario_puzzle, scenario_rooms


def _tuples(solution: dict) -> dict:
    """Placement with tuple cells (the clue_truth input convention)."""
    return {pid: tuple(cell) for pid, cell in solution.items()}


def _cross_check_clue_holds(difficulty, seed, placements):
    """clue_holds must agree with the independent evaluator everywhere."""
    result = generate(seed, difficulty)
    puzzle = result.puzzle
    ctx = TruthContext(puzzle)
    for clue in puzzle.clues:
        for name, placement in placements.items():
            got = ctx.clue_holds(clue, placement)
            want = clue_is_true(puzzle, placement, clue)
            assert got == want, (
                f"{difficulty} seed={seed} [{name}] clue={clue}: "
                f"clue_truth={got}, independent={want}")


def _swapped(solution, pid_a, pid_b):
    """Placement with two people's cells exchanged (always stays on valid
    room cells, unlike blind shifts that can land in voids)."""
    out = dict(solution)
    out[pid_a], out[pid_b] = solution[pid_b], solution[pid_a]
    return out


def test_clue_holds_agrees_with_independent_evaluator():
    result = generate(3, "easy")
    solution = _tuples(result.solution)
    _cross_check_clue_holds("easy", 3, {
        "solution": solution,
        "swapped s1/s2": _swapped(solution, "suspect_1", "suspect_2"),
        "swapped s1/victim": _swapped(solution, "suspect_1", "victim"),
    })


def test_clue_holds_agrees_on_hard_puzzle():
    result = generate(1, "hard")
    solution = _tuples(result.solution)
    _cross_check_clue_holds("hard", 1, {
        "solution": solution,
        "swapped s2/s3": _swapped(solution, "suspect_2", "suspect_3"),
        "swapped s1/victim": _swapped(solution, "suspect_1", "victim"),
    })


def test_rules_ok_rejects_bad_placements():
    result = generate(3, "easy")
    puzzle = result.puzzle
    ctx = TruthContext(puzzle)
    good = _tuples(result.solution)
    assert ctx.rules_ok(good)

    # off-field coords: "not ok", never an exception
    off_field = dict(good)
    off_field["suspect_1"] = (-1, 0)
    assert not ctx.rules_ok(off_field)

    # duplicate row (target cell is allowed, so the row rule is the breaker)
    victim_row = good["victim"][0]
    for cell in sorted(puzzle.allowed_cells()):
        if cell[0] == victim_row and cell != good["victim"] \
                and all(cell != good[pid] for pid in puzzle.people_ids()):
            dup_row = dict(good)
            dup_row["suspect_1"] = cell
            assert not ctx.rules_ok(dup_row)
            break
    else:
        raise AssertionError("no duplicate-row probe cell found")


def test_unique_killer_and_placement_satisfies():
    result = generate(3, "easy")
    puzzle = result.puzzle
    solution = _tuples(result.solution)
    killer = unique_killer(puzzle, solution)
    assert killer in puzzle.suspect_ids()
    assert placement_satisfies(puzzle, solution)
    # every solver solution satisfies rules and clues
    for sol in solutions(puzzle, 5):
        assert placement_satisfies(puzzle, _tuples(sol))


def test_unique_killer_requires_exactly_one_suspect_with_victim():
    """Synthetic 3x3 scenario: 0 or 2 suspects in the victim's room -> None."""
    puzzle = scenario_puzzle()  # room 1: (0,0),(0,1),(1,0),(1,1); room 3: row 2
    # victim in room 1, both suspects in room 3 -> nobody with the victim
    alone = {"suspect_1": (2, 0), "suspect_2": (2, 2), "victim": (0, 0)}
    assert unique_killer(puzzle, alone) is None
    # victim in room 1 with BOTH suspects -> ambiguous
    crowded = {"suspect_1": (1, 1), "suspect_2": (0, 1), "victim": (0, 0)}
    assert unique_killer(puzzle, crowded) is None
    # victim in room 1 with exactly suspect_1 -> suspect_1
    clean = {"suspect_1": (1, 1), "suspect_2": (2, 2), "victim": (0, 0)}
    assert unique_killer(puzzle, clean) == "suspect_1"


def _only_units_puzzle():
    """3x3: TWO sofa instances (rooms 2 and 3) plus an armchair in room 1 —
    unit semantics for ``alone`` and the B5 ``only_*`` kinds."""
    objects = (
        ObjectInstance("obj_1", "sofa", frozenset({(0, 2)})),      # room 2
        ObjectInstance("obj_2", "sofa", frozenset({(2, 0)})),      # room 3
        ObjectInstance("obj_3", "armchair", frozenset({(0, 1)})),  # room 1
    )
    puzzle = Puzzle(3, 3, scenario_rooms(), objects,
                    (Person("suspect_1", "Пётр", 101, "m"),
                     Person("suspect_2", "Анна", 102, "f"),
                     Person("victim", "Борис", 103, "m")), ())
    puzzle.validate()
    return puzzle


def test_alone_and_only_kind_semantics():
    """Unit semantics of the B4-negation and B5 kinds (clue truth only —
    the placements below need not satisfy the §3 murder rule)."""
    puzzle = _only_units_puzzle()
    ctx = TruthContext(puzzle)

    def holds(clue, placement):
        return ctx.clue_holds(clue, placement)

    # both sofas occupied by two different people: the sofa type has no
    # lone on/room bearer, and standing ON it is never «рядом»
    both = {"suspect_1": (2, 0), "suspect_2": (1, 1), "victim": (0, 2)}
    assert not holds({"kind": "only_on", "person": "suspect_1",
                      "object_type": "sofa"}, both)
    assert not holds({"kind": "only_room_has_object", "person": "suspect_1",
                      "object_type": "sofa"}, both)
    assert not holds({"kind": "only_adjacent", "person": "suspect_1",
                      "object_type": "sofa"}, both)
    # premise false: room 1 holds no sofa
    assert not holds({"kind": "only_room_has_object", "person": "suspect_2",
                      "object_type": "sofa"}, both)
    # s1 in room 3 with nobody else there; s2 alone in room 1
    assert holds({"kind": "alone", "person": "suspect_1"}, both)
    assert holds({"kind": "alone", "person": "suspect_2"}, both)
    assert not holds({"kind": "not_alone", "person": "suspect_1"}, both)

    # the victim stands ON the other sofa — never «рядом» (own-cell rule) —
    # so s2 at (2,1) is the lone adjacent bearer; rooms 2 and 3 both hold a
    # sofa, so no lone room holder exists
    near = {"suspect_1": (1, 0), "suspect_2": (2, 1), "victim": (0, 2)}
    assert holds({"kind": "only_adjacent", "person": "suspect_2",
                  "object_type": "sofa"}, near)
    assert not holds({"kind": "only_adjacent", "person": "victim",
                      "object_type": "sofa"}, near)
    assert not holds({"kind": "only_room_has_object", "person": "suspect_2",
                      "object_type": "sofa"}, near)
    assert holds({"kind": "alone", "person": "suspect_1"}, near)

    # same-room sharing: the victim in s1's room kills the room-level
    # uniqueness ("other person's room" is the same room) and, being
    # adjacent to the same armchair, the adjacent uniqueness too
    same = {"suspect_1": (1, 1), "suspect_2": (2, 2), "victim": (0, 0)}
    assert not holds({"kind": "only_room_has_object", "person": "suspect_1",
                      "object_type": "armchair"}, same)
    assert not holds({"kind": "only_adjacent", "person": "suspect_1",
                      "object_type": "armchair"}, same)
    assert not holds({"kind": "alone", "person": "suspect_1"}, same)
    assert holds({"kind": "alone", "person": "suspect_2"}, same)

    # lone on-bearers on the scenario puzzle (single armchair/sofa/bed)
    solution = {"suspect_1": (1, 1), "suspect_2": (2, 2), "victim": (0, 0)}
    sctx = TruthContext(scenario_puzzle())
    assert sctx.clue_holds({"kind": "only_on", "person": "suspect_1",
                            "object_type": "armchair"}, solution)
    assert sctx.clue_holds({"kind": "only_on", "person": "suspect_2",
                            "object_type": "sofa"}, solution)
    # the evaluator counts any person — the victim can be a (never emitted)
    # lone bearer too
    assert sctx.clue_holds({"kind": "only_on", "person": "victim",
                            "object_type": "bed"}, solution)
    assert sctx.clue_holds({"kind": "only_adjacent", "person": "suspect_1",
                            "object_type": "bed"}, solution)
    assert sctx.clue_holds({"kind": "only_room_has_object",
                            "person": "suspect_2",
                            "object_type": "sofa"}, solution)
    assert not sctx.clue_holds({"kind": "alone", "person": "suspect_1"},
                               solution)
    assert sctx.clue_holds({"kind": "alone", "person": "suspect_2"}, solution)

    # a person on a void cell has no room -> alone is false (mirrors
    # not_alone's ``room is None`` verdict)
    void_rooms = (
        Room(1, frozenset({(0, 0), (0, 1), (1, 0)})),
        Room(2, frozenset({(0, 2), (1, 2), (2, 2)})),
        Room(3, frozenset({(2, 0), (2, 1)})),
    )
    void_puzzle = Puzzle(3, 3, void_rooms, (), puzzle.people, ())
    void_ctx = TruthContext(void_puzzle)
    assert not void_ctx.clue_holds(
        {"kind": "alone", "person": "suspect_1"},
        {"suspect_1": (1, 1), "suspect_2": (0, 0), "victim": (2, 2)})


def test_only_and_alone_agree_with_independent_evaluator():
    """The canonical evaluator and the independent test evaluator agree on
    every distinct-rows/cols placement of the units puzzle (exhaustive)."""
    puzzle = _only_units_puzzle()
    ctx = TruthContext(puzzle)
    clue_set = (
        {"kind": "alone", "person": "suspect_1"},
        {"kind": "alone", "person": "suspect_2"},
        {"kind": "not_alone", "person": "suspect_2"},
        {"kind": "only_on", "person": "suspect_1", "object_type": "sofa"},
        {"kind": "only_on", "person": "suspect_2", "object_type": "armchair"},
        {"kind": "only_adjacent", "person": "suspect_1",
         "object_type": "armchair"},
        {"kind": "only_adjacent", "person": "suspect_2",
         "object_type": "sofa"},
        {"kind": "only_room_has_object", "person": "suspect_1",
         "object_type": "armchair"},
        {"kind": "only_room_has_object", "person": "suspect_2",
         "object_type": "sofa"},
    )
    cells = sorted(puzzle.allowed_cells())
    pids = puzzle.people_ids()
    for combo in permutations(cells, len(pids)):
        placement = dict(zip(pids, combo))
        for clue in clue_set:
            got = ctx.clue_holds(clue, placement)
            want = clue_is_true(puzzle, placement, clue)
            assert got == want, (clue, placement)


def test_from_dict_roundtrip_matches_evaluation():
    """The token-embedded puzzle dict evaluates identically after from_dict."""
    result = generate(3, "easy")
    restored = Puzzle.from_dict(result.puzzle.to_dict())
    solution = _tuples(result.solution)
    assert placement_satisfies(restored, solution)
    assert unique_killer(restored, solution) == unique_killer(result.puzzle, solution)
