# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import math
from random import Random

import pytest

from hypothesis import given, strategies as st
from hypothesis.control import BuildContext
from hypothesis.internal.conjecture.choice import (
    Hole,
    choice_equal,
    choice_permitted,
)
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.internal.conjecture.mutators import (
    duplicate_span,
    edit_sequence,
    edit_string,
    nudge_choices,
    randomize_span,
    replace_span,
)
from hypothesis.internal.intervalsets import IntervalSet

from tests.conjecture.common import nodes, nodes_inline


def run(strategy, choices):
    """Draw from the strategy with these choices, and any others at random."""
    data = ConjectureData(prefix=choices, random=Random(0))
    with BuildContext(data, wrapped_test=lambda: None):
        value = data.draw(strategy)
    data.freeze()
    return value, data


def draw_at_random(strategy, random, *, prefix=()):
    data = ConjectureData(random=random, prefix=prefix)
    with BuildContext(data, wrapped_test=lambda: None):
        data.draw(strategy)
    data.freeze()
    return data


def mutants(edit, strategy, choices, *args):
    """Every value that this edit makes of the one from ``choices``."""
    _, data = run(strategy, choices)
    assert data.choices == choices
    results = []
    for seed in range(300):
        mutant = edit(data.choices, data.spans, *args, Random(seed))
        # leaving aside those with something to draw afresh, which could be anything
        if mutant is not None and not any(isinstance(c, Hole) for c in mutant):
            results.append(run(strategy, mutant)[0])
    return results


LISTS = st.lists(st.integers(0, 9))


ONE_TWO_THREE = (True, 1, True, 2, True, 3, False)


def test_edit_sequence_deletes_repeats_and_moves_list_elements():
    results = mutants(edit_sequence, LISTS, ONE_TWO_THREE)
    # deleted
    assert [1, 3] in results
    assert [] in results
    # repeated
    assert [1, 2, 2, 3] in results
    assert [1, 2, 3, 1, 2, 3] in results
    # moved
    assert [2, 1, 3] in results
    assert [3, 1, 2] in results
    # it only rearranges the elements, and never misreads what follows
    assert all(set(result) <= {1, 2, 3} for result in results)


def test_edit_sequence_handles_a_single_item():
    results = mutants(edit_sequence, LISTS, (True, 5, False))
    assert {tuple(result) for result in results} == {(), (5, 5)}


@pytest.mark.parametrize(
    "strategy, choices", [(st.integers(), (1,)), (LISTS, (False,))]
)
def test_edit_sequence_needs_a_sequence(strategy, choices):
    assert mutants(edit_sequence, strategy, choices) == []


def test_edit_sequence_edits_nested_sequences():
    choices = (True, True, 1, True, 2, False, True, True, 3, False, False)
    results = mutants(edit_sequence, st.lists(LISTS), choices)
    assert [[3], [1, 2]] in results
    assert [[2], [3]] in results
    assert [[1, 2], [3, 3]] in results


def holes(strategy, choices, edit):
    """The mutants of ``choices`` which have holes, with the label of each hole
    replaced by the span of choices which it stands for."""
    _, data = run(strategy, choices)
    results = set()
    for seed in range(300):
        mutant = edit(data.choices, data.spans, Random(seed))
        if mutant is not None and any(isinstance(c, Hole) for c in mutant):
            results.add(tuple("?" if isinstance(c, Hole) else c for c in mutant))
    return results


def test_edit_sequence_inserts_items_to_draw_afresh():
    results = holes(LISTS, ONE_TWO_THREE, edit_sequence)
    # an item keeps its choice to continue the list, and loses its element
    assert results == {
        (True, "?", True, 1, True, 2, True, 3, False),
        (True, 1, True, "?", True, 2, True, 3, False),
        (True, 1, True, 2, True, "?", True, 3, False),
        (True, 1, True, 2, True, 3, True, "?", False),
    }


def test_inserted_items_are_drawn_afresh():
    _, data = run(LISTS, ONE_TWO_THREE)
    inserted = set()
    for seed in range(300):
        mutant = edit_sequence(data.choices, data.spans, Random(seed))
        if any(isinstance(c, Hole) for c in mutant):
            at = next(i for i, c in enumerate(mutant) if isinstance(c, Hole)) // 2
            replayed = draw_at_random(LISTS, Random(seed), prefix=mutant)
            ls = [n.value for n in replayed.nodes if n.type == "integer"]
            assert replayed.misaligned_at is None
            assert ls[:at] + ls[at + 1 :] == [1, 2, 3]
            inserted.add(ls[at])
    assert len(inserted) > 5


@pytest.mark.parametrize(
    "strategy, choices",
    [
        (st.tuples(st.integers(), st.integers()), (1, 2)),
        (st.tuples(st.booleans(), st.booleans()), (True, True)),
        # each starts with a boolean as an item of a list does, but is a draw
        (st.tuples(st.booleans(), st.booleans(), st.booleans()), (True, True, False)),
        (st.tuples(st.integers(), st.none(), st.none(), st.none()), (1,)),
    ],
)
def test_edit_sequence_leaves_other_spans_with_one_label_alone(strategy, choices):
    assert mutants(edit_sequence, strategy, choices) == []
    assert holes(strategy, choices, edit_sequence) == set()


def test_edit_sequence_needs_all_but_the_last_span_to_continue():
    data = ConjectureData(prefix=(True, False, True, False), random=Random(0))
    for _ in range(4):
        data.start_span(1)
        data.draw_boolean()
        data.stop_span()
    data.freeze()
    assert edit_sequence(data.choices, data.spans, Random(0)) is None


def test_edit_sequence_edits_lists_and_not_the_tuple_of_them():
    strategy = st.tuples(LISTS, LISTS)
    results = mutants(edit_sequence, strategy, (True, 1, False, False))
    assert set(map(repr, results)) == {"([], [])", "([1, 1], [])"}


def test_randomize_span_redraws_one_of_several_arguments():
    strategy = st.tuples(st.integers(), st.integers())
    assert holes(strategy, (1, 2), randomize_span) == {("?", 2), (1, "?")}


def test_inserted_items_have_a_hole_for_each_span_within_them():
    strategy = st.lists(st.tuples(st.integers(0, 9), st.just(None), st.booleans()))
    results = holes(strategy, (True, 1, True, False), edit_sequence)
    # the tuple is one span, so one hole
    assert results == {
        (True, "?", True, 1, True, False),
        (True, 1, True, True, "?", False),
    }


def test_inserted_items_have_no_hole_for_a_span_without_choices():
    strategy = st.lists(st.just(0), max_size=5)
    assert holes(strategy, (True, False), edit_sequence) == set()
    assert [0, 0] in mutants(edit_sequence, strategy, (True, False))


def test_randomize_span_leaves_a_hole_with_the_label_of_the_span():
    strategy = st.tuples(LISTS, st.text("ab"))
    choices = (True, 1, True, 2, False, "ab")
    _, data = run(strategy, choices)
    assert holes(strategy, choices, randomize_span) == {
        ("?", "ab"),  # the list
        (True, "?", True, 2, False, "ab"),  # an element
        (True, 1, True, "?", False, "ab"),
        (True, 1, True, 2, False, "?"),  # the text
    }
    labels = {span.label for span in data.spans}
    for seed in range(20):
        mutant = randomize_span(data.choices, data.spans, Random(seed))
        assert {c.label for c in mutant if isinstance(c, Hole)} <= labels


@pytest.mark.parametrize(
    "strategy, choices", [(st.just(1), ()), (st.integers(), (1,)), (LISTS, (False,))]
)
def test_randomize_span_needs_a_span_with_only_some_of_the_choices(strategy, choices):
    _, data = run(strategy, choices)
    assert randomize_span(data.choices, data.spans, Random(0)) is None


def test_randomize_span_only_makes_holes_for_the_draws_of_strategies():
    data = ConjectureData(prefix=(1, 2, 3), random=Random(0))
    with BuildContext(data, wrapped_test=lambda: None):
        # a span which some strategy might use to mark part of what it does
        data.start_span(1)
        data.draw_integer(0, 9)
        data.stop_span()
        data.draw(st.integers(0, 9))
        data.draw_integer(0, 9)
    data.freeze()
    mutants = {
        randomize_span(data.choices, data.spans, Random(seed)) for seed in range(50)
    }
    assert mutants == {(1, Hole.for_span(data.spans[2]), 3)}


def test_can_redraw_and_insert_the_elements_of_a_unique_collection():
    # whose elements are drawn inside a span for each attempt to find a new one
    strategy = st.lists(st.tuples(st.integers(0, 100)), unique=True)
    choices = (True, 1, True, 2, False)
    assert holes(strategy, choices, randomize_span) == {
        (True, "?", True, 2, False),
        (True, 1, True, "?", False),
    }
    assert (True, 1, True, "?", True, 2, False) in holes(
        strategy, choices, edit_sequence
    )


def test_replace_span_takes_a_span_with_the_same_label_from_the_donor():
    strategy = st.tuples(LISTS, st.text("ab", max_size=3))
    _, donor = run(strategy, (True, 7, True, 8, False, "ab"))
    results = mutants(
        replace_span, strategy, (True, 1, False, "b"), donor.choices, donor.spans
    )
    assert ([7, 8], "b") in results
    assert ([1], "ab") in results
    assert ([7], "b") in results or ([8], "b") in results


def test_replace_span_needs_a_matching_span():
    _, donor = run(st.text("ab"), ("a",))
    assert (
        mutants(replace_span, LISTS, (True, 1, False), donor.choices, donor.spans) == []
    )


def test_replace_span_needs_a_span_to_replace():
    data = ConjectureData(prefix=(), random=Random(0))
    data.freeze()
    assert replace_span((), data.spans, (), data.spans, Random(0)) is None


def test_duplicate_span_copies_one_span_over_another():
    choices = (True, 1, True, 2, False, True, 3, False)
    results = mutants(duplicate_span, st.tuples(LISTS, LISTS), choices)
    assert ([1, 2], [1, 2]) in results
    assert ([3], [3]) in results


def test_duplicate_span_needs_two_spans_with_one_label():
    assert mutants(duplicate_span, st.integers(), (1,)) == []


@given(st.integers(0, 2**32))
def test_edits_give_choices_which_can_be_replayed(seed):
    strategy = st.tuples(
        st.lists(st.lists(st.integers() | st.text()) | st.booleans()),
        st.none(),
        st.none(),
        st.just(1) | st.integers(),
    )
    random = Random(seed)
    first = draw_at_random(strategy, random)
    second_data = draw_at_random(strategy, random)
    for choices in [
        duplicate_span(first.choices, first.spans, random),
        replace_span(
            first.choices, first.spans, second_data.choices, second_data.spans, random
        ),
        edit_sequence(second_data.choices, second_data.spans, random),
        randomize_span(second_data.choices, second_data.spans, random),
    ]:
        if choices is not None:
            run(strategy, choices)


@given(st.lists(nodes()).map(tuple), st.integers())
def test_nudged_choices_are_permitted(nodes, seed):
    nudged = nudge_choices(nodes, Random(seed))
    if nudged is None:
        return
    assert len(nudged) == len(nodes)
    assert nudged != tuple(n.value for n in nodes)
    for node, choice in zip(nodes, nudged, strict=True):
        assert choice_permitted(choice, node.constraints)
        if node.was_forced:
            assert choice_equal(choice, node.value)


@pytest.mark.parametrize(
    "value, expected",
    [
        (False, {(True,)}),
        (10, {(9,), (11,), (12,), (26,)}),
        (1.5, {(0.5,), (1.25,), (2.5,)}),
        (math.nan, {(0.0,)}),
        (math.inf, {(0.0,)}),
        (b"b", {(b"",), (b"a",), (b"c",)}),
        ("b", {("",), ("0",), ("0b",), ("b0",)}),
        (("", {"intervals": IntervalSet(), "min_size": 0, "max_size": 9}), {None}),
    ],
)
def test_nudges(value, expected):
    nodes = tuple(nodes_inline(value))
    nudged = {nudge_choices(nodes, Random(seed)) for seed in range(20_000)}
    assert expected <= nudged


def test_edit_string_edits_one_character():
    # single characters are left alone, since deleting or repeating one is
    # usually invalid
    choices = (1, "abc", "x", b"01")
    results = {edit_string(choices, Random(seed)) for seed in range(300)}
    strings = "ab ac bc aabc abbc abcc abc bbc cbc aac acc aba abb".split()
    assert results == {
        *((1, s, "x", b"01") for s in strings),
        *((1, "abc", "x", b) for b in b"0 1 001 011 01 00 11".split()),
    }


def test_edit_string_needs_a_string():
    choices = (1, True, 0.5, "", "a", b"", b"a")
    assert edit_string(choices, Random(0)) is None
