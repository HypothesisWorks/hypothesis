# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from random import Random

import pytest

from hypothesis import given, strategies as st
from hypothesis.extra.hypofuzz.bayes import (
    BehaviorRate,
    SwitchCost,
    thompson_sample,
)

observations = st.lists(
    st.tuples(st.integers(0, 100), st.floats(0, 1000)), min_size=1, max_size=20
)


def test_prior_mean():
    assert BehaviorRate().mean == 1
    assert BehaviorRate(prior_behaviors=1, prior_seconds=5).mean == 0.2


def test_evidence_is_weighted_by_recency():
    rate = BehaviorRate()
    rate.update(behaviors=8, seconds=4)
    assert rate.mean == (1 + 8 / 2) / (1 + 4 / 2)
    rate.update(behaviors=0, seconds=4)
    assert rate.mean == pytest.approx((1 + 8 / 4) / (1 + 8 / 2))


@given(observations, st.integers(2, 10))
def test_evidence_window_does_not_depend_on_how_often_we_update(observed, n):
    whole, parts = BehaviorRate(), BehaviorRate()
    for _, seconds in observed:
        whole.update(behaviors=0, seconds=seconds)
        for _ in range(n):
            parts.update(behaviors=0, seconds=seconds / n)
    assert whole.seconds == pytest.approx(parts.seconds)
    assert whole.seconds == pytest.approx(whole.total_seconds / 2)


@given(observations)
def test_evidence_window_is_at_most_time_spent(observed):
    rate = BehaviorRate()
    for behaviors, seconds in observed:
        rate.update(behaviors=behaviors, seconds=seconds)
    total = sum(seconds for _, seconds in observed)
    assert rate.total_seconds == pytest.approx(total)
    assert 0 <= rate.seconds <= total + 1e-6
    assert rate.mean >= 0


@given(observations, st.randoms(use_true_random=False))
def test_samples_are_positive_rates(observed, random):
    rate = BehaviorRate()
    for behaviors, seconds in observed:
        rate.update(behaviors=behaviors, seconds=seconds)
    assert rate.sample(random) >= 0


def choose(rates, random, *, incumbent=None, cost=0.0, n=1000):
    names = list(rates)
    return [
        thompson_sample(
            names,
            [rates[name].sample(random) for name in names],
            switch_costs=[0.0 if name == incumbent else cost for name in names],
            horizon=10,
        )
        for _ in range(n)
    ]


def observed(*, behaviors, seconds):
    rate = BehaviorRate()
    rate.update(behaviors=behaviors, seconds=seconds)
    return rate


def test_thompson_sampling_prefers_the_better_source_but_explores():
    rates = {
        "good": observed(behaviors=40, seconds=20),
        "bad": observed(behaviors=10, seconds=20),
    }
    assert 900 < choose(rates, Random(0)).count("good") < 1000


def test_thompson_sampling_tries_sources_we_know_little_about():
    rates = {"known": observed(behaviors=20, seconds=200), "unknown": BehaviorRate()}
    assert choose(rates, Random(0)).count("unknown") > 500


def test_switch_cost_keeps_us_on_the_incumbent():
    rates = {
        "a": observed(behaviors=20, seconds=20),
        "b": observed(behaviors=20, seconds=20),
    }
    free = choose(rates, Random(0), incumbent="a")
    assert 400 < free.count("a") < 600
    costly = choose(rates, Random(0), incumbent="a", cost=3)
    assert costly.count("a") > free.count("a") + 100
    # but not when the alternative is much better
    rates["b"] = observed(behaviors=200, seconds=20)
    assert choose(rates, Random(0), incumbent="a", cost=3).count("b") > 990


def test_never_switch_if_it_would_take_the_whole_horizon():
    rates = {"a": observed(behaviors=1, seconds=100), "b": BehaviorRate()}
    assert set(choose(rates, Random(0), incumbent="a", cost=10)) == {"a"}


def test_switch_cost_is_a_running_average():
    cost = SwitchCost(initial=5)
    assert cost.seconds == 5
    cost.update(1)
    assert cost.seconds == 1
    cost.update(2)
    assert cost.seconds == pytest.approx(1.2)
