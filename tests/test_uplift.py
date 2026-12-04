"""Uplift model checks: on made-up data where the answer is known, then on the real Hillstrom file if it's there."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import hillstrom  # noqa: E402
import uplift  # noqa: E402


def fake(n=40000, seed=0):
    """Randomised test where the email only works on people who bought both lines before."""
    rng = np.random.default_rng(seed)
    d = pd.DataFrame({
        "months_since_purchase": rng.integers(1, 13, n), "spend_last_year": rng.gamma(2, 120, n),
        "bought_mens": rng.random(n) < 0.6, "bought_womens": rng.random(n) < 0.6, "new_customer": rng.random(n) < 0.5,
        "area": rng.choice(["urban", "suburban", "rural"], n), "purchase_channel": rng.choice(["web", "phone"], n),
        "arm": rng.choice(["control", "mens_email"], n),
    })
    both = d.bought_mens & d.bought_womens
    p = 0.10 + np.where((d.arm == "mens_email") & both, 0.15, 0.0)
    d["visited"] = rng.random(n) < p
    return uplift.prepare(d)


def test_qini_ends_at_the_overall_effect():
    d = fake()
    q = uplift.qini(d, np.random.default_rng(0).random(len(d)))
    t, c = d[d.treated == 1], d[d.treated == 0]
    expected = t.y.sum() - c.y.sum() * len(t) / len(c)
    assert q.extra_visits.iloc[-1] == pytest.approx(expected)
    assert q.share_targeted.iloc[0] == 0 and q.share_targeted.iloc[-1] == pytest.approx(1)


def test_t_learner_finds_the_group_that_responds():
    d = fake()
    train, test = uplift.split(d)
    for kind in ("gradient boosting", "logistic regression"):
        score = uplift.t_learner(train, test, kind)
        dec = uplift.deciles(test, score)
        # the top decile should be mostly "bought both" customers, who are the only ones it works on
        assert dec.actual_uplift.iloc[0] > 0.10
        assert dec.actual_uplift.iloc[-1] < 0.05


@pytest.mark.skipif(not hillstrom.CSV.exists(), reason="Hillstrom CSV not downloaded")
def test_real_data_results():
    res = uplift.run(hillstrom.CSV)
    s = res["20_uplift_summary"].set_index("model")
    assert (s.extra_visits_all > 0).all()
    # both models should do at least a little better than emailing at random
    assert (s.qini_coefficient > 0).all()
    dec = res["20_uplift_deciles"]
    lr = dec[dec.model == "logistic regression"].set_index("decile")
    overall = (lr.actual_uplift * lr.customers).sum() / lr.customers.sum()
    assert lr.actual_uplift.loc[1] > overall
