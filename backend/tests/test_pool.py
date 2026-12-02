"""Tests for the background pre-generation pool (murdoku.server.pool) and
its wiring into /api/puzzle (murdoku.server.app).

Conventions (mirrors test_server.py):
- ``MURDOKU_POOL`` is forced to ``0`` by tests/conftest.py; pool tests opt in
  explicitly and never let the REAL generator warm anything except where a
  fast difficulty is used on purpose (the spawn test).
- Unit tests inject ``submit_fn`` (a ``(seed, difficulty) -> Future``
  callable) so no process is spawned and every step is deterministic.
- App-level tests attach a stub pool to ``murdoku.server.app._pool`` via the
  :func:`_attached` context manager and drive generation through the
  ``sys.modules["murdoku.generator"]`` seam.
"""

import asyncio
import os
import sys
import time
import types
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

import murdoku.server.app as app_module
from murdoku import clue_truth, solver
from murdoku.model import Person, Puzzle, Room
from murdoku.server import pool as pool_mod
from murdoku.server import tokens
from murdoku.server.app import app
from murdoku.server.pool import PoolItem, PuzzlePool


# ----------------------------------------------------------------------
# Fixtures & helpers
# ----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _secret_env(monkeypatch):
    monkeypatch.setenv(tokens.SECRET_ENV, "pool-test-secret")
    monkeypatch.delenv(tokens.DEV_ENV, raising=False)


@pytest.fixture(autouse=True)
def _no_attached_pool():
    """Tests attach pools via _attached(); nothing leaks between tests."""
    app_module.set_pool(None)


@pytest.fixture(scope="module")
def fixture_puzzle() -> Puzzle:
    """Same 3x3 two-room puzzle as test_server.py: valid murder-room rule."""
    room1 = Room(1, frozenset({(0, 0), (0, 1), (1, 0)}))
    room2 = Room(
        2,
        frozenset({(0, 2), (1, 1), (1, 2), (2, 0), (2, 1), (2, 2)}),
    )
    people = (
        Person("suspect_1", "Подозреваемый_1", 1),
        Person("suspect_2", "Подозреваемый_2", 2),
        Person("victim", "Убитый", 3),
    )
    puzzle = Puzzle(3, 3, (room1, room2), (), people, ())
    puzzle.validate()
    return puzzle


@pytest.fixture(scope="module")
def fixture_solution(fixture_puzzle) -> dict:
    (solution,) = list(solver.solutions(fixture_puzzle, 1))
    return solution


class ControlledSubmitter:
    """submit_fn seam: records submissions, resolves them manually."""

    def __init__(self, runner):
        self.runner = runner
        self.submitted = []  # (seed, difficulty, future)

    def __call__(self, seed, difficulty):
        future = Future()
        self.submitted.append((seed, difficulty, future))
        return future

    def resolve_all(self):
        for seed, difficulty, future in self.submitted:
            if future.done():
                continue
            try:
                future.set_result(self.runner(seed, difficulty))
            except Exception as exc:  # mirror a failed worker
                future.set_exception(exc)

    def pending(self):
        return [f for _, _, f in self.submitted if not f.done()]


def _stub_triple(seed, difficulty):
    return (
        {"stub": True, "seed": seed, "difficulty": difficulty},
        {"victim": [0, 0], "suspect_1": [1, 1]},
        "suspect_1",
    )


def _seed_seq(start: int):
    counter = {"next": start}

    def fn():
        value = counter["next"]
        counter["next"] += 1
        return value

    return fn


def _wait_until(condition, timeout=5.0, message="condition not met"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    pytest.fail(f"{message} (waited {timeout:.1f}s)")


@contextmanager
def _attached(pool: PuzzlePool):
    app_module.set_pool(pool)
    try:
        yield pool
    finally:
        app_module.set_pool(None)
        pool.stop()


def _install_stub_generator(monkeypatch, generate):
    """The stage-2 seam: a fake ``murdoku.generator`` module."""
    module = types.ModuleType("murdoku.generator")
    module.generate = generate
    module.GenerationError = type("GenerationError", (RuntimeError,), {})
    monkeypatch.setitem(sys.modules, "murdoku.generator", module)


def _recording_generate(calls: list, fixture_puzzle: Puzzle, fixture_solution):
    """Stub generator recording its calls, returning the fixture puzzle."""

    def generate(seed, difficulty):
        calls.append({"seed": seed, "difficulty": difficulty})
        return SimpleNamespace(puzzle=fixture_puzzle, solution=fixture_solution)

    return generate


# ----------------------------------------------------------------------
# Env knobs
# ----------------------------------------------------------------------


def test_pool_enabled_by_default(monkeypatch):
    monkeypatch.delenv(pool_mod.POOL_ENV, raising=False)
    assert pool_mod.pool_enabled() is True
    monkeypatch.setenv(pool_mod.POOL_ENV, "1")
    assert pool_mod.pool_enabled() is True
    monkeypatch.setenv(pool_mod.POOL_ENV, "0")
    assert pool_mod.pool_enabled() is False


def test_pool_targets_defaults(monkeypatch):
    for difficulty in pool_mod.DIFFICULTY_ORDER:
        monkeypatch.delenv(pool_mod.SIZE_ENV_PREFIX + difficulty.upper(),
                           raising=False)
    assert pool_mod.pool_targets() == {
        "easy": 3, "medium": 2, "hard": 1, "expert": 1,
    }


def test_pool_targets_env_override(monkeypatch):
    monkeypatch.setenv("MURDOKU_POOL_SIZE_MEDIUM", "5")
    monkeypatch.setenv("MURDOKU_POOL_SIZE_EXPERT", "0")
    assert pool_mod.pool_targets()["medium"] == 5
    assert pool_mod.pool_targets()["expert"] == 0


def test_pool_targets_invalid_env_falls_back(monkeypatch, capsys):
    monkeypatch.setenv("MURDOKU_POOL_SIZE_HARD", "many")
    monkeypatch.setenv("MURDOKU_POOL_SIZE_EASY", "-2")
    targets = pool_mod.pool_targets()
    assert targets["hard"] == pool_mod.DEFAULT_SIZES["hard"]
    assert targets["easy"] == pool_mod.DEFAULT_SIZES["easy"]
    assert "MURDOKU_POOL_SIZE_HARD" in capsys.readouterr().err


def test_pool_workers_knob(monkeypatch):
    monkeypatch.setenv(pool_mod.WORKERS_ENV, "2")
    assert pool_mod.pool_workers() == 2
    monkeypatch.setenv(pool_mod.WORKERS_ENV, "junk")
    assert pool_mod.pool_workers() == min(4, os.cpu_count() or 1)


# ----------------------------------------------------------------------
# PuzzlePool unit behavior (stubbed submitter, no processes)
# ----------------------------------------------------------------------


def test_pop_serves_prepared_item():
    submitter = ControlledSubmitter(_stub_triple)
    pool = PuzzlePool(
        {"easy": 1, "expert": 1}, seed_fn=_seed_seq(101), submit_fn=submitter,
    )
    pool.start()
    submitter.resolve_all()
    _wait_until(lambda: pool.ready("easy") == 1 and pool.ready("expert") == 1)

    item = pool.pop("easy")
    assert isinstance(item, PoolItem)
    assert item.seed == 101
    assert item.puzzle_dict == {"stub": True, "seed": 101, "difficulty": "easy"}
    assert item.solution == {"victim": [0, 0], "suspect_1": [1, 1]}
    assert item.killer_id == "suspect_1"
    assert pool.ready("easy") == 0
    assert pool.pop("easy") is None  # slot is being refilled, nothing ready

    expert_item = pool.pop("expert")
    assert expert_item.seed == 102
    assert pool.pop("hard") is None  # difficulty without a target
    pool.stop()


def test_pop_triggers_refill():
    submitter = ControlledSubmitter(_stub_triple)
    pool = PuzzlePool({"medium": 1}, seed_fn=_seed_seq(1), submit_fn=submitter)
    pool.start()
    submitter.resolve_all()
    _wait_until(lambda: pool.ready("medium") == 1)

    assert pool.pop("medium") is not None
    # the popped slot must be re-queued promptly (wakeup event, no tick wait)
    _wait_until(
        lambda: len(submitter.submitted) == 2,
        message="pop did not trigger a refill submission",
    )
    submitter.resolve_all()
    _wait_until(lambda: pool.ready("medium") == 1)
    pool.stop()


def test_warm_generation_failure_backs_off_then_recovers(capsys):
    state = {"calls": 0}

    def flaky_runner(seed, difficulty):
        state["calls"] += 1
        if state["calls"] == 1:
            raise ValueError("boom")
        return _stub_triple(seed, difficulty)

    submitter = ControlledSubmitter(flaky_runner)
    pool = PuzzlePool(
        {"easy": 1}, seed_fn=_seed_seq(1), submit_fn=submitter, retry_base=0.05,
    )
    pool.start()
    submitter.resolve_all()  # first future fails
    _wait_until(
        lambda: len(submitter.submitted) == 2,
        message="failed warm generation was not retried",
    )
    assert "warm generation failed" in capsys.readouterr().err
    # fresh seed on the retry (never the same failed seed)
    assert submitter.submitted[1][0] != submitter.submitted[0][0]
    submitter.resolve_all()  # retry succeeds
    _wait_until(lambda: pool.ready("easy") == 1)
    assert pool.pop("easy").seed == submitter.submitted[1][0]
    pool.stop()


def test_worker_death_disables_pool_and_is_logged(capsys):
    """A worker process dying (BrokenProcessPool through the future) must
    suspend the pool, log a warning, and leave requests on the fallback."""
    submitter = ControlledSubmitter(_stub_triple)
    pool = PuzzlePool({"easy": 1}, seed_fn=_seed_seq(1), submit_fn=submitter)
    pool.start()
    _wait_until(lambda: len(submitter.submitted) == 1)
    submitter.submitted[0][2].set_exception(BrokenProcessPool("worker died"))
    # readouterr resets on every call, so poll until the warning surfaces;
    # the flag flips before the print, so the warning is the source of truth
    _wait_until(
        lambda: "process pool died" in capsys.readouterr().err,
        message="broken-executor warning was not logged",
    )
    assert pool.executor is None
    pool.break_executor()  # idempotent
    assert pool.pop("easy") is None
    pool.stop()  # idempotent with a broken executor


def test_stop_prevents_pop_and_is_idempotent():
    pool = PuzzlePool({"easy": 1}, seed_fn=_seed_seq(1),
                      submit_fn=ControlledSubmitter(_stub_triple))
    pool.start()
    pool.start()  # idempotent
    pool.stop()
    pool.stop()  # idempotent
    assert pool.pop("easy") is None


# ----------------------------------------------------------------------
# App wiring: seeded bypass, unseeded pop, fallback, disabled mode
# ----------------------------------------------------------------------


def _ready_pool_with_item(seed: int = 123):
    """A started stub pool holding exactly one ready easy item."""
    submitter = ControlledSubmitter(_stub_triple)
    pool = PuzzlePool({"easy": 1}, seed_fn=lambda: seed, submit_fn=submitter)
    pool.start()
    submitter.resolve_all()
    _wait_until(lambda: pool.ready("easy") == 1)
    return pool, submitter


def test_seeded_request_bypasses_pool(monkeypatch, fixture_puzzle,
                                      fixture_solution):
    calls: list[dict] = []
    _install_stub_generator(
        monkeypatch, _recording_generate(calls, fixture_puzzle, fixture_solution))
    pool, _ = _ready_pool_with_item(seed=123)
    with _attached(pool):
        client = TestClient(app)
        response = client.get(
            "/api/puzzle", params={"difficulty": "easy", "seed": 7})
    assert response.status_code == 200
    # deterministic path: exactly the stub generator, exactly seed 7
    assert calls == [{"seed": 7, "difficulty": "easy"}]
    payload = tokens.read_token(response.json()["token"])
    assert payload["seed"] == 7
    assert payload["puzzle"] == fixture_puzzle.to_dict()
    # the ready item was NOT consumed
    assert pool.ready("easy") == 1


def test_unseeded_request_pops_pool_item(monkeypatch):
    calls: list[dict] = []

    def must_not_generate(seed, difficulty):
        calls.append({"seed": seed, "difficulty": difficulty})
        raise AssertionError("on-demand generation must not run for a pop")

    _install_stub_generator(monkeypatch, must_not_generate)
    pool, submitter = _ready_pool_with_item(seed=123)
    with _attached(pool):
        client = TestClient(app)
        response = client.get("/api/puzzle", params={"difficulty": "easy"})
    assert response.status_code == 200
    assert response.json()["puzzle"] == {
        "stub": True, "seed": 123, "difficulty": "easy",
    }
    payload = tokens.read_token(response.json()["token"])
    # the token carries THIS item's actual seed and solution
    assert payload["seed"] == 123
    assert payload["solution"] == {"victim": [0, 0], "suspect_1": [1, 1]}
    assert payload["killer_id"] == "suspect_1"
    assert calls == []  # on-demand generation never ran
    # the taken slot is refilled in the background
    _wait_until(lambda: len(submitter.submitted) == 2)


def test_unseeded_falls_back_when_pool_empty(monkeypatch, fixture_puzzle,
                                             fixture_solution):
    calls: list[dict] = []
    _install_stub_generator(
        monkeypatch, _recording_generate(calls, fixture_puzzle, fixture_solution))
    submitter = ControlledSubmitter(_stub_triple)
    pool = PuzzlePool({"easy": 1}, seed_fn=_seed_seq(1), submit_fn=submitter)
    with _attached(pool):  # started, but nothing resolved yet -> empty
        client = TestClient(app)
        response = client.get("/api/puzzle", params={"difficulty": "easy"})
    assert response.status_code == 200
    assert len(calls) == 1  # fallback ran through the stub seam
    assert isinstance(calls[0]["seed"], int)
    payload = tokens.read_token(response.json()["token"])
    assert payload["seed"] == calls[0]["seed"]


def test_disabled_pool_matches_pre_pool_behavior(monkeypatch, fixture_puzzle,
                                                 fixture_solution):
    calls: list[dict] = []
    _install_stub_generator(
        monkeypatch, _recording_generate(calls, fixture_puzzle, fixture_solution))
    assert pool_mod.pool_enabled() is False  # set by conftest
    assert app_module._pool is None
    client = TestClient(app)
    unseeded = client.get("/api/puzzle", params={"difficulty": "easy"})
    seeded = client.get(
        "/api/puzzle", params={"difficulty": "easy", "seed": 5})
    assert unseeded.status_code == 200
    assert seeded.status_code == 200
    # on-demand path only: one unseeded call (random seed) + one seeded call
    assert len(calls) == 2
    assert isinstance(calls[0]["seed"], int)
    assert calls[1]["seed"] == 5
    assert app_module._pool is None  # never attached while disabled


def test_lifespan_starts_and_stops_pool(monkeypatch):
    started, stopped = [], []

    class RecorderPool:
        def __init__(self, targets):
            self.targets = targets

        def start(self):
            started.append(self)

        def stop(self):
            stopped.append(self)

    monkeypatch.setenv(pool_mod.POOL_ENV, "1")
    for difficulty in pool_mod.DIFFICULTY_ORDER:  # belt & braces: no real warm
        monkeypatch.setenv(pool_mod.SIZE_ENV_PREFIX + difficulty.upper(), "0")
    monkeypatch.setattr(pool_mod, "PuzzlePool", RecorderPool)
    with TestClient(app) as client:
        assert started and app_module._pool is started[0]
        assert client.get("/").status_code == 200
    assert stopped == started
    assert app_module._pool is None


def test_lifespan_skips_pool_when_disabled(monkeypatch):
    monkeypatch.setenv(pool_mod.POOL_ENV, "0")
    monkeypatch.setattr(
        pool_mod, "PuzzlePool",
        lambda targets: pytest.fail("pool must not be created when disabled"),
    )
    with TestClient(app):
        assert app_module._pool is None


# ----------------------------------------------------------------------
# Responsiveness gates (acceptance criterion)
# ----------------------------------------------------------------------


def _async_requests(*paths):
    """Fire GET requests concurrently against the app; returns responses and
    per-request completion times.

    Runs in one real event loop (httpx ASGITransport), i.e. exactly the
    production topology: async endpoints + whatever the pool/threadpool do
    in threads or processes.
    """

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            started = time.perf_counter()
            finished_at: dict[int, float] = {}

            async def timed(index, coro):
                response = await coro
                finished_at[index] = time.perf_counter()
                return response

            responses = await asyncio.gather(*(
                timed(i, client.get(path)) for i, path in enumerate(paths)
            ))
        total = time.perf_counter() - started
        elapsed = {i: t - started for i, t in finished_at.items()}
        return responses, elapsed, total

    return asyncio.run(run())


def test_gate_pool_pop_serves_instantly_while_generation_in_flight():
    """While a stubbed generation is in flight, an unseeded request pops a
    ready item instantly and a concurrent static request completes promptly
    — the event loop is never blocked by generation."""
    submitter = ControlledSubmitter(_stub_triple)
    pool = PuzzlePool({"easy": 2}, seed_fn=_seed_seq(1), submit_fn=submitter)
    pool.start()
    _wait_until(lambda: len(submitter.submitted) == 2)
    seed0, _, future0 = submitter.submitted[0]
    future0.set_result(_stub_triple(seed0, "easy"))
    _wait_until(lambda: pool.ready("easy") == 1)
    assert len(submitter.pending()) == 1  # a generation is still in flight

    with _attached(pool):
        responses, done_at, total = _async_requests(
            "/api/puzzle?difficulty=easy", "/")
    puzzle_elapsed, static_elapsed = done_at[0], done_at[1]

    assert responses[0].status_code == 200
    assert responses[0].json()["puzzle"]["seed"] == seed0
    assert responses[1].status_code == 200
    assert static_elapsed < 1.0, f"static took {static_elapsed:.3f}s"
    assert puzzle_elapsed < 0.5, f"pool pop took {puzzle_elapsed:.3f}s"
    # overlap proven: a generation was still unfinished when static finished
    assert len(submitter.pending()) >= 1
    pool.stop()
    print(f"gate(a): puzzle={puzzle_elapsed:.3f}s static={static_elapsed:.3f}s "
          f"total={total:.3f}s")


def test_gate_static_responsive_during_busy_on_demand_generation(
        monkeypatch, fixture_puzzle, fixture_solution):
    """The on-demand fallback (disabled mode / no executor) runs in a worker
    thread.  Measured on the dev machine: a GIL-bound busy stub keeps the
    loop ALIVE (static completes, no stall) but shares throughput — static
    finished in roughly the busy duration (~0.43 s vs 0.4 s), i.e. the GIL
    costs concurrent request handling real latency.  That measurement is
    exactly why production routes on-demand generation through the pool's
    ProcessPoolExecutor whenever one exists (see gate (a): 12 ms static).
    Here we assert the loop never STALLS (static well under the panic
    bound), not GIL-free latency."""
    calls: list[dict] = []

    def busy_generate(seed, difficulty):
        calls.append({"seed": seed, "difficulty": difficulty})
        end = time.perf_counter() + 0.4
        x = 1
        while time.perf_counter() < end:
            x = (x * 48271) % 2147483647  # keep the GIL busy throughout
        return SimpleNamespace(puzzle=fixture_puzzle, solution=fixture_solution)

    _install_stub_generator(monkeypatch, busy_generate)
    pool = PuzzlePool({"easy": 1}, seed_fn=_seed_seq(1),
                      submit_fn=ControlledSubmitter(_stub_triple))
    pool.start()  # running, but empty -> the request takes the fallback path
    with _attached(pool):
        responses, done_at, total = _async_requests(
            "/api/puzzle?difficulty=easy", "/")
    puzzle_elapsed, static_elapsed = done_at[0], done_at[1]

    assert responses[0].status_code == 200
    assert responses[1].status_code == 200
    assert len(calls) == 1
    assert puzzle_elapsed >= 0.4, "stub generation did not actually run"
    # no stall: static completes in the same order of magnitude as the
    # generation itself; a loop blocked by generation would never reply
    assert static_elapsed < 2 * puzzle_elapsed + 0.5, (
        f"static took {static_elapsed:.3f}s during a "
        f"{puzzle_elapsed:.3f}s generation"
    )
    pool.stop()
    print(f"gate(b): puzzle={puzzle_elapsed:.3f}s static={static_elapsed:.3f}s "
          f"total={total:.3f}s")


# ----------------------------------------------------------------------
# Real process pool (Windows spawn) with the real generator
# ----------------------------------------------------------------------


def test_generate_worker_returns_picklable_triple():
    """The worker itself: plain data in, plain data out (fast difficulty)."""
    puzzle_dict, solution, killer_id = pool_mod.generate_worker(42, "easy")
    puzzle = Puzzle.from_dict(puzzle_dict)
    puzzle.validate()
    assert solver.count_solutions(puzzle, 2) == 1
    as_tuples = {pid: (cells[0], cells[1]) for pid, cells in solution.items()}
    assert killer_id == clue_truth.unique_killer(puzzle, as_tuples)


def test_windows_spawn_process_pool_generates_real_puzzle():
    """The real ProcessPoolExecutor (spawn start method, Windows default)
    warms a real puzzle in a child process; pop + refill both work."""
    pool = PuzzlePool({"easy": 1}, seed_fn=lambda: 42)
    pool.start()
    try:
        _wait_until(
            lambda: pool.ready("easy") == 1,
            timeout=60.0,
            message="spawned worker did not deliver a warm puzzle",
        )
        item = pool.pop("easy")
        puzzle = Puzzle.from_dict(item.puzzle_dict)
        puzzle.validate()
        assert item.seed == 42
        assert solver.count_solutions(puzzle, 2) == 1
        # the popped slot refills through the real executor as well
        _wait_until(
            lambda: pool.ready("easy") == 1,
            timeout=60.0,
            message="spawned worker did not refill the popped slot",
        )
    finally:
        pool.stop()
