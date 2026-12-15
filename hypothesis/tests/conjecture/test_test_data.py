# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import gc
import itertools
from random import Random

import pytest

from hypothesis import strategies as st
from hypothesis.control import BuildContext
from hypothesis.errors import Frozen
from hypothesis.internal.conjecture.choice import Hole, ValueHole
from hypothesis.internal.conjecture.data import (
    MAX_DEPTH,
    ConjectureData,
    DataObserver,
    Overrun,
    Status,
    StopTest,
    no_recorded_value,
    structural_coverage,
)
from hypothesis.strategies import SearchStrategy

from tests.conjecture.common import (
    buffer_size_limit,
    fresh_data,
    interesting_origin,
)


def test_cannot_draw_after_freeze():
    d = ConjectureData.for_choices((True,))
    d.draw_boolean()
    d.freeze()
    with pytest.raises(Frozen):
        d.draw_boolean()


def test_can_double_freeze():
    d = ConjectureData.for_choices([])
    d.freeze()
    assert d.frozen
    d.freeze()
    assert d.frozen


def test_draw_past_end_sets_overflow():
    d = ConjectureData.for_choices((True,))

    d.draw_boolean()
    with pytest.raises(StopTest) as e:
        d.draw_boolean()

    assert e.value.testcounter == d.testcounter
    assert d.frozen
    assert d.status == Status.OVERRUN


def test_can_mark_interesting():
    d = ConjectureData.for_choices([])
    with pytest.raises(StopTest):
        d.mark_interesting(interesting_origin())
    assert d.frozen
    assert d.status == Status.INTERESTING


def test_can_mark_invalid():
    d = ConjectureData.for_choices([])
    with pytest.raises(StopTest):
        d.mark_invalid()
    assert d.frozen
    assert d.status == Status.INVALID


def test_can_mark_invalid_with_why():
    d = ConjectureData.for_choices([])
    with pytest.raises(StopTest):
        d.mark_invalid("some reason")
    assert d.frozen
    assert d.status == Status.INVALID
    assert d.events == {"gave up because": "some reason"}


def test_drawing_from_empty_strategy_reports_the_strategy():
    d = ConjectureData.for_choices([])
    with pytest.raises(StopTest):
        d.draw(st.nothing())
    assert d.status == Status.INVALID
    assert d.events == {"gave up because": f"empty strategy {st.nothing()!r}"}


class BoomStrategy(SearchStrategy):
    def do_draw(self, data):
        data.draw_boolean()
        raise ValueError


def test_closes_interval_on_error_in_strategy():
    d = ConjectureData.for_choices((True,))
    with pytest.raises(ValueError):
        d.draw(BoomStrategy())
    d.freeze()
    assert not any(eg.end is None for eg in d.spans)


class BigStrategy(SearchStrategy):
    def do_draw(self, data):
        data.draw_bytes(10**6, 10**6)


def test_does_not_double_freeze_in_interval_close():
    d = ConjectureData.for_choices((b"hi",))
    with pytest.raises(StopTest):
        d.draw(BigStrategy())
    assert d.frozen
    assert not any(eg.end is None for eg in d.spans)


def test_triviality():
    d = ConjectureData.for_choices((True, False, b"1"))

    d.start_span(label=1)
    d.draw(st.booleans())
    d.draw(st.booleans())
    d.stop_span()

    d.start_span(label=2)
    d.draw_bytes(1, 1, forced=bytes([2]))
    d.stop_span()

    d.freeze()

    def trivial(u, v):
        ex = next(ex for ex in d.spans if ex.start == u and ex.end == v)
        return all(node.trivial for node in d.nodes[ex.start : ex.end])

    assert not trivial(0, 2)
    assert not trivial(0, 1)
    assert trivial(1, 2)
    assert trivial(2, 3)


def test_example_depth_marking():
    d = ConjectureData.for_choices((0,) * 6)
    d.draw(st.integers())  # v1
    d.start_span(0)
    d.draw(st.integers())  # v2
    d.draw(st.integers())  # v3
    d.stop_span()
    d.draw(st.integers())  # v4
    d.freeze()

    assert len(d.spans) == 6

    depths = [(ex.choice_count, ex.depth) for ex in d.spans]
    assert depths == [
        (4, 0),  # top
        (1, 1),  # v1
        (2, 1),  # inner
        (1, 2),  # v2
        (1, 2),  # v3
        (1, 1),  # v4
    ]


def test_has_examples_even_when_empty():
    d = ConjectureData.for_choices([])
    d.draw(st.just(False))
    d.freeze()
    assert d.spans


def test_has_cached_examples_even_when_overrun():
    d = ConjectureData.for_choices((False,))
    d.start_span(3)
    d.draw_boolean()
    d.stop_span()
    try:
        d.draw_boolean()
    except StopTest:
        pass
    assert d.status == Status.OVERRUN
    assert any(ex.label == 3 and ex.choice_count == 1 for ex in d.spans)
    assert d.spans is d.spans


def test_can_observe_draws():
    class LoggingObserver(DataObserver):
        def __init__(self):
            self.log = []

        def draw_boolean(self, value: bool, *, was_forced: bool, constraints: dict):
            self.log.append(("draw_boolean", value, was_forced))

        def draw_integer(self, value: int, *, was_forced: bool, constraints: dict):
            self.log.append(("draw_integer", value, was_forced))

        def conclude_test(self, *args):
            assert d.frozen
            self.log.append(("concluded", *args))

    observer = LoggingObserver()
    d = ConjectureData.for_choices((True, 1, 3), observer=observer)

    origin = interesting_origin()
    d.draw_boolean()
    d.draw_integer(0, 2**7 - 1, forced=10)
    d.draw_integer(0, 2**8 - 1)
    with pytest.raises(StopTest):
        d.conclude_test(Status.INTERESTING, interesting_origin=origin)

    assert observer.log == [
        ("draw_boolean", True, False),
        ("draw_integer", 10, True),
        ("draw_integer", 3, False),
        ("concluded", Status.INTERESTING, origin),
    ]


def test_calls_concluded_implicitly():
    class NoteConcluded(DataObserver):
        def conclude_test(self, status, reason):
            assert d.frozen
            self.conclusion = (status, reason)

    observer = NoteConcluded()

    d = ConjectureData.for_choices((True,), observer=observer)
    d.draw_boolean()
    d.freeze()

    assert observer.conclusion == (Status.VALID, None)


def test_examples_show_up_as_discarded():
    d = ConjectureData.for_choices((True, False, True))

    d.start_span(1)
    d.draw_boolean()
    d.stop_span(discard=True)
    d.start_span(1)
    d.draw_boolean()
    d.stop_span()
    d.freeze()

    assert len([ex for ex in d.spans if ex.discarded]) == 1


def test_examples_support_negative_indexing():
    d = ConjectureData.for_choices((True, True))
    d.draw(st.booleans())
    d.draw(st.booleans())
    d.freeze()
    assert d.spans[-1].choice_count == 1


def test_examples_out_of_bounds_index():
    d = ConjectureData.for_choices((False,))
    d.draw(st.booleans())
    d.freeze()
    with pytest.raises(IndexError):
        d.spans[10]


def test_can_override_label():
    d = ConjectureData.for_choices((False,))
    d.draw(st.booleans(), label=7)
    d.freeze()
    assert any(ex.label == 7 for ex in d.spans)


def test_will_mark_too_deep_examples_as_invalid():
    d = ConjectureData.for_choices((0,))

    s = st.integers()
    for _ in range(MAX_DEPTH + 1):
        s = s.map(lambda x: None)

    with pytest.raises(StopTest):
        d.draw(s)
    assert d.status == Status.INVALID


def test_empty_strategy_is_invalid():
    d = ConjectureData.for_choices([])
    with pytest.raises(StopTest):
        d.draw(st.nothing())
    assert d.status == Status.INVALID


def test_can_note():
    d = ConjectureData.for_choices([])
    d.note("foo")
    assert d.notes == ["foo"]


def test_result_is_overrun():
    d = ConjectureData.for_choices([])
    with pytest.raises(StopTest):
        d.draw_boolean()
    assert d.as_result() is Overrun


def test_trivial_before_force_agrees_with_trivial_after():
    d = ConjectureData.for_choices((False, True, True))
    d.draw_boolean()
    d.draw_boolean(forced=True)
    d.draw_boolean()

    t1 = [d.nodes[i].trivial for i in range(3)]
    d.freeze()
    r = d.as_result()
    t2 = [n.trivial for n in r.nodes]
    t3 = [r.nodes[i].trivial for i in range(3)]

    assert t1 == t2 == t3


def test_events_are_noted():
    d = ConjectureData.for_choices([])
    d.events["hello"] = ""
    assert "hello" in d.events


def test_child_indices():
    d = ConjectureData.for_choices((True,) * 4)

    d.start_span(0)  # examples[1]
    d.start_span(1)  # examples[2]
    d.draw(st.booleans())  # examples[3] (st.booleans)
    d.draw(st.booleans())  # examples[4] (st.booleans)
    d.stop_span()
    d.stop_span()
    d.draw(st.booleans())  # examples[5] (st.booleans)
    d.draw(st.booleans())  # examples[6] (st.booleans)
    d.freeze()

    assert list(d.spans.children[0]) == [1, 5, 6]
    assert list(d.spans.children[1]) == [2]
    assert list(d.spans.children[2]) == [3, 4]

    assert d.spans[0].parent is None
    for ex in list(d.spans)[1:]:
        assert ex in d.spans[ex.parent].children


def test_example_equality():
    d = ConjectureData.for_choices((False, False))

    d.start_span(0)
    d.draw_boolean()
    d.stop_span()
    d.start_span(0)
    d.draw_boolean()
    d.stop_span()
    d.freeze()

    examples = list(d.spans)
    for ex1, ex2 in itertools.combinations(examples, 2):
        assert ex1 != ex2
        assert not (ex1 == ex2)  # noqa

    for ex in examples:
        assert ex == ex
        assert not (ex != ex)  # noqa

        assert not (ex == "hello")  # noqa
        assert ex != "hello"


def test_structural_coverage_is_cached():
    assert structural_coverage(50) is structural_coverage(50)


def test_examples_create_structural_coverage():
    data = ConjectureData.for_choices([])
    data.start_span(42)
    data.stop_span()
    data.freeze()
    assert structural_coverage(42) in data.tags


def test_discarded_examples_do_not_create_structural_coverage():
    data = ConjectureData.for_choices([])
    data.start_span(42)
    data.stop_span(discard=True)
    data.freeze()
    assert structural_coverage(42) not in data.tags


def test_children_of_discarded_examples_do_not_create_structural_coverage():
    data = ConjectureData.for_choices([])
    data.start_span(10)
    data.start_span(42)
    data.stop_span()
    data.stop_span(discard=True)
    data.freeze()
    assert structural_coverage(42) not in data.tags
    assert structural_coverage(10) not in data.tags


def test_overruns_at_exactly_max_length():
    with buffer_size_limit(1):
        data = ConjectureData(prefix=[True], random=None, suffix_limit=0)
        data.draw_boolean()
        try:
            data.draw_boolean()
        except StopTest:
            pass
        assert data.status is Status.OVERRUN


@pytest.mark.parametrize(
    "strategy, choices",
    [
        (st.integers(), [42]),
        (st.booleans(), [True]),
        (st.text(), ["hello"]),
        (st.binary(), [b"abc"]),
        (st.floats(), [1.5]),
    ],
)
def test_primitive_strategy_spans_record_their_value(strategy, choices):
    d = ConjectureData.for_choices(choices)
    value = d.draw(strategy)
    d.freeze()
    strategy_span = next(sp for sp in d.spans if sp.depth == 1)
    assert strategy_span.recorded_value == value == choices[0]


def test_non_primitive_strategy_spans_do_not_record_a_value():
    d = ConjectureData.for_choices([])
    d.draw(st.just((1, "x")))
    d.freeze()
    outer = next(sp for sp in d.spans if sp.depth == 1)
    assert outer.recorded_value is no_recorded_value


def test_none_strategy_spans_record_none():
    d = ConjectureData.for_choices([])
    assert d.draw(st.none()) is None
    d.freeze()
    span = next(sp for sp in d.spans if sp.depth == 1)
    # a recorded None is distinguishable from nothing-recorded
    assert span.recorded_value is None


def test_top_level_span_does_not_record_a_value():
    d = ConjectureData.for_choices([0])
    d.draw(st.integers())
    d.freeze()
    # The top-level span wraps the whole test run, not a single strategy.
    assert d.spans[0].recorded_value is no_recorded_value


def test_span_without_value_returns_sentinel():
    d = ConjectureData.for_choices([])
    d.start_span(1)
    d.stop_span()
    d.freeze()
    span = next(sp for sp in d.spans if sp.label == 1)
    assert span.recorded_value is no_recorded_value


def test_record_value_for_span_ignores_non_weakrefable_containers():
    d = ConjectureData.for_choices([])
    d.start_span(1)
    d._ConjectureData__span_record.record_value_for_span(1, [1, 2, 3])
    d.stop_span()
    d.freeze()
    span = next(sp for sp in d.spans if sp.label == 1)
    assert span.recorded_value is no_recorded_value


def test_record_value_for_span_holds_objects_weakly():
    class Box:
        pass

    d = ConjectureData.for_choices([])
    d.start_span(1)
    box = Box()
    d._ConjectureData__span_record.record_value_for_span(1, box)
    d.stop_span()
    d.freeze()
    span = next(sp for sp in d.spans if sp.label == 1)
    assert span.recorded_value is box
    del box
    gc.collect()
    # a collected weakly-held value reads as not-recorded, not as None
    assert span.recorded_value is no_recorded_value


def test_record_value_for_span_records_by_index():
    d = ConjectureData.for_choices([])
    record = d._ConjectureData__span_record
    d.start_span(1)
    d.start_span(2)
    record.record_value_for_span(2, 42)
    d.stop_span()
    d.stop_span()
    record.record_value_for_span(1, "outer")
    d.freeze()
    values = {sp.label: sp.recorded_value for sp in d.spans if sp.label in (1, 2)}
    assert values == {1: "outer", 2: 42}


def test_value_hole_is_claimed_by_the_drawn_strategy():
    # The strategy drawn at the hole's position re-encodes the value via its
    # own _invert, so the replay produces exactly that value.
    d = ConjectureData(prefix=(0, ValueHole(5000)), random=None)
    with BuildContext(d, wrapped_test=lambda: None):
        value = d.draw(st.integers() | st.sampled_from([4991, 4999]))
    d.freeze()
    assert value == 5000
    assert d.misaligned_at is None
    assert d.choices == (0, 5000)


def test_hole_is_filled_by_drawing_afresh():
    # The strategy drawn at the hole generates as it would past the end of the
    # prefix, and then the replay carries on with the choices after the hole.
    values = set()
    for seed in range(20):
        d = ConjectureData(prefix=(Hole(), 7), random=Random(seed))
        with BuildContext(d, wrapped_test=lambda: None):
            ls = d.draw(st.lists(st.integers(0, 9)))
            n = d.draw(st.integers(0, 9))
        d.freeze()
        assert n == 7
        assert d.misaligned_at is None
        assert d.choices[-1] == 7
        values.add(tuple(ls))
    assert len(values) > 5


def test_hole_can_name_the_span_which_fills_it():
    inner = st.integers(0, 9)
    outer = st.tuples(inner, st.integers(0, 9))
    for seed in range(10):
        # both spans start at the hole, and only the inner one may claim it
        prefix = (Hole(label=inner.label), 7)
        d = ConjectureData(prefix=prefix, random=Random(seed))
        with BuildContext(d, wrapped_test=lambda: None):
            assert d.draw(outer)[1] == 7
        assert d.misaligned_at is None


def test_hole_can_give_the_depth_of_the_span_which_fills_it():
    # the tuple and its first element both start at the hole
    strategy = st.tuples(st.integers(0, 9), st.integers(0, 9))
    for seed in range(10):
        d = ConjectureData(prefix=(Hole(depth=2), 7), random=Random(seed))
        with BuildContext(d, wrapped_test=lambda: None):
            assert d.draw(strategy)[1] == 7
        assert d.misaligned_at is None

    d = ConjectureData(prefix=(Hole(depth=3), 7), random=Random(0))
    with BuildContext(d, wrapped_test=lambda: None):
        d.draw(strategy)
    assert d.misaligned_at is not None


def test_hole_is_left_for_the_next_span_by_one_which_draws_nothing():
    values = set()
    for seed in range(20):
        d = ConjectureData(prefix=(Hole(), 7), random=Random(seed))
        with BuildContext(d, wrapped_test=lambda: None):
            assert d.draw(st.none()) is None
            values.add(d.draw(st.integers(0, 9)))
            assert d.draw(st.integers(0, 9)) == 7
        assert d.misaligned_at is None
    assert len(values) > 3


@pytest.mark.parametrize(
    "hole, random",
    [(Hole(label=1), Random(0)), (Hole(), None)],
)
def test_hole_which_cannot_be_filled_is_a_misalignment(hole, random):
    # because no span with that label starts there, or we have no way to draw
    d = ConjectureData(prefix=(hole,), random=random)
    with BuildContext(d, wrapped_test=lambda: None):
        value = d.draw(st.integers(0, 10))
    d.freeze()
    assert value == 0
    assert d.misaligned_at is not None


def test_value_hole_out_of_image_is_a_misalignment():
    # integers(0, 10) cannot invert 5000, so the hole is left unclaimed and
    # the underlying draw treats it as a misalignment (drawing the simplest
    # permitted value instead).
    d = ConjectureData(prefix=(ValueHole(5000),), random=None)
    with BuildContext(d, wrapped_test=lambda: None):
        value = d.draw(st.integers(0, 10))
    d.freeze()
    assert value == 0
    assert d.misaligned_at is not None


def test_value_hole_reaching_a_raw_draw_is_a_misalignment():
    # A hole consumed by a raw draw_* call, with no strategy to claim it,
    # falls back to misalignment semantics.
    d = ConjectureData(prefix=(ValueHole("xyz"),), random=None)
    assert d.draw_integer(0, 100) == 0
    assert d.misaligned_at is not None


def test_value_hole_keeps_the_first_misalignment():
    d = ConjectureData(prefix=("not an int", ValueHole(5)), random=None)
    assert d.draw_integer() == 0
    assert d.draw_integer() == 0
    assert d.misaligned_at[0] == 0


def test_value_hole_overruns_when_the_simplest_choice_is_too_large():
    # as for a suffix of the simplest choices, when drawing even the simplest
    # choice in place of an unclaimed hole would exceed BUFFER_SIZE
    d = ConjectureData(prefix=(ValueHole(b""),), random=None)
    with pytest.raises(StopTest):
        d.draw_bytes(10_000, 10_000)
    assert d.status is Status.OVERRUN


def test_simplest_suffix_enumerates_unique_collection_elements():
    # an all-simplest draw would duplicate elements and never satisfy the
    # uniqueness constraint, so the suffix enumerates instead.
    data = ConjectureData(prefix=(), random=None, suffix="simplest")
    with BuildContext(data, wrapped_test=lambda: None):
        result = data.draw(st.lists(st.integers(), unique=True, min_size=3, max_size=3))
    assert len(set(result)) == 3

    data = ConjectureData(prefix=(), random=None, suffix="simplest")
    with BuildContext(data, wrapped_test=lambda: None):
        assert data.draw(st.lists(st.booleans(), unique=True, min_size=2)) == [
            False,
            True,
        ]


def test_simplest_suffix_unique_collections_are_canonical():
    # the enumeration restarts for each top-level unique collection, so probes
    # do not depend on what was drawn earlier in the test case...
    strategy = st.lists(st.integers(), unique=True, min_size=3, max_size=3)
    data = ConjectureData(prefix=(), random=None, suffix="simplest")
    with BuildContext(data, wrapped_test=lambda: None):
        assert data.draw(strategy) == data.draw(strategy)

    # ...but nested unique collections keep counting, so that the sibling
    # elements of their parent collection remain distinct.
    data = ConjectureData(prefix=(), random=None, suffix="simplest")
    with BuildContext(data, wrapped_test=lambda: None):
        result = data.draw(
            st.lists(
                st.lists(st.integers(), min_size=2, max_size=2),
                unique_by=tuple,
                min_size=2,
                max_size=2,
            )
        )
    assert len({tuple(inner) for inner in result}) == 2


@pytest.mark.parametrize(
    "strategy",
    [
        st.sets(st.frozensets(st.integers(), min_size=1), min_size=3),
        st.lists(st.lists(st.integers(), min_size=1), unique_by=tuple, min_size=3),
        st.sets(st.from_regex(r"[a-z]+", fullmatch=True), min_size=3),
        st.sets(
            st.frozensets(st.frozensets(st.integers(), min_size=1), min_size=2),
            min_size=3,
        ),
    ],
)
def test_simplest_suffix_unique_collections_of_collections(strategy):
    # Regression test for an infinite loop, where each "continue" draw of an
    # inner collection was enumerated to True.
    data = ConjectureData(prefix=(), random=None, suffix="simplest")
    with BuildContext(data, wrapped_test=None):
        assert len(data.draw(strategy)) == 3
    assert len(data.choices) < 50


def test_simplest_suffix_still_simplest_without_uniqueness():
    data = ConjectureData(prefix=(), random=None, suffix="simplest")
    with BuildContext(data, wrapped_test=lambda: None):
        assert data.draw(st.lists(st.integers(), min_size=3, max_size=3)) == [0, 0, 0]


def _raises(_):
    raise ValueError


@pytest.mark.parametrize(
    "strategy",
    [
        st.integers().map(_raises),
        st.integers().filter(_raises),
        st.lists(st.integers().map(_raises), min_size=1),
        st.lists(st.integers().map(_raises), min_size=1, unique=True),
    ],
    ids=repr,
)
def test_exception_from_draw_closes_all_spans(strategy):
    data = fresh_data(random=Random(0))
    depth = data.depth
    with (
        BuildContext(data, wrapped_test=lambda: None),
        pytest.raises(ValueError),
    ):
        data.draw(strategy)
    assert data.depth == depth


def test_can_draw_afresh_in_place_of_a_misaligned_choice():
    values = set()
    for seed in range(20):
        d = ConjectureData(
            prefix=("a", Hole(depth=9), 5, 7),
            random=Random(seed),
            on_misalignment="fresh",
        )
        # the wrong type, an unclaimed hole, and a value which isn't permitted
        values.add(tuple(d.draw_integer(0, 3) for _ in range(3)))
        assert d.draw_integer(0, 9) == 7
        assert d.misaligned_at[0] == 0
    assert len(values) > 10


def test_forced_choice_in_place_of_a_misaligned_choice_is_not_drawn_afresh():
    d = ConjectureData(prefix=("a", 7), random=None, on_misalignment="fresh")
    assert d.draw_integer(0, 3, forced=2) == 2
    assert d.draw_integer(0, 9) == 7


def test_draws_the_simplest_choices_after_the_prefix_if_asked_to():
    d = ConjectureData(prefix=(5,), random=None, suffix="simplest")
    with BuildContext(d, wrapped_test=lambda: None):
        assert d.draw(st.integers(0, 9)) == 5
        assert d.draw(st.integers(3, 9)) == 3
        assert d.draw(st.integers(4, 9)) == 4


def test_set_prefix_replays_choices_from_then_on():
    d = ConjectureData(random=Random(0), suffix_limit=1)
    d.set_prefix((3, "a"), on_misalignment="fresh")
    assert d.draw_integer(0, 9) == 3
    assert 0 <= d.draw_integer(0, 9) <= 9
    assert d.misaligned_at is not None
    d.draw_integer(0, 9)
    # the limit on what follows a prefix is on what follows this one
    with pytest.raises(StopTest):
        d.draw_integer(0, 9)


def test_cannot_set_a_prefix_in_place_of_another():
    d = ConjectureData(prefix=(1,), random=Random(0))
    with pytest.raises(ValueError, match="already replaying"):
        d.set_prefix((2,))


@pytest.mark.parametrize("known", [True, False])
def test_asks_whether_its_choices_are_known_once_its_holes_are_filled(known):
    asked = []

    def is_known(choices):
        asked.append(choices)
        return known

    d = ConjectureData(prefix=(1, Hole(), Hole(), 4), random=Random(0))
    d.is_known = is_known
    with BuildContext(d, wrapped_test=lambda: None):
        assert d.draw(st.integers(0, 9)) == 1
        d.draw(st.booleans())
        assert asked == []
        if known:
            with pytest.raises(StopTest):
                d.draw(st.booleans())
            assert d.frozen
        else:
            d.draw(st.booleans())
            assert d.draw(st.integers(0, 9)) == 4
    # with the choices to come as well as those it has made
    assert [(c[0], c[3]) for c in asked] == [(1, 4)]
    assert d.stopped_as_known == known


def test_asks_whether_its_choices_are_known_when_a_value_fills_its_last_hole():
    asked = []
    d = ConjectureData(prefix=(ValueHole(5), 4), random=Random(0))
    d.is_known = asked.append
    with BuildContext(d, wrapped_test=lambda: None):
        assert d.draw(st.integers(0, 9)) == 5
    assert asked == [(5, 4)]
