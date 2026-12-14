# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Edits to a test case which follow its structure."""

from random import Random
from typing import TypeAlias

from hypothesis.internal.conjecture.choice import ChoiceT
from hypothesis.internal.conjecture.data import Spans

ChoicesT: TypeAlias = tuple[ChoiceT, ...]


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
