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

from hypothesis import assume, given, strategies as st
from hypothesis.extra.hypofuzz.bayes import (
    MAX_COMMITMENT,
    BehaviorRate,
    Ewma,
    FirstLookPrior,
    commitment,
    crowding,
    thompson_sample,
)


def mean(rate):
    # of the posterior, which is a Gamma distribution
    return (rate.prior_behaviors + rate.behaviors) / (rate.prior_seconds + rate.seconds)


observations = st.lists(
    st.tuples(st.integers(0, 100), st.floats(0, 1000)), min_size=1, max_size=20
)


def test_prior_mean():
    assert mean(BehaviorRate()) == 1
    assert mean(BehaviorRate(prior_behaviors=1, prior_seconds=5)) == 0.2


def test_evidence_is_weighted_by_recency():
    rate = BehaviorRate()
    rate.update(behaviors=8, seconds=4)
    assert mean(rate) == (1 + 8 / 2) / (1 + 4 / 2)
    rate.update(behaviors=0, seconds=4)
    assert mean(rate) == pytest.approx((1 + 8 / 4) / (1 + 8 / 2))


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
    assert mean(rate) >= 0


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
            costs=[0.0 if name == incumbent else cost for name in names],
            horizons=[10] * len(names),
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


def test_ewma_is_a_running_average():
    cost = Ewma()
    assert not cost.observed
    cost.update(1)
    assert cost.seconds == 1
    cost.update(2)
    assert cost.seconds == pytest.approx(1.2)


@given(st.floats(0.001, 100), st.floats(1, 1e6))
def test_commitment_minimises_time_lost(switch_cost, age):
    def lost(d):
        # to switching, and to our option's rate drifting while we stay on it
        return switch_cost / d + d / age

    best = commitment(switch_cost=switch_cost, age=age)
    assert lost(best) <= lost(best * 0.9)
    if best < MAX_COMMITMENT * switch_cost:
        assert lost(best) <= lost(best * 1.1)


def test_commitment_is_capped():
    assert commitment(switch_cost=1, age=100) == 10
    assert commitment(switch_cost=1, age=1e9) == MAX_COMMITMENT
    assert commitment(switch_cost=0.01, age=1e9) == MAX_COMMITMENT * 0.01


def test_observe_takes_running_totals():
    whole, parts = BehaviorRate(), BehaviorRate()
    whole.update(behaviors=3, seconds=10)
    whole.update(behaviors=2, seconds=5)
    parts.observe(3, 10)
    parts.observe(5, 15)
    assert mean(parts) == mean(whole)
    assert parts.total_seconds == 15


def test_first_look_prior_is_soon_corrected():
    prior = FirstLookPrior()
    assert prior.seconds_per_behavior == 0.01
    # slow tests, which discover one behavior every ten seconds
    for _ in range(3):
        prior.update(behaviors=1, seconds=10)
    assert prior.seconds_per_behavior == pytest.approx(10, rel=0.3)


@given(observations, st.data())
def test_extend_is_the_same_as_observing_it_all(observed, data):
    split = data.draw(st.integers(0, len(observed)))
    whole, first, second = BehaviorRate(), BehaviorRate(), BehaviorRate()
    for i, (behaviors, seconds) in enumerate(observed):
        for rate in (whole, first if i < split else second):
            rate.update(behaviors=behaviors, seconds=seconds)
    # we have no way to weight evidence which took no time
    assume(first.total_seconds > 0 and second.total_seconds > 0)
    first.extend(second)
    for name in ["behaviors", "seconds", "total_behaviors", "total_seconds"]:
        assert getattr(first, name) == pytest.approx(getattr(whole, name))


def test_crowding_spreads_workers_between_new_options_only():
    assert crowding(workers=0, age=1, horizon=10) == 1
    assert crowding(workers=1, age=1, horizon=10) < 0.1
    assert crowding(workers=1, age=1e5, horizon=10) > 0.99
    assert crowding(workers=3, age=5, horizon=10) < crowding(
        workers=1, age=5, horizon=10
    )
