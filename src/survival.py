"""How long do customers keep paying? Kaplan-Meier survival curves by acquisition channel.

The lifetime value query (07_ltv_cac.sql) uses a simple churn rate: customers
lost divided by customer-months. That's fine as a summary, but most customers
are still paying when the data ends, and a churn rate can't show how the risk
changes over time. Kaplan-Meier handles both. A customer still paying in the
last month counts as "still alive, as far as we know" (censored) rather than
as a lifetime that ended, and the curve shows the share still paying after
each month.

The curves are compared with a log-rank test, which asks whether the gaps
between them are bigger than chance would give.

A customer's lifetime is the number of months they paid. They've churned if
their last invoice was before the last month of data.

Outputs (output/):
  19_survival_curves.csv    share still paying by month for each group, with 95% intervals
  19_survival_summary.csv   customers, churned, share still paying at 6 and 12 months, median lifetime
  19_survival_logrank.csv   log-rank test across the groups

Usage:  python src/survival.py [--db data/marketing.duckdb] [--out output]
"""
from __future__ import annotations

import argparse
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parents[1]
GROUPS = ["Google Search", "Meta Ads", "LinkedIn Ads"]


def lifetimes(db: Path) -> pd.DataFrame:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return con.execute("""
            WITH last_month AS (SELECT MAX(DATE_TRUNC('month', order_date)) AS m FROM fact_orders)
            SELECT l.channel, o.user_id,
                   COUNT(*) AS months_paid,
                   DATE_TRUNC('month', MAX(o.order_date)) < (SELECT m FROM last_month) AS churned
            FROM fact_orders o JOIN fact_leads l USING (user_id)
            GROUP BY ALL
        """).df()
    finally:
        con.close()


def kaplan_meier(durations: np.ndarray, events: np.ndarray) -> pd.DataFrame:
    """Survival after each month with a Greenwood 95% interval (log-log, so it stays within 0-1)."""
    durations, events = np.asarray(durations), np.asarray(events, dtype=bool)
    rows = [dict(month=0, at_risk=len(durations), churned=0, survival=1.0, ci_low=1.0, ci_high=1.0)]
    s, var_sum = 1.0, 0.0
    for t in range(1, int(durations.max()) + 1):
        n = int((durations >= t).sum())
        d = int(((durations == t) & events).sum())
        if n == 0:
            break
        if d:
            s *= 1 - d / n
            var_sum += d / (n * (n - d)) if n > d else np.inf
        if 0 < s < 1 and np.isfinite(var_sum) and var_sum > 0:
            se = np.sqrt(var_sum) / abs(np.log(s))
            lo, hi = s ** np.exp(1.96 * se), s ** np.exp(-1.96 * se)
        else:
            lo = hi = s
        rows.append(dict(month=t, at_risk=n, churned=d, survival=s, ci_low=lo, ci_high=hi))
    return pd.DataFrame(rows)


def logrank(durations: np.ndarray, events: np.ndarray, groups: np.ndarray) -> tuple[float, int, float]:
    """Log-rank test across any number of groups. Returns chi-square, degrees of freedom, p-value."""
    durations, events, groups = np.asarray(durations), np.asarray(events, dtype=bool), np.asarray(groups)
    labels = np.unique(groups)
    k = len(labels)
    observed = np.zeros(k)
    expected = np.zeros(k)
    V = np.zeros((k, k))
    for t in np.unique(durations[events]):
        at_risk = durations >= t
        n = at_risk.sum()
        d = ((durations == t) & events).sum()
        n_g = np.array([(at_risk & (groups == g)).sum() for g in labels])
        d_g = np.array([((durations == t) & events & (groups == g)).sum() for g in labels])
        observed += d_g
        expected += d * n_g / n
        if n > 1:
            f = d * (n - d) / (n * n * (n - 1))
            V += f * (np.diag(n_g * n) - np.outer(n_g, n_g))
    diff = (observed - expected)[:-1]
    chi2 = float(diff @ np.linalg.pinv(V[:-1, :-1]) @ diff)
    df = k - 1
    return chi2, df, float(stats.chi2.sf(chi2, df))


def run(db: Path) -> dict[str, pd.DataFrame]:
    lt = lifetimes(db)
    curves, summary = [], []
    for g in [*GROUPS, "All customers"]:
        sub = lt if g == "All customers" else lt[lt.channel == g]
        km = kaplan_meier(sub.months_paid.to_numpy(), sub.churned.to_numpy())
        km.insert(0, "group", g)
        curves.append(km)
        at = lambda m, km=km: km.loc[km.month <= m, "survival"].iloc[-1]  # noqa: E731
        below = km[km.survival <= 0.5]
        summary.append(dict(group=g, customers=len(sub), churned=int(sub.churned.sum()),
                            still_paying_6m=at(6), still_paying_12m=at(12),
                            median_months=int(below.month.iloc[0]) if len(below) else None))
    sel = lt[lt.channel.isin(GROUPS)]
    chi2, df, p = logrank(sel.months_paid.to_numpy(), sel.churned.to_numpy(), sel.channel.to_numpy())
    test = pd.DataFrame([dict(groups=", ".join(GROUPS), chi_square=chi2, degrees_of_freedom=df, p_value=p)])
    return {"19_survival_curves": pd.concat(curves, ignore_index=True).round(4),
            "19_survival_summary": pd.DataFrame(summary).round(4), "19_survival_logrank": test.round(6)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=ROOT / "data" / "marketing.duckdb")
    ap.add_argument("--out", type=Path, default=ROOT / "output")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    res = run(args.db)
    for name, df in res.items():
        df.to_csv(args.out / f"{name}.csv", index=False)
    print(res["19_survival_summary"].to_string(index=False))
    print(res["19_survival_logrank"].to_string(index=False))


if __name__ == "__main__":
    main()
