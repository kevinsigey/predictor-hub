"""Anytime-valid statistics for the paper report: confidence sequences and Holm.

A fixed-n interval is only valid if you look once. The report is read every day,
so its verdict cells use a CONFIDENCE SEQUENCE: an interval that stays valid at
every n at once, so checking it repeatedly and stopping when it looks good does
not inflate the error rate.

Unit of evidence: one GAME (or race). The input is one value per game (the mean
of that game's rows), in time order. Rungs of one game are not independent, so
they are collapsed before any boundary is applied.

Boundary (normal mixture; Howard, Ramdas, McAuliffe & Sekhon 2021, "Time-uniform,
nonparametric, nonasymptotic confidence sequences", Annals of Statistics 49(2),
Eq. for the normal mixture / Robbins 1970):

  Standardise by the scale sigma. With S_n = sum (x_i - mu)/sigma and intrinsic
  time V = n, mixing exp(lam*S - lam^2*V/2) over lam ~ N(0, 1/rho) gives the
  martingale  M_n = sqrt(rho/(V+rho)) * exp(S^2 / (2(V+rho))).
  By Ville's inequality P(exists n: M_n >= 1/alpha) <= alpha, i.e. with
  probability >= 1-alpha, for ALL n simultaneously

      |S_n| < u(V) = sqrt( (V + rho) * log( (V + rho) / (rho * alpha^2) ) )

  so  mu in  mean_n +/- sigma * u(n) / n.
  rho is tuned so the boundary is tightest at n_tune games (Howard et al. 2021): rho = n_tune / (2 log(1/alpha) + log(1 + 2 log(1/alpha))). Here
  alpha = 0.05 and n_tune = 1000 games.

The anytime-valid p-value for H0: mu = 0 is  p_n = min(1, min_{t<=n} 1/M_t)  (the
running minimum, valid by Ville).

Approximation, stated plainly: sigma is the sample sd of the game values so far,
a plug-in, not a known sub-Gaussian constant. That is exact for known sigma and
slightly anti-conservative for small n with heavy tails; the simulation test
checks the null crossing rate with the plug-in, and `MIN_GAMES` keeps the first
few noisy sd estimates from being read at all.

Holm (1979) step-down adjustment is applied across the declared family of cells.
"""
from __future__ import annotations

import math

ALPHA = 0.05
N_TUNE = 1000
MIN_GAMES = 10  # no interval below this many games: the plug-in sd is too noisy


def rho_for(n_tune: int = N_TUNE, alpha: float = ALPHA) -> float:
    a = math.log(1.0 / alpha)
    return n_tune / (2.0 * a + math.log(1.0 + 2.0 * a))


def boundary(v: float, *, rho: float, alpha: float = ALPHA) -> float:
    """u(V): the mixture boundary on the standardised sum at intrinsic time V."""
    return math.sqrt((v + rho) * math.log((v + rho) / (rho * alpha * alpha)))


def _log_mixture(s: float, v: float, rho: float) -> float:
    return 0.5 * math.log(rho / (v + rho)) + s * s / (2.0 * (v + rho))


def confidence_sequence(values, *, alpha: float = ALPHA, n_tune: int = N_TUNE,
                        min_games: int = MIN_GAMES) -> dict | None:
    """The sequence's state after the last value: mean, interval, anytime p.

    `values` is one number per game, oldest game first. None below `min_games`.
    """
    xs = [float(v) for v in values]
    n = len(xs)
    if n < min_games:
        return None
    rho = rho_for(n_tune, alpha)
    total = sq = 0.0
    log_m_best = 0.0
    sd = mean = 0.0
    for t, x in enumerate(xs, 1):
        total += x
        sq += x * x
        if t < min_games:
            continue
        mean = total / t
        sd = math.sqrt(max(sq - t * mean * mean, 0.0) / (t - 1))
        if sd > 0:
            log_m_best = max(log_m_best, _log_mixture(total / sd, t, rho))
    half = sd * boundary(n, rho=rho, alpha=alpha) / n
    return {"n_games": n, "mean": mean, "lo": mean - half, "hi": mean + half,
            "p_anytime": min(1.0, math.exp(-log_m_best)),
            "excludes_zero": mean - half > 0 or mean + half < 0}


def crosses_zero_anywhere(values, *, alpha: float = ALPHA, n_tune: int = N_TUNE,
                          min_games: int = MIN_GAMES) -> bool:
    """True if the sequence's interval excluded 0 at ANY n along the path (for the null test)."""
    rho = rho_for(n_tune, alpha)
    total = sq = 0.0
    for t, x in enumerate(values, 1):
        total += x
        sq += x * x
        if t < min_games:
            continue
        mean = total / t
        sd = math.sqrt(max(sq - t * mean * mean, 0.0) / (t - 1))
        if abs(mean) > sd * boundary(t, rho=rho, alpha=alpha) / t:
            return True
    return False


def holm(pvalues: dict) -> dict:
    """Holm step-down adjusted p-values for {cell: p}; None p's are left out of the family."""
    items = sorted(((p, k) for k, p in pvalues.items() if p is not None))
    m = len(items)
    out, running = {k: None for k in pvalues}, 0.0
    for i, (p, k) in enumerate(items):
        running = max(running, min(1.0, (m - i) * p))
        out[k] = running
    return out
