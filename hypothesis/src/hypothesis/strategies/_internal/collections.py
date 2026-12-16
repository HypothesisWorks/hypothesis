# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import copy
from bisect import bisect_left
from collections.abc import Callable, Iterable, Mapping
from itertools import islice
from typing import Any, TypeGuard, overload

from hypothesis import strategies as st
from hypothesis.control import current_build_context
from hypothesis.errors import InvalidArgument
from hypothesis.internal.conjecture import utils as cu
from hypothesis.internal.conjecture.choice import (
    ChoiceT,
    Impossible,
    ImpureInversion,
    InvertResultT,
    ValueHole,
)
from hypothesis.internal.conjecture.data import UNIQUE_COLLECTION_LABEL, ConjectureData
from hypothesis.internal.conjecture.engine import BUFFER_SIZE
from hypothesis.internal.conjecture.junkdrawer import LazySequenceCopy, equal_values
from hypothesis.internal.conjecture.utils import combine_labels
from hypothesis.internal.filtering import get_integer_predicate_bounds
from hypothesis.internal.reflection import is_identity_function
from hypothesis.lowlevel import many
from hypothesis.strategies._internal.strategies import (
    T1,
    T3,
    T4,
    T5,
    Ex,
    FilteredStrategy,
    RecurT,
    SampledFromStrategy,
    SearchStrategy,
    T,
    check_strategy,
    filter_not_satisfied,
)
from hypothesis.strategies._internal.utils import cacheable, defines_strategy
from hypothesis.utils.conventions import UniqueIdentifier
from hypothesis.vendor.pretty import (
    ArgLabelsT,
    IDKey,
    _fixeddict_pprinter,
    _tuple_pprinter,
)


class TupleStrategy(SearchStrategy[tuple[Ex, ...]]):
    """A strategy responsible for fixed length tuples based on heterogeneous
    strategies for each of their elements."""

    def __init__(self, strategies: Iterable[SearchStrategy[Any]]):
        super().__init__()
        self.element_strategies = tuple(strategies)

    def do_validate(self) -> None:
        for s in self.element_strategies:
            s.validate()

    def calc_label(self) -> int:
        return combine_labels(
            self.class_label, *(s.label for s in self.element_strategies)
        )

    def __repr__(self) -> str:
        tuple_string = ", ".join(map(repr, self.element_strategies))
        return f"TupleStrategy(({tuple_string}))"

    def calc_has_reusable_values(self, recur: RecurT) -> bool:
        return all(recur(e) for e in self.element_strategies)

    def do_draw(self, data: ConjectureData) -> tuple[Ex, ...]:
        context = current_build_context()
        arg_labels: ArgLabelsT = {}
        result = []
        for i, strategy in enumerate(self.element_strategies):
            with data.track_arg_label(f"arg[{i}]") as arg_label:
                result.append(data.draw(strategy))
            arg_labels |= arg_label

        result = tuple(result)
        if arg_labels:
            context.known_object_printers[IDKey(result)].append(
                _tuple_pprinter(arg_labels)
            )
        return result

    def _invert(self, value: Any) -> InvertResultT:
        if not isinstance(value, tuple) or len(value) != len(self.element_strategies):
            return Impossible(
                f"{value!r} is not a tuple of length {len(self.element_strategies)}"
            )
        choices: list[ChoiceT | ValueHole] = []
        for i, (strategy, element) in enumerate(
            zip(self.element_strategies, value, strict=True)
        ):
            sub = strategy._invert(element)
            if isinstance(sub, Impossible):
                return sub.with_note(f"at index {i} of {value!r}, strategy={self!r}")
            choices.extend(sub)
        return tuple(choices)

    def calc_is_empty(self, recur: RecurT) -> bool:
        return any(recur(e) for e in self.element_strategies)


@overload
def tuples() -> SearchStrategy[tuple[()]]: ...


@overload
def tuples(__a1: SearchStrategy[Ex]) -> SearchStrategy[tuple[Ex]]: ...


@overload
def tuples(
    __a1: SearchStrategy[T1], __a2: SearchStrategy[T]
) -> SearchStrategy[tuple[T1, T]]: ...


@overload
def tuples(
    __a1: SearchStrategy[T1], __a2: SearchStrategy[T], __a3: SearchStrategy[T3]
) -> SearchStrategy[tuple[T1, T, T3]]: ...


@overload
def tuples(
    __a1: SearchStrategy[T1],
    __a2: SearchStrategy[T],
    __a3: SearchStrategy[T3],
    __a4: SearchStrategy[T4],
) -> SearchStrategy[tuple[T1, T, T3, T4]]: ...


@overload
def tuples(
    __a1: SearchStrategy[T1],
    __a2: SearchStrategy[T],
    __a3: SearchStrategy[T3],
    __a4: SearchStrategy[T4],
    __a5: SearchStrategy[T5],
) -> SearchStrategy[tuple[T1, T, T3, T4, T5]]: ...


@overload
def tuples(
    *args: SearchStrategy[Any],
) -> SearchStrategy[tuple[Any, ...]]: ...


@cacheable
@defines_strategy()
def tuples(*args: SearchStrategy[Any]) -> SearchStrategy[tuple[Any, ...]]:
    """Return a strategy which generates a tuple of the same length as args by
    generating the value at index i from args[i].

    e.g. tuples(integers(), integers()) would generate a tuple of length
    two with both values an integer.

    Examples from this strategy shrink by shrinking their component parts.
    """
    for arg in args:
        check_strategy(arg)

    return TupleStrategy(args)


# pyrefly: ignore [invalid-variance]
class ListStrategy(SearchStrategy[list[Ex]]):
    """A strategy for lists which takes a strategy for its elements and the
    allowed lengths, and generates lists with the correct size and contents."""

    _nonempty_filters: tuple[Callable[[Any], Any], ...] = (bool, len, tuple, list)

    def __init__(
        self,
        elements: SearchStrategy[Ex],
        min_size: int = 0,
        max_size: int | None = None,
    ):
        super().__init__()
        self.min_size = min_size or 0
        self.max_size = max_size
        assert 0 <= self.min_size
        assert self.max_size is None or self.min_size <= self.max_size
        self.average_size: float = max(self.min_size * 2, self.min_size + 5)
        if self.max_size is not None:
            self.average_size = min(
                self.average_size, 0.5 * (self.min_size + self.max_size)
            )
        self.element_strategy = elements
        if min_size > BUFFER_SIZE:
            raise InvalidArgument(
                f"{self!r} can never generate a value, because min_size is larger "
                "than Hypothesis supports.  Including it is at best slowing down your "
                "tests for no benefit; at worst making them fail (maybe flakily) with "
                "a HealthCheck error."
            )

    def calc_label(self) -> int:
        return combine_labels(self.class_label, self.element_strategy.label)

    def do_validate(self) -> None:
        self.element_strategy.validate()
        if self.is_empty:
            raise InvalidArgument(
                "Cannot create non-empty lists with elements drawn from "
                f"strategy {self.element_strategy!r} because it has no values."
            )
        if self.element_strategy.is_empty and self.max_size:
            raise InvalidArgument(
                f"Cannot create a collection of max_size={self.max_size!r}, "
                "because no elements can be drawn from the element strategy "
                f"{self.element_strategy!r}"
            )

    def calc_is_empty(self, recur: RecurT) -> bool:
        if self.min_size == 0:
            return False
        return recur(self.element_strategy)

    def do_draw(self, data: ConjectureData) -> list[Ex]:
        if self.element_strategy.is_empty:
            assert self.min_size == 0
            return []

        with many(
            min_size=self.min_size,
            max_size=self.max_size,
            average_size=self.average_size,
        ) as elements:
            return [data.draw(self.element_strategy) for _ in elements]

    def _invert(self, value: Any) -> InvertResultT:
        if not isinstance(value, list):
            return Impossible(f"{value!r} is not a list")
        if len(value) < self.min_size or (
            self.max_size is not None and len(value) > self.max_size
        ):
            return Impossible(
                f"len={len(value)} outside "
                f"[{self.min_size}, {self.max_size!r}] for {self!r}"
            )
        if self.element_strategy.is_empty:
            # do_draw returns [] without drawing anything
            if value:
                return Impossible(f"elements of {self!r} are empty")
            return ()
        elements = cu.invert_many(self.min_size, self.max_size)
        choices: list[ChoiceT | ValueHole] = []
        for i, element in enumerate(value):
            choices.extend(elements.more())
            sub = self.element_strategy._invert(element)
            if isinstance(sub, Impossible):
                return sub.with_note(f"at index {i} of {value!r}, strategy={self!r}")
            choices.extend(sub)
        choices.extend(elements.done())
        return tuple(choices)

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}({self.element_strategy!r}, "
            f"min_size={self.min_size:_}, max_size={self.max_size!r})"
        )

    @overload
    def filter(
        self, condition: Callable[[list[Ex]], TypeGuard[T]]
    ) -> "SearchStrategy[T]": ...
    @overload
    def filter(
        self, condition: Callable[[list[Ex]], Any]
    ) -> "SearchStrategy[list[Ex]]": ...
    def filter(self, condition):
        if condition in self._nonempty_filters or is_identity_function(condition):
            # Unsatisfiable filters are easiest to understand without rewriting.
            if self.max_size == 0:
                return SearchStrategy.filter(self, condition)
            if self.min_size >= 1:
                return self
            new = copy.copy(self)
            new.min_size = 1
            return new

        constraints, pred = get_integer_predicate_bounds(condition)
        if constraints.get("len") and (
            "min_value" in constraints or "max_value" in constraints
        ):
            new = copy.copy(self)
            new.min_size = max(
                self.min_size, constraints.get("min_value", self.min_size)
            )
            if "max_value" in constraints:
                new.max_size = (
                    constraints["max_value"]
                    if self.max_size is None
                    else min(self.max_size, constraints["max_value"])
                )
            # Unsatisfiable filters are easiest to understand without rewriting.
            if new.max_size is not None and new.min_size > new.max_size:
                return SearchStrategy.filter(self, condition)
            # Recompute average size; this is cheaper than making it into a property.
            new.average_size = max(new.min_size * 2, new.min_size + 5)
            if new.max_size is not None:
                new.average_size = min(
                    new.average_size, 0.5 * (new.min_size + new.max_size)
                )
            if pred is None:
                return new
            return SearchStrategy.filter(new, condition)

        return SearchStrategy.filter(self, condition)


class UniqueListStrategy(ListStrategy[Ex]):
    def __init__(
        self,
        elements: SearchStrategy[Ex],
        min_size: int,
        max_size: int | None,
        # TODO: keys are guaranteed to be Hashable, not just Any, but this makes
        # other things harder to type
        keys: tuple[Callable[[Ex], Any], ...],
        tuple_suffixes: SearchStrategy[tuple[Ex, ...]] | None,
    ):
        super().__init__(elements, min_size, max_size)
        self.keys = keys
        self.tuple_suffixes = tuple_suffixes

    def do_draw(self, data: ConjectureData) -> list[Ex]:
        if self.element_strategy.is_empty:
            assert self.min_size == 0
            return []

        seen_sets: tuple[set[Ex], ...] = tuple(set() for _ in self.keys)
        # actually list[Ex], but if self.tuple_suffixes is present then Ex is a
        # tuple[T, ...] because self.element_strategy is a TuplesStrategy, and
        # appending a concrete tuple to `result: list[Ex]` makes mypy unhappy
        # without knowing that Ex = tuple.
        result: list[Any] = []

        # We construct a filtered strategy here rather than using a check-and-reject
        # approach because some strategies have special logic for generation under a
        # filter, and FilteredStrategy can consolidate multiple filters.
        def not_yet_in_unique_list(val: Ex) -> bool:  # type: ignore # covariant type param
            return all(
                key(val) not in seen
                for key, seen in zip(self.keys, seen_sets, strict=True)
            )

        filtered = FilteredStrategy(
            self.element_strategy, conditions=(not_yet_in_unique_list,)
        )
        data.start_span(UNIQUE_COLLECTION_LABEL)
        if data.unique_element_depth == 0:
            # Reset the enumeration of "simplest" template draws for each
            # top-level unique collection, so that probes are canonical.  A
            # collection nested inside another unique collection keeps
            # counting, so that sibling elements remain distinct.
            data.simplest_index = 0
        try:
            with many(
                min_size=self.min_size,
                max_size=self.max_size,
                average_size=self.average_size,
            ) as elements:
                for _ in elements:
                    data.unique_element_depth += 1
                    try:
                        value = filtered.do_filtered_draw(data)
                    finally:
                        data.unique_element_depth -= 1
                    if value is filter_not_satisfied:
                        elements.reject(
                            f"Aborted test because unable to satisfy {filtered!r}"
                        )
                    else:
                        assert not isinstance(value, UniqueIdentifier)
                        for key, seen in zip(self.keys, seen_sets, strict=True):
                            seen.add(key(value))
                        if self.tuple_suffixes is not None:
                            value = (value, *data.draw(self.tuple_suffixes))
                        result.append(value)
        finally:
            data.stop_span()
        assert len(result) >= self.min_size
        assert self.max_size is None or len(result) <= self.max_size
        return result

    def _unique_keys_issue(
        self, value: Any, targets: list[Any]
    ) -> InvertResultT | None:
        for keyfunc in self.keys:
            try:
                keys = list(map(keyfunc, targets))
                unique = len(set(keys)) == len(keys)
            except Exception:
                # a raising key function is not evidence either way
                return self._hole(
                    value, f"could not compute uniqueness keys for {self!r}"
                )
            if not unique:
                return Impossible(f"{targets!r} has duplicate keys for {self!r}")
        return None

    def _split_suffixed(self, value: list[Any]) -> "list[Any] | Impossible":
        # With tuple_suffixes, each element is (key, *suffix): the key drawn
        # from element_strategy, then the suffix from tuple_suffixes.
        # Uniqueness applies to the key alone.
        if not all(isinstance(e, tuple) and e for e in value):
            return Impossible(f"{value!r} is not a list of nonempty tuples")
        return [e[0] for e in value]

    def _invert(self, value: Any) -> InvertResultT:
        if not isinstance(value, list):
            return Impossible(f"{value!r} is not a list")
        if self.tuple_suffixes is None:
            targets = value
        else:
            split = self._split_suffixed(value)
            if isinstance(split, Impossible):
                return split
            targets = split
        if (issue := self._unique_keys_issue(value, targets)) is not None:
            return issue
        if self.tuple_suffixes is None:
            # A valid unique list draws exactly like a ListStrategy, since
            # every element passes the uniqueness filter on its first draw.
            return ListStrategy._invert(self, value)
        if len(value) < self.min_size or (
            self.max_size is not None and len(value) > self.max_size
        ):
            return Impossible(
                f"len={len(value)} outside "
                f"[{self.min_size}, {self.max_size!r}] for {self!r}"
            )
        elements = cu.invert_many(self.min_size, self.max_size)
        choices: list[ChoiceT | ValueHole] = []
        for i, element in enumerate(value):
            choices.extend(elements.more())
            for sub in (
                self.element_strategy._invert(element[0]),
                self.tuple_suffixes._invert(tuple(element[1:])),
            ):
                if isinstance(sub, Impossible):
                    return sub.with_note(
                        f"at index {i} of {value!r}, strategy={self!r}"
                    )
                choices.extend(sub)
        choices.extend(elements.done())
        return tuple(choices)


class UniqueSampledListStrategy(UniqueListStrategy):
    def do_draw(self, data: ConjectureData) -> list[Ex]:
        assert isinstance(self.element_strategy, SampledFromStrategy)

        seen_sets: tuple[set[Ex], ...] = tuple(set() for _ in self.keys)
        result: list[Any] = []

        remaining = LazySequenceCopy(self.element_strategy.elements)

        with many(
            min_size=self.min_size,
            max_size=self.max_size,
            average_size=self.average_size,
        ) as elements:
            for _ in elements:
                j = data.draw_integer(0, len(remaining) - 1)
                value = self.element_strategy._transform(remaining.pop(j), data=data)
                if value is not filter_not_satisfied and all(
                    key(value) not in seen
                    for key, seen in zip(self.keys, seen_sets, strict=True)
                ):
                    for key, seen in zip(self.keys, seen_sets, strict=True):
                        seen.add(key(value))
                    if self.tuple_suffixes is not None:
                        value = (value, *data.draw(self.tuple_suffixes))
                    result.append(value)
                else:
                    elements.reject(
                        "UniqueSampledListStrategy filter not satisfied or "
                        "value already seen"
                    )
                if not remaining:
                    break
        assert len(result) >= self.min_size
        assert self.max_size is None or len(result) <= self.max_size
        return result

    def _invert(self, value: Any) -> InvertResultT:
        if not isinstance(value, list):
            return Impossible(f"{value!r} is not a list")
        if len(value) < self.min_size or (
            self.max_size is not None and len(value) > self.max_size
        ):
            return Impossible(
                f"len={len(value)} outside "
                f"[{self.min_size}, {self.max_size!r}] for {self!r}"
            )
        if self.tuple_suffixes is None:
            targets = value
        else:
            split = self._split_suffixed(value)
            if isinstance(split, Impossible):
                return split
            targets = split
        if (issue := self._unique_keys_issue(value, targets)) is not None:
            return issue
        # do_draw indexes into the pool of not-yet-drawn elements, so each
        # index is relative to what remains, not to the original elements.
        assert isinstance(self.element_strategy, SampledFromStrategy)
        pool = self.element_strategy.elements
        # A range with no transformations is indexed directly, as in
        # SampledFromStrategy._invert.  Otherwise we scan the pool, giving up
        # - like sampled_from - past its first _MAX_FILTER_CALLS elements.
        direct = isinstance(pool, range) and not self.element_strategy._transformations
        limit = self.element_strategy._MAX_FILTER_CALLS
        remaining = [] if direct else list(islice(pool, limit))
        drawn: list[int] = []  # sorted indices into a directly-indexed pool
        elements = cu.invert_many(self.min_size, self.max_size)
        choices: list[ChoiceT | ValueHole] = []
        for i, (element, target) in enumerate(zip(value, targets, strict=True)):
            choices.extend(elements.more())
            j, unknown = None, False
            if not direct:
                j, unknown = self._pop_match(remaining, target)
                unknown |= len(pool) > limit
            elif type(target) is int and target in pool:
                index = pool.index(target)
                before = bisect_left(drawn, index)
                if drawn[before : before + 1] != [index]:
                    drawn.insert(before, index)
                    j = index - before
            if j is None:
                if unknown:
                    # a hole here would desynchronize the later pool indices
                    return self._hole(
                        value, f"cannot tell whether {self!r} produces it"
                    )
                return Impossible(
                    f"at index {i} of {value!r}: {target!r} is not among the "
                    f"remaining elements of {self!r}"
                )
            choices.append(j)
            if self.tuple_suffixes is not None:
                sub = self.tuple_suffixes._invert(tuple(element[1:]))
                if isinstance(sub, Impossible):
                    return sub.with_note(
                        f"at index {i} of {value!r}, strategy={self!r}"
                    )
                choices.extend(sub)
        choices.extend(elements.done())
        return tuple(choices)

    def _pop_match(self, remaining: list[Any], target: Any) -> tuple[int | None, bool]:
        # Remove the first element of remaining which certainly transforms to
        # target and return its index - or None, and whether some element
        # might have done so.
        assert isinstance(self.element_strategy, SampledFromStrategy)
        unknown = False
        for j, candidate in enumerate(remaining):
            try:
                result, impure = self.element_strategy._invert_transform(candidate)
                matches = equal_values(result, target)
            except (ImpureInversion, Exception):
                # as for sampled_from, user code which draws or errors
                # tells us nothing about whether this candidate matches
                unknown = True
                continue
            if matches and not impure:
                remaining.pop(j)
                return j, unknown
            unknown |= matches
        return None, unknown


class FixedDictStrategy(SearchStrategy[Mapping[Any, Any]]):
    """A strategy which produces mappings with a fixed set of keys, given a
    strategy for each of their equivalent values.

    e.g. {'foo' : some_int_strategy} would generate mappings with the single
    key 'foo' mapping to some integer.
    """

    def __init__(
        self,
        mapping: Mapping[Any, SearchStrategy[Any]],
        *,
        optional: Mapping[Any, SearchStrategy[Any]] | None,
    ):
        super().__init__()
        dict_type = type(mapping)
        self.mapping = mapping
        keys = tuple(mapping.keys())
        self.fixed = st.tuples(*[mapping[k] for k in keys]).map(
            lambda value: dict_type(zip(keys, value, strict=True))  # type: ignore
        )
        self.optional = optional

    def do_draw(self, data: ConjectureData) -> Mapping[Any, Any]:
        context = current_build_context()
        arg_labels: ArgLabelsT = {}
        pairs: list[tuple[Any, Any]] = []

        for key, strategy in self.mapping.items():
            with data.track_arg_label(str(key)) as arg_label:
                pairs.append((key, data.draw(strategy)))
            arg_labels |= arg_label

        if self.optional is not None:
            remaining = [k for k, v in self.optional.items() if not v.is_empty]
            with many(
                min_size=0,
                max_size=len(remaining),
                average_size=len(remaining) / 2,
            ) as elements:
                for _ in elements:
                    j = data.draw_integer(0, len(remaining) - 1)
                    remaining[-1], remaining[j] = remaining[j], remaining[-1]
                    key = remaining.pop()
                    with data.track_arg_label(str(key)) as arg_label:
                        pairs.append((key, data.draw(self.optional[key])))
                    arg_labels |= arg_label

        # Vary the dict's iteration order (#3906).  We shuffle after choosing
        # the optional keys, so only order varies, not the set of keys.
        cu.fisher_yates_shuffle(data, pairs)
        value = type(self.mapping)(pairs)  # type: ignore

        if arg_labels:
            context.known_object_printers[IDKey(value)].append(
                _fixeddict_pprinter(arg_labels)
            )
        return value

    def _invert(self, value: Any) -> InvertResultT:
        if not isinstance(value, Mapping):
            return Impossible(f"{value!r} is not a mapping")
        optional = self.optional or {}
        if any(k not in value for k in self.mapping) or any(
            k not in self.mapping and k not in optional for k in value
        ):
            return Impossible(f"{value!r} has the wrong keys for {self!r}")

        choices: list[ChoiceT | ValueHole] = []
        npairs = len(self.mapping)
        for key, strategy in self.mapping.items():
            sub = strategy._invert(value[key])
            if isinstance(sub, Impossible):
                return sub.with_note(f"at key {key!r} of {value!r}, strategy={self!r}")
            choices.extend(sub)

        if self.optional is not None:
            # do_draw selects each present optional key by its index in the
            # remaining-keys list, which pops via swap-with-last.
            remaining = [k for k, v in self.optional.items() if not v.is_empty]
            present = [k for k in remaining if k in value and k not in self.mapping]
            if npairs + len(present) != len(value):
                # a present optional key whose strategy is empty
                return Impossible(f"{value!r} has the wrong keys for {self!r}")
            selector = cu.invert_many(0, len(remaining))
            for key in present:
                choices.extend(selector.more())
                j = remaining.index(key)
                choices.append(j)
                remaining[-1], remaining[j] = remaining[j], remaining[-1]
                remaining.pop()
                sub = self.optional[key]._invert(value[key])
                if isinstance(sub, Impossible):
                    return sub.with_note(
                        f"at key {key!r} of {value!r}, strategy={self!r}"
                    )
                choices.extend(sub)
            choices.extend(selector.done())
            npairs += len(present)

        # an identity shuffle for do_draw's final fisher_yates_shuffle of the
        # pairs; mappings compare equal regardless of iteration order
        choices.extend(range(npairs - 1))
        return tuple(choices)

    def calc_is_empty(self, recur: RecurT) -> bool:
        return recur(self.fixed)

    def __repr__(self) -> str:
        if self.optional is not None:
            return f"fixed_dictionaries({self.mapping!r}, optional={self.optional!r})"
        return f"fixed_dictionaries({self.mapping!r})"
