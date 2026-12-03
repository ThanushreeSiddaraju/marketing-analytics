"""Kaplan-Meier and the log-rank test, checked against hand-worked numbers, then run on the sample data."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import survival  # noqa: E402
from build_model import build  # noqa: E402


def test_kaplan_meier_matches_hand_calculation():
    # five customers: churned after 1, churned after 2, still paying at 2, churned after 3, still paying at 4
    km = survival.kaplan_meier([1, 2, 2, 3, 4], [1, 1, 0, 1, 0]).set_index("month")
    # month 1: 4/5 = 0.8; month 2: 0.8 * 3/4 = 0.6; month 3: two at risk, one churns -> 0.3; month 4: no churn
    assert km.survival.loc[[0, 1, 2, 3, 4]].tolist() == pytest.approx([1, 0.8, 0.6, 0.3, 0.3])
    assert km.at_risk.loc[3] == 2
    assert (km.ci_low <= km.survival).all() and (km.survival <= km.ci_high).all()


def test_nobody_churning_means_flat_survival():
    km = survival.kaplan_meier([3, 5, 6], [0, 0, 0])
    assert (km.survival == 1).all()


def two_group_logrank(d, e, g):
    """The textbook two-group version, written out separately to check the general one."""
    O1 = E1 = V = 0.0
    for t in np.unique(d[e]):
        r = d >= t
        n, n1 = r.sum(), (r & (g == 0)).sum()
        dt = ((d == t) & e).sum()
        O1 += ((d == t) & e & (g == 0)).sum()
        E1 += dt * n1 / n
        if n > 1:
            V += dt * (n1 / n) * (1 - n1 / n) * (n - dt) / (n - 1)
    return (O1 - E1) ** 2 / V


def test_logrank_matches_the_two_group_formula():
    rng = np.random.default_rng(0)
    d = rng.integers(1, 13, 200)
    e = rng.random(200) < 0.4
    g = rng.integers(0, 2, 200)
    chi2, df, _ = survival.logrank(d, e, g)
    assert df == 1
    assert chi2 == pytest.approx(two_group_logrank(d, e, g), rel=1e-9)


def test_logrank_separates_different_groups_and_not_identical_ones():
    rng = np.random.default_rng(1)
    n = 300
    g = np.repeat([0, 1, 2], n // 3)
    churn = np.where(g == 2, 0.25, 0.05)        # group 2 churns five times as fast
    d = np.minimum(rng.geometric(churn), 12)
    e = d < 12
    assert survival.logrank(d, e, g)[2] < 0.001
    same = rng.integers(0, 3, n)                  # random labels, no real difference
    assert survival.logrank(d, e, same)[2] > 0.01


@pytest.fixture(scope="module")
def res(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("surv")
    subprocess.run([sys.executable, str(ROOT / "src" / "make_sample_data.py"), "--out", str(tmp / "raw")],
                   check=True, capture_output=True)
    build(tmp / "raw", tmp / "s.duckdb")
    return survival.run(tmp / "s.duckdb")


def test_sample_data_curves(res):
    s = res["19_survival_summary"].set_index("group")
    assert s.loc["All customers", "customers"] == 623
    assert s.loc[survival.GROUPS, "customers"].sum() < 623
    c = res["19_survival_curves"]
    for _, g in c.groupby("group"):
        assert g.survival.is_monotonic_decreasing and g.survival.iloc[0] == 1
    # LinkedIn customers churn least in the generator's settings
    assert s.loc["LinkedIn Ads", "still_paying_6m"] > s.loc["Meta Ads", "still_paying_6m"]
