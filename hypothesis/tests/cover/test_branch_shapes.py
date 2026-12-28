# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import sys

import pytest

from hypothesis import settings
from hypothesis.internal.branches import HAS_MONITORING, Tracer
from hypothesis.internal.compat import PYPY

# ruff: noqa: PLW0120, E701

# Our autoformatter removes any redundant `pass`, which would change the branches
# these tests check for. Where we need a statement which does nothing, we
# evaluate this name instead.
noop = None

# The way to read the branch format for these tests is:
#  ((source_line, source_column), (destination_line, destination_column))

pytestmark = [
    pytest.mark.skipif(
        not HAS_MONITORING or PYPY,
        reason="these are the branches of CPython's bytecode",
    ),
    pytest.mark.skipif(
        settings.get_current_profile_name() == "threading",
        reason="only one thread can trace at a time",
    ),
]


class Collector:
    """
    A Corpus-compatible coverage collector which improves branch readability in
    tests:
    * drop the filename from branches (assumes single-file usage)
    * offset branches relative to the first line of the passed function (decorators
      count as part of the definition)
    """

    def __init__(self, f):
        self.offset = f.__code__.co_firstlineno
        self.filename = f.__code__.co_filename
        self.context = Tracer(branches=True)

    @property
    def branches(self) -> set[tuple[tuple[int, int], tuple[int, int]]]:
        branches = set()
        for branch in self.context.branches:
            if branch.start[0] == branch.end[0] == self.filename:
                # only collect branches from the same file the function is in
                branches.add(
                    (
                        (branch.start[1] - self.offset, branch.start[2]),
                        (branch.end[1] - self.offset, branch.end[2]),
                    )
                )

        return branches

    def __enter__(self) -> "Collector":
        self.context.__enter__()
        return self

    def __exit__(self, *args, **kwargs):
        return self.context.__exit__(*args, **kwargs)


def test_branchless():
    def f():
        noop
        noop
        noop

    with Collector(f) as collector:
        f()
    assert collector.branches == set()


def test_branchless_nested_function():
    def f():
        noop

        def g():
            return 1

        g()
        noop

    with Collector(f) as collector:
        f()
    assert collector.branches == set()


def test_branchless_unconditional_true():
    # I think the interpreter optimizes this branch out.
    def f():
        if True:
            pass

    with Collector(f) as collector:
        f()
    assert collector.branches == set()


def test_branchless_unconditional_false():
    def f():
        if False:
            pass

    with Collector(f) as collector:
        f()
    assert collector.branches == set()


def test_if():
    def f(x):
        if x == 1:
            pass
        noop

    # false
    with Collector(f) as collector:
        f(0)
    assert collector.branches == {((1, 11), (3, 8))}

    # true
    with Collector(f) as collector:
        f(1)
    assert collector.branches == {((1, 11), (2, 12))}


def test_if_oneline():
    # fmt: off
    def f(x):
        if x == 1: pass
        noop
    # fmt: on

    # false
    with Collector(f) as collector:
        f(0)
    assert collector.branches == {((1, 11), (2, 8))}

    # true
    with Collector(f) as collector:
        f(1)
    assert collector.branches == {((1, 11), (1, 19))}


def test_if_ternary():
    def f(x):
        return 1 if x == 1 else 0

    # false
    with Collector(f) as collector:
        f(0)
    assert collector.branches == {((1, 20), (1, 32))}

    # true
    with Collector(f) as collector:
        f(1)
    assert collector.branches == {((1, 20), (1, 15))}


def test_if_with_else():
    def f(x):
        if x == 1:  # L1
            pass  # L2
        else:
            pass  # L4

    # false
    with Collector(f) as collector:
        f(0)
    assert collector.branches == {((1, 11), (4, 12))}

    # true
    with Collector(f) as collector:
        f(1)
    assert len(collector.branches) == 1
    assert collector.branches == {((1, 11), (2, 12))}


def test_if_nested():
    def f(x):
        if x == 1:
            if x == 1:
                pass  # L3
            else:
                pass  # L5
        else:
            pass  # L7
        noop

    # false
    collector = Collector(f)
    with collector:
        f(0)
    assert collector.branches == {((1, 11), (7, 12))}

    # true
    collector = Collector(f)
    with collector:
        f(1)
    assert collector.branches == {((1, 11), (2, 15)), ((2, 15), (3, 16))}


def test_while():
    def f():
        n = 0
        while n < 5:
            n += 1
        noop

    collector = Collector(f)
    with collector:
        f()

    # I'm not sure what this (2, 14) self-reference branch is for. It appears
    # on all versions except 3.14, but it not appearing on 3.14 makes me think
    # it's something weird we don't have to worry too much about.
    # TODO look at the bytecode here
    weird_branch = {((2, 14), (2, 14))} if sys.version_info[:2] < (3, 14) else set()
    assert (
        collector.branches
        == {
            ((2, 14), (3, 12)),
            ((2, 14), (4, 8)),
        }
        | weird_branch
    )


def test_while_initial_false():
    def f(x):
        while x == 1:
            pass
        noop

    collector = Collector(f)
    with collector:
        f(0)
    assert collector.branches == {((1, 14), (3, 8))}


def test_for_no_else_no_break():
    # `for` branches from:
    # *  the definition of the loop container `range(10)` to the loop variable
    #    `_`, during a loop iteration
    # * `range(10)` to the `pass` statement after the loop, when the loop
    #   ends
    #
    # The details of which instruction gets branched to/from are somewhat sensitive
    # to interpreter changes. Even minor version bumps like python3.12.3 to
    # python3.12.10 can behavior here. The *number* of branches should remain
    # stable, though.
    def f():
        for _ in range(10):
            pass
        noop

    with Collector(f) as collector:
        f()
    assert collector.branches == {((1, 17), (1, 12)), ((1, 17), (3, 8))}


def test_for_no_else_break():
    # Ideally the break statement would generate a branch ((2, 12), (3, 8)) here,
    # but it doesn't. See test_for_loop_break_does_not_branch.
    def f():
        for _ in range(10):
            break
        noop

    with Collector(f) as collector:
        f()
    assert collector.branches == {((1, 17), (1, 12))}


def test_for_else_no_break():
    def f():
        for _ in range(10):  # L1
            pass  # L2
        else:
            pass  # L4
        noop

    with Collector(f) as collector:
        f()
    assert collector.branches == {((1, 17), (1, 12)), ((1, 17), (4, 12))}


def test_for_else_break():
    def f():
        for _ in range(10):
            break
        else:
            pass
        noop

    with Collector(f) as collector:
        f()
    assert collector.branches == {((1, 17), (1, 12))}


def test_for_loop_break_does_not_branch():
    # `break` inside of a for loop does not generate a branch event. This is
    # unfortunate for us, because we can't distinguish a for loop which completes
    # normally from a for loop which breaks early.
    def f(*, should_break):
        for i in range(10):
            if i == 5 and should_break:
                break
        noop

    with Collector(f) as collector:
        f(should_break=False)
    no_break = collector.branches
    # remove the branches corresponding to the if for should_break
    no_break.remove(((2, 26), (2, 26)))

    with Collector(f) as collector:
        f(should_break=True)
    with_break = collector.branches
    with_break.remove(((2, 26), (3, 16)))
    # this assertion is descriptive, not perscriptive. We wish there was a new
    # branch here.
    assert with_break.issubset(no_break)


def test_or():
    def f(x):
        a = x or 42
        return a

    with Collector(f) as collector:
        f(False)
    # A false value does not short circuit, so we go on to evaluate...`x` again?
    # Maybe a STORE? TODO check the bytecode here to ensure I understand correctly
    assert collector.branches == {((1, 12), (1, 12))}

    # A true value short circuits and goes back to `a`
    with Collector(f) as collector:
        f(True)
    assert collector.branches == {((1, 12), (1, 8))}


def test_and():
    def f(x):
        a = x and 42
        return a

    with Collector(f) as collector:
        f(False)
    assert collector.branches == {((1, 12), (1, 8))}

    with Collector(f) as collector:
        f(True)
    assert collector.branches == {((1, 12), (1, 12))}


def test_hot_branches_are_collected_again_in_each_test_case():
    # From Python 3.14, the tracer stops listening to a branch once it has been
    # taken twice in a test case, and has to start again for the next one.
    def f(n):
        total = 0
        for i in range(n):
            if i % 2:
                total += 1
            else:
                total -= 1
        return total

    seen = []
    for _ in range(3):
        with Collector(f) as collector:
            f(100)
        seen.append(collector.branches)
    assert len(seen[0]) >= 4
    assert seen[0] == seen[1] == seen[2]

    # and a branch which is first taken in a later test case is still seen
    with Collector(f) as collector:
        f(0)
    assert collector.branches < seen[0]
