import os

import pytest
from hypothesis import given, settings, strategies as st
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.stateful import RuleBasedStateMachine, get_state_machine_test, rule

from hypothesis.extra.hypofuzz import coverage
from hypothesis.extra.hypofuzz.database import (
    HypofuzzDatabase,
)
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget
from hypothesis.extra.hypofuzz.provider import QueuePriority


def fuzz_target(test):
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test, database=db)
    target._enter_fixtures()
    return target


def run(target, choices=None):
    """Run one input from the mutator or the queue, and return what was drawn."""
    target.provider._choices_queue.clear()
    if choices is not None:
        target.provider._enqueue(QueuePriority.COVERING, choices)
    target.run_one()
    nodes = target.provider.most_recent_observation.metadata.choice_nodes
    return tuple(node.value for node in nodes)


@given(st.lists(st.integers(), min_size=3))
def nonempty_lists(xs):
    pass


class Machine(RuleBasedStateMachine):
    @rule(n=st.integers())
    def step(self, n):
        pass


@pytest.mark.parametrize(
    "test", [nonempty_lists, get_state_machine_test(Machine, settings=settings())]
)
def test_replays_sequences_with_forced_choices(test):
    target = fuzz_target(test)
    for _ in range(20):
        choices = run(target)
        assert run(target, choices) == choices


def test_traces_packages_installed_outside_a_virtualenv():
    assert coverage.should_trace(str(coverage.stdlib_path / "site-packages" / "a.py"))
    assert not coverage.should_trace(os.__file__)
