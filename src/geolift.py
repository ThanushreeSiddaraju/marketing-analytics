"""Geo holdout test: what happens to sign-ups if Meta ads are switched off in a few markets?

Attribution models can only reshuffle credit between channels. A holdout is
how you find out what a channel actually adds: turn it off somewhere, keep it
on everywhere else, and compare. User-level tests aren't possible for most ad
platforms any more, so this is usually done by market.

There's no real holdout to analyse, so this simulates one with a known
answer. 24 markets with their own size, trend and noise (built from a few
shared patterns, the way real regions move together), weekly sign-ups for a
year, and Meta switched off in 4 randomly picked markets for the last 8 weeks.
Because I set the effect, the estimate can be checked against it.

Two estimates:
  difference-in-differences  how much more the test markets changed than all the others
  synthetic control          a weighted mix of untouched markets that tracked the test
                             markets before the pause, used as the "what would have
                             happened" line during it

For uncertainty, each method is rerun 200 times pretending a random set of
untouched markets had been the test group. Those placebo effects show how big
a gap you get from noise alone, which gives a p-value and an interval.

Outputs (output/):
  18_geolift_summary.csv   estimate, interval and p-value per method, next to the true effect
  18_geolift_weekly.csv    test markets each week: actual, synthetic control, true counterfactual
  18_geolift_weights.csv   which untouched markets make up the synthetic control
  18_geolift_repeat_check.csv  both methods on 12 differently simulated sets of markets

Usage:  python src/geolift.py [--out output] [--seed 11]
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import nnls

ROOT = Path(__file__).resolve().parents[1]
MARKETS = 24
TREATED = 4
WEEKS = 52
TEST_WEEKS = 8
META_SHARE = 0.12      # share of a market's sign-ups that only happen because of Meta ads
PLACEBOS = 200
META_SPEND_PER_MARKET_WEEK = 1400.0


def simulate(seed: int = 11) -> tuple[pd.DataFrame, list[str], np.ndarray]:
    """Weekly sign-ups per market. Returns the panel (actual), the test markets, and
    the true counterfactual for the test markets (what they'd have done with Meta on)."""
    rng = np.random.default_rng(seed)
    t = np.arange(WEEKS)
    factors = np.vstack([
        np.ones(WEEKS),
        np.sin(2 * np.pi * t / 52),
        np.cos(2 * np.pi * t / 26),
        np.cumsum(rng.normal(0, 0.03, WEEKS)),
    ])
    names = [f"Market {i + 1:02d}" for i in range(MARKETS)]
    size = rng.lognormal(np.log(120), 0.5, MARKETS)
    load = np.column_stack([np.ones(MARKETS), rng.normal(0.12, 0.05, MARKETS),
                            rng.normal(0.06, 0.03, MARKETS), rng.normal(1.0, 0.4, MARKETS)])
    base = size[:, None] * (load @ factors)
    base = base * (1 + rng.normal(0, 0.04, base.shape))
    treated = sorted(rng.choice(names, TREATED, replace=False).tolist())
    actual = base.copy()
    idx = [names.index(m) for m in treated]
    actual[idx, -TEST_WEEKS:] *= 1 - META_SHARE
    panel = pd.DataFrame(np.round(actual, 1).T, columns=names)
    panel.index.name = "week"
    counterfactual = base[idx].sum(axis=0)
    return panel, treated, counterfactual


def diff_in_diff(panel: pd.DataFrame, treated: list[str]) -> float:
    """Average weekly change in the test group minus the change in the rest, scaled to the test group."""
    pre, post = slice(0, WEEKS - TEST_WEEKS), slice(WEEKS - TEST_WEEKS, WEEKS)
    t = panel[treated].sum(axis=1)
    c = panel.drop(columns=treated).sum(axis=1)
    # compare in relative terms so a big control group doesn't swamp the test group
    t_change = t.iloc[post].mean() / t.iloc[pre].mean()
    c_change = c.iloc[post].mean() / c.iloc[pre].mean()
    return (t_change - c_change) * t.iloc[pre].mean() * TEST_WEEKS


def synth_weights(panel: pd.DataFrame, treated: list[str], controls: list[str]) -> pd.Series:
    """Non-negative weights summing to one so the weighted controls match the test group before the pause.

    Solved as non-negative least squares with an extra, heavily weighted row that asks the
    weights to add up to one. NNLS has an exact solution, so the answer is the same on every
    machine, which a general-purpose optimiser on this badly scaled problem didn't manage.
    """
    pre = slice(0, WEEKS - TEST_WEEKS)
    y = panel[treated].sum(axis=1).iloc[pre].to_numpy()
    X = panel[controls].iloc[pre].to_numpy()
    scale = y.mean() / X.mean(axis=0)            # put every control on the test group's scale first
    A = X * scale / y.mean()
    b = y / y.mean()
    penalty = 1000.0
    w, _ = nnls(np.vstack([A, penalty * np.ones(len(controls))]), np.append(b, penalty))
    return pd.Series(w * scale, index=controls)


def synth_effect(panel: pd.DataFrame, treated: list[str], controls: list[str]) -> tuple[float, pd.Series, pd.Series]:
    w = synth_weights(panel, treated, controls)
    synth = panel[controls] @ w
    actual = panel[treated].sum(axis=1)
    gap = actual - synth
    return gap.iloc[-TEST_WEEKS:].sum(), synth, w


def placebo_effects(panel: pd.DataFrame, treated: list[str], rng: np.random.Generator,
                    n: int = PLACEBOS) -> dict[str, np.ndarray]:
    controls = [m for m in panel.columns if m not in treated]
    out = {"difference-in-differences": [], "synthetic control": []}
    for _ in range(n):
        fake = sorted(rng.choice(controls, TREATED, replace=False).tolist())
        rest = [m for m in controls if m not in fake]
        sub = panel[fake + rest]
        base = sub[fake].sum(axis=1).iloc[:WEEKS - TEST_WEEKS].mean() * TEST_WEEKS
        out["difference-in-differences"].append(diff_in_diff(sub, fake) / base)
        out["synthetic control"].append(synth_effect(sub, fake, rest)[0] / base)
    return {k: np.array(v) for k, v in out.items()}


def analyse(seed: int, placebos: int = PLACEBOS) -> dict:
    """Simulate one holdout and estimate it both ways. Shared by run() and the repeat check."""
    panel, treated, cf = simulate(seed)
    controls = [m for m in panel.columns if m not in treated]
    actual = panel[treated].sum(axis=1)
    true_effect = (actual.to_numpy() - cf)[-TEST_WEEKS:].sum()
    pre_level = actual.iloc[:WEEKS - TEST_WEEKS].mean() * TEST_WEEKS
    placebo = placebo_effects(panel, treated, np.random.default_rng(seed + 1), placebos)
    sc_effect, synth, w = synth_effect(panel, treated, controls)
    est = {"difference-in-differences": diff_in_diff(panel, treated), "synthetic control": sc_effect}
    rows = []
    for m, e in est.items():
        pl = placebo[m] * pre_level   # placebo gaps on the test group's scale
        rows.append(dict(method=m, estimated_change=e, ci90_low=e - np.percentile(pl, 95),
                         ci90_high=e - np.percentile(pl, 5), true_change=true_effect,
                         p_value=(np.abs(pl) >= abs(e)).mean()))
    return dict(panel=panel, treated=treated, cf=cf, actual=actual, synth=synth, weights=w, rows=rows)


def repeat_check(seeds: range = range(1, 13), placebos: int = 60) -> pd.DataFrame:
    """Run the whole thing on 12 differently simulated sets of markets, so the comparison
    between methods doesn't rest on one lucky draw."""
    out = []
    for sd in seeds:
        for r in analyse(sd, placebos)["rows"]:
            out.append(dict(seed=sd, method=r["method"], error_vs_truth=r["estimated_change"] / r["true_change"] - 1,
                            interval_holds_truth=r["ci90_low"] <= r["true_change"] <= r["ci90_high"]))
    df = pd.DataFrame(out)
    return df.groupby("method").agg(simulations=("seed", "size"),
                                    median_abs_error=("error_vs_truth", lambda x: x.abs().median()),
                                    interval_held_truth=("interval_holds_truth", "mean")).reset_index()


def run(seed: int = 11) -> dict[str, pd.DataFrame]:
    a = analyse(seed)
    actual, synth, w, cf, panel, treated = a["actual"], a["synth"], a["weights"], a["cf"], a["panel"], a["treated"]
    spend = META_SPEND_PER_MARKET_WEEK * TREATED * TEST_WEEKS
    summary = pd.DataFrame(a["rows"])
    test_total = actual.iloc[-TEST_WEEKS:].sum()
    summary["relative_change"] = summary.estimated_change / (test_total - summary.estimated_change)
    summary["true_relative_change"] = -META_SHARE
    summary["meta_spend_paused"] = spend
    summary["cost_per_incremental_signup"] = np.where(summary.estimated_change < 0, spend / -summary.estimated_change, np.nan)
    pre = slice(0, WEEKS - TEST_WEEKS)
    summary["pre_period_fit_mape"] = ((actual.iloc[pre] - synth.iloc[pre]).abs() / actual.iloc[pre]).mean()
    summary["test_markets"] = ", ".join(treated)
    weekly = pd.DataFrame({"week": panel.index + 1, "test_markets_actual": actual.to_numpy(),
                           "synthetic_control": synth.to_numpy(), "true_counterfactual": cf,
                           "in_test": panel.index >= WEEKS - TEST_WEEKS})
    weights = (w / w.sum()).rename("weight").reset_index().rename(columns={"index": "market"})
    weights = weights[weights.weight > 0.005].sort_values("weight", ascending=False)
    return {"18_geolift_summary": summary.round(4), "18_geolift_weekly": weekly.round(1),
            "18_geolift_weights": weights.round(4), "18_geolift_repeat_check": repeat_check().round(4)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "output")
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    res = run(args.seed)
    for name, df in res.items():
        df.to_csv(args.out / f"{name}.csv", index=False)
    print(res["18_geolift_summary"].T.to_string())
    print(res["18_geolift_weights"].to_string(index=False))


if __name__ == "__main__":
    main()
