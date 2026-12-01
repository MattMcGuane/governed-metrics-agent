"""Helpers for the eval scoreboard."""

from __future__ import annotations


def cost_per_correct(total_usd: float, n_correct: int) -> float | None:
    """Dollars spent per correct answer.

    Returns None when nothing was correct — dividing by zero would hide
    a complete failure behind a fake number. The harness should print
    that case as "n/a (0 correct)".
    """
    if n_correct <= 0:
        return None
    return total_usd / n_correct
