"""Background puzzle pre-generation pool (ARCHITECTURE §8).

Unseeded ``GET /api/puzzle`` requests are answered instantly from an
in-memory pool of puzzles generated AHEAD of time in worker PROCESSES; the
pool silently refills itself in the background.  Seeded requests never touch
the pool (their deterministic contract must not depend on what happens to be
warm).

Why processes: generation is CPU-bound pure Python.  A worker THREAD holds
the GIL and competes with the event loop for bytecode slices; a PROCESS does
not share the GIL, so a ~30 s expert generation cannot stall HTTP handling.
The worker (:func:`generate_worker`) is a module-level top-level function
with picklable arguments and return value — required by the ``spawn`` start
method (the Windows default, forced here explicitly).

Pool items are plain data: ``(seed, puzzle_dict, solution, killer_id)``.
The anti-cheat token is minted per request and carries THAT item's actual
seed, so a popped item is exactly as trustworthy as an on-demand generated
one (SPEC §7).  Nothing is persisted.

Knobs (read once, when the pool is created / started):
- ``MURDOKU_POOL``           ``1`` (default) / ``0`` — ``0`` disables the
                             pool entirely and reproduces the pre-pool
                             behavior (on-demand generation only).
- ``MURDOKU_POOL_SIZE_<D>``  ready puzzles kept per difficulty ``D`` in
                             ``{EASY, MEDIUM, HARD, EXPERT}`` (defaults
                             3/2/1/1 — expert is expensive, so its default
                             is small).
- ``MURDOKU_POOL_WORKERS``   ProcessPoolExecutor ``max_workers``
                             (default ``min(4, os.cpu_count())``).

Failure policy: a warm generation that raises is logged to stderr and
retried with a fresh seed after an exponential backoff (2 s .. 30 s); warm
failures never crash the server.  If the executor dies or cannot be created
at all, the pool stops submitting and every request transparently falls back
to the on-demand path.
"""

import multiprocessing
import os
import secrets
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future, ProcessPoolExecutor, wait
from concurrent.futures import BrokenExecutor
from dataclasses import dataclass

POOL_ENV = "MURDOKU_POOL"
SIZE_ENV_PREFIX = "MURDOKU_POOL_SIZE_"  # + difficulty.upper()
WORKERS_ENV = "MURDOKU_POOL_WORKERS"

DIFFICULTY_ORDER = ("easy", "medium", "hard", "expert")
DEFAULT_SIZES = {"easy": 3, "medium": 2, "hard": 1, "expert": 1}
RETRY_DELAY_BASE = 2.0
RETRY_DELAY_MAX = 30.0
CONTROL_TICK = 0.5  # control-thread wakeup; pops nudge it via an Event


def generate_worker(seed: int, difficulty: str) -> tuple[dict, dict, str]:
    """Process-pool worker (spawn-safe: module-level, picklable in/out).

    Returns ``(puzzle_dict, solution, killer_id)`` — exactly the triple the
    /api/puzzle handler needs to mint a token.  Any failure raises; the
    exception travels back through the future.  Imports are deferred so a
    freshly spawned child interpreter does not drag the whole package in
    just to unpickle the task.
    """
    from .. import clue_truth
    from ..generator import generate

    result = generate(seed, difficulty)
    killer_id = clue_truth.unique_killer(result.puzzle, result.solution)
    if killer_id is None:
        raise RuntimeError(
            "generated solution violates SPEC §3: no suspect in the victim's room"
        )
    puzzle_dict = result.puzzle.to_dict()
    solution = {pid: [r, c] for pid, (r, c) in result.solution.items()}
    return puzzle_dict, solution, killer_id


def pool_enabled() -> bool:
    """``MURDOKU_POOL`` != ``0`` (pool on by default)."""
    return os.environ.get(POOL_ENV, "1") != "0"


def _env_int(name: str, default: int, minimum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        print(
            f"warning: {name}={raw!r} is not an integer; using default {default}",
            file=sys.stderr,
        )
        return default
    if value < minimum:
        print(
            f"warning: {name}={value} is below the minimum {minimum}; "
            f"using default {default}",
            file=sys.stderr,
        )
        return default
    return value


def pool_targets() -> dict[str, int]:
    """Ready-puzzle targets per difficulty (env-overridable, defaults 3/2/1/1)."""
    return {
        difficulty: _env_int(
            SIZE_ENV_PREFIX + difficulty.upper(), DEFAULT_SIZES[difficulty], 0
        )
        for difficulty in DIFFICULTY_ORDER
    }


def pool_workers() -> int:
    """Process-pool size (``MURDOKU_POOL_WORKERS``, default min(4, cpus))."""
    return _env_int(WORKERS_ENV, min(4, os.cpu_count() or 1), 1)


@dataclass(frozen=True)
class PoolItem:
    """One ready puzzle: everything /api/puzzle needs to mint its token."""

    seed: int
    puzzle_dict: dict
    solution: dict  # person_id -> [row, col]
    killer_id: str


class PuzzlePool:
    """In-memory ready-puzzle store, refilled by a background control thread.

    The control thread tops every difficulty up to its target through a
    ProcessPoolExecutor (spawn context; worker = :func:`generate_worker`).
    Tests may inject ``submit_fn`` — a ``(seed, difficulty) -> Future``
    callable — to stub generation without spawning any process.  ``pop`` is
    non-blocking and safe to call from the event loop thread; all pool state
    is guarded by one small lock.
    """

    def __init__(
        self,
        targets: dict[str, int],
        *,
        seed_fn=None,
        submit_fn=None,
        retry_base: float = RETRY_DELAY_BASE,
    ):
        self._targets = {
            d: int(targets[d]) for d in DIFFICULTY_ORDER if d in targets
        }
        self._seed_fn = seed_fn or (lambda: secrets.randbelow(2**32))
        self._submit_fn = submit_fn  # None -> real ProcessPoolExecutor
        self._retry_base = retry_base
        self._lock = threading.Lock()
        self._items: dict[str, deque] = {d: deque() for d in self._targets}
        self._inflight: dict[str, int] = {d: 0 for d in self._targets}
        self._futures: dict[Future, tuple[str, int]] = {}
        self._next_attempt: dict[str, float] = {d: 0.0 for d in self._targets}
        self._failures: dict[str, int] = {d: 0 for d in self._targets}
        self._wakeup = threading.Event()
        self._stopped = False
        self._executor: ProcessPoolExecutor | None = None
        self._executor_broken = False
        self._thread: threading.Thread | None = None

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Create the executor and launch the control thread (idempotent).

        Never blocks on generation: the thread fills the queues in the
        background, so the server starts serving immediately.
        """
        with self._lock:
            if self._stopped or self._thread is not None:
                return
        if self._submit_fn is None:
            try:
                self._executor = ProcessPoolExecutor(
                    max_workers=pool_workers(),
                    mp_context=multiprocessing.get_context("spawn"),
                )
            except OSError as exc:
                self._executor = None
                self._executor_broken = True
                print(
                    "warning: puzzle pool disabled — cannot start the process "
                    f"pool ({exc}); requests fall back to on-demand generation",
                    file=sys.stderr,
                )
        thread = threading.Thread(
            target=self._control_loop, name="murdoku-pool", daemon=True
        )
        with self._lock:
            self._thread = thread
        thread.start()
        self._wakeup.set()  # fill the queues right away

    def stop(self) -> None:
        """Stop warming and release the executor (idempotent)."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        self._wakeup.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        executor = self._executor
        self._executor = None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    # -- access ------------------------------------------------------------

    def pop(self, difficulty: str) -> PoolItem | None:
        """Take a ready puzzle (non-blocking); ``None`` -> caller falls back.

        Safe for the event loop thread: the critical section is a deque pop.
        A successful pop nudges the control thread so the taken slot is
        refilled promptly.
        """
        with self._lock:
            item = None
            if not self._stopped:
                queue = self._items.get(difficulty)
                item = queue.popleft() if queue else None
        if item is not None:
            self._wakeup.set()
        return item

    def ready(self, difficulty: str) -> int:
        """How many puzzles are ready to pop right now (test/diagnostic aid)."""
        with self._lock:
            return len(self._items.get(difficulty, ()))

    @property
    def executor(self) -> ProcessPoolExecutor | None:
        """Live process executor for off-loop on-demand generation, or None
        (stubbed pool, disabled pool, or a broken executor)."""
        return None if self._executor_broken else self._executor

    def break_executor(self) -> None:
        """Stop using a process executor that died (e.g. BrokenProcessPool).

        Warming is suspended and requests fall back to the in-process
        threadpool — availability over throughput.
        """
        with self._lock:
            if self._executor_broken:
                return
            self._executor_broken = True
            self._executor = None
            self._futures.clear()
            self._inflight = {d: 0 for d in self._targets}
        print(
            "warning: puzzle pool's process pool died; requests fall back to "
            "on-demand generation (consider a server restart)",
            file=sys.stderr,
        )

    # -- control thread ----------------------------------------------------

    def _control_loop(self) -> None:
        while True:
            with self._lock:
                if self._stopped:
                    return
            self._submit_missing()
            self._wakeup.wait(CONTROL_TICK)
            with self._lock:
                if self._stopped:
                    return
            self._wakeup.clear()
            self._collect_done()

    def _submit_missing(self) -> None:
        if self._submit_fn is None and self._executor is None:
            return  # broken/disabled executor: nothing to submit through
        now = time.monotonic()
        for difficulty in DIFFICULTY_ORDER:
            if difficulty not in self._targets:
                continue
            # submit the whole shortfall at once; the executor's max_workers
            # throttles actual concurrency (cheap difficulties land first —
            # DIFFICULTY_ORDER is fastest-first)
            while True:
                with self._lock:
                    need = (
                        self._targets[difficulty]
                        - len(self._items[difficulty])
                        - self._inflight[difficulty]
                    )
                    if (
                        self._stopped
                        or need <= 0
                        or now < self._next_attempt[difficulty]
                    ):
                        break
                    self._inflight[difficulty] += 1
                    seed = self._seed_fn()
                future = None
                try:
                    future = self._submit_one(seed, difficulty)
                except Exception as exc:
                    # the executor rejected the task outright — treat it the
                    # same as a failed generation (backoff, warn)
                    self._note_failure(difficulty, exc)
                if future is None:
                    with self._lock:
                        self._inflight[difficulty] -= 1
                    break  # stop submitting for this difficulty this pass
                with self._lock:
                    self._futures[future] = (difficulty, seed)

    def _submit_one(self, seed: int, difficulty: str) -> Future | None:
        if self._submit_fn is not None:
            return self._submit_fn(seed, difficulty)
        executor = self._executor
        if executor is None:
            return None
        return executor.submit(generate_worker, seed, difficulty)

    def _collect_done(self) -> None:
        with self._lock:
            entries = list(self._futures.items())
        if not entries:
            return
        done, _ = wait([future for future, _ in entries], timeout=CONTROL_TICK)
        for future, (difficulty, seed) in entries:
            if future not in done:
                continue
            with self._lock:
                self._futures.pop(future, None)
                self._inflight[difficulty] -= 1
            self._handle_result(future, difficulty, seed)

    def _handle_result(
        self, future: Future, difficulty: str, seed: int
    ) -> None:
        try:
            puzzle_dict, solution, killer_id = future.result()
        except BaseException as exc:
            # noqa: BLE001 deliberate: a worker crash (pickled GenerationError,
            # BrokenProcessPool, a generator bug) must never kill the pool.
            if isinstance(exc, BrokenExecutor):
                self.break_executor()
            else:
                self._note_failure(difficulty, exc)
            return
        item = PoolItem(
            seed=seed, puzzle_dict=puzzle_dict, solution=solution,
            killer_id=killer_id,
        )
        with self._lock:
            self._items[difficulty].append(item)
            self._failures[difficulty] = 0
            self._next_attempt[difficulty] = 0.0

    def _note_failure(self, difficulty: str, exc: BaseException) -> None:
        with self._lock:
            count = self._failures[difficulty] + 1
            self._failures[difficulty] = count
            delay = min(self._retry_base * 2 ** (count - 1), RETRY_DELAY_MAX)
            self._next_attempt[difficulty] = time.monotonic() + delay
        print(
            f"warning: puzzle pool warm generation failed "
            f"(difficulty={difficulty!r}): {exc!r}; retrying in {delay:.1f}s",
            file=sys.stderr,
        )
