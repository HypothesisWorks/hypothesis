# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Warm-start fuzzing from example values which Hypothesis did not generate.

HypoFuzz mutates choice sequences, not values, so an example value - from an
``@example``, scraped from production, or proposed by a language model - is only
useful as a seed once we know which choices make the test's strategies produce
it.  Hypothesis strategies can often work that out ("inversion"); where they
can't, we can ask a solver to search for such choices (see hypothesis.extra.hypofuzz.solver).
"""

from collections.abc import Callable, Iterable, Iterator
from random import Random
from typing import Any, TypeVar

from hypothesis.control import BuildContext
from hypothesis.errors import StopTest
from hypothesis.extra.hypofuzz.database import ChoicesT
from hypothesis.internal.conjecture.choice import ValueHole
from hypothesis.internal.conjecture.data import ConjectureData, Status
from hypothesis.internal.reflection import get_signature

T = TypeVar("T", bound=Callable[..., Any])
SeedsT = Iterable[dict[str, Any]] | Callable[[], Iterable[dict[str, Any]]]

SEEDS_ATTRIBUTE = "_hypofuzz_seeds"


def seeds(examples: SeedsT) -> Callable[[T], T]:
    """Decorator which gives HypoFuzz a corpus of example inputs for a test.

    ``examples`` is an iterable of dicts mapping the argument names passed to
    ``@given`` to values, or a function returning such an iterable (so that a
    large corpus is only loaded when fuzzing).  Unlike ``@example``, seeds
    are not run by Hypothesis itself, are best-effort, and need not be valid
    for the test's strategies - HypoFuzz skips or approximates those it cannot
    reproduce.
    """

    def accept(test: T) -> T:
        test.__dict__.setdefault(SEEDS_ATTRIBUTE, []).append(examples)
        return test

    return accept


def _explicit_examples(wrapped_test: Any) -> Iterator[dict[str, Any]]:
    inner_test = wrapped_test.hypothesis.inner_test
    posargs = [
        p.name
        for p in get_signature(inner_test).parameters.values()
        if p.kind is p.POSITIONAL_OR_KEYWORD
    ]
    for example in reversed(getattr(wrapped_test, "hypothesis_explicit_examples", ())):
        if example.args:
            if len(example.args) > len(posargs):
                continue
            yield dict(zip(posargs[-len(example.args) :], example.args, strict=True))
        else:
            yield dict(example.kwargs)


def seed_examples(wrapped_test: Any) -> Iterator[dict[str, Any]]:
    """Yield each ``@example`` and ``@seeds`` input for this test, as kwargs."""
    yield from _explicit_examples(wrapped_test)
    for fn in (wrapped_test, wrapped_test.hypothesis.inner_test):
        for examples in getattr(fn, SEEDS_ATTRIBUTE, ()):
            yield from examples() if callable(examples) else examples


def _equal(a: Any, b: Any) -> bool:
    try:
        return bool(a == b)
    except Exception:
        return False


def invert_example(
    strategies: dict[str, Any],
    example: dict[str, Any],
    *,
    wrapped_test: Callable[..., Any],
    random: Random,
) -> tuple[ChoicesT, bool] | None:
    """Return ``(choices, exact)`` for a choice sequence which makes
    ``strategies`` draw ``example``, or as close as we could get.

    ``exact`` is whether replaying ``choices`` really does draw ``example``.
    If not, the choices are still a valid input which shares whatever parts of
    the example we could invert.  Returns None if the example does not match
    the test's arguments, or we couldn't draw anything at all.
    """
    if not isinstance(example, dict) or set(example) != set(strategies):
        return None

    data = ConjectureData.for_choices(
        tuple(ValueHole(example[name]) for name in strategies), random=random
    )
    drawn = {}
    try:
        with BuildContext(data, wrapped_test=wrapped_test):
            for name, strategy in strategies.items():
                drawn[name] = data.draw(strategy)
    except StopTest:
        pass
    except Exception:
        return None
    data.freeze()
    if data.status < Status.VALID:
        return None
    exact = data.misaligned_at is None and all(
        _equal(drawn[name], example[name]) for name in strategies
    )
    return data.choices, exact
