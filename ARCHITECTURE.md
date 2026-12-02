# Murdoku — Architecture & Contracts (v1)

Single source of truth for **technical** contracts: stack, module APIs, data formats.
Game rules live in `SPEC.md` (Russian) — if SPEC and this file disagree on *game rules*,
SPEC wins; report the discrepancy to the orchestrator instead of silently picking one.

## 0. Stages

| Stage | Scope | Depends on |
|---|---|---|
| 1 | `backend/murdoku/model.py`, `backend/murdoku/solver.py` + tests + bench | — |
| 2 | `backend/murdoku/clues.py`, `backend/murdoku/generator.py` + tests | 1 |
| 3 | `backend/murdoku/server/` (`app.py`, `tokens.py`) + tests | 1 (contracts only) |
| 4 | `frontend/` (static SPA, mock API mode) | contracts only |
| 5 | Integration, e2e, polish | 1–4 |

Agents never `git commit` — the orchestrator reviews and commits.

## 1. Stack

- Python >= 3.12 (3.15 in this env). Core (model/solver/generator/clues): **stdlib only**.
  External libraries for the core are sanctioned by the user (2026-12-01, ideas.md)
  and are adopted deliberately: as an optional extra with a pure-stdlib fallback,
  determinism untouched. The first candidate — an OR-tools CP-SAT solver engine —
  was evaluated and rejected on measurement (2026-12-01, see §6), so the core
  currently ships with no third-party dependency of its own.
- Server: **Starlette + uvicorn** (no pydantic), tokens via `cryptography` Fernet.
- Frontend: **vanilla JS ES-modules**, no build step, served by the backend as static files.
- Backend tests: pytest. Frontend pure-logic tests: `node --test`.
- venv lives at repo root: `.venv/` (project installed editable: `.venv/bin/pip install -e 'backend[dev]'`).
  Run backend tests: `cd backend && ../.venv/bin/python -m pytest -q`.

## 2. Repository layout

```
backend/
  pyproject.toml
  murdoku/
    __init__.py
    model.py          # stage 1: object registry, dataclasses, validation, (de)serialization
    solver.py         # stage 1: count_solutions / solutions
    clues.py          # stage 2: enumeration of true clues + greedy pruning
    generator.py      # stage 2: full pipeline
    metrics.py        # clue-set quality metrics: diversity, utility, gate thresholds
    server/
      __init__.py
      app.py          # stage 3: Starlette app, routes, static mount, __main__ entry
      tokens.py       # stage 3: Fernet token make/read
  tests/              # pytest
  scripts/
    bench_solver.py       # stage 1 benchmark
    bench_generator.py    # generator wall-time benchmark
    bench_clue_metrics.py # clue-set metric distributions / gate calibration
    export_clue_fixtures.py  # frontend contract fixtures
frontend/
  index.html
  styles.css
  js/
    main.js           # app state, wiring, DOM
    api.js            # fetch wrappers, mock switch (?mock=1)
    mock.js           # in-browser mock of the API (UI development / offline demo)
    board.js          # board rendering, drag&drop, clicks
    clues.js          # clueToText + pluralization + person inflection (pure, DOM-free)
    portraits.js      # portrait derivation from portrait_seed (pure, DOM-free)
  tests/              # node --test for pure-logic modules (*.test.mjs)
```

## 3. Domain model (`murdoku/model.py`)

```python
Cell = tuple[int, int]          # (r, c); r=0 top row, c=0 left column

@dataclass(frozen=True)
class ObjectTypeDef:
    id: str          # registry key, see table below
    cls: str         # "full" | "partial"
    size: int        # 1, or 2 for bed (always exactly 2)
    mergeable: bool  # visual merging only (table, carpet)

OBJECT_TYPES: dict[str, ObjectTypeDef]   # insertion order = registry order
OBJECT_TYPE_IDS: tuple[str, ...]

@dataclass(frozen=True)
class Room:
    id: int                       # 1..R, dense, sorted by corner cell (SPEC §1)
    cells: frozenset[Cell]
    name: str = ""                # display nominative ("Спальня"); "" = unnamed
    forms: dict = ...             # {"gen", "prep"}; display metadata only
    @property
    def corner(self) -> Cell      # min (r, c) lexicographic

@dataclass(frozen=True)
class ObjectInstance:
    id: str                       # "obj_1".. (dense in generation order)
    type: str                     # key in OBJECT_TYPES
    cells: frozenset[Cell]        # bed: 2 orthogonally adjacent cells, same room

@dataclass(frozen=True)
class Person:
    id: str                       # "suspect_1".. "suspect_{N-1}", victim id == "victim"
    name: str                     # real Russian name (curated pool) or legacy placeholder
    portrait_seed: int            # 0 .. 2**32-1
    gender: str = ""              # "" | "m" | "f"
    forms: dict = ...             # {"gen", "prep"}; display metadata only

@dataclass(frozen=True)
class Puzzle:
    width: int
    height: int
    rooms: tuple[Room, ...]           # sorted by id
    objects: tuple[ObjectInstance, ...]
    people: tuple[Person, ...]        # suspects in numeric order, victim LAST
    clues: tuple[dict, ...]           # plain dicts, SPEC §4 clue format

    # derived helpers (lru_cache-friendly, pure):
    def playable_cells(self) -> frozenset[Cell]          # union of room cells
    def room_of(self, cell: Cell) -> Room | None
    def object_at(self, cell: Cell) -> ObjectInstance | None
    def allowed_cells(self) -> frozenset[Cell]           # playable minus full-object cells
    def suspect_ids(self) -> list[str]                   # ["suspect_1", ...]
    def people_ids(self) -> list[str]                    # suspects then "victim"
    def validate(self) -> None                           # raises PuzzleValidationError(ValueError)
    def to_dict(self) -> dict                            # SPEC §4 JSON
    @classmethod
    def from_dict(cls, d: dict) -> "Puzzle"              # strict, validating
```

Registry (ids are English; RU display forms are a frontend concern, see §5):

| id | RU (nominative) | class | size | mergeable |
|---|---|---|---|---|
| `table` | стол | full | 1 | yes |
| `tv` | телевизор | full | 1 | no |
| `wardrobe` | шкаф | full | 1 | no |
| `fridge` | холодильник | full | 1 | no |
| `bed` | кровать | partial | 2 | no |
| `carpet` | ковёр | partial | 1 | yes |
| `armchair` | кресло | partial | 1 | no |
| `sofa` | диван | partial | 1 | no |

`validate()` checks (raise `PuzzleValidationError` with a descriptive message):
- dimensions ≥ 1; room/object cells inside bounds;
- room cell sets pairwise disjoint; room ids dense 1..R and ordered by corner;
  each room orthogonally connected (SPEC §1 — room = maximal connected cell set);
- objects: known type; cells pairwise disjoint across all objects; all cells of an
  instance in one room; bed == 2 orth-adjacent cells; object ids dense `obj_i`;
- people: ≥ 3; suspect ids `suspect_1..suspect_{N-1}` in order; exactly one `victim`
  last; portrait_seed in `0..2**32-1`; names are non-empty and pairwise distinct
  (format is free — real names or legacy placeholders); `gender ∈ {"", "m", "f"}`;
  `forms` maps a subset of {gen, prep} to non-empty strings; room names are
  distinct when non-empty;
- clues: kind in the whitelist; only the allowed fields present with correct types;
  referenced room id / person ids / object_type exist; `person != person2`;
  `count >= 0`; `op ∈ {eq,ne,gt,ge,lt,le}`.

Clue `kind` whitelist (exact strings):
`on, not_on, adjacent, not_adjacent, room_has_object, room_not_has_object,
adjacent_gender, not_alone, alone, only_on, only_adjacent, only_room_has_object,
south, north, east, west, same_room, not_same_room,
room_count, no_empty_rooms`.

Clue dict fields: `person`, `person2` (person ids), `object_type` (registry id),
`gender` (`"m"`/`"f"`, only `adjacent_gender`), `room` (int room id), `count` (int),
`op` (str). `not_alone` / `alone` carry only `person`; the `only_*` kinds carry
`person` + `object_type`; `no_empty_rooms` has no extra fields.

`adjacent_gender` semantics (SPEC §4 B3): the person's room holds ANOTHER person
of the given gender — any person counts (victim included, both for truth and for
emission; its gender is public knowledge, and the clue never names the victim by
id). Same-room, not orth-adjacent cells: two people can never occupy
orth-adjacent cells because the distinct-rows/cols rule forbids sharing a row or
column — hence the RU wording «в одной комнате», not «рядом». For suspect-only
rooms the full set already contains the stronger
same_room clue, so the emission's genuinely new information is exactly the
murder-room hints (victim-only rooms).

`not_alone` semantics (SPEC §4 B4): the person's room holds at least one OTHER
person (any, victim included). Weaker than `adjacent_gender` (no gender named)
and fully covered by it over the full set, so it never shifts the uniqueness
gate — emitted as a player-facing weaker variant (ideas.md utility metrics).

`alone` semantics (SPEC §4 B4 negation): the person's room holds NO other
person (the victim counts as "other"). Stronger than every C3 incident to the
person (it implies all `not_same_room(P, ·)`) and implies the person is
neither in the murder room nor the killer — a nice player deduction.

`only_on` / `only_adjacent` / `only_room_has_object` semantics (SPEC §4 B5):
the person satisfies the base predicate («on O» / the §4 same-room «adjacent
to O» / «the person's room holds O») and NO other person does — "no other"
counts ALL people, the victim included (mirrors B3/B4; the victim is never
named by id). The premise is part of the clue: a person failing the base
predicate makes the whole clue false (clue_truth never throws for well-formed
clues). For `only_room_has_object` a room-mate shares the person's room, so a
shared object room kills the clue for everyone in it.

## 4. Puzzle JSON

Exactly as SPEC §4: `{"width", "height", "rooms": [{"id", "cells": [{"r","c"}],
"name"?, "forms"?}], "objects": [{"id","type","cells":[...]}],
"people": [{"id","name","portrait_seed", "gender"?, "forms"?}], "clues": [...]}`.
Cell lists sorted by (r, c) for deterministic output. No solution in it.

## 5. Russian clue text (frontend `js/clues.js`, pure functions)

```js
clueToText(clue, /* map person_id -> person */, /* optional map room_id -> room */)
    -> string   // no trailing period
peopleForm(k)      // "человек" | "человека" | "человек"  (1; 2–4; 5+; 11–14 → человек)
personGenitive(name) // legacy heuristic decline ("Подозреваемый_3" -> "Подозреваемого_3")
```

Names and inflection (ideas.md v2): the puzzle JSON carries `gender` and explicit
`forms` {gen, prep} for people and `name`/`forms` for rooms; `clueToText` prefers
them (`была` for `gender === "f"`; «южнее Дарьи»; «В спальне было…») and falls back
to the legacy placeholders/heuristics when the fields are absent. Rooms never get
a capital letter mid-sentence («В» is the capitalized word).

Object RU forms (used by templates):

| id | nom (где есть …) | prep (был на …) | instr (рядом с/со …) | gen (нет …) |
|---|---|---|---|---|
| table | стол | столе | со столом | стола |
| tv | телевизор | телевизоре | с телевизором | телевизора |
| wardrobe | шкаф | шкафу | со шкафом | шкафа |
| fridge | холодильник | холодильнике | с холодильником | холодильника |
| bed | кровать | кровати | с кроватью | кровати |
| carpet | ковёр | ковре | с ковром | ковра |
| armchair | кресло | кресле | с креслом | кресла |
| sofa | диван | диване | с диваном | дивана |

Templates (P = person name, Q = personGenitive(person2)):

| kind | text |
|---|---|
| on | `{P} был на {prep}` |
| not_on | `{P} был не на {prep}` |
| adjacent | `{P} был рядом {instr}` (instr already includes с/со) |
| not_adjacent | `{P} был не рядом {instr}` |
| adjacent_gender | `{P} был/была в одной комнате с мужчиной/женщиной` (verb agrees with gender) |
| not_alone | `{P} был/была в комнате не один/не одна` (verb and один/одна agree with gender) |
| alone | `{P} был/была в комнате один/одна` (verb and один/одна agree with gender) |
| only_on | `{P} был/была единственным/единственной, кто был на {prep}` (verb and единственным/единственной agree with gender; «кто был» stays masculine singular — agreement with «кто») |
| only_adjacent | `{P} был/была единственным/единственной, кто был рядом {instr}` (same agreement) |
| only_room_has_object | `{P} был/была единственным/единственной, кто был в комнате, где есть {nom}` (same agreement) |
| room_has_object | `{P} был в комнате, где есть {nom}` |
| room_not_has_object | `{P} был в комнате, где нет {gen}` |
| south / north / east / west | `{P} был южнее / севернее / восточнее / западнее {Q}` |
| same_room | `{P} и {P2} были в одной комнате` |
| not_same_room | `{P} и {P2} были в разных комнатах` |
| room_count | `В комнате_{room} было {op} {count} {noun}` — op: eq `ровно`, ne `не`, gt `более`, ge `не менее`, lt `менее`, le `не более`. Noun: for eq/ne use `peopleForm(count)`; for gt/ge/lt/le use the **genitive** form (`человека` when count%10==1 and count%100!=11, else `человек`) — per SPEC §4 D1: «более 1 человека», «не менее 2 человек» |
| no_empty_rooms | `Пустых комнат не было` |

Portraits (`js/portraits.js`, pure): `hue = portrait_seed % 360`. Suspect chip: a
pastel circle `hsl(hue, 45%, 82%)` filled with a composite SVG portrait assembled
from `portrait_seed` via a deterministic PRNG (mulberry32): skin tone, hair form +
color, glasses (35%), beard (30%), collar (3 shapes; collar colors are hue-derived
from `portrait_seed`, like the chip background). Victim: near-black circle with
`☠` (no SVG).
`clueListToTexts` renders the clue list, merging consecutive same-person
adjacent / not_adjacent clues into one sentence («рядом со столом и с креслом»);
merging is display-only.

## 6. Solver (`murdoku/solver.py`)

```python
def solutions(puzzle: Puzzle, limit: int) -> Iterator[dict[str, Cell]]
def count_solutions(puzzle: Puzzle, limit: int = 2) -> int
```

- Enforces ALL of SPEC §3 (one cell per person, distinct rows, distinct cols, no full
  objects, murder room) plus every clue. Semantics notes:
  - «рядом с O» — person's cell has an orth-adjacent cell containing an instance of O
    AND that instance cell lies in the same room as the person's cell (same-room
    semantics, SPEC §4) AND the person's own cell does not contain an instance of O
    (applies to both bed cells). `adj` is orth-only, a cell is not adjacent to itself.
  - `adjacent_gender` — the person's room holds another person of the given gender
    (same room; verified exactly at complete assignments, plus a sound optimistic
    static prune over rooms that some gender-g person could still occupy).
  - `not_alone` — the person's room holds another person at all; verified exactly
    at complete assignments (the room counters are exact there), plus a sound
    static prune: rooms whose D1 capacity is below two are dropped from the
    person's mask.
  - `alone` — the negation (room counter == 1); verified the same way, pruned
    by rooms whose D1 lower bound is two or more (a room that must hold ≥ 2
    people can never satisfy it).
  - `only_on` / `only_adjacent` / `only_room_has_object` — pure static cell
    masks, no completion check: the premise mask (has O / near O / room-holds-O)
    restricts the named person, and the uniqueness half applies the exact
    complement mask to every other person's cell (all three base predicates
    depend only on the person's own cell, since object positions are static).
  - D-counters count **all** people incl. the victim.
  - Murder room = victim's room: exactly one suspect there (all other suspects outside).
- Algorithm: backtracking with MRV; **place the victim first** (murder-room pruning
  applies immediately after); row/col usage bitmasks; per-person cell masks precomputed
  from that person's A/B clues; C/D-clues checked on assignment events; `no_empty_rooms`,
  `adjacent_gender` and `not_alone` verified at complete assignments. Deterministic
  iteration order.
- Implementation notes (perf, result-preserving — same solutions in the same order):
  - clue parsing in `Prepared` is a **single pass** over the clue list (the former
    per-kind parse passes computed the same fields in six sweeps; greedy clue
    pruning builds hundreds of `Prepared` contexts per generated puzzle);
  - the D1 lower-bound reachability check is folded into the MRV scan (one pass
    over the person masks instead of one per lacking room), and the empty-room
    count is a running counter instead of a `counts.count(0)` scan per node;
  - `solutions`/`count_solutions` results, including enumeration order, are
    unchanged by both.
- Alternative engines (2026-12-01 evaluation): an OR-tools CP-SAT model over the
  prepared masks (10.0.0rc1 installs on Python 3.15) was differential-fuzzed
  against this solver on 160 puzzle/probe comparisons (0 mismatches) and timed
  on real prune workloads: 21.2 s vs 2.4 s and 39.7 s vs 13.3 s per prune —
  per-probe Python model construction (~30-40 ms) loses to the bitmask search
  (~2-19 ms). Not integrated; `ortools` is not a project dependency.
- Performance: `count_solutions` on a dense 9×9 N=9 puzzle with a few hundred clues
  — target < 100 ms typical (SPEC §5). `scripts/bench_solver.py` prints measured times.

## 7. Clues & generator (`murdoku/clues.py`, `murdoku/generator.py`)

```python
# clues.py
def enumerate_true_clues(puzzle: Puzzle, solution: Mapping[str, Cell]) -> list[dict]
    # deterministic order (sort key: kind order as in SPEC §4, person number, object
    # type id, gender, room id, count, op index); only clue domains from SPEC §6
    # step 5: A/B per suspect × type present on the field; B3 adjacent_gender per
    # suspect × gender present among the other suspects of the room; B4 not_alone
    # per suspect whose room holds another person; B4 negation alone per suspect
    # alone in their room; B5 only_* per suspect × type present on the field where
    # the suspect is the lone predicate bearer among all people (victim included);
    # C1 ordered
    # pairs, C2/C3 unordered; D1 room × op × k ∈ 0..N (true combos only); D2 global
    # if true.
def prune_clues(puzzle: Puzzle, clues: list[dict], rng: random.Random,
                abort_when: Callable[[dict], bool] | None = None) -> list[dict]
    # two-pass greedy thinning (one rng stream): pass 1 shuffles and probes only the
    # directional C1 clues, pass 2 the rest; drop a clue if count_solutions(puzzle
    # without it, limit=2) == 1; returns the locally-minimal set; caller asserts final
    # count == 1. Directionals are probed first, so kept sets rarely contain any
    # (SPEC §6 step 5).
    # abort_when (optional) is called with each dropped clue right after the drop;
    # a truthy return raises PruneAborted. Probes and drops consume no RNG, so an
    # aborted prune sits at the exact rng position a completed prune would reach —
    # a caller whose guard mirrors a post-prune rejection gets the identical final
    # outcome while skipping the remaining probes (raises PruneAborted).

# generator.py
@dataclass
class GenerationResult:
    puzzle: Puzzle
    solution: dict[str, Cell]   # full placement, incl. victim & killer
    meta: dict                  # {"seed", "difficulty", "generation_ms", "clue_count", "metrics", ...}

def generate(seed: int, difficulty: str) -> GenerationResult

# metrics.py — clue-set quality metrics (ideas.md; SPEC §6 «Метрики набора
# подсказок»). Pure functions over the kept set; no solution counting.
FAMILY_OF: dict[str, str]   # clue kind -> family (10 families, stable order)
FAMILIES: tuple[str, ...]
def clue_family(clue: dict) -> str
def family_counts(clues: list[dict]) -> dict[str, int]
    # kept-set size per family, zeros included
def shannon_diversity(clues: list[dict]) -> float
    # Pielou evenness: Shannon entropy of family shares / ln(#present
    # families); 1.0 = even spread, 0.0 = single family (empty set too)
def clue_utilities(puzzle: Puzzle, clues: list[dict]) -> list[float]
    # per-clue relative candidate-space reduction on top of the OTHER kept
    # clues: one solver Prepared build per clue (shared Geometry, no
    # search).  Cell-level families: summed cell-mask reduction over the
    # affected persons (person / person+person2 / all people for only_*).
    # room_count: admissible-population interval(+ne holes) of the room
    # under the other kept D-clues vs the whole set.  no_empty_rooms:
    # share of rooms whose population lower bound it newly raises.
def utility_summary(utilities: list[float]) -> dict     # mean/min/max
def compute_metrics(puzzle: Puzzle, clues: list[dict]) -> dict
    # {"diversity", "family_counts", "utility", "utility_per_clue"} —
    # floats rounded to 4 decimals; stored in GenerationResult.meta["metrics"]
DIVERSITY_MIN: dict[str, float]   # per-difficulty gate thresholds (p05 of
                                  # the measured pre-gate distribution)
def passes_gate(diversity: float, difficulty: str) -> bool
```

- Difficulty params per SPEC §6 table; the **rooms range counts rooms including
  voids** (playable rooms = drawn value minus `x`); `x ∈ {0,1}` (void rooms) is
  chosen first, `R + x` regions grown, then `x` removed. **People count = board
  size** (one person per row/column — ideas.md; makes the victim-lock check
  automatic).
- Generation invariants (attempt rejected otherwise, ideas.md): every playable
  room holds ≥ 1 object instance; every suspect appears in ≥ 1 kept clue.
- One `random.Random(seed)` for the whole pipeline; ≤ 50 attempts per step; on
  exhaustion restart the outer attempt (same RNG), ≤ 40 outer attempts.
- Suspect-mention guard (ideas.md invariant "every suspect appears in ≥ 1 kept
  clue") doubles as an early-abort: the generator counts each suspect's mentions
  in the full set and passes an `abort_when` guard to `prune_clues`; the first
  drop that removes a suspect's last reference abandons the attempt (the
  outcome is identical to running the prune to completion and failing the
  mention check — probes consume no RNG — so the seed -> puzzle mapping is
  unchanged; only wasted probes are saved).
- Diversity gate (ideas.md): after the uniqueness assert, `_attempt` computes
  `shannon_diversity(kept)` and rejects the attempt when
  `not metrics.passes_gate(diversity, difficulty)`; the accepted attempt then
  gets `compute_metrics(final, kept)` (the per-clue utility pass — one
  `Prepared` build per kept clue) which travels in `meta["metrics"]`.
  Metrics consume no RNG, so the mapping stays deterministic; a rejected
  attempt costs the prune it already paid, which is why `DIVERSITY_MIN`
  holds the conservative p05 quantiles of the measured pre-gate
  distribution (bench_clue_metrics.py; ~5% of attempts rejected per
  difficulty). `MURDOKU_NO_DIVERSITY_GATE=1` disables the gate (the flag
  lives in `generator.DIVERSITY_GATE`, read at import; tests may
  monkeypatch it). The metrics are internal generator metadata — the API
  response shape is unchanged.
- Objects: pick class first (P(full) = 0.4), then a uniform type within the class
  (bed only reachable via the partial branch); distinct cells; bed = random cell +
  random orth neighbor in the same room.
- Murder room: a room with ≥ 2 allowed cells in distinct rows AND distinct cols.
- Determinism: same seed ⇒ same puzzle bytes.

## 8. Server (`murdoku/server/`)

- `GET /api/puzzle?difficulty={easy|medium|hard|expert}[&seed=N]` →
  `200 {"puzzle": {...}, "token": "..."}`; default difficulty `medium`;
  unknown difficulty or bad seed → `400 {"error": "..."}`.
  Generation failure (`GenerationError`) → `503 {"error": "..."}` (same JSON shape,
  SPEC §7): a request WITHOUT `seed` silently re-seeds with fresh random seeds up to
  `GENERATION_RETRIES = 5` attempts before answering 503; a request WITH an explicit
  seed makes exactly one attempt (the seed is never replaced — same seed ⇒ same
  puzzle bytes).
- `POST /api/check` body `{"token", "placements": [{"person_id","r","c"}...], "accusation"}`:
  - `400 {"error"}` on: bad JSON / missing fields / invalid token / placements not
    covering exactly all people ids exactly once / non-int coords / accusation not a
    suspect id.
  - `200 {"won": true, "solution": {person_id: [r, c]}}` — placements match solution
    AND accusation == killer id.
  - `200 {"won": false, "misplaced_person_id": "..."}` — first wrong placement in
    order `suspect_1..suspect_{N-1}, victim` (exactly one id).
  - `200 {"won": false, "correct_accusation": false}` — all placements correct,
    accusation wrong.
- Token: Fernet, key = `urlsafe_b64encode(sha256(MURDOKU_SECRET).digest())`;
  payload `{"game_id": uuid4-hex, "difficulty": str, "seed": int, "solution":
  {pid: [r,c]}, "killer_id": suspect-id, "puzzle": <SPEC §4 puzzle dict>}` —
  `/api/check` is stateless, so the killer id travels in the token (the server has
  no puzzle there to recompute rooms); the embedded puzzle dict enables
  alternative-solution validation for placements that differ from the embedded
  solution. Tokens without `"puzzle"` (pre-feature) fall back to exact-match only.
  `MURDOKU_SECRET` required; if unset and `MURDOKU_DEV=1` → random per-process key +
  stderr warning (tokens die on restart); if unset otherwise → refuse to start.
- Alternative wins (ideas.md): when placements differ from the token solution but
  satisfy ALL clues and SPEC §3 (`murdoku/clue_truth.py` — canonical evaluator;
  `Puzzle.from_dict` on the embedded dict) and the accusation equals the killer
  inferred from the USER's arrangement → `200 {"won": true, "solution": ...,
  "alternative": true}`; otherwise every legacy response is byte-identical.
  Such a win implies a generator/validation bug, so it is appended to
  `<MURDOKU_DATA_DIR>/alt_wins.jsonl` (default `data/`; IO errors are swallowed
  with a stderr warning and never affect the response).
- `GET /api/solution?token=...` → `200 {"solution": {pid: [r,c]}, "killer_id"}` —
  reveal endpoint (the player gives up); missing/invalid token or a token without
  solution/killer_id → `400 {"error"}`. Stateless: data comes from the token.
- Static: repo-root `frontend/` mounted at `/` (StaticFiles, html=True).
- Entry: `python -m murdoku.server` → uvicorn on `MURDOKU_HOST`/`MURDOKU_PORT`
  (default 127.0.0.1:8000). Out-of-field coords in placements are simply "wrong cells"
  (→ misplaced), not errors — only malformed types are 400.
- Background puzzle pool (`murdoku/server/pool.py`): pre-generated ready puzzles so
  UNSEEDED `/api/puzzle` answers instantly.  Design:
  - Process model: generation is CPU-bound pure Python, so it NEVER runs on the event
    loop thread.  Warm generation runs in a `ProcessPoolExecutor` (explicit `spawn`
    context — the Windows default, kept explicit for portability) whose worker is a
    module-level top-level function `generate_worker(seed, difficulty)` with picklable
    in/out — required by spawn.  It returns `(puzzle_dict, solution, killer_id)` plain
    data (the exact triple the handler needs to mint a token).  A control daemon
    thread tops every difficulty up to its target and refills popped slots promptly
    (an Event nudges it; otherwise it ticks every 0.5 s).
  - Request path: unseeded request → non-blocking `pool.pop(difficulty)`; the minted
    token carries THAT item's actual seed, so the anti-cheat/stateless contract is
    unchanged.  Empty pool (startup, bursts) → the pre-pool on-demand path with its
    `GENERATION_RETRIES = 5` fresh random seeds and a 503 on exhaustion.  Seeded
    requests never touch the pool (deterministic contract).
  - Event-loop offload: on-demand generation (`_generate_attempt`) prefers the pool's
    process executor (no GIL contention) and falls back to Starlette's threadpool —
    the threadpool path is also what keeps the `sys.modules["murdoku.generator"]`
    test seam working (stubs only exist in-process; process workers always run the
    real generator).  Measured (dev machine): with a GIL-bound busy generation in the
    threadpool a concurrent static request completed in ~0.4 s (loop alive, throughput
    shared); with the process pool it completed in ~0.01 s.  If the executor dies
    (`BrokenProcessPool`), the pool suspends itself with a stderr warning and every
    request transparently uses the threadpool.
  - Lifecycle: the Starlette lifespan creates and starts the pool AFTER uvicorn binds
    the socket (listen is never delayed) and stops it on shutdown.  Pool state is
    in-memory only — nothing persisted, tokens are minted per request as before.
  - Failure policy: a warm generation that raises is logged to stderr and retried
    with a FRESH seed after exponential backoff (2 s doubling, 30 s cap); pool
    failures never crash the server or affect responses.
  - Env knobs (read once at pool creation): `MURDOKU_POOL` = `1` (default) / `0` —
    `0` disables the pool entirely (no lifespan attachment, no processes; requests
    behave exactly as pre-pool, answers byte-identical); `MURDOKU_POOL_SIZE_EASY` /
    `_MEDIUM` / `_HARD` / `_EXPERT` — ready-puzzle targets, defaults 3/2/1/1
    (expert is the expensive one, hence 1); `MURDOKU_POOL_WORKERS` — executor
    `max_workers`, default `min(4, os.cpu_count())`.  Invalid values fall back to
    defaults with a stderr warning.
  - Test seams: `PuzzlePool(targets, seed_fn=..., submit_fn=...)` accepts an injected
    `(seed, difficulty) -> Future` submitter so unit tests drive warming with stub
    triples and zero processes; app-level tests attach a stub pool to
    `murdoku.server.app.set_pool(...)`; `tests/conftest.py` forces `MURDOKU_POOL=0`
    for the whole suite (a bare `TestClient` does not run lifespan anyway, so the
    pool is doubly inactive there).  One test exercises the real spawn executor with
    the real generator on the fast `easy` difficulty (Windows spawn verification).

## 9. Frontend behavior (SPEC §7 + amendments)

- `js/api.js`: `fetchPuzzle(difficulty, seed?)`, `checkAnswer(token, placements, accusation)`;
  mock mode active only with `?mock=1` (in-browser fake implementing the same contract,
  sample puzzle embedded in `js/mock.js` — uniqueness not guaranteed in the mock).
- Pure-logic modules (`clues.js`, `portraits.js`, and the pure parts of `api.js`) must
  be DOM-free and covered by `node --test` tests in `frontend/tests/`.
- Board: CSS grid `W×H`; voids not rendered; room = pastel accent tint: board.js
  sets `--room-h` (hue from the curated `ROOM_HUES` palette, `roomHue(id)`) and
  CSS supplies saturation/lightness per theme (`--room-sat`/`--room-lit`:
  45%/88% light, 36%/28% dark) — 8 quiet hues, deterministic per room id;
  walls = thick borders between cells of different rooms / at borders / around voids;
  room badge (name, or number for legacy puzzles) in the corner cell; objects =
  inline SVG line icons from the `OBJECT_ICONS` registry in `js/board.js`
  (table, tv, wardrobe, fridge, bed, carpet, armchair, sofa; 24x24 viewBox,
  `stroke="currentColor"` so CSS controls color, size scales with `--cell`;
  unknown type falls back to «❓» — `objectIcon(type)` is the lookup helper);
  mergeable neighbors (table/carpet, same room) render as one bigger icon over their
  union (one icon per rectangle of the union decomposition); full objects cover the
  cell (no drop); bed icon spans both cells.
- Dynamic cell sizing (full-viewport 16:9 layout): `Board.observeArea(areaEl)` fits
  once and then refits via a `ResizeObserver` on the board wrap; `fitToArea` measures
  the wrap (`getBoundingClientRect` + computed padding) minus the board's own
  padding/border frame and applies `computeCellSize(availW, availH, W, H)` —
  clamped to 40–96 px — by setting the `--cell` custom property on the board
  container. The window does not scroll during play; the side panel is a fixed
  ~384px column that scrolls internally (narrow screens <960px stack and scroll
  normally; windows <540px tall also fall back to page scroll). The board centers
  in its wrap via auto margins, so a min-clamp board that overflows a narrow wrap
  stays scrollable instead of being clipped. `Board.destroy()` disconnects the
  observer (called by main.js before building a new board).
- Drag & drop via Pointer Events (works for mouse/touch): palette chips are sources;
  drop ignored (no effects) on: occupied cell, full-object cell, void. Click a placed
  portrait → back to palette. Click an empty cell → red «✕» (никого нет), click again
  → remove. Misplaced person (after failed check) gets a red outline.
- Right panel: clue list (clueToText), palette (suspects + victim ☠), difficulty select
  (Легко/Средняя/Сложная/Эксперт), «Новая игра», «Обвинить» button — enabled only when
  all N people are placed AND exactly one suspect stands in the victim's room per the
  user's placements (the accusation is derived, SPEC §7); otherwise the request is
  not sent.
- Win: overlay «Дело раскрыто!» + killer name, board switched to the `solution` from
  the server response, button «Новая игра». Fail: stay on board, retry allowed.
- Theming (`js/theme.js`): the choice lives in `localStorage` under `THEME_KEY`
  ('murdoku-theme'); helpers (`normalizeTheme`, `loadTheme`, `storeTheme`,
  `oppositeTheme`, `applyTheme`) take the storage/document as arguments and are
  covered by `node --test` (anything but 'dark' normalizes to 'light', the default;
  storage failures degrade to light instead of throwing). The persisted theme is
  applied pre-paint by an inline snippet in `index.html` (main.js is a deferred
  module — without it the page would flash light), then re-applied and wired by
  `initTheme()` in main.js, which also syncs the toggle button (`aria-pressed`,
  Russian aria-label «Включить тёмную/светлую тему») and `<meta name="theme-color">`.
  The stylesheet stays single-sheet: dark noir only re-declares the custom
  properties under `html[data-theme="dark"]` (+ `color-scheme: dark`), and both
  themes keep text contrast >= 4.5:1 (dark, on the panel: ink 13.8:1, ink-soft
  8.2:1, ink-faint 5.1:1; error 6.8:1 on its bg, ok 5.4:1 on the card, white on
  the accent button 5.2:1; object ink >= 4.79:1 on every dark room tint).
- Loading state: `setStatus(text, isError, busy)` toggles `.status--busy`
  (CSS spinner) and `aria-busy` on the status pill. Puzzle generation shows
  «Генерируем дело…», the check «Проверяем…», the reveal «Получаем решение…» —
  all funnel through `setControlsEnabled(false)`, which disables every control
  (incl. «Новая игра») and adds `.board--locked` to the board (`pointer-events:
  none` + dimmed) for the whole in-flight window; cleared in the `finally`.
- Entry animations are CSS keyframes only (`rise`, `cell-in`, `chip-in`):
  board cells stagger diagonally by `--step = r + c` (set by board.js), clue list
  items and palette chips cascade by `--i` (set by main.js), portraits and ✕ marks
  pop in on placement; the global `prefers-reduced-motion` rule disables all of
  them together with the smooth theme-switch transition.
- Object icons: per-type stroke weight where the 0.34x partial-corner size needs
  it — `armchair`/`sofa` at 2.0 (curled arms otherwise self-intersect into mud),
  carpet's inner stripes thinned to 1.5; `svg(body, stroke)` builds the open tag,
  the registry stays one line per type.
- All UI text in Russian.

## 10. Testing & budgets

- Backend: unit tests per module + `scripts/bench_solver.py`; generator tests assert
  determinism (same seed ⇒ identical JSON), uniqueness (`count_solutions == 1` after
  pruning), difficulty parameter ranges, and expert-puzzle generation time
  (SPEC budget: < 3 s average — measure over ≥ 10 seeds; report actual numbers).
- Server: Starlette `TestClient` (httpx) with handcrafted puzzles + `tokens.make_token`;
  full e2e (generator → API → solver-simulated client) is stage 5 (orchestrator).

## 11. Conventions

- Code, identifiers, comments, docstrings — English. UI strings and RU clue text — Russian.
- No AI attribution lines in commit messages (user rule; orchestrator commits anyway).
- Deterministic output everywhere it can be (sorting, seeding, serialization).
