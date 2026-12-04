"""Uplift model on the real Hillstrom data: who does the email actually change?

The experiment analysis (hillstrom.py) answers "did the men's email work on
average". An uplift model asks something more useful for targeting: for each
customer, how much does the email change their chance of visiting? Someone who
would have visited anyway isn't worth emailing, and neither is someone who
won't come either way.

Uplift can't be seen for any one person (each customer either got the email or
didn't), so it's learned from the randomised groups. This uses the T-learner:
one model for visit probability among emailed customers, one among the
no-email group, and the uplift is the difference. I fit it with gradient
boosting and with logistic regression and compare them.

Everything is scored on a held-out half of the customers. Customers are ranked
by predicted uplift; for the top 10%, 20% and so on, the real uplift in that
group (visit rate of the emailed minus visit rate of the not emailed) shows
whether the ranking means anything. The Qini curve sums that up: how many
extra visits you'd get by emailing the top-ranked share, compared with picking
people at random.

Outputs (output/):
  20_uplift_deciles.csv   real uplift by decile of predicted uplift, per model
  20_uplift_qini.csv      the Qini curve per model and for random targeting
  20_uplift_summary.csv   Qini coefficient and extra visits from emailing the top 30% / 50%

Usage:  python src/uplift.py [--out output]
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

import hillstrom

ROOT = Path(__file__).resolve().parents[1]
TREATMENT = "mens_email"
OUTCOME = "visited"
NUMERIC = ["months_since_purchase", "spend_last_year"]
FLAGS = ["bought_mens", "bought_womens", "new_customer"]
CATEGORICAL = ["area", "purchase_channel"]


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    d = df[df.arm.isin([TREATMENT, "control"])].copy()
    d["treated"] = (d.arm == TREATMENT).astype(int)
    d["y"] = d[OUTCOME].astype(int)
    for f in FLAGS:
        d[f] = d[f].astype(int)
    return d.reset_index(drop=True)


def split(d: pd.DataFrame, seed: int = 0) -> tuple[pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    test = rng.random(len(d)) < 0.5
    return d[~test], d[test]


def make_model(kind: str):
    if kind == "gradient boosting":
        pre = ColumnTransformer([("cat", OneHotEncoder(handle_unknown="ignore"), CATEGORICAL)], remainder="passthrough")
        return make_pipeline(pre, HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200,
                                                                 min_samples_leaf=200, random_state=0))
    pre = ColumnTransformer([("cat", OneHotEncoder(handle_unknown="ignore"), CATEGORICAL),
                             ("num", StandardScaler(), NUMERIC)], remainder="passthrough")
    return make_pipeline(pre, LogisticRegression(max_iter=2000, C=1.0))


def t_learner(train: pd.DataFrame, test: pd.DataFrame, kind: str) -> np.ndarray:
    cols = NUMERIC + FLAGS + CATEGORICAL
    preds = {}
    for t in (0, 1):
        part = train[train.treated == t]
        m = make_model(kind).fit(part[cols], part.y)
        preds[t] = m.predict_proba(test[cols])[:, 1]
    return preds[1] - preds[0]


def qini(test: pd.DataFrame, score: np.ndarray, points: int = 20) -> pd.DataFrame:
    """Extra visits from emailing the top-scored share, scaled to the whole held-out group."""
    order = np.argsort(-score, kind="stable")
    t = test.treated.to_numpy()[order]
    y = test.y.to_numpy()[order]
    n = len(order)
    rows = [dict(share_targeted=0.0, extra_visits=0.0)]
    for k in np.linspace(n / points, n, points).astype(int):
        nt, nc = t[:k].sum(), (1 - t[:k]).sum()
        yt, yc = (y[:k] * t[:k]).sum(), (y[:k] * (1 - t[:k])).sum()
        # visits among the emailed, minus what the not-emailed suggest they'd have done anyway
        extra = yt - yc * (nt / nc) if nc else 0.0
        rows.append(dict(share_targeted=k / n, extra_visits=extra))
    return pd.DataFrame(rows)


def deciles(test: pd.DataFrame, score: np.ndarray) -> pd.DataFrame:
    d = test.assign(score=score)
    d["decile"] = 10 - pd.qcut(d.score.rank(method="first"), 10, labels=False)   # 1 = highest predicted uplift
    out = []
    for dec, g in d.groupby("decile"):
        t, c = g[g.treated == 1], g[g.treated == 0]
        out.append(dict(decile=int(dec), customers=len(g), predicted_uplift=g.score.mean(),
                        actual_uplift=t.y.mean() - c.y.mean(), visit_rate_emailed=t.y.mean(), visit_rate_not_emailed=c.y.mean()))
    return pd.DataFrame(out)


def run(csv: Path | None = None) -> dict[str, pd.DataFrame]:
    d = prepare(hillstrom.load(csv or hillstrom.fetch()))
    train, test = split(d)
    qini_rows, dec_rows, summary = [], [], []
    random_curve = qini(test, np.random.default_rng(1).random(len(test)))
    total = random_curve.extra_visits.iloc[-1]
    random_area = np.trapezoid(random_curve.extra_visits, random_curve.share_targeted)
    for kind in ["gradient boosting", "logistic regression"]:
        score = t_learner(train, test, kind)
        q = qini(test, score)
        area = np.trapezoid(q.extra_visits, q.share_targeted)
        at = lambda s, q=q: float(np.interp(s, q.share_targeted, q.extra_visits))  # noqa: E731
        qini_rows.append(q.assign(model=kind))
        dec_rows.append(deciles(test, score).assign(model=kind))
        summary.append(dict(model=kind, qini_coefficient=(area - random_area) / abs(total),
                            extra_visits_all=total, extra_visits_top30=at(0.3), extra_visits_top50=at(0.5),
                            share_of_extra_from_top30=at(0.3) / total, share_of_extra_from_top50=at(0.5) / total,
                            test_customers=len(test)))
    qini_rows.append(random_curve.assign(model="random"))
    return {"20_uplift_summary": pd.DataFrame(summary).round(4),
            "20_uplift_qini": pd.concat(qini_rows, ignore_index=True).round(3),
            "20_uplift_deciles": pd.concat(dec_rows, ignore_index=True).round(4)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "output")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    res = run()
    for name, df in res.items():
        df.to_csv(args.out / f"{name}.csv", index=False)
    print(res["20_uplift_summary"].T.to_string())
    print(res["20_uplift_deciles"][res["20_uplift_deciles"].model == "gradient boosting"].to_string(index=False))


if __name__ == "__main__":
    main()
