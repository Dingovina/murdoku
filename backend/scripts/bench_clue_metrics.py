"""Calibration benchmark for the clue-set quality metrics (ideas.md).

Generates a fixed batch of puzzles per difficulty and prints the
distribution of the kept-set metrics: diversity (Pielou evenness over the
family taxonomy), per-family mean counts, and the utility summary.

The diversity gate is DISABLED for the run (the script exports
``MURDOKU_NO_DIVERSITY_GATE=1`` before importing ``murdoku.generator``),
so the measured distribution is the raw pre-gate one — use it to choose
``metrics.DIVERSITY_MIN`` thresholds (suggested quantiles are printed at
the bottom), then re-run WITHOUT the flag (or with ``--gate``) to measure
the post-gate generation cost, attempt inflation and dead seeds.

Usage (repo root, with the project venv):
    python backend/scripts/bench_clue_metrics.py [--gate] [--seeds N]
"""

import os
import sys
import time

if "--gate" not in sys.argv:
    # must be set before murdoku.generator is imported (flag read at import)
    os.environ["MURDOKU_NO_DIVERSITY_GATE"] = "1"

from murdoku.generator import DIFFICULTIES, GenerationError, generate
from murdoku.metrics import DIVERSITY_MIN, compute_metrics

DEFAULT_SEEDS = 40  # per difficulty
QUANTILES = (0.05, 0.10)  # suggested-threshold rejection rates to report


def quantile(sorted_values: list[float], q: float) -> float:
    """Linear-interpolated quantile of an ascending list."""
    if not sorted_values:
        return 0.0
    pos = q * (len(sorted_values) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac


def fmt_row(values: list[float]) -> str:
    return (f"min {values[0]:.3f}  p10 {values[1]:.3f}  p25 {values[2]:.3f}  "
            f"med {values[3]:.3f}  p75 {values[4]:.3f}  p90 {values[5]:.3f}  "
            f"max {values[6]:.3f}")


def distribution(values: list[float]) -> list[float]:
    ordered = sorted(values)
    return [min(ordered) if ordered else 0.0,
            quantile(ordered, 0.10), quantile(ordered, 0.25),
            quantile(ordered, 0.50), quantile(ordered, 0.75),
            quantile(ordered, 0.90),
            max(ordered) if ordered else 0.0]


def main() -> int:
    seeds_per = DEFAULT_SEEDS
    if "--seeds" in sys.argv:
        seeds_per = int(sys.argv[sys.argv.index("--seeds") + 1])
    from murdoku.metrics import FAMILIES
    gate_on = "--gate" in sys.argv
    print(f"bench_clue_metrics: {seeds_per} seeds per difficulty, "
          f"diversity gate {'ON' if gate_on else 'OFF (raw distribution)'}")
    for difficulty in DIFFICULTIES:
        diversities = []
        utilities = []
        clue_counts = []
        times = []
        attempts = []
        family_sum: dict[str, float] = dict.fromkeys(FAMILIES, 0.0)
        dead = 0
        below = 0
        for seed in range(1, seeds_per + 1):
            started = time.perf_counter()
            try:
                result = generate(seed, difficulty)
            except GenerationError:
                dead += 1
                continue
            times.append((time.perf_counter() - started) * 1000.0)
            attempts.append(result.meta["attempts"])
            clue_counts.append(result.meta["clue_count"])
            metrics = compute_metrics(result.puzzle, list(result.puzzle.clues))
            diversities.append(metrics["diversity"])
            utilities.append(metrics["utility"]["mean"])
            for family, count in metrics["family_counts"].items():
                family_sum[family] += count
            if gate_on and metrics["diversity"] < DIVERSITY_MIN[difficulty]:
                below += 1  # must stay zero: the gate rejected them already
        n = len(diversities)
        print(f"\n{difficulty}: ok {n}, dead {dead}")
        if not n:
            continue
        print(f"  time ms     avg {sum(times) / n:.0f}  max {max(times):.0f}"
              f"   attempts max {max(attempts)}"
              f"   clues avg {sum(clue_counts) / n:.1f}")
        print(f"  diversity   {fmt_row(distribution(diversities))}")
        print(f"  utility avg {fmt_row(distribution(utilities))}")
        print("  families    " + "  ".join(
            f"{f}={family_sum[f] / n:.1f}" for f in FAMILIES
            if family_sum[f]))
        if not gate_on:
            for q in QUANTILES:
                thr = quantile(sorted(diversities), q)
                rejected = sum(1 for d in diversities if d < thr)
                print(f"  threshold at p{int(q * 100):02d} = {thr:.3f} "
                      f"-> would reject {rejected}/{n} "
                      f"({100.0 * rejected / n:.1f}%)")
        elif below:
            print(f"  WARNING: {below} accepted puzzles are below "
                  f"DIVERSITY_MIN[{difficulty}]={DIVERSITY_MIN[difficulty]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
