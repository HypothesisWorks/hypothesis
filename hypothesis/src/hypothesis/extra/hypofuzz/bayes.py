# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Bayesian estimates of how quickly we are discovering new behaviors.

Whatever HypoFuzz schedules, such as which test to fuzz next, is a choice
between sources of inputs, each of which discovers behaviors at some unknown
and gradually falling rate.  We keep a posterior over each rate, and choose by
Thompson sampling: draw a rate from each posterior and use the source with the
highest draw, which chooses each source exactly as often as it is likely to be
the best.

Switching is not free, for example because fixtures are torn down and set up,
so we commit to each choice for a while, see commitment(), and then only switch
if the gain would pay for it.
"""

import math
from collections.abc import Sequence
from random import Random
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget

# The longest we commit for, as a multiple of what the switch cost, in case
# commitment() is wrong about how little there is to gain from switching.
MAX_COMMITMENT = 200

T = TypeVar("T")


class BehaviorRate:
    """A posterior over the rate, in behaviors per second, at which one source
    of inputs is currently discovering new behaviors.

    Discoveries are a Poisson process, for which the conjugate prior is a
    Gamma distribution: after ``behaviors`` in ``seconds`` the posterior is
    ``Gamma(prior_behaviors + behaviors, prior_seconds + seconds)``.

    Rates fall as a test's behaviors are exhausted, so we weight evidence from
    time ``t`` of the ``total_seconds`` spent on this source by ``t /
    total_seconds``, which makes the effective window half of that time.
    """

    def __init__(
        self, *, prior_behaviors: float = 1.0, prior_seconds: float = 1.0
    ) -> None:
        self.prior_behaviors = prior_behaviors
        self.prior_seconds = prior_seconds
        # recency-weighted evidence, and the unweighted time it covers
        self.behaviors = 0.0
        self.seconds = 0.0
        self.total_seconds = 0.0
        self._observed = (0.0, 0.0)

    def observe(self, behaviors: float, seconds: float) -> None:
        """Update from running totals for this source."""
        last_behaviors, last_seconds = self._observed
        self.update(
            behaviors=behaviors - last_behaviors, seconds=seconds - last_seconds
        )
        self._observed = (behaviors, seconds)

    def update(self, *, behaviors: float, seconds: float) -> None:
        assert behaviors >= 0
        assert seconds >= 0
        total = self.total_seconds + seconds
        # the weights of what we knew, and of this observation taken as spread
        # evenly over its duration.
        old = self.total_seconds / total if total else 1.0
        new = (self.total_seconds + seconds / 2) / total if total else 1.0
        self.behaviors = self.behaviors * old + behaviors * new
        self.seconds = self.seconds * old + seconds * new
        self.total_seconds = total

    def sample(self, random: Random) -> float:
        return random.gammavariate(
            self.prior_behaviors + self.behaviors,
            1 / (self.prior_seconds + self.seconds),
        )


def thompson_sample(
    options: Sequence[T],
    samples: Sequence[float],
    *,
    costs: Sequence[float],
    horizon: float,
) -> T:
    """Choose the option which we expect to discover the most behaviors over the
    next ``horizon`` seconds, given a draw from the posterior over the rate of
    each, and how many of those seconds choosing it would cost us.

    Charging for a switch gives our choices hysteresis: we stay with what we
    are doing unless something else is better by enough to pay for the change.
    """
    assert len(options) == len(samples) == len(costs) > 0
    values = [
        sample * max(horizon - cost, 0.0)
        for sample, cost in zip(samples, costs, strict=True)
    ]
    return options[values.index(max(values))]


def commitment(*, switch_cost: float, age: float) -> float:
    """How many seconds to stay with an option for, having paid ``switch_cost``
    seconds to switch to it, when we had spent ``age`` seconds on what we were
    doing before.

    If we commit for ``d`` seconds then switching costs ``switch_cost / d`` of
    our time. Rates fall as roughly the reciprocal of the time spent, so in
    ``d`` seconds an option's rate drifts by about ``d / age`` of itself,
    which is the share of our progress that we lose by not following it. The
    total is least at ``d = sqrt(switch_cost * age)``: we switch freely while
    rates change quickly, and less and less as a campaign goes on.
    """
    return min(math.sqrt(switch_cost * age), MAX_COMMITMENT * switch_cost)


class Ewma:
    """An exponentially weighted moving average of how many seconds something
    takes. Until we've observed it, ``seconds`` is whatever guess we set."""

    def __init__(self) -> None:
        self.seconds = 0.0
        self.observed = False

    def update(self, seconds: float) -> None:
        if self.observed:
            self.seconds += 0.2 * (seconds - self.seconds)
        else:
            self.seconds = seconds
            self.observed = True


# for the behaviors estimators, we should incorporate a lookback across the
# history of workers for this test. Give higher weight to newer estimators
# (proportional to their confidence ie sample size).


def behaviors_per_input(target: "FuzzTarget") -> float:
    # an estimator for the number of behaviors the next input will discover.
    since = target.provider.since_new_behavior
    return (1 / since) if since > 0 else 1


def behaviors_per_second(target: "FuzzTarget") -> float:
    # an estimator for the number of behaviors discovered per second, assuming
    # one process is fuzzing this target continuously over that second.
    # This is a simple adjustment of behaviors_per_input for the test runtime.
    ninputs = target.provider.ninputs
    elapsed_time = target.provider.elapsed_time

    if elapsed_time == 0:
        return 1

    inputs_per_second = ninputs / elapsed_time
    return behaviors_per_input(target) * inputs_per_second


def softmax(values: list[float]) -> list[float]:
    if not values:
        return []
    # subtract max for numerical stability
    max_value = max(values)
    softmaxed = [math.exp(value - max_value) for value in values]

    total = sum(softmaxed)
    return [value / total for value in softmaxed]
