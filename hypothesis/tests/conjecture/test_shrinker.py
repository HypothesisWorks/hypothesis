# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import dataclasses
import datetime as dt
import time
from random import Random

import pytest

from hypothesis import HealthCheck, assume, example, given, settings, strategies as st
from hypothesis.control import BuildContext
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.internal.compat import PYPY
from hypothesis.internal.conjecture.choice import Impossible
from hypothesis.internal.conjecture.data import ChoiceNode, ConjectureData, Status
from hypothesis.internal.conjecture.datatree import compute_max_children
from hypothesis.internal.conjecture.engine import ConjectureRunner
from hypothesis.internal.conjecture.shrinker import (
    ElementNode,
    Shrinker,
    ShrinkPass,
    StopShrinking,
    collapse_nodes,
    expand_node,
    sort_key,
    sort_key_lt,
)
from hypothesis.internal.conjecture.shrinking.common import Shrinker as ShrinkerPass
from hypothesis.internal.conjecture.utils import Sampler
from hypothesis.internal.floats import MAX_PRECISE_INTEGER
from hypothesis.internal.intervalsets import IntervalSet
from hypothesis.strategies._internal.lazy import unwrap_strategies

from tests.common.utils import skipif_time_unpatched
from tests.conjecture.common import (
    SOME_LABEL,
    clamped_shrink_towards,
    float_constr,
    integer_constr,
    interesting_origin,
    nodes,
    nodes_inline,
    run_to_nodes,
    shrinking_from,
)


@pytest.mark.parametrize("n", [1, 5, 8, 15])
def test_can_shrink_variable_draws_with_just_deletion(n):
    @shrinking_from((n,) + (0,) * (n - 1) + (1,))
    def shrinker(data: ConjectureData):
        n = data.draw_integer(0, 2**4 - 1)
        b = [data.draw_integer(0, 2**8 - 1) for _ in range(n)]
        if any(b):
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_individual_choices)])
    assert shrinker.choices == (1, 1)


def test_deletion_and_lowering_fails_to_shrink(monkeypatch):
    monkeypatch.setattr(
        Shrinker,
        "shrink",
        lambda self: self.fixate_shrink_passes(
            [ShrinkPass(self.minimize_individual_choices)]
        ),
    )
    monkeypatch.setattr(
        ConjectureRunner,
        "generate_new_test_cases",
        lambda runner: runner.cached_test_function((b"\0",) * 10),
    )

    @run_to_nodes
    def nodes(data):
        for _ in range(10):
            data.draw_bytes(1, 1)
        data.mark_interesting(interesting_origin())

    assert tuple(n.value for n in nodes) == (b"\0",) * 10


def test_duplicate_nodes_that_go_away():
    @shrinking_from((1234567, 1234567) + (b"\1",) * (1234567 & 255))
    def shrinker(data: ConjectureData):
        x = data.draw_integer(min_value=0)
        y = data.draw_integer(min_value=0)
        if x != y:
            data.mark_invalid()
        b = [data.draw_bytes(1, 1) for _ in range(x & 255)]
        if len(set(b)) <= 1:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_duplicated_choices)])
    assert shrinker.shrink_target.choices == (0, 0)


def test_accidental_duplication():
    @shrinking_from((12, 12) + (b"\2",) * 12)
    def shrinker(data: ConjectureData):
        x = data.draw_integer(0, 2**8 - 1)
        y = data.draw_integer(0, 2**8 - 1)
        if x != y:
            data.mark_invalid()
        if x < 5:
            data.mark_invalid()
        b = [data.draw_bytes(1, 1) for _ in range(x)]
        if len(set(b)) == 1:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_duplicated_choices)])
    print(shrinker.choices)
    assert shrinker.choices == (5, 5, *([b"\x00"] * 5))


def test_can_zero_subintervals():
    @shrinking_from((3, 0, 0, 0, 1) * 10)
    def shrinker(data: ConjectureData):
        for _ in range(10):
            data.start_span(SOME_LABEL)
            n = data.draw_integer(0, 2**8 - 1)
            for _ in range(n):
                data.draw_integer(0, 2**8 - 1)
            data.stop_span()
            if data.draw_integer(0, 2**8 - 1) != 1:
                return
        data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.choices == (0, 1) * 10


def test_can_pass_to_an_indirect_descendant():
    def tree(data):
        data.start_span(label=1)
        n = data.draw_integer(0, 1)
        data.draw_integer(0, 2**8 - 1)
        if n:
            tree(data)
            tree(data)
        data.stop_span(discard=True)

    initial = (1, 10, 0, 0, 1, 0, 0, 10, 0, 0)
    target = (0, 10)
    good = {initial, target}

    @shrinking_from(initial)
    def shrinker(data: ConjectureData):
        tree(data)
        if data.choices in good:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.pass_to_descendant)])
    assert shrinker.choices == target


def test_shrinking_blocks_from_common_offset():
    @shrinking_from((11, 10))
    def shrinker(data: ConjectureData):
        m = data.draw_integer(0, 2**8 - 1)
        n = data.draw_integer(0, 2**8 - 1)
        if abs(m - n) <= 1 and max(m, n) > 0:
            data.mark_interesting(interesting_origin())

    shrinker.mark_changed(0)
    shrinker.mark_changed(1)
    shrinker.lower_common_node_offset()
    assert shrinker.choices in {(0, 1), (1, 0)}


def test_handle_empty_draws():
    @run_to_nodes
    def nodes(data):
        while True:
            data.start_span(SOME_LABEL)
            n = data.draw_integer(0, 1)
            data.start_span(SOME_LABEL)
            data.stop_span()
            data.stop_span(discard=n > 0)
            if not n:
                break
        data.mark_interesting(interesting_origin())

    assert tuple(n.value for n in nodes) == (0,)


def test_can_reorder_spans():
    # grouped by iteration: (1, 1) (1, 1) (0) (0) (0)
    @shrinking_from((1, 1, 1, 1, 0, 0, 0))
    def shrinker(data: ConjectureData):
        total = 0
        for _ in range(5):
            data.start_span(label=0)
            if data.draw_integer(0, 2**8 - 1):
                total += data.draw_integer(0, 2**9 - 1)
            data.stop_span()
        if total == 2:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.reorder_spans)])
    assert shrinker.choices == (0, 0, 0, 1, 1, 1, 1)


def test_permits_but_ignores_raising_order(monkeypatch):
    monkeypatch.setattr(
        ConjectureRunner,
        "generate_new_test_cases",
        lambda runner: runner.cached_test_function((1,)),
    )

    monkeypatch.setattr(
        Shrinker, "shrink", lambda self: self.consider_new_nodes(nodes_inline(2))
    )

    @run_to_nodes
    def nodes(data):
        data.draw_integer(0, 3)
        data.mark_interesting(interesting_origin())

    assert tuple(n.value for n in nodes) == (1,)


def test_node_deletion_can_delete_short_ranges():
    @shrinking_from([v for i in range(5) for _ in range(i + 1) for v in [i]])
    def shrinker(data: ConjectureData):
        while True:
            n = data.draw_integer(0, 2**16 - 1)
            for _ in range(n):
                if data.draw_integer(0, 2**16 - 1) != n:
                    data.mark_invalid()
            if n == 4:
                data.mark_interesting(interesting_origin())

    passes = [shrinker.node_program("X" * i) for i in range(1, 5)]
    shrinker.fixate_shrink_passes(passes)
    assert shrinker.choices == (4,) * 5


def test_dependent_block_pairs_is_up_to_shrinking_integers():
    # Unit test extracted from a failure in tests/nocover/test_integers.py
    distribution = Sampler([4.0, 8.0, 1.0, 1.0, 0.5])
    sizes = [8, 16, 32, 64, 128]

    @shrinking_from((3, True, 65538, 1))
    def shrinker(data: ConjectureData):
        size = sizes[distribution.sample(data)]
        result = data.draw_integer(0, 2**size - 1)
        sign = (-1) ** (result & 1)
        result = (result >> 1) * sign
        cap = data.draw_integer(0, 2**8 - 1)

        if result >= 32768 and cap == 1:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_individual_choices)])
    assert shrinker.choices == (1, True, 65536, 1)


def test_finding_a_minimal_balanced_binary_tree():
    # Tests iteration while the shape of the thing being iterated over can
    # change. In particular the current example can go from trivial to non
    # trivial.

    def tree(data):
        # Returns height of a binary tree and whether it is height balanced.
        data.start_span(label=0)
        if not data.draw_boolean():
            result = (1, True)
        else:
            h1, b1 = tree(data)
            h2, b2 = tree(data)
            result = (1 + max(h1, h2), b1 and b2 and abs(h1 - h2) <= 1)
        data.stop_span()
        return result

    # Starting from an unbalanced tree of depth six
    @shrinking_from((True,) * 5 + (False,) * 6)
    def shrinker(data: ConjectureData):
        _, b = tree(data)
        if not b:
            data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.choices == (True, False, True, False, True, False, False)


def test_node_programs_are_adaptive():
    @shrinking_from((False,) * 1000 + (True,))
    def shrinker(data: ConjectureData):
        while not data.draw_boolean():
            pass
        data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([shrinker.node_program("X")])

    assert len(shrinker.choices) == 1
    assert shrinker.calls <= 60


def test_zero_examples_with_variable_min_size():
    @shrinking_from((255,) * 100)
    def shrinker(data: ConjectureData):
        any_nonzero = False
        for i in range(1, 10):
            any_nonzero |= data.draw_integer(0, 2**i - 1) > 0
        if not any_nonzero:
            data.mark_invalid()
        data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.choices == (0,) * 8 + (1,)


def test_zero_contained_examples():
    @shrinking_from((1,) * 8)
    def shrinker(data: ConjectureData):
        for _ in range(4):
            data.start_span(1)
            if data.draw_integer(0, 2**8 - 1) == 0:
                data.mark_invalid()
            data.start_span(1)
            data.draw_integer(0, 2**8 - 1)
            data.stop_span()
            data.stop_span()
        data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.choices == (1, 0) * 4


def test_zig_zags_quickly():
    @shrinking_from((255,) * 4)
    def shrinker(data: ConjectureData):
        m = data.draw_integer(0, 2**16 - 1)
        n = data.draw_integer(0, 2**16 - 1)
        if m == 0 or n == 0:
            data.mark_invalid()
        if abs(m - n) <= 1:
            data.mark_interesting(interesting_origin(0))
        # Two different interesting origins for avoiding slipping in the
        # shrinker.
        if abs(m - n) <= 10:
            data.mark_interesting(interesting_origin(1))

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_individual_choices)])
    assert shrinker.engine.valid_test_cases <= 100
    assert shrinker.choices == (1, 1)


@pytest.mark.parametrize(
    "min_value, max_value, forced, shrink_towards, expected",
    [
        # this test disallows interesting values in radius 10 interval around shrink_towards
        # to avoid trivial shrinks messing with things, which is why the expected
        # values are ±10 from shrink_towards.
        (-100, 0, -100, 0, (-10, -10)),
        (-100, 0, -100, -35, (-25, -25)),
        (0, 100, 100, 0, (10, 10)),
        (0, 100, 100, 65, (75, 75)),
    ],
)
def test_zig_zags_quickly_with_shrink_towards(
    min_value, max_value, forced, shrink_towards, expected
):
    # we should be able to efficiently incorporate shrink_towards when dealing
    # with zig zags.

    @shrinking_from((forced,) * 2)
    def shrinker(data: ConjectureData):
        m = data.draw_integer(min_value, max_value, shrink_towards=shrink_towards)
        n = data.draw_integer(min_value, max_value, shrink_towards=shrink_towards)
        # avoid trivial counterexamples
        if abs(m - shrink_towards) < 10 or abs(n - shrink_towards) < 10:
            data.mark_invalid()
        if abs(m - n) <= 1:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_individual_choices)])
    assert shrinker.engine.valid_test_cases <= 40
    assert shrinker.choices == expected


def test_zero_irregular_examples():
    @shrinking_from((255,) * 6)
    def shrinker(data: ConjectureData):
        data.start_span(1)
        data.draw_integer(0, 2**8 - 1)
        data.draw_integer(0, 2**16 - 1)
        data.stop_span()
        data.start_span(1)
        interesting = (
            data.draw_integer(0, 2**8 - 1) > 0 and data.draw_integer(0, 2**16 - 1) > 0
        )
        data.stop_span()
        if interesting:
            data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.choices == (0,) * 2 + (1, 1)


def test_retain_end_of_buffer():
    @shrinking_from((1, 2, 3, 4, 5, 6, 0))
    def shrinker(data: ConjectureData):
        interesting = False
        while True:
            n = data.draw_integer(0, 2**8 - 1)
            if n == 6:
                interesting = True
            if n == 0:
                break
        if interesting:
            data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.choices == (6, 0)


def test_can_expand_zeroed_region():
    @shrinking_from((255,) * 5)
    def shrinker(data: ConjectureData):
        seen_non_zero = False
        for _ in range(5):
            if data.draw_integer(0, 2**8 - 1) == 0:
                if seen_non_zero:
                    data.mark_invalid()
            else:
                seen_non_zero = True
        data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.choices == (0,) * 5


def test_can_expand_deleted_region():
    @shrinking_from((1, 2, 3, 4, 0, 0))
    def shrinker(data: ConjectureData):
        def t():
            data.start_span(1)

            data.start_span(1)
            m = data.draw_integer(0, 2**8 - 1)
            data.stop_span()

            data.start_span(1)
            n = data.draw_integer(0, 2**8 - 1)
            data.stop_span()

            data.stop_span()
            return (m, n)

        v1 = t()
        if v1 == (1, 2):
            if t() != (3, 4):
                data.mark_invalid()
        if v1 == (0, 0) or t() == (0, 0):
            data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.choices == (0, 0)


@skipif_time_unpatched
def test_will_terminate_stalled_shrinks():
    # Suppress the time based slow shrinking check - we only want
    # the one that checks if we're in a stall where we've shrunk
    # as far as we're going to get.
    time.freeze()

    @shrinking_from((255,) * 100)
    def shrinker(data: ConjectureData):
        count = 0

        for _ in range(100):
            if data.draw_integer(0, 2**8 - 1) != 255:
                count += 1
                if count >= 10:
                    return
        data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.calls <= 1 + 2 * shrinker.max_stall


def test_will_let_fixate_shrink_passes_do_a_full_run_through():
    @shrinking_from(list(range(50)))
    def shrinker(data: ConjectureData):
        for i in range(50):
            if data.draw_integer(0, 2**8 - 1) != i:
                data.mark_invalid()
        data.mark_interesting(interesting_origin())

    shrinker.max_stall = 5
    passes = [shrinker.node_program("X" * i) for i in range(1, 11)]
    with pytest.raises(StopShrinking):
        shrinker.fixate_shrink_passes(passes)

    assert passes[-1].calls > 0


@pytest.mark.parametrize("n_gap", [0, 1, 2])
def test_can_simultaneously_lower_non_duplicated_nearby_integers(n_gap):
    @shrinking_from((1, 1) + (0,) * n_gap + (2,))
    def shrinker(data: ConjectureData):
        # Block off lowering the whole buffer
        if data.draw_integer(0, 2**1 - 1) == 0:
            data.mark_invalid()
        m = data.draw_integer(0, 2**8 - 1)
        for _ in range(n_gap):
            data.draw_integer(0, 2**8 - 1)
        n = data.draw_integer(0, 2**16 - 1)

        if n == m + 1:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.lower_integers_together)])
    assert shrinker.choices == (1, 0) + (0,) * n_gap + (1,)


@given(
    nodes(choice_types=["integer"], was_forced=False),
    nodes(choice_types=["integer"], was_forced=False),
    st.integers(0, 2),
)
@example(
    ChoiceNode(
        type="integer",
        value=1500,
        constraints=integer_constr(0, 2000, shrink_towards=1000),
        was_forced=False,
    ),
    ChoiceNode(
        type="integer",
        value=1501,
        constraints=integer_constr(0, 2000, shrink_towards=1000),
        was_forced=False,
    ),
    0,
)
@settings(suppress_health_check=[HealthCheck.filter_too_much])
def test_lower_integers_together(node1, node2, n_gap):
    assume(not node1.trivial)
    difference = node2.value - node1.value

    @shrinking_from((node1.value,) + (0,) * n_gap + (node2.value,))
    def shrinker(data: ConjectureData):
        v1 = data.draw_integer(**node1.constraints)
        for _ in range(n_gap):
            data.draw_integer(0, 0)
        v2 = data.draw_integer(**node2.constraints)
        if v2 - v1 == difference:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.lower_integers_together)])

    # node1 should move as close to its shrink_towards as node2's bounds allow,
    # with the difference preserved.
    expected = clamped_shrink_towards(node1.constraints)
    c2 = node2.constraints
    if c2["min_value"] is not None:
        expected = max(expected, c2["min_value"] - difference)
    if c2["max_value"] is not None:
        expected = min(expected, c2["max_value"] - difference)
    assert shrinker.choices[0] == expected
    assert shrinker.choices[-1] == expected + difference


def test_redistribute_with_forced_node_integer():
    @shrinking_from((15, 10))
    def shrinker(data: ConjectureData):
        n1 = data.draw_integer(0, 100)
        n2 = data.draw_integer(0, 100, forced=10)
        if n1 + n2 > 20:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.redistribute_numeric_pairs)])
    # redistribute_numeric_pairs shouldn't try modifying forced nodes while
    # shrinking. Since the second draw is forced, this isn't possible to shrink
    # with just this pass.
    assert shrinker.choices == (15, 10)


@pytest.mark.parametrize("n", [10, 50, 100, 200])
def test_can_quickly_shrink_to_trivial_collection(n):
    @shrinking_from([b"\x01" * n])
    def shrinker(data: ConjectureData):
        b = data.draw_bytes()
        if len(b) >= n:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_individual_choices)])
    assert shrinker.choices == (b"\x00" * n,)
    assert shrinker.calls < 10


def test_alternative_shrinking_will_lower_to_alternate_value():
    # We want to reject the first integer value we see when shrinking
    # this alternative, because it will be the result of transmuting the
    # bytes value, and we want to ensure that we can find other values
    # there when we detect the shape change.
    seen_int = None

    @shrinking_from((1, b"hello world"))
    def shrinker(data: ConjectureData):
        nonlocal seen_int
        i = data.draw_integer(min_value=0, max_value=1)
        if i == 1:
            if data.draw_bytes():
                data.mark_interesting(interesting_origin())
        else:
            n = data.draw_integer(0, 100)
            if n == 0:
                return
            if seen_int is None:
                seen_int = n
            elif n != seen_int:
                data.mark_interesting(interesting_origin())

    shrinker.initial_coarse_reduction()
    assert shrinker.choices[0] == 0


class BadShrinker(ShrinkerPass):
    """
    A shrinker that really doesn't do anything at all. This is mostly a covering
    test for the shrinker interface methods.
    """

    def run_step(self):
        return


def test_silly_shrinker_subclass():
    assert BadShrinker.shrink(10, lambda _: True) == 10


numeric_nodes = nodes(choice_types=["integer", "float"])


@given(numeric_nodes, numeric_nodes, st.integers() | st.floats(allow_nan=False))
@example(
    ChoiceNode(
        type="float",
        value=float(MAX_PRECISE_INTEGER - 1),
        constraints=float_constr(),
        was_forced=False,
    ),
    ChoiceNode(
        type="float",
        value=float(MAX_PRECISE_INTEGER - 1),
        constraints=float_constr(),
        was_forced=False,
    ),
    0,
)
@settings(suppress_health_check=[HealthCheck.filter_too_much])
def test_redistribute_numeric_pairs(node1, node2, stop):
    assume(node1.value + node2.value > stop)
    # don't test extreme shrink_towards values, which lead to this test flaking
    # from floating point errors
    assume(abs(node1.constraints.get("shrink_towards", 0)) <= 1e10)
    assume(abs(node2.constraints.get("shrink_towards", 0)) <= 1e10)
    # avoid exhausting the tree while generating, which causes @shrinking_from's
    # runner to raise
    assume(
        compute_max_children(node1.type, node1.constraints)
        + compute_max_children(node2.type, node2.constraints)
        > 2
    )

    @shrinking_from([node1.value, node2.value])
    def shrinker(data: ConjectureData):
        v1 = getattr(data, f"draw_{node1.type}")(**node1.constraints)
        v2 = getattr(data, f"draw_{node2.type}")(**node2.constraints)
        if v1 + v2 > stop:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.redistribute_numeric_pairs)])
    assert len(shrinker.choices) == 2

    shrink_towards = (
        node1.constraints["shrink_towards"] if node1.type == "integer" else 0
    )
    # we should always have brought the first choice closer to shrink_towards,
    # or left the choices the same. And the values should sum to where they started.
    assert abs(shrinker.choices[0] - shrink_towards) <= abs(
        node1.value - shrink_towards
    )
    assert (
        # pytest.approx for differences in floating-point summations
        pytest.approx(shrinker.choices[0] + shrinker.choices[1], rel=0.001)
        == node1.value + node2.value
    )


def test_redistribute_numeric_pairs_to_large_integer():
    # integers have no precision cliff at MAX_PRECISE_INTEGER, so redistributing
    # from a float node into an integer node should be able to push the integer
    # past it.
    @shrinking_from((10.0, MAX_PRECISE_INTEGER - 5))
    def shrinker(data: ConjectureData):
        v1 = data.draw_float()
        v2 = data.draw_integer()
        if v1 + v2 >= MAX_PRECISE_INTEGER:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.redistribute_numeric_pairs)])
    assert shrinker.choices == (0.0, MAX_PRECISE_INTEGER + 5)


@pytest.mark.parametrize(
    "node1_type, node2_type",
    [
        ("integer", "integer"),
        ("integer", "float"),
        ("float", "integer"),
        ("float", "float"),
    ],
)
@pytest.mark.parametrize(
    "near_overflow",
    [False, True],
    ids=["normal", "near_max_precise_integer"],
)
def test_redistribute_numeric_pairs_type_combinations(
    node1_type, node2_type, near_overflow
):
    """Test redistribute_numeric_pairs with each combination of node types,
    including cases where node2's value is near MAX_PRECISE_INTEGER to exercise
    the float precision guard."""
    if near_overflow:
        # Place values near MAX_PRECISE_INTEGER so that increasing node2
        # triggers the float precision guard (when node2 is a float).
        big = float(MAX_PRECISE_INTEGER - 1)
        if node1_type == "integer":
            v1 = int(MAX_PRECISE_INTEGER - 1)
        else:
            v1 = big
        if node2_type == "integer":
            v2 = int(MAX_PRECISE_INTEGER - 1)
        else:
            v2 = big
    else:
        v1 = 100 if node1_type == "integer" else 100.0
        v2 = 100 if node2_type == "integer" else 100.0

    if node1_type == "integer":
        c1 = integer_constr()
    else:
        c1 = float_constr()
    if node2_type == "integer":
        c2 = integer_constr()
    else:
        c2 = float_constr()

    @shrinking_from([v1, v2])
    def shrinker(data: ConjectureData):
        val1 = getattr(data, f"draw_{node1_type}")(**c1)
        val2 = getattr(data, f"draw_{node2_type}")(**c2)
        if val1 + val2 > 0:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.redistribute_numeric_pairs)])
    assert len(shrinker.choices) == 2

    shrink_towards = c1.get("shrink_towards", 0) if node1_type == "integer" else 0
    # node1 should move towards shrink_towards (or stay the same)
    assert abs(shrinker.choices[0] - shrink_towards) <= abs(v1 - shrink_towards)
    # sum should be preserved (with float tolerance)
    assert (
        pytest.approx(shrinker.choices[0] + shrinker.choices[1], rel=0.001) == v1 + v2
    )


@pytest.mark.parametrize("gap", [0, 1, 3, 10])
def test_minimize_duplicated_elements_across_choices(gap):
    # the draws from `gap` are irrelevant and only test that we can still shrink
    # duplicated characters from different choices when they are far apart.
    @shrinking_from(["a5b", *([0] * gap), "5c5"])
    def shrinker(data: ConjectureData):
        s1 = data.draw(st.text())

        for _ in range(gap):
            data.draw(st.integers())

        s2 = data.draw(st.text())
        if len(s1) == len(s2) == 3 and s1[1] == s2[0] == s2[2]:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_duplicated_choices)])
    assert shrinker.choices == ("a0b", *([0] * gap), "0c0")


def test_duplicated_elements_are_not_grouped_with_integers():
    @shrinking_from([5, b"\x05\x05"])
    def shrinker(data: ConjectureData):
        n = data.draw_integer(0, 10)
        b = data.draw_bytes(2, 2)
        if n == 5 and b[0] == b[1] > 0:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_duplicated_choices)])
    assert shrinker.choices == (5, b"\x01\x01")


@pytest.mark.parametrize("kind", ["string", "bytes"])
def test_node_programs_delete_elements(kind):
    initial = "abcdefghijklm" * 20
    target = "h" if kind == "string" else b"h"

    @shrinking_from([initial if kind == "string" else initial.encode()])
    def shrinker(data: ConjectureData):
        if kind == "string":
            value = data.draw_string(IntervalSet.from_string("abcdefghijklm"))
        else:
            value = data.draw_bytes()
        if target in value:
            data.mark_interesting(interesting_origin())

    passes = [shrinker.node_program("X" * i) for i in (3, 2, 1)]
    shrinker.fixate_shrink_passes(passes)
    assert shrinker.choices == (target,)


def test_node_programs_are_adaptive_for_elements():
    @shrinking_from(["a" * 1000 + "b"])
    def shrinker(data: ConjectureData):
        if "b" in data.draw_string(IntervalSet.from_string("ab")):
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([shrinker.node_program("X")])

    assert shrinker.choices == ("b",)
    assert shrinker.calls <= 60


def test_node_programs_do_not_delete_elements_below_min_size():
    @shrinking_from(["abc"])
    def shrinker(data: ConjectureData):
        data.draw_string(IntervalSet.from_string("abc"), min_size=3)
        data.mark_interesting(interesting_origin())

    passes = [shrinker.node_program("X" * i) for i in (2, 1)]
    shrinker.fixate_shrink_passes(passes)
    assert shrinker.choices == ("abc",)
    assert shrinker.calls == 1


def test_node_programs_delete_nodes_along_with_their_elements():
    @shrinking_from([True, "abc", True, "abc", False])
    def shrinker(data: ConjectureData):
        values = []
        while data.draw_boolean():
            values.append(data.draw_string(IntervalSet.from_string("abc"), min_size=3))
        if values:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([shrinker.node_program("XX")])
    assert shrinker.choices == (True, "abc", False)


def test_minimize_individual_choices_minimizes_elements():
    @shrinking_from(["wxyz", b"wxyz"])
    def shrinker(data: ConjectureData):
        s = data.draw_string(IntervalSet.from_string("abcdefghijklmnopqrstuvwxyz"))
        b = data.draw_bytes()
        if len(s) == len(b) == 4 and s[1] >= "c" and b[2] >= 5:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_individual_choices)])
    assert shrinker.choices == ("acaa", b"\x00\x00\x05\x00")


def test_try_trivial_spans_is_adaptive():
    @shrinking_from([5] * 1000)
    def shrinker(data: ConjectureData):
        values = []
        for _ in range(1000):
            data.start_span(SOME_LABEL)
            values.append(data.draw_integer(0, 10))
            data.stop_span()
        if values[0] == 5:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.try_trivial_spans)])
    assert shrinker.choices == (5, *[0] * 999)
    assert shrinker.calls <= 30


@pytest.mark.parametrize("initial", ["z" * 1000, b"z" * 1000], ids=["string", "bytes"])
def test_try_trivial_elements_is_adaptive(initial):
    @shrinking_from([initial])
    def shrinker(data: ConjectureData):
        if isinstance(initial, str):
            value = data.draw_string(IntervalSet.from_string("0z"))
        else:
            value = data.draw_bytes()
        if len(value) == 1000 and value[0] == initial[0]:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.try_trivial_elements)])
    expected = "z" + "0" * 999 if isinstance(initial, str) else b"z" + bytes(999)
    assert shrinker.choices == (expected,)
    assert shrinker.calls <= 30


def test_normalize_unicode_chars_is_adaptive():
    @shrinking_from(["\xe9" * 1000])
    def shrinker(data: ConjectureData):
        value = data.draw_string(IntervalSet.from_string("e\xe9"))
        if len(value) == 1000 and value[0] == "\xe9":
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.normalize_unicode_chars)])
    assert shrinker.choices == ("\xe9" + "e" * 999,)
    assert shrinker.calls <= 30


def test_minimize_individual_choices_tries_simplest_collection():
    @shrinking_from(["wxyz"])
    def shrinker(data: ConjectureData):
        data.draw_string(IntervalSet.from_string("wxyz"))
        data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_individual_choices)])
    assert shrinker.choices == ("",)
    assert shrinker.calls == 2


@pytest.mark.parametrize(
    "initial, expected", [("xyz", "0"), (b"xyz", b"\x00")], ids=["string", "bytes"]
)
def test_minimize_duplicated_collections(initial, expected):
    @shrinking_from([initial, initial])
    def shrinker(data: ConjectureData):
        draw = data.draw_string if isinstance(initial, str) else data.draw_bytes
        args = (IntervalSet.from_string("0xyz"),) if isinstance(initial, str) else ()
        v1 = draw(*args)
        v2 = draw(*args)
        if v1 == v2 and v1:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.minimize_duplicated_choices)])
    assert shrinker.choices == (expected, expected)


def test_redistribute_numeric_pairs_between_elements():
    @shrinking_from([b"\x05\x06\x07"])
    def shrinker(data: ConjectureData):
        b = data.draw_bytes()
        if len(b) == 3 and sum(b) == 18:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.redistribute_numeric_pairs)])
    assert shrinker.choices == (b"\x00\x00\x12",)


def test_lower_integers_together_with_elements():
    @shrinking_from([7, "h", b"\x05\x06"])
    def shrinker(data: ConjectureData):
        n = data.draw_integer(0, 100)
        s = data.draw_string(IntervalSet.from_string("abcdefghijklmnopqrstuvwxyz"))
        b = data.draw_bytes()
        if len(s) == 1 and ord(s) - ord("a") == n and len(b) == 2 and b[1] == b[0] + 1:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.lower_integers_together)])
    assert shrinker.choices == (0, "a", b"\x00\x01")


@pytest.mark.parametrize(
    "initial, expected", [("dcba", "abcd"), (b"\x04\x03\x02\x01", b"\x01\x02\x03\x04")]
)
def test_reorder_elements(initial, expected):
    @shrinking_from([initial])
    def shrinker(data: ConjectureData):
        if isinstance(initial, str):
            value = data.draw_string(IntervalSet.from_string("abcd"))
        else:
            value = data.draw_bytes()
        if sorted(value) == sorted(initial):
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.reorder_elements)])
    assert shrinker.choices == (expected,)


def test_does_not_shrink_elements_of_forced_nodes():
    @shrinking_from(["abc", b"abc"])
    def shrinker(data: ConjectureData):
        data.draw_string(IntervalSet.from_string("abc"), forced="abc")
        data.draw_bytes(forced=b"abc")
        data.mark_interesting(interesting_origin())

    assert shrinker.expanded_nodes is shrinker.nodes
    shrinker.shrink()
    assert shrinker.calls == 1


@given(st.lists(nodes()))
def test_collapse_nodes_inverts_expand_node(nodes):
    expanded = [n for node in nodes for n in expand_node(node)]
    collapsed = collapse_nodes(expanded)
    assert len(collapsed) == len(nodes)
    assert all(n1 is n2 for n1, n2 in zip(collapsed, nodes, strict=True))

    # and we get an equal node if we have to rebuild it from its elements
    copied = [n.copy() if isinstance(n, ElementNode) else n for n in expanded]
    assert collapse_nodes(copied) == nodes
    reset = [
        n.copy(with_value=n.value) if isinstance(n, ElementNode) else n
        for n in expanded
    ]
    assert collapse_nodes(reset) == nodes


def test_collapse_nodes_drops_elements_without_their_parent():
    integer, string, bytestring = nodes_inline(1, "abc", b"abc")
    expanded = [n for node in (integer, string, bytestring) for n in expand_node(node)]
    assert [type(n) for n in expanded] == [
        ChoiceNode,
        *[ElementNode] * 3,
        ChoiceNode,
        *[ElementNode] * 3,
        ChoiceNode,
    ]
    # deleting the string leaves its elements behind, and they do not become
    # part of the bytestring.
    assert collapse_nodes(expanded[:4] + expanded[5:]) == [integer, bytestring]
    assert collapse_nodes(expanded[:-1]) == [integer, string]


def test_collapse_nodes_rejects_invalid_elements():
    for node in nodes_inline("abc", b"abc"):
        *elements, node = expand_node(node)
        for value in (-1, elements[0].constraints["max_value"] + 1):
            assert collapse_nodes([elements[0].copy(with_value=value), node]) is None


def test_shrinking_one_of_with_same_shape():
    # This is a covering test for our one_of shrinking logic for the case when
    # the choice sequence *doesn't* change shape in the newly chosen one_of branch.
    @shrinking_from([1, 0])
    def shrinker(data: ConjectureData):
        n = data.draw_integer(0, 1)
        data.draw_integer()
        if n == 1:
            data.mark_interesting(interesting_origin())

    shrinker.initial_coarse_reduction()
    assert shrinker.choices == (1, 0)


@pytest.mark.parametrize("invert", [False, True])  # cover the negative case
@pytest.mark.parametrize(
    "min_value, max_value", [(None, None), (None, 15), (-15, None), (-15, 15)]
)
@pytest.mark.parametrize(
    "shrink_towards, start",
    [
        # straddles shrink_towards
        (5, (2, 10)),
        # both below shrink_towards
        (5, (2, 4)),
        # both above shrink_towards
        (5, (8, 10)),
        # exactly shrink_towards
        (5, (5, 5)),
    ],
)
def test_redistribute_numeric_pairs_shrink_towards_explicit_integer(
    min_value, max_value, shrink_towards, start, invert
):
    if invert:
        shrink_towards = -shrink_towards
        start = (-start[1], -start[0])

    # redistributing should redistribute towards shrink_towards, not 0
    target = start[0] + start[1]

    @shrinking_from(start)
    def shrinker(data: ConjectureData):
        v1 = data.draw_integer(
            shrink_towards=shrink_towards, min_value=min_value, max_value=max_value
        )
        v2 = data.draw_integer(
            shrink_towards=shrink_towards, min_value=min_value, max_value=max_value
        )
        if v1 + v2 == target:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.redistribute_numeric_pairs)])
    assert shrinker.choices == (shrink_towards, target - shrink_towards)


@pytest.mark.parametrize("invert", [False, True])
@pytest.mark.parametrize(
    "start",
    [
        (2.0, 10.0),
        (2.0, 4.0),
        (8.0, 10.0),
        (5.0, 5.0),
    ],
)
def test_redistribute_numeric_pairs_shrink_towards_explicit_float(start, invert):
    if invert:
        start = (-start[1], -start[0])

    target = start[0] + start[1]

    @shrinking_from(start)
    def shrinker(data: ConjectureData):
        v1 = data.draw_float()
        v2 = data.draw_float()
        if v1 + v2 == target:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.redistribute_numeric_pairs)])
    assert shrinker.choices == (0, target)


@pytest.mark.parametrize(
    "shrink_towards, start",
    [
        (5, (2, 10.0)),
        (5, (2, 4.0)),
        (5, (8, 10.0)),
        (5, (5, 5.0)),
    ],
)
def test_redistribute_numeric_pairs_shrink_towards_explicit_combined(
    shrink_towards, start
):
    # test case for one integer and one float draw. No `invert` parametrization
    # because it moderately complicates things
    target = start[0] + start[1]

    @shrinking_from(start)
    def shrinker(data: ConjectureData):
        v1 = data.draw_integer(shrink_towards=shrink_towards)
        v2 = data.draw_float()
        if v1 + v2 == target:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.redistribute_numeric_pairs)])
    assert shrinker.choices == (shrink_towards, target - shrink_towards)


@given(st.data(), st.integers(), st.integers())
def test_redistribute_numeric_pairs_shrink_towards_integer(
    data, target, shrink_towards
):
    start = data.draw(st.integers(max_value=target))
    end = target - start

    @shrinking_from([start, end])
    def shrinker(data: ConjectureData):
        v1 = data.draw_integer(shrink_towards=shrink_towards)
        v2 = data.draw_integer(shrink_towards=shrink_towards)
        if v1 + v2 == target:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.redistribute_numeric_pairs)])
    assert shrinker.choices == (shrink_towards, target - shrink_towards)


@pytest.mark.parametrize(
    "start, expected",
    [
        # NFKD decomposition + drop combining: latin letters with diacritics.
        ("À", "A"),
        ("é", "e"),
        ("Ñ", "N"),
        # Compatibility decomposition: superscripts, mathematical alphabets,
        # circled forms, fullwidth.
        ("²", "2"),
        ("𝕿", "T"),
        ("Ⓐ", "A"),
        ("Ｂ", "B"),
        # Ligatures decompose to their first base char under NFKD.
        ("ﬁ", "f"),
        # Case mapping that produces multiple chars: ``ß.casefold() == "ss"``,
        # and we accept any of the individual characters of the case-mapped
        # form as a single-char replacement.
        ("ß", "s"),
        # Case mapping: uppercase has a smaller shrink-order index than
        # lowercase, so we can swap a→A.
        ("a", "A"),
        # Multi-character: the pass operates one character at a time, so a
        # mixed string should reduce each accented char independently.
        ("Àé", "Ae"),
    ],
)
def test_normalize_unicode_chars_pass(start, expected):
    @shrinking_from([start])
    def shrinker(data: ConjectureData):
        s = data.draw(st.text(min_size=1))
        # Accept any string where each character is either the original or the
        # natural-simpler replacement at that position. The pass replaces
        # characters one at a time, so it must be able to reach `expected` via
        # a sequence of single-character substitutions.
        if len(s) == len(start) and all(
            c in (sc, ec) for c, sc, ec in zip(s, start, expected, strict=True)
        ):
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.normalize_unicode_chars)])
    assert shrinker.choices == (expected,)


def test_normalize_unicode_chars_respects_intervals():
    # When the strategy's allowed alphabet excludes the simpler ascii form,
    # the pass must not produce out-of-alphabet replacements. A range that
    # contains 'À' but not 'A' should leave 'À' alone.
    alphabet = st.characters(min_codepoint=0xC0, max_codepoint=0xFF)

    @shrinking_from(["À"])
    def shrinker(data: ConjectureData):
        data.draw(st.text(min_size=1, alphabet=alphabet))
        data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.normalize_unicode_chars)])
    assert shrinker.choices == ("À",)


def test_discards_string_outside_its_intervals():
    intervals = IntervalSet.from_string("ab")

    @shrinking_from(["b"])
    def shrinker(data: ConjectureData):
        data.draw_string(intervals, min_size=1)
        data.mark_interesting(interesting_origin())

    invalid = shrinker.nodes[0].copy(with_value="z")
    assert shrinker.cached_test_function([invalid]) == (False, None)


def test_normalize_unicode_chars_skips_when_no_simplification():
    # Plain ascii 'A' has no natural simplification (it is already a base
    # uppercase letter), so the pass should leave it untouched.
    @shrinking_from(["A"])
    def shrinker(data: ConjectureData):
        data.draw(st.text(min_size=1))
        data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes([ShrinkPass(shrinker.normalize_unicode_chars)])
    assert shrinker.choices == ("A",)


def test_widening_replaces_branch_choices_with_wide_encoding():
    # Starting from the sampled_from branch (selector=1) with index 1, the
    # widening pass alone rewrites the sequence to the integers() branch
    # (selector=0) carrying the recorded value - and nothing else.
    strategy = st.integers() | st.sampled_from([4991, 4999])

    @shrinking_from((1, 1))
    def shrinker(data: ConjectureData):
        value = data.draw(strategy)
        if 4990 <= value <= 5010:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes(
        [ShrinkPass(shrinker.widen_to_span_with_recorded_value)]
    )
    assert shrinker.choices == (0, 4999)


def test_widening_replaces_multi_choice_span_with_wide_encoding():
    # The specific branch spends three choices building its string; widening
    # re-encodes the whole span as one text() draw of the same value.
    compound = st.builds(
        lambda a, b: a + b, st.sampled_from("xy"), st.sampled_from(["zzy", "zzy"])
    )
    strategy = st.text() | compound

    @shrinking_from((1, 0, 0))
    def shrinker(data: ConjectureData):
        # builds() requires a build context
        with BuildContext(data, wrapped_test=lambda: None):
            value = data.draw(strategy)
        if "zz" in value:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes(
        [ShrinkPass(shrinker.widen_to_span_with_recorded_value)]
    )
    assert shrinker.choices == (0, "xzzy")


def test_full_shrink_widens_and_then_minimizes():
    # End-to-end at the choice level: from the specific branch all the way to
    # the minimal value of the wide branch.
    strategy = st.integers() | st.sampled_from([4991, 4999])

    @shrinking_from((1, 1))
    def shrinker(data: ConjectureData):
        value = data.draw(strategy)
        if 4990 <= value <= 5010:
            data.mark_interesting(interesting_origin())

    shrinker.shrink()
    assert shrinker.choices == (0, 4990)


def test_widening_targets_the_simplest_viable_alternative():
    # booleans() cannot invert an integer, so widening settles on the
    # integers() branch rather than giving up after the first alternative.
    strategy = st.booleans() | st.integers() | st.sampled_from([4991, 4999])

    @shrinking_from((2, 1))
    def shrinker(data: ConjectureData):
        value = data.draw(strategy)
        if 4990 <= value <= 5010:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes(
        [ShrinkPass(shrinker.widen_to_span_with_recorded_value)]
    )
    assert shrinker.choices == (1, 4999)


def test_widening_keeps_improving_on_the_best_alternative():
    # The first viable alternative (a verbose two-choice encoding) is
    # accepted, then replaced by the strictly simpler one-choice text()
    # encoding: we try every simpler alternative, not just the first success.
    intervals = unwrap_strategies(st.characters()).intervals

    class VerboseText(st.SearchStrategy):
        def do_draw(self, data):
            value = data.draw_string(intervals, min_size=0)
            data.draw_integer(0, 1)
            return value

        def _invert(self, value):
            if not isinstance(value, str):
                return Impossible(f"{value!r} is not a string")
            return (value, 0)

    compound = st.builds(
        lambda a, b: a + b, st.sampled_from("xy"), st.sampled_from(["zzy", "zzy"])
    )
    strategy = VerboseText() | st.text() | compound

    @shrinking_from((2, 0, 0))
    def shrinker(data: ConjectureData):
        with BuildContext(data, wrapped_test=lambda: None):
            value = data.draw(strategy)
        if "zz" in value:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes(
        [ShrinkPass(shrinker.widen_to_span_with_recorded_value)]
    )
    assert shrinker.choices == (1, "xzzy")


def test_widening_does_not_apply_to_just():
    # A just() branch has no choices to re-encode; the widening pass must
    # leave the sequence alone (re-encoding would make it longer).
    strategy = st.text() | st.just("dragonfruit")

    @shrinking_from((1,))
    def shrinker(data: ConjectureData):
        value = data.draw(strategy)
        if "dragon" in value:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes(
        [ShrinkPass(shrinker.widen_to_span_with_recorded_value)]
    )
    assert shrinker.choices == (1,)


def test_widening_re_encodes_a_multipart_span():
    # The specific branch encodes its date in four choices via sampled parts;
    # widening re-encodes the whole span - selector included - as the dates()
    # branch's equal-length (year, month, day) form, which can then shrink.
    specific = st.builds(
        dt.date,
        st.sampled_from([2021, 2022]),
        st.sampled_from([6, 7]),
        st.sampled_from([15, 20]),
    )
    strategy = st.dates() | specific

    @shrinking_from((1, 0, 0, 0))
    def shrinker(data: ConjectureData):
        # builds() requires a build context
        with BuildContext(data, wrapped_test=lambda: None):
            value = data.draw(strategy)
        if dt.date(2021, 6, 10) <= value <= dt.date(2021, 7, 1):
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes(
        [ShrinkPass(shrinker.widen_to_span_with_recorded_value)]
    )
    assert shrinker.choices == (0, 2021, 6, 15)


def test_widening_does_not_accept_longer_encodings():
    # datetimes() would re-encode the value in nine choices, strictly longer
    # than the sampled branch's two - and the shrinker never accepts a longer
    # choice sequence, so the specific branch is kept.
    values = [dt.datetime(2021, 6, 15, 4), dt.datetime(2021, 6, 20, 12)]
    strategy = st.datetimes() | st.sampled_from(values)

    @shrinking_from((1, 1))
    def shrinker(data: ConjectureData):
        value = data.draw(strategy)
        if dt.datetime(2021, 6, 10) <= value <= dt.datetime(2021, 7, 1):
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes(
        [ShrinkPass(shrinker.widen_to_span_with_recorded_value)]
    )
    assert shrinker.choices == (1, 1)


@dataclasses.dataclass
class Point:
    x: int


def test_widening_a_weakly_recorded_object():
    # Class instances are recorded via weakref; sampled_from keeps its
    # elements alive, so the recorded value is still there to widen from.
    strategy = st.builds(Point, st.integers()) | st.sampled_from(
        [Point(4991), Point(4999)]
    )

    @shrinking_from((1, 0))
    def shrinker(data: ConjectureData):
        with BuildContext(data, wrapped_test=lambda: None):
            value = data.draw(strategy)
        if 4990 <= value.x <= 5010:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes(
        [ShrinkPass(shrinker.widen_to_span_with_recorded_value)]
    )
    assert shrinker.choices == (0, 4991)


@pytest.mark.skipif(PYPY, reason="requires refcounting for prompt collection")
def test_ephemeral_objects_are_not_widened():
    # A weakly-recorded object built fresh each draw is collected as soon as
    # the generating run finishes, so there is no recorded value to widen.
    strategy = st.builds(Point, st.integers()) | st.builds(
        Point, st.sampled_from([4991, 4999])
    )

    @shrinking_from((1, 0))
    def shrinker(data: ConjectureData):
        with BuildContext(data, wrapped_test=lambda: None):
            value = data.draw(strategy)
        if 4990 <= value.x <= 5010:
            data.mark_interesting(interesting_origin())

    shrinker.fixate_shrink_passes(
        [ShrinkPass(shrinker.widen_to_span_with_recorded_value)]
    )
    assert shrinker.choices == (1, 0)


@given(st.lists(nodes(), max_size=4), st.data())
def test_sort_key_lt_matches_sort_key(a, data):
    shared = st.sampled_from(a) if a else st.nothing()
    b = data.draw(st.lists(nodes() | shared, max_size=4))
    assert sort_key_lt(a, b) == (sort_key(a) < sort_key(b))
    assert not sort_key_lt(a, list(a))


def test_try_lower_node_as_alternative_handles_shorter_attempt_spans():
    # Regression test for https://github.com/HypothesisWorks/hypothesis/issues/4977:
    # When ParetoOptimiser shrinks a target, try_lower_node_as_alternative
    # iterates over span indices computed on the initial shrink target and
    # indexes them into a re-randomised attempt whose span list may be shorter.
    extra_spans = True

    def test_function(data: ConjectureData):
        nonlocal extra_spans
        if extra_spans:
            for _ in range(10):
                data.start_span(label=SOME_LABEL)
                data.stop_span()
            extra_spans = False
        data.start_span(label=SOME_LABEL + 1)
        branch = data.draw_integer(0, 2)
        if branch == 2:
            data.draw_integer(0, 100)
            data.draw_integer(0, 100)
            data.target_observations["t"] = 2.0
        elif branch == 1:
            data.draw_integer(0, 100)
            data.target_observations["t"] = 1.0
        else:
            data.draw(st.text())
            data.target_observations["t"] = 0.0
        data.stop_span()

    runner = ConjectureRunner(
        test_function,
        settings=settings(
            max_examples=50,
            database=InMemoryExampleDatabase(),
            suppress_health_check=list(HealthCheck),
        ),
        database_key=b"test_4977",
        random=Random(0),
    )
    runner.cached_test_function([2, 50, 50])
    runner.pareto_optimise()
    assert len(runner.pareto_front) >= 1


def test_try_lower_node_as_alternative_skips_misaligned_attempt_spans():
    # If the re-randomised attempt opens fewer spans before i and more after i,
    # an index j from initial.spans_starting_at[i] may still be in bounds on
    # random_attempt.spans while referring to a span starting after i.
    extra_spans = True

    def test_function(data: ConjectureData):
        nonlocal extra_spans
        if extra_spans:
            for _ in range(4):
                data.start_span(label=SOME_LABEL)
                data.stop_span()
            extra_spans = False
        data.start_span(label=SOME_LABEL + 1)
        branch = data.draw_integer(0, 2)
        if branch == 2:
            data.draw_integer(0, 100)
            data.draw_integer(0, 100)
        elif branch == 1:
            data.draw_integer(0, 100)
            for _ in range(6):
                data.start_span(label=SOME_LABEL + 2)
                data.stop_span()
        else:
            data.draw(st.text())
            for _ in range(6):
                data.start_span(label=SOME_LABEL + 2)
                data.stop_span()
        data.stop_span()

    runner = ConjectureRunner(
        test_function,
        settings=settings(max_examples=50, database=None),
        random=Random(0),
    )
    initial = runner.cached_test_function([2, 50, 50])
    shrinker = runner.new_shrinker(
        initial, predicate=lambda d: d.status >= Status.VALID and d.choices[0] == 2
    )
    shrinker.reduce_each_alternative()
    assert shrinker.choices[0] == 2


def test_try_lower_node_as_alternative_returns_when_random_attempt_shrinks():
    # When random_attempt itself improves self.shrink_target via
    # incorporate_test_data, try_lower_node_as_alternative should return True
    # immediately without indexing into random_attempt.spans using stale spans.
    def test_function(data: ConjectureData):
        branch = data.draw_integer(0, 1)
        if branch == 1:
            data.draw_integer(0, 100)
            data.draw_integer(0, 100)
            data.mark_interesting(interesting_origin())
        else:
            val = data.draw_integer(0, 10)
            if val != 5:
                data.mark_interesting(interesting_origin())

    runner = ConjectureRunner(
        test_function,
        settings=settings(max_examples=50, database=None),
        random=Random(0),
    )
    # Replacing branch 1 -> 0 with the existing suffix keeps val=5 (not
    # interesting), so consider_new_nodes fails and the random_attempt loop
    # runs. A random draw with val != 5 is shorter and immediately improves
    # self.shrink_target inside incorporate_test_data.
    initial = runner.cached_test_function([1, 5, 50])
    shrinker = runner.new_shrinker(
        initial, predicate=lambda d: d.status == Status.INTERESTING
    )
    assert shrinker.try_lower_node_as_alternative(0, 0)
    assert shrinker.choices[0] == 0
