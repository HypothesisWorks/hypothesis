# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Edits to a test case which follow its structure.

Each function here takes the choices of a test case and its spans, and returns
the choices of a similar test case, or None if it has nothing to edit. Because
we only cut and paste at span boundaries, the choices after an edit usually keep
their meaning. Labels are only a best guess as to whether two spans are
equivalent, and an edit can violate a constraint, so the result is not certain
to replay as written. It is a perfectly acceptable choice sequence to try.
"""

import math
from random import Random
from typing import Any, cast

from hypothesis.internal.conjecture.choice import (
    ChoiceNode,
    ChoicesHolesT,
    ChoicesT,
    ChoiceT,
    Hole,
    StringConstraints,
    choice_permitted,
)
from hypothesis.internal.conjecture.data import Spans


def duplicate_span(choices: ChoicesT, spans: Spans, random: Random) -> ChoicesT | None:
    """Copy one span over another with the same label.

    A thing that is often useful but rarely happens by accident is to generate
    the same value at multiple different points in the test case.
    """
    groups = spans.mutator_groups
    if not groups:
        return None

    group = random.choice(groups)
    (start1, end1), (start2, end2) = random.sample(group, 2)
    if start1 > start2:
        (start1, end1), (start2, end2) = (start2, end2), (start1, end1)

    if (
        start1 <= start2 <= end2 <= end1
    ):  # pragma: no cover  # flaky on conjecture-cover tests
        # One span entirely contains the other. The strategy is very
        # likely some kind of tree. e.g. we might have
        #
        #                   ┌─────┐
        #             ┌─────┤  a  ├──────┐
        #             │     └─────┘      │
        #          ┌──┴──┐            ┌──┴──┐
        #       ┌──┤  b  ├──┐      ┌──┤  c  ├──┐
        #       │  └──┬──┘  │      │  └──┬──┘  │
        #     ┌─┴─┐ ┌─┴─┐ ┌─┴─┐  ┌─┴─┐ ┌─┴─┐ ┌─┴─┐
        #     │ d │ │ e │ │ f │  │ g │ │ h │ │ i │
        #     └───┘ └───┘ └───┘  └───┘ └───┘ └───┘
        #
        # where each node is drawn from the same strategy and so
        # has the same span label. We might have selected the spans
        # corresponding to the a and c nodes, which is the entire
        # tree and the subtree of (and including) c respectively.
        #
        # There are two possible mutations we could apply in this case:
        # 1. replace a with c (replace child with parent)
        # 2. replace c with a (replace parent with child)
        #
        # (1) results in multiple partial copies of the
        # parent:
        #                 ┌─────┐
        #           ┌─────┤  a  ├────────────┐
        #           │     └─────┘            │
        #        ┌──┴──┐                   ┌─┴───┐
        #     ┌──┤  b  ├──┐          ┌─────┤  a  ├──────┐
        #     │  └──┬──┘  │          │     └─────┘      │
        #   ┌─┴─┐ ┌─┴─┐ ┌─┴─┐     ┌──┴──┐            ┌──┴──┐
        #   │ d │ │ e │ │ f │  ┌──┤  b  ├──┐      ┌──┤  c  ├──┐
        #   └───┘ └───┘ └───┘  │  └──┬──┘  │      │  └──┬──┘  │
        #                    ┌─┴─┐ ┌─┴─┐ ┌─┴─┐  ┌─┴─┐ ┌─┴─┐ ┌─┴─┐
        #                    │ d │ │ e │ │ f │  │ g │ │ h │ │ i │
        #                    └───┘ └───┘ └───┘  └───┘ └───┘ └───┘
        #
        # While (2) results in truncating part of the parent:
        #
        #                    ┌─────┐
        #                 ┌──┤  c  ├──┐
        #                 │  └──┬──┘  │
        #               ┌─┴─┐ ┌─┴─┐ ┌─┴─┐
        #               │ g │ │ h │ │ i │
        #               └───┘ └───┘ └───┘
        #
        # (1) is the same as Example IV.4. in Nautilus (NDSS '19)
        # (https://wcventure.github.io/FuzzingPaper/Paper/NDSS19_Nautilus.pdf),
        # except we do not repeat the replacement additional times
        # (the paper repeats it once for a total of two copies).
        #
        # We currently only apply mutation (1), and ignore mutation
        # (2). The reason is that the attempt generated from (2) is
        # always something that Hypothesis could easily have generated
        # itself, by simply not making various choices. Whereas
        # duplicating the exact value + structure of particular choices
        # in (1) would have been hard for Hypothesis to generate by
        # chance.
        #
        # TODO: an extension of this mutation might repeat (1) on
        # a geometric distribution between 0 and ~10 times. We would
        # need to find the corresponding span to recurse on in the new
        # choices, probably just by using the choices index.

        # case (1): duplicate the choices in start1:start2.
        return choices[:start2] + choices[start1:]
    else:
        start, end = random.choice([(start1, end1), (start2, end2)])
        replacement = choices[start:end]
        # We attempt to replace both the spans with
        # whichever choice we made. Note that this might end
        # up messing up and getting the span boundaries
        # wrong - labels matching are only a best guess as to
        # whether the two are equivalent - but it doesn't
        # really matter. It may not achieve the desired result,
        # but it's still a perfectly acceptable choice sequence
        # to try.
        return (
            choices[:start1]
            + replacement
            + choices[end1:start2]
            + replacement
            + choices[end2:]
        )


def edit_string(choices: ChoicesT, random: Random) -> ChoicesT | None:
    """Delete, repeat, or replace one character of a string, or byte of a bytestring.

    If the string was in some particular format, the result is probably almost -
    but not quite - in that format, which is otherwise unlikely to be generated.
    """
    indices = [
        i for i, c in enumerate(choices) if isinstance(c, (str, bytes)) and len(c) > 1
    ]
    if not indices:
        return None
    index = random.choice(indices)
    # str or bytes, but mypy can't tell that slices of it are the same type
    value: Any = choices[index]
    # We don't know which characters are allowed here, so we only use those which
    # are already in the string.
    at, other = random.choices(range(len(value)), k=2)
    new = random.choice((value[:0], value[at : at + 1] * 2, value[other : other + 1]))
    mutant = value[:at] + new + value[at + 1 :]
    return (*choices[:index], mutant, *choices[index + 1 :])


def replace_span(
    choices: ChoicesT,
    spans: Spans,
    donor_choices: ChoicesT,
    donor_spans: Spans,
    random: Random,
) -> ChoicesT | None:
    """Replace a span with one from another test case which has the same label."""
    if len(spans) < 2:
        return None
    # the first span is the whole test case
    target = spans[random.randrange(1, len(spans))]
    donors = [span for span in donor_spans if span.label == target.label]
    if not donors:
        return None
    donor = random.choice(donors)
    return (
        choices[: target.start]
        + donor_choices[donor.start : donor.end]
        + choices[target.end :]
    )


def _continues(choices: ChoicesT, spans: Spans, index: int) -> bool | None:
    """The boolean which this span itself starts by drawing, if there is one."""
    span = spans[index]
    starts = [spans[child].start for child in spans.children[index]]
    if span.start == span.end or span.start in starts:
        return None
    value = choices[span.start]
    return value if isinstance(value, bool) else None


def _sequences(choices: ChoicesT, spans: Spans) -> list[list[int]]:
    """The spans of each sequence, such as the elements of a list or the steps
    of a state machine.

    We can't see what a span was for, so we look for the shape which those
    have: sibling spans with the same label, none of them a strategy's draw,
    where each starts by choosing whether there is another, and only the last
    chooses that there isn't.
    """
    sequences = []
    for children in spans.children:
        run: list[int] = []
        for child in [*children, None]:
            if child is not None and (
                not run or spans[child].label == spans[run[-1]].label
            ):
                run.append(child)
                continue
            flags = [_continues(choices, spans, span) for span in run]
            if (
                len(run) > 1
                and spans.draws.isdisjoint(run)
                and None not in flags
                and flags[-1] is not flags[0]
                and len(set(flags[:-1])) == 1
            ):
                sequences.append(run)
            run = [] if child is None else [child]
    return sequences


def randomize_span(
    choices: ChoicesT, spans: Spans, random: Random
) -> ChoicesHolesT | None:
    """Replace a strategy's draw with a hole, so that it is drawn afresh."""
    # Other spans mark part of what a strategy does, and a different part would
    # often need different choices after it, such as when one decides whether
    # to continue a list or to retry a filter.
    targets = []
    for parent, children in enumerate(spans.children):
        extent = (spans[parent].start, spans[parent].end)
        targets += [
            spans[child]
            for child in children
            if child in spans.draws
            # redrawing the whole test case wouldn't be an edit
            and 0 < spans[child].end - spans[child].start < len(choices)
            # this would be the same as redrawing its parent
            and not (
                parent in spans.draws
                and (spans[child].start, spans[child].end) == extent
            )
        ]
    if not targets:
        return None
    target = random.choice(targets)
    return (*choices[: target.start], Hole.for_span(target), *choices[target.end :])


def _outermost_draws(spans: Spans, index: int) -> list[int]:
    """The strategy draws within this span which aren't part of another."""
    result = []
    for child in spans.children[index]:
        result += [child] if child in spans.draws else _outermost_draws(spans, child)
    return result


def _fresh_item(choices: ChoicesT, spans: Spans, item: int) -> ChoicesHolesT:
    """Like this item, except that each strategy's draw within it is a hole.
    That keeps what makes it an item, such as the choice to continue a list."""
    result: list[ChoiceT | Hole] = []
    at = spans[item].start
    for child in _outermost_draws(spans, item):
        span = spans[child]
        if span.start < span.end:
            result.extend(choices[at : span.start])
            result.append(Hole.for_span(span))
            at = span.end
    return (*result, *choices[at : spans[item].end])


def _some_items(
    spans: Spans, items: list[int], random: Random, *, at_most: int
) -> tuple[int, int]:
    """The start and end of a few adjacent items. We favor short slices, which
    are more likely to keep whatever the rest of the test case relies on."""
    length = random.randint(1, random.randint(1, at_most))
    first = random.randint(0, len(items) - length)
    return spans[items[first]].start, spans[items[first + length - 1]].end


def edit_sequence(
    choices: ChoicesT, spans: Spans, random: Random
) -> ChoicesHolesT | None:
    """Delete or repeat some adjacent items of a sequence, insert an item to be
    drawn afresh, or occasionally move some items."""
    if not (sequences := _sequences(choices, spans)):
        return None
    # the last span only ends the sequence, so it stays where it is
    items = random.choice(sequences)[:-1]
    boundaries = [spans[items[0]].start] + [spans[item].end for item in items]
    # Order matters less often than which items there are, so we rarely move.
    if len(items) > 1 and random.random() < 0.1:
        start, end = _some_items(spans, items, random, at_most=len(items) - 1)
        to = random.choice([b for b in boundaries if not start <= b <= end])
        if to < start:
            return choices[:to] + choices[start:end] + choices[to:start] + choices[end:]
        return choices[:start] + choices[end:to] + choices[start:end] + choices[to:]

    edit = random.choice(("delete", "repeat", "insert"))
    if edit == "insert":
        to = random.choice(boundaries)
        fresh = _fresh_item(choices, spans, random.choice(items))
        return (*choices[:to], *fresh, *choices[to:])
    start, end = _some_items(spans, items, random, at_most=len(items))
    if edit == "delete":
        return choices[:start] + choices[end:]
    return choices[:end] + choices[start:]


def _step(magnitude: int, random: Random, *, smallest: int = 0) -> float:
    """A step in either direction, where every scale is equally likely, so that we
    can both cover a long distance and then stop at just the right place."""
    return random.choice((-1, 1)) * 2.0 ** random.randint(smallest, magnitude)


def _nudge(node: ChoiceNode, random: Random) -> ChoiceT:
    """A value which is similar to that of this node, but might not be permitted."""
    value = node.value
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + int(_step(min(max(value.bit_length(), 4), 1000), random))
    if isinstance(value, float):
        if not math.isfinite(value):
            return 0.0  # there's nothing nearby
        return value + _step(max(math.frexp(value)[1], 4) - 1, random, smallest=-20)

    at = random.randint(0, len(value))
    edit = random.choice(("insert", "delete", "replace"))
    end = at if edit == "insert" else at + 1
    if isinstance(value, bytes):
        if edit == "replace" and at < len(value) and random.random() < 0.5:
            new = bytes([(value[at] + int(_step(7, random))) % 256])
        else:
            new = b"" if edit == "delete" else random.randbytes(1)
        return value[:at] + new + value[end:]
    intervals = cast(StringConstraints, node.constraints)["intervals"]
    if edit == "delete" or not intervals:
        return value[:at] + value[end:]
    # favor simple characters, which are first
    size = random.choice((min(len(intervals), 128), len(intervals)))
    char = intervals.char_in_shrink_order(random.randrange(size))
    return value[:at] + char + value[end:]


def nudge_choices(nodes: tuple[ChoiceNode, ...], random: Random) -> ChoicesT | None:
    """Make a small change to one choice, or occasionally to a few of them. This
    is for climbing towards a better score, when we already have a good one."""
    candidates = [i for i, node in enumerate(nodes) if not node.was_forced]
    choices = [node.value for node in nodes]
    changed = False
    while candidates:
        i = candidates.pop(random.randrange(len(candidates)))
        value = _nudge(nodes[i], random)
        if value != choices[i] and choice_permitted(value, nodes[i].constraints):
            choices[i] = value
            changed = True
        if changed and random.random() < 0.7:
            break
    return tuple(choices) if changed else None
