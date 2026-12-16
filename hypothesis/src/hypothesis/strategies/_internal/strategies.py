# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import os
import sys
import threading
import warnings
from collections import Counter, OrderedDict, abc, defaultdict, deque
from collections.abc import Callable, Sequence
from functools import lru_cache, partial
from itertools import islice
from random import shuffle
from threading import RLock
from types import FrameType
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Generic,
    Literal,
    TypeAlias,
    TypeGuard,
    TypeVar,
    cast,
    overload,
)

from hypothesis._settings import HealthCheck, Phase, Verbosity, settings
from hypothesis.control import _current_build_context, current_build_context
from hypothesis.errors import (
    HypothesisException,
    HypothesisWarning,
    InvalidArgument,
    NonInteractiveExampleWarning,
    UnsatisfiedAssumption,
)
from hypothesis.internal.conjecture import utils as cu
from hypothesis.internal.conjecture.choice import (
    ChoiceT,
    Impossible,
    ImpureInversion,
    InvertResultT,
    ValueHole,
)
from hypothesis.internal.conjecture.data import MAX_DEPTH, ConjectureData
from hypothesis.internal.conjecture.junkdrawer import equal_values
from hypothesis.internal.conjecture.utils import (
    calc_label_from_cls,
    calc_label_from_name,
    combine_labels,
    identity,
)
from hypothesis.internal.coverage import check_function
from hypothesis.internal.escalation import is_hypothesis_file
from hypothesis.internal.filtering import min_len
from hypothesis.internal.invertstring import string_template
from hypothesis.internal.reflection import (
    get_pretty_function_description,
    is_identity_function,
)
from hypothesis.strategies._internal.utils import defines_strategy
from hypothesis.utils.conventions import UniqueIdentifier, not_set
from hypothesis.utils.dynamicvariables import DynamicVariable

if TYPE_CHECKING:
    Ex = TypeVar("Ex", covariant=True, default=Any)
else:
    Ex = TypeVar("Ex", covariant=True)

T = TypeVar("T")
T1 = TypeVar("T1")
T3 = TypeVar("T3")
T4 = TypeVar("T4")
T5 = TypeVar("T5")
MappedFrom = TypeVar("MappedFrom")
MappedTo = TypeVar("MappedTo")
RecurT: TypeAlias = Callable[["SearchStrategy"], bool]
calculating = UniqueIdentifier("calculating")

MAPPED_SEARCH_STRATEGY_DO_DRAW_LABEL = calc_label_from_name(
    "another attempted draw in MappedStrategy"
)

FILTERED_SEARCH_STRATEGY_DO_DRAW_LABEL = calc_label_from_name(
    "single loop iteration in FilteredStrategy"
)

label_lock = RLock()

# When hypothesis re-applies a filter condition internally, eg in LazyStrategy, we override
# stack walking with the correct original location here.
_filter_location_override: DynamicVariable[Any] = DynamicVariable(not_set)


def current_filter_call_site() -> str | None:
    """The filename:lineno of the nearest enclosing non-hypothesis .filter() call.

    Callers are expected to only call this from within a .filter() implementation. This
    function simply respects _filter_location_override or walks to the nearest non-hypothesis
    frame.
    """
    if (location := _filter_location_override.value) is not not_set:
        return location
    frame: FrameType | None = sys._getframe(1)
    while frame is not None and is_hypothesis_file(frame.f_code.co_filename):
        frame = frame.f_back
    if frame is None:  # pragma: no cover  # ran out of frames
        return None
    return f"{frame.f_code.co_filename}:{frame.f_lineno}"


def recursive_property(strategy: "SearchStrategy", name: str, default: object) -> Any:
    """Handle properties which may be mutually recursive among a set of
    strategies.

    These are essentially lazily cached properties, with the ability to set
    an override: If the property has not been explicitly set, we calculate
    it on first access and memoize the result for later.

    The problem is that for properties that depend on each other, a naive
    calculation strategy may hit infinite recursion. Consider for example
    the property is_empty. A strategy defined as x = st.deferred(lambda: x)
    is certainly empty (in order to draw a value from x we would have to
    draw a value from x, for which we would have to draw a value from x,
    ...), but in order to calculate it the naive approach would end up
    calling x.is_empty in order to calculate x.is_empty in order to etc.

    The solution is one of fixed point calculation. We start with a default
    value that is the value of the property in the absence of evidence to
    the contrary, and then update the values of the property for all
    dependent strategies until we reach a fixed point.

    The approach taken roughly follows that in section 4.2 of Adams,
    Michael D., Celeste Hollenbeck, and Matthew Might. "On the complexity
    and performance of parsing with derivatives." ACM SIGPLAN Notices 51.6
    (2016): 224-236.
    """
    assert name in {"is_empty", "has_reusable_values", "is_cacheable"}
    cache_key = "cached_" + name
    calculation = "calc_" + name
    force_key = "force_" + name

    def forced_or_cached_value(target: SearchStrategy) -> Any:
        # Fast path: check the instance dict directly, which avoids raising and
        # catching an AttributeError for the (usually absent) force_key.
        d = target.__dict__
        if force_key in d:
            return d[force_key]
        if cache_key in d:
            return d[cache_key]
        try:
            return getattr(target, force_key)
        except AttributeError:
            return getattr(target, cache_key)

    try:
        return forced_or_cached_value(strategy)
    except AttributeError:
        pass

    mapping: dict[SearchStrategy, Any] = {}
    sentinel = object()
    hit_recursion = False

    # For a first pass we do a direct recursive calculation of the
    # property, but we block recursively visiting a value in the
    # computation of its property: When that happens, we simply
    # note that it happened and return the default value.
    def recur(strat: SearchStrategy) -> Any:
        nonlocal hit_recursion
        try:
            return forced_or_cached_value(strat)
        except AttributeError:
            pass
        result = mapping.get(strat, sentinel)
        if result is calculating:
            hit_recursion = True
            return default
        elif result is sentinel:
            mapping[strat] = calculating
            mapping[strat] = getattr(strat, calculation)(recur)
            return mapping[strat]
        return result

    recur(strategy)

    # If we hit self-recursion in the computation of any strategy
    # value, our mapping at the end is imprecise - it may or may
    # not have the right values in it. We now need to proceed with
    # a more careful fixed point calculation to get the exact
    # values. Hopefully our mapping is still pretty good and it
    # won't take a large number of updates to reach a fixed point.

    # We track which strategies use which in the course of
    # calculating their property value. If A ever uses B in
    # the course of calculating its value, then whenever the
    # value of B changes we might need to update the value of
    # A.
    listeners: dict[SearchStrategy, set[SearchStrategy]] = defaultdict(set)
    needs_update = set(mapping) if hit_recursion else None

    def recur2(strat: SearchStrategy) -> Any:
        def recur_inner(other: SearchStrategy) -> Any:
            try:
                return forced_or_cached_value(other)
            except AttributeError:
                pass
            listeners[other].add(strat)
            result = mapping.get(other, sentinel)
            if result is sentinel:
                assert needs_update is not None
                needs_update.add(other)
                mapping[other] = default
                return default
            return result

        return recur_inner

    count = 0
    seen = set()
    while needs_update:
        count += 1
        # If we seem to be taking a really long time to stabilize we
        # start tracking seen values to attempt to detect an infinite
        # loop. This should be impossible, and most code will never
        # hit the count, but having an assertion for it means that
        # testing is easier to debug and we don't just have a hung
        # test.
        if count > 50:
            key = frozenset(mapping.items())
            assert key not in seen, (key, name)
            seen.add(key)
        to_update = needs_update
        needs_update = set()
        for strat in to_update:
            new_value = getattr(strat, calculation)(recur2(strat))
            if new_value != mapping[strat]:
                needs_update.update(listeners[strat])
                mapping[strat] = new_value

    # We now have a complete and accurate calculation of the
    # property values for everything we have seen in the course of
    # running this calculation. We simultaneously update all of
    # them (not just the strategy we started out with).
    for k, v in mapping.items():
        setattr(k, cache_key, v)
    # This used to simply be `getattr(strategy, cache_key)`. That relied on the invariant
    # that our loop above has set `strategy.cached_* = v` on `strategy` if we've reached
    # here. However, under threading, this is not necessarily true. If a concurrent thread
    # sets `strategy.force_* = v` in between the two places we check for `force_*`, we
    # will not set `strategy.cached_*`.
    #
    # There are several places where we might do this. unwrap_strategies sets
    # force_has_reusable_values = True. our numpy.py's `arrays` strategy also does.
    #
    # We guard against this in general by checking the forced and cached values here,
    # rather than just the cached value.
    return forced_or_cached_value(strategy)


class SearchStrategy(Generic[Ex]):
    """A ``SearchStrategy`` tells Hypothesis how to generate that kind of input.

    This class is only part of the public API for use in type annotations, so that
    you can write e.g. ``-> SearchStrategy[Foo]`` for your function which returns
    ``builds(Foo, ...)``.  Do not inherit from or directly instantiate this class.
    """

    __module__: str = "hypothesis.strategies"
    LABELS: ClassVar[dict[type, int]] = {}
    # triggers `assert isinstance(label, int)` under threading when setting this
    # in init instead of a classvar. I'm not sure why, init should be safe. But
    # this works so I'm not looking into it further atm.
    __label: int | UniqueIdentifier | None = None

    def __init__(self) -> None:
        self.validate_called: dict[int, bool] = {}

    def is_currently_empty(self, data: ConjectureData) -> bool:
        """
        Returns whether this strategy is currently empty. Unlike ``empty``,
        which is computed based on static information and cannot change,
        ``is_currently_empty`` may change over time based on choices made
        during the test case.

        This is currently only used for stateful testing, where |Bundle| grows a
        list of values to choose from over the course of a test case.

        ``data`` will only be used for introspection. No values will be drawn
        from it in a way that modifies the choice sequence.
        """
        return self.is_empty

    @property
    def is_empty(self) -> Any:
        # Returns True if this strategy can never draw a value and will always
        # result in the data being marked invalid.
        # The fact that this returns False does not guarantee that a valid value
        # can be drawn - this is not intended to be perfect, and is primarily
        # intended to be an optimisation for some cases.
        d = self.__dict__
        if "cached_is_empty" in d and "force_is_empty" not in d:
            return d["cached_is_empty"]
        return recursive_property(self, "is_empty", True)

    # Returns True if values from this strategy can safely be reused without
    # this causing unexpected behaviour.

    # True if values from this strategy can be implicitly reused (e.g. as
    # background values in a numpy array) without causing surprising
    # user-visible behaviour. Should be false for built-in strategies that
    # produce mutable values, and for strategies that have been mapped/filtered
    # by arbitrary user-provided functions.
    @property
    def has_reusable_values(self) -> Any:
        return recursive_property(self, "has_reusable_values", True)

    @property
    def is_cacheable(self) -> Any:
        """
        Whether it is safe to hold on to instances of this strategy in a cache.
        See _STRATEGY_CACHE.
        """
        return recursive_property(self, "is_cacheable", True)

    def calc_is_cacheable(self, recur: RecurT) -> bool:
        return True

    def calc_is_empty(self, recur: RecurT) -> bool:
        # Note: It is correct and significant that the default return value
        # from calc_is_empty is False despite the default value for is_empty
        # being true. The reason for this is that strategies should be treated
        # as empty absent evidence to the contrary, but most basic strategies
        # are trivially non-empty and it would be annoying to have to override
        # this method to show that.
        return False

    def calc_has_reusable_values(self, recur: RecurT) -> bool:
        return False

    def example(self) -> Ex:  # FIXME
        """Provide an example of the sort of value that this strategy generates.

        This method is designed for use in a REPL, and will raise an error if
        called from inside |@given| or a strategy definition.  For serious use,
        see |@composite| or |st.data|.
        """
        if getattr(sys, "ps1", None) is None and (
            # The main module's __spec__ is None when running interactively
            # or running a source file directly.
            # See https://docs.python.org/3/reference/import.html#main-spec.
            sys.modules["__main__"].__spec__ is not None
            # __spec__ is also None under pytest-xdist. To avoid an unfortunate
            # missed alarm here, always warn under pytest.
            or os.environ.get("PYTEST_CURRENT_TEST") is not None
        ):  # pragma: no branch
            # The other branch *is* covered in cover/test_interactive_example.py;
            # but as that uses `pexpect` for an interactive session `coverage`
            # doesn't see it.
            warnings.warn(
                "The `.example()` method is good for exploring strategies, but should "
                "only be used interactively.  We recommend using `@given` for tests - "
                "it performs better, saves and replays failures to avoid flakiness, "
                f"and reports minimal failing test cases. (strategy: {self!r})",
                NonInteractiveExampleWarning,
                stacklevel=2,
            )

        context = _current_build_context.value
        if context is not None:
            if context.data is not None and context.data.depth > 0:
                raise HypothesisException(
                    "Using example() inside a strategy definition is a bad "
                    "idea. Instead consider using hypothesis.strategies.builds() "
                    "or @hypothesis.strategies.composite to define your strategy."
                    " See https://hypothesis.readthedocs.io/en/latest/reference/"
                    "strategies.html#hypothesis.strategies.builds or "
                    "https://hypothesis.readthedocs.io/en/latest/reference/"
                    "strategies.html#hypothesis.strategies.composite for more "
                    "details."
                )
            else:
                raise HypothesisException(
                    "Using example() inside a test function is a bad "
                    "idea. Instead consider using hypothesis.strategies.data() "
                    "to draw more values during testing. See "
                    "https://hypothesis.readthedocs.io/en/latest/reference/"
                    "strategies.html#hypothesis.strategies.data for more details."
                )

        try:
            return self.__examples.pop()
        except (AttributeError, IndexError):
            self.__examples: list[Ex] = []

        from hypothesis.core import given

        # Note: this function has a weird name because it might appear in
        # tracebacks, and we want users to know that they can ignore it.
        @given(self)
        @settings(
            database=None,
            # generate only a few examples at a time to avoid slow interactivity
            # for large strategies. The overhead of @given is very small relative
            # to generation, so a small batch size is fine.
            max_examples=10,
            deadline=None,
            verbosity=Verbosity.quiet,
            phases=(Phase.generate,),
            suppress_health_check=list(HealthCheck),
        )
        def example_generating_inner_function(
            ex: Ex,  # type: ignore # mypy is overzealous in preventing covariant params
        ) -> None:
            self.__examples.append(ex)

        example_generating_inner_function()
        shuffle(self.__examples)
        return self.__examples.pop()

    def map(self, pack: Callable[[Ex], T]) -> "SearchStrategy[T]":
        """Returns a new strategy which generates a value from this one, and
        then returns ``pack(value)``.  For example, ``integers().map(str)``
        could generate ``str(5)`` == ``"5"``.
        """
        if is_identity_function(pack):
            return self  # type: ignore  # Mypy has no way to know that `Ex == T`
        return MappedStrategy(self, pack=pack)

    def flatmap(
        self, expand: Callable[[Ex], "SearchStrategy[T]"]
    ) -> "SearchStrategy[T]":  # FIXME
        """Old syntax for a special case of |@composite|:

        .. code-block:: python

            @st.composite
            def flatmap_like(draw, base_strategy, expand):
                value = draw(base_strategy)
                new_strategy = expand(value)
                return draw(new_strategy)

        We find that the greater readability of |@composite| usually outweighs
        the verbosity, with a few exceptions for simple cases or recipes like
        ``from_type(type).flatmap(from_type)`` ("pick a type, get a strategy for
        any instance of that type, and then generate one of those").
        """
        from hypothesis.strategies._internal.flatmapped import FlatMapStrategy

        return FlatMapStrategy(self, expand=expand)

    # Note that we previously had condition extracted to a type alias as
    # PredicateT. However, that was only useful when not specifying a relationship
    # between the generic Ts and some other function param / return value.
    # If we do want to - like here, where we want to say that the Ex arg to condition
    # is of the same type as the strategy's Ex - then you need to write out the
    # entire Callable[[Ex], Any] expression rather than use a type alias.
    # TypeAlias is *not* simply a macro that inserts the text. TypeAlias will not
    # reference the local TypeVar context.
    @overload
    def filter(
        self, condition: Callable[[Ex], TypeGuard[T]]
    ) -> "SearchStrategy[T]": ...
    @overload
    def filter(self, condition: Callable[[Ex], Any]) -> "SearchStrategy[Ex]": ...
    def filter(self, condition):
        """Returns a new strategy that generates values from this strategy
        which satisfy the provided condition.

        Note that if the condition is too hard to satisfy this might result
        in your tests failing with an Unsatisfiable exception.
        A basic version of the filtering logic would look something like:

        .. code-block:: python

            @st.composite
            def filter_like(draw, strategy, condition):
                for _ in range(3):
                    value = draw(strategy)
                    if condition(value):
                        return value
                assume(False)
        """
        return FilteredStrategy(
            self,
            conditions=(condition,),
            condition_locations=(current_filter_call_site(),),
        )

    @property
    def branches(self) -> Sequence["SearchStrategy[Ex]"]:
        return [self]

    def __or__(self, other: "SearchStrategy[T]") -> "SearchStrategy[Ex | T]":
        """Return a strategy which produces values by randomly drawing from one
        of this strategy or the other strategy.

        This method is part of the public API.
        """
        if not isinstance(other, SearchStrategy):
            raise ValueError(f"Cannot | a SearchStrategy with {other!r}")

        # Unwrap explicitly or'd strategies. This turns the
        # common case of e.g. st.integers() | st.integers() | st.integers() from
        #
        #   one_of(one_of(integers(), integers()), integers())
        #
        # into
        #
        #   one_of(integers(), integers(), integers())
        #
        # This is purely an aesthetic unwrapping, for e.g. reprs. In practice
        # we use .branches / .element_strategies to get the list of possible
        # strategies, so this unwrapping is *not* necessary for correctness.
        strategies: list[SearchStrategy] = []
        strategies.extend(
            self.original_strategies if isinstance(self, OneOfStrategy) else [self]
        )
        strategies.extend(
            other.original_strategies if isinstance(other, OneOfStrategy) else [other]
        )
        return OneOfStrategy(strategies)

    def __bool__(self) -> bool:
        warnings.warn(
            f"bool({self!r}) is always True, did you mean to draw a value?",
            HypothesisWarning,
            stacklevel=2,
        )
        return True

    def validate(self) -> None:
        """Throw an exception if the strategy is not valid.

        Strategies should implement ``do_validate``, which is called by this
        method. They should not override ``validate``.

        This can happen due to invalid arguments, or lazy construction.
        """
        thread_id = threading.get_ident()
        if self.validate_called.get(thread_id, False):
            return
        # we need to set validate_called before calling do_validate, for
        # recursive / deferred strategies. But if a thread switches after
        # validate_called but before do_validate, we might have a strategy
        # which does weird things like drawing when do_validate would error but
        # its params are technically valid (e.g. a param was passed as 1.0
        # instead of 1) and get into weird internal states.
        #
        # There are two ways to fix this.
        # (1) The first is a per-strategy lock around do_validate. Even though we
        #   expect near-zero lock contention, this still adds the lock overhead.
        # (2) The second is allowing concurrent .validate calls. Since validation
        #   is (assumed to be) deterministic, both threads will produce the same
        #   end state, so the validation order or race conditions does not matter.
        #
        # In order to avoid the lock overhead of (1), we use (2) here. See also
        # discussion in https://github.com/HypothesisWorks/hypothesis/pull/4473.
        try:
            self.validate_called[thread_id] = True
            self.do_validate()
            self.is_empty
            self.has_reusable_values
        except Exception:
            self.validate_called[thread_id] = False
            raise

    @property
    def class_label(self) -> int:
        cls = self.__class__
        try:
            return cls.LABELS[cls]
        except KeyError:
            pass
        result = calc_label_from_cls(cls)
        cls.LABELS[cls] = result
        return result

    @property
    def label(self) -> int:
        """An opaque hash of this strategy's structure, which identifies the
        spans it draws.  Unrelated to the ``label`` argument of ``data.draw()``
        and ``target()``, which is user-facing text.
        """
        if isinstance((label := self.__label), int):
            # avoid locking if we've already completely computed the label.
            return label

        with label_lock:
            if self.__label is calculating:
                return 0
            self.__label = calculating
            self.__label = self.calc_label()
            return self.__label

    def calc_label(self) -> int:
        return self.class_label

    def do_validate(self) -> None:
        pass

    def do_draw(self, data: ConjectureData) -> Ex:
        raise NotImplementedError(f"{type(self).__name__}.do_draw")

    def _invert(self, value: Any) -> InvertResultT:
        """
        Return a choice sequence ``choices`` such that we expect

            data = ConjectureData.for_choices(choices)
            drawn = data.draw(self)

        would produce ``drawn == value``. Total and best-effort: a (sub)value
        we cannot encode becomes a ValueHole in the returned encoding, a
        value this strategy provably cannot produce returns Impossible, and
        callers must replay a complete encoding and check the outcome rather
        than rely on it.
        """
        return self._hole(value, f"{type(self).__name__} does not support inversion")

    def _hole(
        self,
        value: Any,
        cause: str,
        *,
        candidates: tuple[tuple[ChoiceT | ValueHole, ...], ...] = (),
    ) -> tuple[ValueHole, ...]:
        return (ValueHole(value, strategy=self, candidates=candidates, cause=cause),)


def is_hashable(value: object) -> bool:
    try:
        hash(value)
    except TypeError:
        return False
    return True


class SampledFromStrategy(SearchStrategy[Ex]):
    """A strategy which samples from a set of elements. This is essentially
    equivalent to using a OneOfStrategy over Just strategies but may be more
    efficient and convenient.
    """

    _MAX_FILTER_CALLS: ClassVar[int] = 10_000

    def __init__(
        self,
        elements: Sequence[Ex],
        *,
        force_repr: str | None = None,
        force_repr_braces: tuple[str, str] | None = None,
        # (name, function, location of the .filter()/.map() call, if known)
        transformations: tuple[
            tuple[Literal["filter", "map"], Callable[[Ex], Any], str | None],
            ...,
        ] = (),
    ):
        super().__init__()
        self.elements = cu.check_sample(elements, "sampled_from")
        assert self.elements
        self.force_repr = force_repr
        self.force_repr_braces = force_repr_braces
        self._transformations = transformations

        self._cached_repr: str | None = None

    def map(self, pack: Callable[[Ex], T]) -> SearchStrategy[T]:
        s = type(self)(
            self.elements,
            force_repr=self.force_repr,
            force_repr_braces=self.force_repr_braces,
            transformations=(*self._transformations, ("map", pack, None)),
        )
        # guaranteed by the ("map", pack) transformation
        return cast(SearchStrategy[T], s)

    @overload
    def filter(
        self, condition: Callable[[Ex], TypeGuard[T]]
    ) -> "SearchStrategy[T]": ...
    @overload
    def filter(self, condition: Callable[[Ex], Any]) -> "SearchStrategy[Ex]": ...
    def filter(self, condition):
        return type(self)(
            self.elements,
            force_repr=self.force_repr,
            force_repr_braces=self.force_repr_braces,
            transformations=(
                *self._transformations,
                ("filter", condition, current_filter_call_site()),
            ),
        )

    def __repr__(self):
        if self._cached_repr is None:
            rep = get_pretty_function_description
            elements_s = (
                ", ".join(rep(v) for v in self.elements[:512]) + ", ..."
                if len(self.elements) > 512
                else ", ".join(rep(v) for v in self.elements)
            )
            braces = self.force_repr_braces or ("(", ")")
            instance_s = (
                self.force_repr or f"sampled_from({braces[0]}{elements_s}{braces[1]})"
            )
            transforms_s = "".join(
                f".{name}({get_pretty_function_description(f)})"
                for name, f, _ in self._transformations
            )
            repr_s = instance_s + transforms_s
            self._cached_repr = repr_s
        return self._cached_repr

    def calc_label(self) -> int:
        # Like every other strategy, our label is determined by our class and
        # the labels of any strategies we contain, and never by the values of
        # other arguments. In particular we must not use hash(element): objects
        # hash by identity unless they define otherwise, and containers hash
        # their contents, so structurally identical strategies created during
        # separate draws would get labels which depend on memory addresses -
        # and therefore generate different examples from run to run.
        if isinstance(self.elements, range):
            return self.class_label
        return combine_labels(
            self.class_label,
            *[e.label for e in self.elements if isinstance(e, SearchStrategy)],
        )

    def calc_has_reusable_values(self, recur: RecurT) -> bool:
        # Because our custom .map/.filter implementations skip the normal
        # wrapper strategies (which would automatically return False for us),
        # we need to manually return False here if any transformations have
        # been applied.
        return not self._transformations

    def calc_is_cacheable(self, recur: RecurT) -> bool:
        return is_hashable(self.elements)

    # pyrefly: ignore [invalid-variance]
    def _transform(
        self,
        # https://github.com/python/mypy/issues/7049, we're not writing `element`
        # anywhere in the class so this is still type-safe. mypy is being more
        # conservative than necessary
        element: Ex,  # type: ignore
        *,
        data: ConjectureData,
    ) -> Ex | UniqueIdentifier:
        # Used in UniqueSampledListStrategy
        for name, f, location in self._transformations:
            if name == "map":
                result = f(element)
                if build_context := _current_build_context.value:
                    build_context.record_call(result, f, args=[element], kwargs={})
                element = result
            else:
                assert name == "filter"
                if not f(element):
                    data._last_rejected_filter = (f, location)
                    return filter_not_satisfied
        return element

    def do_draw(self, data: ConjectureData) -> Ex:
        result = self.do_filtered_draw(data)
        if isinstance(result, SearchStrategy) and all(
            isinstance(x, SearchStrategy) for x in self.elements
        ):
            data._sampled_from_all_strategies_elements_message = (
                (
                    "sampled_from was given a collection of strategies: "
                    "{!r}. Was one_of intended?"
                ),
                self.elements,
            )
        if result is filter_not_satisfied:
            # do_filtered_draw records data._last_rejected_filter.
            data.mark_invalid(
                f"Aborted test because unable to satisfy {self!r}",
                location=data.last_rejected_filter_location(),
            )
        assert not isinstance(result, UniqueIdentifier)
        return result

    def get_element(self, i: int, data: ConjectureData) -> Ex | UniqueIdentifier:
        return self._transform(self.elements[i], data=data)

    def _invert(self, value: Any) -> InvertResultT:
        # The smallest index whose (possibly transformed) element certainly
        # equals value.  Our transformations might depend on external state and
        # give us a wrong answer here; that's fine, since inversion is allowed
        # to be fallible.
        if isinstance(self.elements, range) and not self._transformations:
            # equal_values requires identical types, so only an int can match
            if type(value) is int and value in self.elements:
                return (self.elements.index(value),)
            return Impossible(f"{value!r} is not produced by {self!r}")
        # Like do_filtered_draw, we give up rather than scan very many elements.
        unknown = len(self.elements) > self._MAX_FILTER_CALLS
        for i, element in enumerate(islice(self.elements, self._MAX_FILTER_CALLS)):
            try:
                result, impure = self._invert_transform(element)
                matches = equal_values(result, value)
            except (ImpureInversion, Exception):
                # user code - our map/filter functions, or __eq__ - which draws
                # or errors tells us nothing about whether this element matches
                unknown = True
                continue
            if matches:
                if not impure:
                    return (i,)
                # we can't encode the impure filters' draws
                unknown = True
        if unknown:
            return self._hole(value, f"cannot tell whether {self!r} produces it")
        return Impossible(f"{value!r} is not produced by {self!r}")

    def _invert_transform(self, element: Any) -> tuple[Any, bool]:
        # Like _transform, but a filter which draws is assumed to accept the
        # element unchanged, and reported - so the caller knows whether a
        # match is certain, and that no match at all is still Impossible.
        # There's no such assumption for a map which draws.
        impure = False
        for name, f, _ in self._transformations:
            if name == "map":
                element = f(element)
            else:
                try:
                    if not f(element):
                        return filter_not_satisfied, impure
                except ImpureInversion:
                    impure = True
        return element, impure

    def do_filtered_draw(self, data: ConjectureData) -> Ex | UniqueIdentifier:
        # Set of indices that have been tried so far, so that we never test
        # the same element twice during a draw.
        known_bad_indices: set[int] = set()

        # Start with ordinary rejection sampling. It's fast if it works, and
        # if it doesn't work then it was only a small amount of overhead.
        for _ in range(3):
            i = data.draw_integer(0, len(self.elements) - 1)
            if i not in known_bad_indices:
                element = self.get_element(i, data)
                if element is not filter_not_satisfied:
                    return element
                if not known_bad_indices:
                    data.events[f"Retried draw from {self!r} to satisfy filter"] = ""
                known_bad_indices.add(i)

        # If we've tried all the possible elements, give up now.
        max_good_indices = len(self.elements) - len(known_bad_indices)
        if not max_good_indices:
            return filter_not_satisfied

        # Impose an arbitrary cutoff to prevent us from wasting too much time
        # on very large element lists.
        max_good_indices = min(max_good_indices, self._MAX_FILTER_CALLS - 3)

        # Before building the list of allowed indices, speculatively choose
        # one of them. We don't yet know how many allowed indices there will be,
        # so this choice might be out-of-bounds, but that's OK.
        speculative_index = data.draw_integer(0, max_good_indices - 1)

        # Calculate the indices of allowed values, so that we can choose one
        # of them at random. But if we encounter the speculatively-chosen one,
        # just use that and return immediately.  Note that we also track the
        # allowed elements, in case of .map(some_stateful_function)
        allowed: list[tuple[int, Ex]] = []
        for i in range(min(len(self.elements), self._MAX_FILTER_CALLS - 3)):
            if i not in known_bad_indices:
                element = self.get_element(i, data)
                if element is not filter_not_satisfied:
                    assert not isinstance(element, UniqueIdentifier)
                    allowed.append((i, element))
                    if len(allowed) > speculative_index:
                        # Early-exit case: We reached the speculative index, so
                        # we just return the corresponding element.
                        data.draw_integer(0, len(self.elements) - 1, forced=i)
                        return element

        # The speculative index didn't work out, but at this point we've built
        # and can choose from the complete list of allowed indices and elements.
        if allowed:
            i, element = data.choice(allowed)
            data.draw_integer(0, len(self.elements) - 1, forced=i)
            return element
        # If there are no allowed indices, the filter couldn't be satisfied.
        return filter_not_satisfied


# The (id(strategy), id(value)) pairs of the OneOfStrategy inversions currently
# in progress, and how often they have re-entered a strategy, per thread. See
# OneOfStrategy._invert.
_inverting_one_ofs = threading.local()
_MAX_REENTRANT_INVERSIONS = 1000


class OneOfStrategy(SearchStrategy[Ex]):
    """Implements a union of strategies. Given a number of strategies this
    generates values which could have come from any of them.

    The conditional distribution draws uniformly at random from some
    non-empty subset of these strategies and then draws from the
    conditional distribution of that strategy.
    """

    def __init__(self, strategies: Sequence[SearchStrategy[Ex]]):
        super().__init__()
        self.original_strategies = tuple(strategies)
        self.__element_strategies: Sequence[SearchStrategy[Ex]] | None = None
        self.__in_branches = False
        self.__branch_sampler: SampledFromStrategy | Literal[False] | None = None
        self._branches_lock = RLock()

    def calc_is_empty(self, recur: RecurT) -> bool:
        return all(recur(e) for e in self.original_strategies)

    def calc_has_reusable_values(self, recur: RecurT) -> bool:
        return all(recur(e) for e in self.original_strategies)

    def calc_is_cacheable(self, recur: RecurT) -> bool:
        return all(recur(e) for e in self.original_strategies)

    @property
    def element_strategies(self) -> Sequence[SearchStrategy[Ex]]:
        if self.__element_strategies is None:
            # While strategies are hashable, they use object.__hash__ and are
            # therefore distinguished only by identity.
            #
            # In principle we could "just" define a __hash__ method
            # (and __eq__, but that's easy in terms of type() and hash())
            # to make this more powerful, but this is harder than it sounds:
            #
            # 1. Strategies are often distinguished by non-hashable attributes,
            #    or by attributes that have the same hash value ("^.+" / b"^.+").
            # 2. LazyStrategy: can't reify the wrapped strategy without breaking
            #    laziness, so there's a hash each for the lazy and the nonlazy.
            #
            # Having made several attempts, the minor benefits of making strategies
            # hashable are simply not worth the engineering effort it would take.
            # See also issues #2291 and #2327.
            seen: set[SearchStrategy] = {self}
            strategies: list[SearchStrategy] = []
            for arg in self.original_strategies:
                check_strategy(arg)
                if not arg.is_empty:
                    for s in arg.branches:
                        if s not in seen and not s.is_empty:
                            seen.add(s)
                            strategies.append(s)
            self.__element_strategies = strategies
        return self.__element_strategies

    def calc_label(self) -> int:
        return combine_labels(
            self.class_label, *(p.label for p in self.original_strategies)
        )

    def do_draw(self, data: ConjectureData) -> Ex:
        strategies = self.element_strategies
        if len(strategies) == 1:
            # optimization: skip constructing SampledFromStrategy if we only have one
            # strategy. This can happen for eg `st.integers() | st.nothing()`.
            return data.draw(strategies[0])

        if self.__branch_sampler is None:
            # Only strategies which override is_currently_empty (e.g. stateful
            # Bundles) can become empty dynamically - otherwise element_strategies
            # has already excluded every empty branch, so we can skip the filter
            # and reuse a single sampler rather than building one per draw.
            if any(
                type(s).is_currently_empty is not SearchStrategy.is_currently_empty
                for s in strategies
            ):
                self.__branch_sampler = False
            else:
                self.__branch_sampler = SampledFromStrategy(strategies)
        if self.__branch_sampler is not False:
            return data.draw(data.draw(self.__branch_sampler))

        strategy = data.draw(
            SampledFromStrategy(strategies).filter(
                lambda s: not s.is_currently_empty(data)
            )
        )
        return data.draw(strategy)

    def _invert(self, value: Any) -> InvertResultT:
        # do_draw first draws a branch index, then draws from that branch.
        # Return the simplest complete candidate across all branches: the
        # shortest encoding, breaking ties by the lower branch index -
        # matching the shrinker's ordering over choice sequences. When no
        # branch encodes the value completely, become a single hole with the
        # partially-encoding branches as candidates - unless every branch is
        # Impossible, in which case so is the union.
        #
        # Self-referential strategies (e.g. via st.deferred) can route a
        # branch's inversion of the same value back to this one_of, so guard
        # against re-entry rather than recursing forever. Unlike a structural
        # recursion into a subvalue - which terminates because values are
        # finite - a same-value cycle can make no progress. A cycle through
        # fresh copies of the value is instead stopped by the depth limit,
        # which no value we drew can have exceeded; and re-entries are
        # budgeted, because each branch which recurses multiplies the work.
        if len(self.element_strategies) == 1:
            return self.element_strategies[0]._invert(value)

        state = _inverting_one_ofs
        if not getattr(state, "active", None):
            state.active, state.reentries = set(), 0
        active = state.active
        key = (id(self), id(value))
        if any(strategy_id == id(self) for strategy_id, _ in active):
            state.reentries += 1
            if (
                key in active
                or len(active) >= MAX_DEPTH
                or state.reentries > _MAX_REENTRANT_INVERSIONS
            ):
                return self._hole(value, f"recursive inversion of {self!r}")
        active.add(key)
        try:
            best: tuple[ChoiceT | ValueHole, ...] | None = None
            partials: list[tuple[ChoiceT | ValueHole, ...]] = []
            saw_unknown = False
            for i, branch in enumerate(self.element_strategies):
                result = branch._invert(value)
                if isinstance(result, Impossible):
                    continue
                if any(isinstance(c, ValueHole) for c in result):
                    saw_unknown = True
                    # skip branches which encoded nothing: a whole-value hole
                    # is no better than the hole this one_of becomes
                    if len(result) > 1 or not isinstance(result[0], ValueHole):
                        partials.append((i, *result))
                    continue
                candidate = (i, *result)
                if best is None or len(candidate) < len(best):
                    best = candidate
                if len(best) <= 2:
                    # A selector plus at most one choice: no later branch is
                    # worth trying. (A zero-choice just()-like branch could
                    # still encode in one choice, but we accept two rather
                    # than scanning - possibly recursively - for it.)
                    break
        finally:
            active.discard(key)
        if best is not None:
            return best
        cause = f"{value!r} is not produced by any branch of {self!r}"
        if not saw_unknown:
            return Impossible(cause)
        return self._hole(value, cause, candidates=tuple(partials))

    def __repr__(self) -> str:
        return "one_of({})".format(", ".join(map(repr, self.original_strategies)))

    def do_validate(self) -> None:
        for e in self.element_strategies:
            e.validate()

    @property
    def branches(self) -> Sequence[SearchStrategy[Ex]]:
        if self.__element_strategies is not None:
            # common fast path which avoids the lock
            return self.element_strategies

        with self._branches_lock:
            if not self.__in_branches:
                try:
                    self.__in_branches = True
                    return self.element_strategies
                finally:
                    self.__in_branches = False
            else:
                return [self]

    @overload
    def filter(
        self, condition: Callable[[Ex], TypeGuard[T]]
    ) -> "SearchStrategy[T]": ...
    @overload
    def filter(self, condition: Callable[[Ex], Any]) -> "SearchStrategy[Ex]": ...
    def filter(self, condition):
        return FilteredStrategy(
            OneOfStrategy([s.filter(condition) for s in self.original_strategies]),
            conditions=(),
        )


@overload
def one_of(
    __args: Sequence[SearchStrategy[Ex]],
) -> SearchStrategy[Ex]: ...


@overload
def one_of(__a1: SearchStrategy[Ex]) -> SearchStrategy[Ex]: ...


@overload
def one_of(
    __a1: SearchStrategy[T1], __a2: SearchStrategy[T]
) -> SearchStrategy[T1 | T]: ...


@overload
def one_of(
    __a1: SearchStrategy[T1], __a2: SearchStrategy[T], __a3: SearchStrategy[T3]
) -> SearchStrategy[T1 | T | T3]: ...


@overload
def one_of(
    __a1: SearchStrategy[T1],
    __a2: SearchStrategy[T],
    __a3: SearchStrategy[T3],
    __a4: SearchStrategy[T4],
) -> SearchStrategy[T1 | T | T3 | T4]: ...


@overload
def one_of(
    __a1: SearchStrategy[T1],
    __a2: SearchStrategy[T],
    __a3: SearchStrategy[T3],
    __a4: SearchStrategy[T4],
    __a5: SearchStrategy[T5],
) -> SearchStrategy[T1 | T | T3 | T4 | T5]: ...


@overload
def one_of(*args: SearchStrategy[Any]) -> SearchStrategy[Any]: ...


@defines_strategy(eager=True)
def one_of(
    *args: Sequence[SearchStrategy[Any]] | SearchStrategy[Any],
) -> SearchStrategy[Any]:
    # Mypy workaround alert:  Any is too loose above; the return parameter
    # should be the union of the input parameters.  Unfortunately, Mypy <=0.600
    # raises errors due to incompatible inputs instead.  See #1270 for links.
    # v0.610 doesn't error; it gets inference wrong for 2+ arguments instead.
    """Return a strategy which generates values from any of the argument
    strategies.

    This may be called with one iterable argument instead of multiple
    strategy arguments, in which case ``one_of(x)`` and ``one_of(*x)`` are
    equivalent.

    Examples from this strategy will generally shrink to ones that come from
    strategies earlier in the list, then shrink according to behaviour of the
    strategy that produced them. In order to get good shrinking behaviour,
    try to put simpler strategies first. e.g. ``one_of(none(), text())`` is
    better than ``one_of(text(), none())``.

    This is especially important when using recursive strategies. e.g.
    ``x = st.deferred(lambda: st.none() | st.tuples(x, x))`` will shrink well,
    but ``x = st.deferred(lambda: st.tuples(x, x) | st.none())`` will shrink
    very badly indeed.
    """
    if len(args) == 1 and not isinstance(args[0], SearchStrategy):
        try:
            args = tuple(args[0])
        except TypeError:
            pass
    if len(args) == 1 and isinstance(args[0], SearchStrategy):
        # This special-case means that we can one_of over lists of any size
        # without incurring any performance overhead when there is only one
        # strategy, and keeps our reprs simple.
        return args[0]
    if args and not any(isinstance(a, SearchStrategy) for a in args):
        # And this special case is to give a more-specific error message if it
        # seems that the user has confused `one_of()` for  `sampled_from()`;
        # the remaining validation is left to OneOfStrategy.  See PR #2627.
        raise InvalidArgument(
            f"Did you mean st.sampled_from({list(args)!r})?  st.one_of() is used "
            "to combine strategies, but all of the arguments were of other types."
        )
    # we've handled the case where args is a one-element sequence [(s1, s2, ...)]
    # above, so we can assume it's an actual sequence of strategies.
    return OneOfStrategy(cast(Sequence[SearchStrategy], args))


class MappedStrategy(SearchStrategy[MappedTo], Generic[MappedFrom, MappedTo]):
    """A strategy which is defined purely by conversion to and from another
    strategy.

    Its parameter and distribution come from that other strategy.
    """

    def __init__(
        self,
        strategy: SearchStrategy[MappedFrom],
        pack: Callable[[MappedFrom], MappedTo],
    ) -> None:
        super().__init__()
        self.mapped_strategy = strategy
        self.pack = pack

    def calc_is_empty(self, recur: RecurT) -> bool:
        return recur(self.mapped_strategy)

    def calc_is_cacheable(self, recur: RecurT) -> bool:
        return recur(self.mapped_strategy)

    def __repr__(self) -> str:
        if not hasattr(self, "_cached_repr"):
            self._cached_repr = f"{self.mapped_strategy!r}.map({get_pretty_function_description(self.pack)})"
        return self._cached_repr

    def do_validate(self) -> None:
        self.mapped_strategy.validate()

    def do_draw(self, data: ConjectureData) -> MappedTo:
        with warnings.catch_warnings():
            if isinstance(self.pack, type) and issubclass(
                self.pack, (abc.Mapping, abc.Set)
            ):
                warnings.simplefilter("ignore", BytesWarning)
            for _ in range(3):
                data.start_span(MAPPED_SEARCH_STRATEGY_DO_DRAW_LABEL)
                discard = False
                try:
                    x = data.draw(self.mapped_strategy)
                    result = self.pack(x)
                except UnsatisfiedAssumption as err:
                    # we want to preserve the err.location of the actual exception here if we
                    # re-throw it outside of the loop at the end. The alternative is a
                    # bare `raise UnsatisfiedAssumption` outside of the loop, which would
                    # drop the real err.location for observability.
                    #
                    # If we catch multiple exceptions here, we'll just report the location
                    # of the last one, which is a reasonable tradeoff for a singleton field.
                    failed_assumption = err
                    discard = True
                    continue
                finally:
                    data.stop_span(discard=discard)
                current_build_context().record_call(
                    result, self.pack, args=[x], kwargs={}
                )
                return result
        raise failed_assumption

    def _invert(self, value: Any) -> InvertResultT:
        # map() is not invertible in general, but a dict-like pack - e.g. the
        # dict_class which st.dictionaries maps over a unique list of
        # (key, value) tuples - inverts as its list of items.
        if isinstance(self.pack, type) and issubclass(self.pack, abc.Mapping):
            if not isinstance(value, self.pack):
                return Impossible(f"{value!r} is not an instance of {self.pack!r}")
            inner = self.mapped_strategy._invert(list(value.items()))
            if (
                isinstance(inner, Impossible)
                and getattr(self.mapped_strategy, "tuple_suffixes", None) is None
            ):
                # Only for a list which is unique by key, as in dictionaries(),
                # are the items the pack's sole preimage (up to order).
                return self._hole(value, f"cannot invert {self!r} (value={value!r})")
            return inner
        # A string-building pack may be undone by analysing its source;
        # a pack we cannot analyse tells us nothing either way.
        template = string_template(self.pack) if isinstance(value, str) else None
        if template is None:
            return self._hole(value, f"cannot invert {self!r} (value={value!r})")
        segment = template.split(value)
        if segment is None:
            return Impossible(f"{value!r} does not match the template of {self!r}")
        # Preimages are unverified guesses, so check each by calling pack
        # before handing it to the inner strategy.
        partials: list[tuple[ChoiceT | ValueHole, ...]] = []
        impossible = None
        for preimage in template.parses(segment):
            if not self._packs_to(preimage, value):
                continue
            inner = self.mapped_strategy._invert(preimage)
            if isinstance(inner, Impossible):
                impossible = inner
            elif not any(isinstance(c, ValueHole) for c in inner):
                # a complete encoding of a verified preimage: the whole map inverts
                return inner
            else:
                partials.append(inner)
        if impossible is not None and template.conv == "direct":
            # Concatenating strings has exactly one preimage, and it was
            # Impossible.  Our other candidates are only guesses - other
            # objects may render to the same text - so prove nothing.
            return impossible.with_note(f"as the preimage of {value!r} under {self!r}")
        return self._hole(
            value,
            f"cannot invert {self!r} (value={value!r})",
            candidates=tuple(partials),
        )

    def _packs_to(self, preimage: Any, value: Any) -> bool:
        try:
            return equal_values(self.pack(preimage), value)
        except Exception:
            return False

    @property
    def branches(self) -> Sequence[SearchStrategy[MappedTo]]:
        return [
            MappedStrategy(strategy, pack=self.pack)
            for strategy in self.mapped_strategy.branches
        ]

    @overload
    def filter(
        self, condition: Callable[[MappedTo], TypeGuard[T]]
    ) -> "SearchStrategy[T]": ...
    @overload
    def filter(
        self, condition: Callable[[MappedTo], Any]
    ) -> "SearchStrategy[MappedTo]": ...
    def filter(self, condition):
        # Includes a special case so that we can rewrite filters on collection
        # lengths, when most collections are `st.lists(...).map(the_type)`.
        ListStrategy = _list_strategy_type()
        inner = self.mapped_strategy
        if (
            not isinstance(inner, ListStrategy)
            or (same_len := _packing_preserves_len(inner, self.pack)) is None
        ):
            return super().filter(condition)

        # Check whether our inner list strategy can rewrite this filter condition.
        # If so we get a resized list, perhaps with a filter for the condition -
        # which we discard, because our condition applies to the packed value.
        new = ListStrategy.filter(inner, condition)
        new = getattr(new, "filtered_strategy", new)
        if not same_len and new is not inner:
            # Packing might drop duplicates, so a collection of at least n elements
            # needs a list of at least n elements, but an upper bound on the size
            # of the collection says nothing about the size of the list.
            min_size = new.min_size
            new = inner
            if min_size > inner.min_size:
                new = ListStrategy.filter(inner, partial(min_len, min_size))
        if new is inner:
            return super().filter(condition)  # didn't rewrite

        # Apply a new outer filter even though we rewrote the inner strategy,
        # because the condition might check more than just the length.
        return FilteredStrategy(
            type(self)(new, self.pack),
            conditions=(condition,),
            condition_locations=(current_filter_call_site(),),
        )


@lru_cache
def _list_strategy_type() -> Any:
    from hypothesis.strategies._internal.collections import ListStrategy

    return ListStrategy


def _packing_preserves_len(strategy: Any, pack: Any) -> bool | None:
    """Return True if ``len(pack(xs)) == len(xs)`` for every list ``xs`` from
    this ListStrategy, False if the result might be shorter because pack drops
    duplicates, or None if we don't know how the lengths are related.
    """
    if pack in (tuple, list, bytes, bytearray, deque, *_collection_ish_functions()):
        return True
    if not (isinstance(pack, type) and issubclass(pack, (abc.Set, abc.Mapping))):
        return None
    # A unique list always has keys=(identity,) if the elements are distinct,
    # and tuple_suffixes if those elements are tuples with distinct first items.
    if pack in (set, frozenset, Counter):
        return getattr(strategy, "keys", None) == (identity,)
    if pack in (dict, OrderedDict):
        return getattr(strategy, "tuple_suffixes", None) is not None
    return False


def _collection_ish_functions() -> Sequence[Any]:
    funcs = [sorted]
    if np := sys.modules.get("numpy"):
        # c.f. https://numpy.org/doc/stable/reference/routines.array-creation.html
        # Probably only `np.array` and `np.asarray` will be used in practice,
        # but why should that stop us when we've already gone this far?
        # We omit asmatrix, diag, and rec.fromarrays, which can change the length.
        funcs += [
            np.empty_like,
            np.eye,
            np.identity,
            np.ones_like,
            np.zeros_like,
            np.array,
            np.asarray,
            np.asanyarray,
            np.ascontiguousarray,
            np.copy,
            np.rec.array,
            np.rec.fromrecords,
            # bonus undocumented functions from tab-completion:
            np.asarray_chkfinite,
            np.asfortranarray,
        ]

    return funcs


filter_not_satisfied = UniqueIdentifier("filter not satisfied")


class FilteredStrategy(SearchStrategy[Ex]):
    def __init__(
        self,
        strategy: SearchStrategy[Ex],
        conditions: tuple[Callable[[Ex], Any], ...],
        condition_locations: tuple[str | None, ...] | None = None,
    ):
        super().__init__()
        # Where each condition's .filter() call was made, for observability
        if condition_locations is None:
            condition_locations = (None,) * len(conditions)
        assert len(condition_locations) == len(conditions)
        if isinstance(strategy, FilteredStrategy):
            # Flatten chained filters into a single filter with multiple conditions.
            self.flat_conditions: tuple[Callable[[Ex], Any], ...] = (
                strategy.flat_conditions + conditions
            )
            self.condition_locations: tuple[str | None, ...] = (
                strategy.condition_locations + condition_locations
            )
            self.filtered_strategy: SearchStrategy[Ex] = strategy.filtered_strategy
        else:
            self.flat_conditions = conditions
            self.condition_locations = condition_locations
            self.filtered_strategy = strategy

        assert isinstance(self.flat_conditions, tuple)
        assert not isinstance(self.filtered_strategy, FilteredStrategy)

        self.__condition: Callable[[Ex], Any] | None = None

    def calc_is_empty(self, recur: RecurT) -> bool:
        return recur(self.filtered_strategy)

    def calc_is_cacheable(self, recur: RecurT) -> bool:
        return recur(self.filtered_strategy)

    def __repr__(self) -> str:
        if not hasattr(self, "_cached_repr"):
            self._cached_repr = "{!r}{}".format(
                self.filtered_strategy,
                "".join(
                    f".filter({get_pretty_function_description(cond)})"
                    for cond in self.flat_conditions
                ),
            )
        return self._cached_repr

    def do_validate(self) -> None:
        # Start by validating our inner filtered_strategy.  If this was a LazyStrategy,
        # validation also reifies it so that subsequent calls to e.g. `.filter()` will
        # be passed through.
        self.filtered_strategy.validate()
        # So now we have a reified inner strategy, we'll replay all our saved
        # predicates in case some or all of them can be rewritten.  Note that this
        # replaces the `fresh` strategy too!
        fresh = self.filtered_strategy
        for cond, location in zip(
            self.flat_conditions, self.condition_locations, strict=True
        ):
            with _filter_location_override.with_value(location):
                fresh = fresh.filter(cond)
        if isinstance(fresh, FilteredStrategy):
            # In this case we have at least some non-rewritten filter predicates,
            # so we just re-initialize the strategy.
            FilteredStrategy.__init__(
                self,
                fresh.filtered_strategy,
                fresh.flat_conditions,
                fresh.condition_locations,
            )
        else:
            # But if *all* the predicates were rewritten... well, do_validate() is
            # an in-place method so we still just re-initialize the strategy!
            FilteredStrategy.__init__(self, fresh, ())

    @overload
    def filter(
        self, condition: Callable[[Ex], TypeGuard[T]]
    ) -> "FilteredStrategy[T]": ...
    @overload
    def filter(self, condition: Callable[[Ex], Any]) -> "FilteredStrategy[Ex]": ...
    def filter(self, condition):
        # If we can, it's more efficient to rewrite our strategy to satisfy the
        # condition.  We therefore exploit the fact that the order of predicates
        # doesn't matter (`f(x) and g(x) == g(x) and f(x)`) by attempting to apply
        # condition directly to our filtered strategy as the inner-most filter.
        out = self.filtered_strategy.filter(condition)
        # If it couldn't be rewritten, we'll get a new FilteredStrategy - and then
        # combine the conditions of each in our expected newest=last order.
        if isinstance(out, FilteredStrategy):
            return FilteredStrategy(
                out.filtered_strategy,
                self.flat_conditions + out.flat_conditions,
                self.condition_locations + out.condition_locations,
            )
        # But if it *could* be rewritten, we can return the more efficient form!
        return FilteredStrategy(out, self.flat_conditions, self.condition_locations)

    @property
    def condition(self) -> Callable[[Ex], Any]:
        # We write this defensively to avoid any threading race conditions
        # with our manual FilteredStrategy.__init__ for filter-rewriting.
        # See https://github.com/HypothesisWorks/hypothesis/pull/4522.
        if (condition := self.__condition) is not None:
            return condition

        if len(self.flat_conditions) == 1:
            # Avoid an extra indirection in the common case of only one condition.
            condition = self.flat_conditions[0]
        elif len(self.flat_conditions) == 0:
            # Possible, if unlikely, due to filter predicate rewriting
            condition = lambda _: True
        else:
            condition = lambda x: all(cond(x) for cond in self.flat_conditions)
        self.__condition = condition
        return condition

    def do_draw(self, data: ConjectureData) -> Ex:
        result = self.do_filtered_draw(data)
        if result is not filter_not_satisfied:
            return cast(Ex, result)

        # do_filtered_draw records data._last_rejected_filter.
        data.mark_invalid(
            f"Aborted test because unable to satisfy {self!r}",
            location=data.last_rejected_filter_location(),
        )

    def do_filtered_draw(self, data: ConjectureData) -> Ex | UniqueIdentifier:
        for i in range(3):
            data.start_span(FILTERED_SEARCH_STRATEGY_DO_DRAW_LABEL)
            failing = None
            try:
                value = data.draw(self.filtered_strategy)
                # Check the conditions individually rather than via self.condition,
                # so that we can set data._last_rejected_filter.
                failing = next(
                    (
                        (cond, location)
                        for cond, location in zip(
                            self.flat_conditions, self.condition_locations, strict=True
                        )
                        if not cond(value)
                    ),
                    None,
                )
            finally:
                data.stop_span(discard=failing is not None)
            if failing is None:
                return value
            data._last_rejected_filter = failing
            if i == 0:
                data.events[f"Retried draw from {self!r} to satisfy filter"] = ""

        return filter_not_satisfied

    def _invert(self, value: Any) -> InvertResultT:
        # If the condition accepts value, do_draw would have succeeded on its
        # first try, drawing exactly the inner strategy's encoding.
        try:
            ok = self.condition(value)
        except ImpureInversion:
            # We can't encode what the predicate draws, but it can only reject
            # values: if the inner strategy can't produce this one, nothing can.
            inner = self.filtered_strategy._invert(value)
            if isinstance(inner, Impossible):
                return inner
            return self._hole(value, f"filter {self!r} draws")
        except Exception:
            # a raising predicate is not evidence the value cannot be generated
            return self._hole(value, f"filter {self!r} raised on {value!r}")
        if not ok:
            return Impossible(f"{value!r} does not satisfy filter {self!r}")
        return self.filtered_strategy._invert(value)

    @property
    def branches(self) -> Sequence[SearchStrategy[Ex]]:
        return [
            FilteredStrategy(strategy, self.flat_conditions, self.condition_locations)
            for strategy in self.filtered_strategy.branches
        ]


@check_function
def check_strategy(arg: object, name: str = "") -> None:
    assert isinstance(name, str)
    if not isinstance(arg, SearchStrategy):
        hint = ""
        if isinstance(arg, (list, tuple)):
            hint = ", such as st.sampled_from({}),".format(name or "...")
        if name:
            name += "="
        raise InvalidArgument(
            f"Expected a SearchStrategy{hint} but got {name}{arg!r} "
            f"(type={type(arg).__name__})"
        )
