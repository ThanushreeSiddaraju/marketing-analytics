"""The geo holdout analysis should find the effect I planted, and not find one when there isn't any."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import geolift  # noqa: E402


@pytest.fixture(scope="module")
def result():
    return geolift.analyse(11, placebos=100)


def rows(res):
    return {r["method"]: r for r in res["rows"]}


def test_synthetic_control_weights_are_a_proper_mix(result):
    w = result["weights"]
    share = w / w.sum()
    assert (w >= -1e-9).all() and share.sum() == pytest.approx(1)
    pre = slice(0, geolift.WEEKS - geolift.TEST_WEEKS)
    fit = (result["actual"].iloc[pre] - result["synth"].iloc[pre]).abs() / result["actual"].iloc[pre]
    assert fit.mean() < 0.03   # it tracks the test markets closely before the pause


def test_synthetic_control_recovers_the_planted_effect(result):
    sc = rows(result)["synthetic control"]
    assert sc["ci90_low"] <= sc["true_change"] <= sc["ci90_high"]
    assert sc["p_value"] < 0.05
    assert abs(sc["estimated_change"] / sc["true_change"] - 1) < 0.25


def test_it_beats_difference_in_differences_here(result):
    r = rows(result)
    sc_err = abs(r["synthetic control"]["estimated_change"] - r["synthetic control"]["true_change"])
    did_err = abs(r["difference-in-differences"]["estimated_change"] - r["difference-in-differences"]["true_change"])
    assert sc_err < did_err


def test_no_effect_means_no_finding(monkeypatch):
    monkeypatch.setattr(geolift, "META_SHARE", 0.0)
    sc = rows(geolift.analyse(11, placebos=100))["synthetic control"]
    assert sc["true_change"] == pytest.approx(0, abs=5)  # sign-ups are rounded to one decimal
    assert sc["ci90_low"] <= 0 <= sc["ci90_high"]
    assert sc["p_value"] > 0.05


def test_repeat_check_shape():
    rc = geolift.repeat_check(range(1, 4), placebos=20)
    assert set(rc.method) == {"synthetic control", "difference-in-differences"}
    assert (rc.simulations == 3).all()
    assert np.isfinite(rc.median_abs_error).all()
