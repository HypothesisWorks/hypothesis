# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from collections.abc import Callable, Hashable
from typing import Any, Never, NoReturn

from hypothesis.internal.conjecture.choice import Impossible, InvertResultT, ValueHole
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.internal.reflection import get_pretty_function_description
from hypothesis.lowlevel import FeatureFlags
from hypothesis.strategies._internal.strategies import (
    Ex,
    RecurT,
    SampledFromStrategy,
    SearchStrategy,
    T,
    is_hashable,
)
from hypothesis.strategies._internal.utils import cacheable, defines_strategy
from hypothesis.utils.conventions import UniqueIdentifier


class JustStrategy(SampledFromStrategy[Ex]):
    """A strategy which always returns a single fixed value.

    It's implemented as a length-one SampledFromStrategy so that all our
    special-case logic for filtering and sets applies also to just(x).

    The important difference from a SampledFromStrategy with only one
    element to choose is that JustStrategy *never* touches the underlying
    choice sequence, i.e. drawing neither reads from nor writes to `data`.
    This is a reasonably important optimisation (or semantic distinction!)
    for both JustStrategy and SampledFromStrategy.
    """

    @property
    def value(self) -> Ex:
        return self.elements[0]

    def __repr__(self) -> str:
        suffix = "".join(
            f".{name}({get_pretty_function_description(f)})"
            for name, f, _ in self._transformations
        )
        if self.value is None:
            return "none()" + suffix
        return f"just({get_pretty_function_description(self.value)}){suffix}"

    def calc_is_cacheable(self, recur: RecurT) -> bool:
        return is_hashable(self.value)

    def do_filtered_draw(self, data: ConjectureData) -> Ex | UniqueIdentifier:
        # The parent class's `do_draw` implementation delegates directly to
        # `do_filtered_draw`, which we can greatly simplify in this case since
        # we have exactly one value. (This also avoids drawing any data.)
        return self._transform(self.value, data=data)

    def _invert(self, value: Any) -> InvertResultT:
        result = super()._invert(value)
        if isinstance(result, tuple) and not isinstance(result[0], ValueHole):
            # unlike sampled_from, we draw no index before transforming
            return result[1:]
        return result


@defines_strategy(eager=True)
def just(value: T) -> SearchStrategy[T]:
    """Return a strategy which only generates ``value``.

    Note: ``value`` is not copied. Be wary of using mutable values.

    If ``value`` is the result of a callable, you can use
    :func:`builds(callable) <hypothesis.strategies.builds>` instead
    of ``just(callable())`` to get a fresh value each time.

    Examples from this strategy do not shrink (because there is only one).
    """
    return JustStrategy([value])


@defines_strategy(force_reusable_values=True)
def none() -> SearchStrategy[None]:
    """Return a strategy which only generates None.

    Examples from this strategy do not shrink (because there is only
    one).
    """
    return just(None)


class Nothing(SearchStrategy["Never"]):
    def calc_is_empty(self, recur: RecurT) -> bool:
        return True

    def do_draw(self, data: ConjectureData) -> NoReturn:
        # This method should never be called because draw() will mark the
        # data as invalid immediately because is_empty is True.
        raise NotImplementedError("This should never happen")

    def calc_has_reusable_values(self, recur: RecurT) -> bool:
        return True

    def __repr__(self) -> str:
        return "nothing()"

    def _invert(self, value: Any) -> InvertResultT:
        return Impossible(f"{self!r} produces no values")

    def map(self, pack: Callable[[Any], Any]) -> SearchStrategy["Never"]:
        return self

    def filter(self, condition: Callable[[Any], Any]) -> "SearchStrategy[Never]":
        return self

    def flatmap(
        self, expand: Callable[[Any], "SearchStrategy[Any]"]
    ) -> "SearchStrategy[Never]":
        return self


NOTHING = Nothing()


@cacheable
@defines_strategy(eager=True)
def nothing() -> SearchStrategy["Never"]:
    """This strategy never successfully draws a value and will always reject on
    an attempt to draw.

    Examples from this strategy do not shrink (because there are none).
    """
    return NOTHING


class BooleansStrategy(SearchStrategy[bool]):
    def do_draw(self, data: ConjectureData) -> bool:
        return data.draw_boolean()

    def _invert(self, value: Any) -> InvertResultT:
        if not isinstance(value, bool):
            return Impossible(f"{value!r} is not a bool")
        return (value,)

    def __repr__(self) -> str:
        return "booleans()"


class FeatureFlagsStrategy(SearchStrategy[FeatureFlags]):
    def __init__(
        self, names: tuple[Hashable, ...], at_least_one_of: tuple[Hashable, ...]
    ) -> None:
        super().__init__()
        self.names = names
        self.at_least_one_of = at_least_one_of

    def do_draw(self, data: ConjectureData) -> FeatureFlags:
        # In the original swarm testing paper they turn features on or off
        # uniformly at random. Instead we decide the probability with which to
        # disable features up front. This can allow for scenarios where all or
        # no features are enabled, which are vanishingly unlikely in the
        # original model.
        #
        # We shrink towards zero, i.e. towards every feature being enabled. That's
        # also more likely than any other probability, because some bugs need many
        # different features to interact.
        p_disabled = data.draw_integer(0, 254, weights={0: 0.25}) / 255
        disabled = [name for name in self.names if data.draw_boolean(p_disabled)]
        if self.at_least_one_of and set(self.at_least_one_of).issubset(disabled):
            disabled.remove(data.choice(self.at_least_one_of))
        enabled = [name for name in self.names if name not in disabled]
        return FeatureFlags(enabled=enabled, disabled=disabled)

    def __repr__(self) -> str:
        args = repr(list(self.names))
        if self.at_least_one_of:
            args += f", at_least_one_of={list(self.at_least_one_of)!r}"
        return f"feature_flags({args})"


class WeightedBooleansStrategy(SearchStrategy[bool]):
    def __init__(self, p: float) -> None:
        super().__init__()
        self.p = p

    def do_draw(self, data: ConjectureData) -> bool:
        return data.draw_boolean(self.p)

    def _invert(self, value: Any) -> InvertResultT:
        if not isinstance(value, bool):
            return Impossible(f"{value!r} is not a bool")
        if (value and self.p <= 0) or (not value and self.p >= 1):
            return Impossible(f"{value!r} cannot be drawn from {self!r}")
        return (value,)

    def __repr__(self) -> str:
        return f"weighted_booleans(p={self.p!r})"
