# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import enum
import hashlib
import heapq
import math
import sys
from collections import OrderedDict, abc
from collections.abc import Callable, Iterator, Sequence
from functools import lru_cache, partial
from types import CodeType, FunctionType, MethodType
from typing import TYPE_CHECKING, TypeVar

from hypothesis.errors import InvalidArgument
from hypothesis.internal.compat import int_from_bytes
from hypothesis.internal.floats import next_up
from hypothesis.internal.lambda_sources import _function_key

if TYPE_CHECKING:
    from hypothesis.internal.conjecture.choice import ChoiceT
    from hypothesis.internal.conjecture.data import ConjectureData


LABEL_MASK = 2**64 - 1


def calc_label_from_name(name: str) -> int:
    hashed = hashlib.sha384(name.encode()).digest()
    return int_from_bytes(hashed[:8])


def calc_label_from_callable(f: Callable) -> int:
    # Labels must be equal for structurally identical strategies, so we never
    # use hash(f), which by default depends on the identity of f.
    while isinstance(f, (MethodType, partial)):
        f = f.__func__ if isinstance(f, MethodType) else f.func
    # On PyPy, builtins are functions too but have no bytecode to inspect.
    if isinstance(f, FunctionType) and isinstance(f.__code__, CodeType):
        # Passing the code object ignores default argument values, like we do
        # closed-over values, because their repr might include their address.
        return calc_label_from_name(repr(_function_key(f.__code__, ignore_name=True)))
    # Classes and builtins are labelled by name, and other callables by type.
    name = getattr(f, "__qualname__", None)
    return calc_label_from_name(name if isinstance(name, str) else type(f).__qualname__)


def calc_label_from_cls(cls: type) -> int:
    return calc_label_from_name(cls.__qualname__)


def combine_labels(*labels: int) -> int:
    label = 0
    for l in labels:
        label = (label << 1) & LABEL_MASK
        label ^= l
    return label


SAMPLE_IN_SAMPLER_LABEL = calc_label_from_name("a sample() in Sampler")
ONE_FROM_MANY_LABEL = calc_label_from_name("one more from many()")


T = TypeVar("T")


def identity(v: T) -> T:
    return v


def fisher_yates_shuffle(data: "ConjectureData", ls: list[T]) -> None:
    """Shuffle ``ls`` in place, drawing from ``data``.

    Reversed Fisher-Yates shuffle: swap each element with itself or with a
    later element.  This shrinks i==j for each element, i.e. towards no change,
    so a shuffled sequence shrinks back to its original order.  We don't
    consider the last element as it's always a no-op.
    """
    for i in range(len(ls) - 1):
        j = data.draw_integer(i, len(ls) - 1)
        ls[i], ls[j] = ls[j], ls[i]


def check_sample(
    values: type[enum.Enum] | Sequence[T], strategy_name: str
) -> Sequence[T]:
    if "numpy" in sys.modules and isinstance(values, sys.modules["numpy"].ndarray):
        if values.ndim != 1:
            raise InvalidArgument(
                "Only one-dimensional arrays are supported for sampling, "
                f"and the given value has {values.ndim} dimensions (shape "
                f"{values.shape}).  This array would give samples of array slices "
                "instead of elements!  Use np.ravel(values) to convert "
                "to a one-dimensional array, or tuple(values) if you "
                "want to sample slices."
            )
    elif not isinstance(values, (OrderedDict, abc.Sequence, enum.EnumMeta)):
        raise InvalidArgument(
            f"Cannot sample from {values!r} because it is not an ordered collection. "
            f"Hypothesis goes to some length to ensure that the {strategy_name} "
            "strategy has stable results between runs. To replay a saved "
            "test case, the sampled values must have the same iteration order "
            "on every run - ruling out sets, dicts, etc due to hash "
            "randomization. Most cases can simply use `sorted(values)`, but "
            "mixed types or special values such as math.nan require careful "
            "handling - and note that when shrinking a test case, "
            "Hypothesis treats earlier values as simpler."
        )
    if isinstance(values, range):
        # Pyright is unhappy with every way I've tried to type-annotate this
        # function, so fine, we'll just ignore the analysis error.
        return values  # type: ignore
    # pyrefly: ignore [bad-return]
    return tuple(values)


@lru_cache(64)
def compute_sampler_table(weights: tuple[float, ...]) -> list[tuple[int, int, float]]:
    n = len(weights)
    table: list[list[int | float | None]] = [[i, None, None] for i in range(n)]
    total = sum(weights)
    num_type = type(total)

    zero = num_type(0)  # type: ignore
    one = num_type(1)  # type: ignore

    small: list[int] = []
    large: list[int] = []

    probabilities = [w / total for w in weights]
    scaled_probabilities: list[float] = []

    for i, alternate_chance in enumerate(probabilities):
        scaled = alternate_chance * n
        scaled_probabilities.append(scaled)
        if scaled == 1:
            table[i][2] = zero
        elif scaled < 1:
            small.append(i)
        else:
            large.append(i)
    heapq.heapify(small)
    heapq.heapify(large)

    while small and large:
        lo = heapq.heappop(small)
        hi = heapq.heappop(large)

        assert lo != hi
        assert scaled_probabilities[hi] > one
        assert table[lo][1] is None
        table[lo][1] = hi
        table[lo][2] = one - scaled_probabilities[lo]
        scaled_probabilities[hi] = (
            scaled_probabilities[hi] + scaled_probabilities[lo]
        ) - one

        if scaled_probabilities[hi] < 1:
            heapq.heappush(small, hi)
        elif scaled_probabilities[hi] == 1:
            table[hi][2] = zero
        else:
            heapq.heappush(large, hi)
    while large:
        table[large.pop()][2] = zero
    while small:
        table[small.pop()][2] = zero

    new_table: list[tuple[int, int, float]] = []
    for base, alternate, alternate_chance in table:
        assert isinstance(base, int)
        assert isinstance(alternate, int) or alternate is None
        assert alternate_chance is not None
        if alternate is None:
            new_table.append((base, base, alternate_chance))
        elif alternate < base:
            new_table.append((alternate, base, one - alternate_chance))
        else:
            new_table.append((base, alternate, alternate_chance))
    new_table.sort()
    return new_table


class Sampler:
    """Sampler based on Vose's algorithm for the alias method. See
    http://www.keithschwarz.com/darts-dice-coins/ for a good explanation.

    The general idea is that we store a table of triples (base, alternate, p).
    base. We then pick a triple uniformly at random, and choose its alternate
    value with probability p and else choose its base value. The triples are
    chosen so that the resulting mixture has the right distribution.

    We maintain the following invariants to try to produce good shrinks:

    1. The table is in lexicographic (base, alternate) order, so that choosing
       an earlier value in the list always lowers (or at least leaves
       unchanged) the value.
    2. base[i] < alternate[i], so that shrinking the draw always results in
       shrinking the chosen element.
    """

    table: list[tuple[int, int, float]]  # (base_idx, alt_idx, alt_chance)

    def __init__(self, weights: Sequence[float], *, observe: bool = True):
        self.observe = observe
        self.table = compute_sampler_table(tuple(weights))

    def sample(
        self,
        data: "ConjectureData",
        *,
        forced: int | None = None,
    ) -> int:
        if self.observe:
            data.start_span(SAMPLE_IN_SAMPLER_LABEL)
        forced_choice = (  # pragma: no branch # https://github.com/nedbat/coveragepy/issues/1617
            None
            if forced is None
            else next(
                (base, alternate, alternate_chance)
                for (base, alternate, alternate_chance) in self.table
                if forced == base or (forced == alternate and alternate_chance > 0)
            )
        )
        base, alternate, alternate_chance = data.choice(
            self.table,
            forced=forced_choice,
            observe=self.observe,
        )
        forced_use_alternate = None
        if forced is not None:
            # we maintain this invariant when picking forced_choice above.
            # This song and dance about alternate_chance > 0 is to avoid forcing
            # e.g. draw_boolean(p=0, forced=True), which is an error.
            forced_use_alternate = forced == alternate and alternate_chance > 0
            assert forced == base or forced_use_alternate

        use_alternate = data.draw_boolean(
            alternate_chance,
            forced=forced_use_alternate,
            observe=self.observe,
        )
        if self.observe:
            data.stop_span()
        if use_alternate:
            assert forced is None or alternate == forced, (forced, alternate)
            return alternate
        else:
            assert forced is None or base == forced, (forced, base)
            return base


_INTERLEAVED_MANY_MSG = (
    "Iteration over many() is interleaved with other draws.  Are you iterating "
    "over several many() objects at once, e.g. with zip()?"
)


class many:
    """Utility class for collections. Bundles up the logic we use for "should I
    keep drawing more values?" and handles starting and stopping spans in
    the right place.

    Intended usage is something like:

    with many(data, ...) as elements:
        for _ in elements:
            if not add_stuff_to_result():
                elements.reject()

    Leaving the loop early with ``break``, ``return``, or an exception is
    supported, and keeps both the span tree and the choice sequence well-formed.
    """

    def __init__(
        self,
        data: "ConjectureData",
        min_size: int,
        max_size: int | float,
        average_size: int | float,
        *,
        forced: int | None = None,
        observe: bool = True,
    ) -> None:
        assert 0 <= min_size <= average_size <= max_size
        assert forced is None or min_size <= forced <= max_size
        self.min_size = min_size
        self.max_size = max_size
        self.data = data
        self.forced_size = forced
        self.p_continue = _calc_p_continue(average_size - min_size, max_size - min_size)
        self.count = 0
        self.rejections = 0
        self.force_stop = False
        self.observe = observe
        self._depth: int | None = None
        self._iterated = False
        self._closed = False
        self._done = False
        self._in_element = False
        self._rejected = False

    def __enter__(self) -> "many":
        if self._depth is not None:
            raise InvalidArgument("Cannot reuse a many() object.")
        self._depth = self.data.depth
        return self

    def __exit__(self, exc_type: type | None, *_: object) -> None:
        self._closed = True
        if self.data.frozen:
            return
        if self.data.depth != self._expected_depth():
            if exc_type is None:
                raise InvalidArgument(_INTERLEAVED_MANY_MSG)
            return
        self._finish_element()
        if exc_type is None and not self._done:
            # We exited the loop early, so draw a (forced) stop decision.  This
            # makes our choice sequence look like a natural stop.
            self.force_stop = True
            self._decide()

    def __iter__(self) -> Iterator[None]:
        if self._depth is None or self._closed:
            raise InvalidArgument(
                "many() must be used as `with many(...) as elements:` "
                "followed by `for _ in elements:`, inside the with-block."
            )
        if self._iterated:
            raise InvalidArgument("Cannot iterate over a many() more than once.")
        self._iterated = True
        return self._iterate()

    def _iterate(self) -> Iterator[None]:
        data = self.data
        while True:
            if self._closed:
                raise InvalidArgument("Cannot iterate over many() after exiting it.")
            if data.depth != self._expected_depth():
                raise InvalidArgument(_INTERLEAVED_MANY_MSG)
            if self._in_element:
                self._finish_element()
            if not self._decide():
                return
            self.count += 1
            self._in_element = True
            self._rejected = False
            yield

    def reject(self, why: str | None = None) -> None:
        """Reject the current element (i.e. don't count it towards our budget
        of elements because it's not going to go in the final collection)."""
        if not self._in_element or self._rejected:
            raise InvalidArgument(
                "reject() can only be called once per element, inside the loop."
            )
        self.count -= 1
        self.rejections += 1
        self._rejected = True
        # We set a minimum number of rejections before we give up to avoid
        # failing too fast when we reject the first draw.
        if self.rejections > max(3, 2 * self.count):
            if self.count < self.min_size:
                self.data.mark_invalid(why)
            else:
                self.force_stop = True

    def _expected_depth(self) -> int:
        assert self._depth is not None
        return self._depth + (self._in_element and self.observe)

    def _finish_element(self) -> None:
        if self._in_element:
            self._in_element = False
            if self.observe:
                # A rejected element does not contribute to the collection, so
                # discard its span - the shrinker can then delete it wholesale.
                self.data.stop_span(discard=self._rejected)

    def _decide(self) -> bool:
        if self.force_stop and self.count < self.min_size:
            self.data.mark_invalid(
                f"stopped with {self.count} elements, below min_size={self.min_size}"
            )
        if self.observe:
            self.data.start_span(ONE_FROM_MANY_LABEL)
        if self.min_size == self.max_size:
            # if we have to hit an exact size, draw unconditionally until that
            # point, and no further.
            should_continue = self.count < self.min_size
        else:
            forced_result = None
            if self.force_stop:
                # if our size is forced, we can't stop in a way that would
                # cause us to differ from the forced size.
                assert self.forced_size is None or self.count == self.forced_size
                forced_result = False
            elif self.count < self.min_size:
                forced_result = True
            elif self.count >= self.max_size:
                forced_result = False
            elif self.forced_size is not None:
                forced_result = self.count < self.forced_size
            # Don't enumerate "simplest" choices for this draw, so that probes
            # of collections inside unique collections stop at min_size.
            depth, self.data.unique_element_depth = self.data.unique_element_depth, 0
            should_continue = self.data.draw_boolean(
                self.p_continue,
                forced=forced_result,
                observe=self.observe,
            )
            self.data.unique_element_depth = depth
        if not should_continue:
            self._done = True
            if self.observe:
                self.data.stop_span()
        return should_continue


class invert_many:
    """The inversion counterpart of ``many``: the boolean choices that
    ``many`` would draw around each element. Fixed-size collections draw no
    booleans at all; variable-size ones draw a continuation boolean before
    each element (forced while below min_size, but forced draws still consume
    a choice) and a final False to stop (forced at max_size)."""

    def __init__(self, min_size: int, max_size: int | float) -> None:
        self._variable_size = min_size != max_size

    def more(self) -> tuple["ChoiceT", ...]:
        return (True,) if self._variable_size else ()

    def done(self) -> tuple["ChoiceT", ...]:
        return (False,) if self._variable_size else ()


SMALLEST_POSITIVE_FLOAT: float = next_up(0.0) or sys.float_info.min


@lru_cache
def _calc_p_continue(desired_avg: float, max_size: int | float) -> float:
    """Return the p_continue which will generate the desired average size."""
    assert desired_avg <= max_size, (desired_avg, max_size)
    if desired_avg == max_size:
        return 1.0
    p_continue = 1 - 1.0 / (1 + desired_avg)
    if p_continue == 0 or max_size == math.inf:
        assert 0 <= p_continue < 1, p_continue
        return p_continue
    assert 0 < p_continue < 1, p_continue
    # For small max_size, the infinite-series p_continue is a poor approximation,
    # and while we can't solve the polynomial a few rounds of iteration quickly
    # gets us a good approximate solution in almost all cases (sometimes exact!).
    while _p_continue_to_avg(p_continue, max_size) > desired_avg:
        # This is impossible over the reals, but *can* happen with floats.
        p_continue -= 0.0001
        # If we've reached zero or gone negative, we want to break out of this loop,
        # and do so even if we're on a system with the unsafe denormals-are-zero flag.
        # We make that an explicit error in st.floats(), but here we'd prefer to
        # just get somewhat worse precision on collection lengths.
        if p_continue < SMALLEST_POSITIVE_FLOAT:
            p_continue = SMALLEST_POSITIVE_FLOAT
            break
    # Let's binary-search our way to a better estimate!  We tried fancier options
    # like gradient descent, but this is numerically stable and works better.
    hi = 1.0
    while desired_avg - _p_continue_to_avg(p_continue, max_size) > 0.01:
        assert 0 < p_continue < hi, (p_continue, hi)
        mid = (p_continue + hi) / 2
        if _p_continue_to_avg(mid, max_size) <= desired_avg:
            p_continue = mid
        else:
            hi = mid
    assert 0 < p_continue < 1, p_continue
    assert _p_continue_to_avg(p_continue, max_size) <= desired_avg
    return p_continue


def _p_continue_to_avg(p_continue: float, max_size: int | float) -> float:
    """Return the average_size generated by this p_continue and max_size."""
    if p_continue >= 1:
        return max_size
    return (1.0 / (1 - p_continue) - 1) * (1 - p_continue**max_size)
