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

Everything which HypoFuzz schedules - which test to fuzz next, and whether to
spend the next few seconds on mutation, on a solver, or on searching for a
seed - is a choice between sources of inputs, each of which discovers
behaviors at some unknown and gradually falling rate.  We want to spend our
time wherever that rate is highest, and so keep a posterior over the rate of
each source, and choose between sources by Thompson sampling: draw a rate from
each posterior, and use the source with the highest draw.  A source is thereby
chosen exactly as often as it is likely to be the best one, which spends time
on uncertain sources only in proportion to what we might gain.

Switching is not free - fixtures are torn down and set up, a solver has to
start - so we commit to each choice for long enough to keep the cost of
switching small, and then only switch if the gain would pay for it.
"""

from collections.abc import Sequence
from random import Random
from typing import TypeVar

# We always behave as if a switch costs at least this fraction of the time we
# then commit to, because not everything it costs us can be measured: caches go
# cold, and neither option gets a long enough run to judge it by.
MIN_SWITCH_COST = 0.1
# How long we commit to an option for, as a multiple of what it cost to switch
# to it, so that we spend at most a twentieth of our time on switching.
COMMITMENT = 20

T = TypeVar("T")


class BehaviorRate:
    """A posterior over the rate, in behaviors per second, at which one source
    of inputs is currently discovering new behaviors.

    We model discoveries as a Poisson process, for which the conjugate prior
    is a Gamma distribution: after ``behaviors`` discoveries in ``seconds``,
    the posterior is ``Gamma(prior_behaviors + behaviors, prior_seconds +
    seconds)``.

    Rates fall as a test's behaviors are exhausted, so old evidence overstates
    the current rate.  We therefore weight evidence from time ``t`` of the
    ``total_seconds`` spent on this source by ``t / total_seconds``, which
    makes the effective window of observation half of that time, however
    often we update.
    """

    def __init__(
        self, *, prior_behaviors: float = 1.0, prior_seconds: float = 1.0
    ) -> None:
        self.prior_behaviors = prior_behaviors
        self.prior_seconds = prior_seconds
        # discounted evidence
        self.behaviors = 0.0
        self.seconds = 0.0
        # undiscounted time spent on this source
        self.total_seconds = 0.0

    def update(self, *, behaviors: float, seconds: float) -> None:
        assert behaviors >= 0
        assert seconds >= 0
        total_seconds = self.total_seconds + seconds
        # the weight of our previous evidence, and of this observation, which we
        # take to be spread evenly over its duration.
        old = new = 1.0
        if total_seconds > 0:
            old = self.total_seconds / total_seconds
            new = (self.total_seconds + seconds / 2) / total_seconds
        self.behaviors = self.behaviors * old + behaviors * new
        self.seconds = self.seconds * old + seconds * new
        self.total_seconds = total_seconds

    @property
    def mean(self) -> float:
        return (self.prior_behaviors + self.behaviors) / (
            self.prior_seconds + self.seconds
        )

    def sample(self, random: Random) -> float:
        return random.gammavariate(
            self.prior_behaviors + self.behaviors,
            1 / (self.prior_seconds + self.seconds),
        )


def thompson_sample(
    options: Sequence[T],
    samples: Sequence[float],
    *,
    switch_costs: Sequence[float],
    horizon: float,
) -> T:
    """Choose the option which we expect to discover the most behaviors over the
    next ``horizon`` seconds, given a draw from the posterior over the rate of
    each and how many of those seconds we would lose by switching to it.

    Charging for the switch is what gives our choices hysteresis: we stay with
    what we are doing unless something else is better by enough to pay for
    the change, however noisy the draws are.
    """
    assert options
    assert len(options) == len(samples) == len(switch_costs)
    values = [
        sample * max(horizon - cost, 0.0)
        for sample, cost in zip(samples, switch_costs, strict=True)
    ]
    return options[values.index(max(values))]


class SwitchCost:
    """A running estimate of how many seconds it costs us to switch to
    something, as an exponentially weighted average of what it has cost."""

    def __init__(self, initial: float = 0.0) -> None:
        self.seconds = initial
        self._observed = False

    def update(self, seconds: float) -> None:
        if self._observed:
            self.seconds += 0.2 * (seconds - self.seconds)
        else:
            self.seconds = seconds
            self._observed = True
