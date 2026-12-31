# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import base64
import contextlib
import inspect
import json
import math
import sys
import textwrap
import threading
import time
import warnings
from collections import defaultdict, deque
from contextlib import nullcontext
from datetime import date, timedelta
from functools import partial
from random import Random

import pytest

import hypothesis.internal.observability
import hypothesis.observability
from hypothesis import (
    HealthCheck,
    assume,
    configuration,
    event,
    example,
    given,
    note,
    seed,
    settings,
    strategies as st,
    target,
)
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.errors import InvalidArgument, StopTest, Unsatisfiable
from hypothesis.internal.branches import Tracer
from hypothesis.internal.conjecture import junkdrawer
from hypothesis.internal.conjecture.choice import ChoiceNode, choices_key
from hypothesis.internal.conjecture.data import ConjectureData, Span
from hypothesis.internal.escalation import InterestingOrigin
from hypothesis.internal.floats import SIGNALING_NAN, float_to_int, int_to_float
from hypothesis.internal.intervalsets import IntervalSet
from hypothesis.internal.observability import (
    TESTCASE_CALLBACKS,
    Coverage,
    InfoObservation,
    ObservabilityConfig,
    TestCaseObservation,
    _callbacks,
    _callbacks_all_threads,
    _evict_old_observations,
    add_observability_callback,
    choices_to_json,
    deliver_observation,
    deliver_to_file,
    make_testcase,
    nodes_to_json,
    observability_enabled,
    remove_observability_callback,
    with_observability_callback,
)
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    rule,
    run_state_machine_as_test,
)
from hypothesis.strategies._internal.strategies import FilteredStrategy
from hypothesis.strategies._internal.utils import to_jsonable

from tests.common.utils import (
    Why,
    capture_observations,
    checks_deprecated_behaviour,
    run_concurrently,
    skipif_emscripten,
    skipif_threading,
    xfail_on_crosshair,
)
from tests.conjecture.common import choices, integer_constr, nodes

needs_tracer = pytest.mark.skipif(
    not Tracer.can_trace(), reason="PyPy, or coverage has sys.settrace before 3.12"
)


@seed("deterministic so we don't miss some combination of features")
@example(l=[1], a=0, x=4, data=None)
# explicitly set max_examples=100 to override our lower example limit for coverage tests.
@settings(database=InMemoryExampleDatabase(), deadline=None, max_examples=100)
@given(st.lists(st.integers()), st.integers(), st.integers(), st.data())
def do_it_all(l, a, x, data):
    event(f"{x%2=}")
    target(x % 5, label="x%5")
    assume(a % 9)
    assume(len(l) > 0)
    if data:
        data.draw(st.text("abcdef", min_size=a % 3), label="interactive")
    1 / ((x or 1) % 7)


@skipif_threading  # captures observations from other threads
def test_observability():
    with capture_observations() as ls:
        with pytest.raises(ZeroDivisionError):
            do_it_all()
        with pytest.raises(ZeroDivisionError):
            do_it_all()

    infos = [t for t in ls if t.type == "info"]
    assert len(infos) == 2
    assert {t.title for t in infos} == {"Hypothesis Statistics"}

    testcases = [t for t in ls if t.type == "test_case"]
    assert len(testcases) > 50
    assert {t.property for t in testcases} == {do_it_all.__name__}
    assert len({t.run_start for t in testcases}) == 2
    assert {t.status for t in testcases} == {"gave_up", "passed", "failed"}
    for t in testcases:
        if t.status != "gave_up":
            assert t.timing
            assert ("interactive" in t.arguments) == (
                "generate:interactive" in t.timing
            )


def test_capture_unnamed_arguments():
    @given(st.integers(), st.floats(), st.data())
    def f(v1, v2, data):
        data.draw(st.booleans())

    with capture_observations() as observations:
        f()

    test_cases = [tc for tc in observations if tc.type == "test_case"]
    for test_case in test_cases:
        assert list(test_case.arguments.keys()) == [
            "v1",
            "v2",
            "data",
            "Draw 1",
        ], test_case


@needs_tracer
def test_failure_includes_explain_phase_comments():
    @given(st.integers(), st.integers())
    @settings(database=None)
    def test_fails(x, y):
        if x:
            raise AssertionError

    with capture_observations() as observations, pytest.raises(AssertionError):
        test_fails()

    test_cases = [tc for tc in observations if tc.type == "test_case"]
    # only the last test case observation, once we've finished shrinking it,
    # will include explain phase comments.
    #
    # Note that the output does *not* include `Explanation:` comments. See
    # https://github.com/HypothesisWorks/hypothesis/pull/4399#discussion_r2101559648
    expected = textwrap.dedent(r"""
        test_fails(
            x=1,
            y=0,  # or any other generated value
        )
    """).strip()
    assert test_cases[-1].representation == expected


def test_failure_includes_notes():
    @given(st.data())
    @settings(database=None)
    def test_fails_with_note(data):
        note("not included 1")
        data.draw(st.booleans())
        note("not included 2")
        raise AssertionError

    with capture_observations() as observations, pytest.raises(AssertionError):
        test_fails_with_note()

    expected = textwrap.dedent("""
        test_fails_with_note(
            data=data(...),
        )
        Draw 1: False
    """).strip()
    test_cases = [tc for tc in observations if tc.type == "test_case"]
    assert test_cases[-1].representation == expected


def test_notes_recorded_for_every_observation():
    @given(st.integers(0, 100))
    @settings(database=None)
    def f(x):
        note(f"noted {x}")
        note([x])

    with capture_observations() as observations:
        f()

    test_cases = [tc for tc in observations if tc.type == "test_case"]
    assert test_cases
    for tc in test_cases:
        x = tc.arguments["x"]
        assert tc.metadata.notes == [f"noted {x}", f"[{x}]"]


# the f-string here formats a symbolic integer, which distracts crosshair
# from exploring the x >= 10 branch of the assertion
@xfail_on_crosshair(Why.undiscovered)
def test_notes_recorded_for_minimal_failing_example():
    @given(st.integers())
    @settings(database=None)
    def f(x):
        note(f"noted {x}")
        assert x < 10

    with capture_observations() as observations, pytest.raises(AssertionError):
        f()

    final = [tc for tc in observations if tc.type == "test_case"][-1]
    assert final.how_generated == "minimal failing test case"
    assert final.metadata.notes == ["noted 10"]


def test_normal_representation_includes_draws():
    @given(st.data())
    def f(data):
        b1 = data.draw(st.booleans())
        note("not included")
        b2 = data.draw(st.booleans(), label="second")
        assume(b1 and b2)

    with capture_observations() as observations:
        f()

    expected = textwrap.dedent("""
        f(
            data=data(...),
        )
        Draw 1: True
        Draw 2 (second): True
    """).strip()
    test_cases = [
        tc for tc in observations if tc.type == "test_case" and tc.status == "passed"
    ]
    assert test_cases
    assert {tc.representation for tc in test_cases} == {expected}


def test_capture_named_arguments():
    @given(named1=st.integers(), named2=st.floats(), data=st.data())
    def f(named1, named2, data):
        data.draw(st.booleans())

    with capture_observations() as observations:
        f()

    test_cases = [tc for tc in observations if tc.type == "test_case"]
    for test_case in test_cases:
        assert list(test_case.arguments.keys()) == [
            "named1",
            "named2",
            "data",
            "Draw 1",
        ], test_case


# see https://github.com/HypothesisWorks/hypothesis/issues/4880
@xfail_on_crosshair(Why.other, strict=False)
def test_assume_has_status_reason():
    @given(st.booleans())
    def f(b):
        assume(b)

    with capture_observations() as ls:
        f()

    gave_ups = [t for t in ls if t.type == "test_case" and t.status == "gave_up"]
    assert gave_ups
    for gave_up in gave_ups:
        assert gave_up.status_reason.startswith("failed to satisfy assume() in f")
        filename, lineno = gave_up.metadata.status_reason_location.rsplit(":", 1)
        assert filename == __file__
        assert int(lineno) > 0


def _get_filter_gave_ups(strategy):
    @settings(suppress_health_check=list(HealthCheck), max_examples=10)
    @given(strategy)
    def f(n):
        raise NotImplementedError("unreachable")

    with capture_observations() as ls, pytest.raises(Unsatisfiable):
        f()

    gave_ups = [t for t in ls if t.type == "test_case" and t.status == "gave_up"]
    assert gave_ups
    return gave_ups


# We report the location of the .filter() call, not of the predicate itself -
# which might be e.g. the stdlib, or a widely-shared helper. Each maker below
# builds a filtered strategy and returns it with the expected filename:lineno
# of its unsatisfiable .filter() call.


def make_filtered_integers():
    def unsatisfiable(x):
        return len(str(x)) < 0

    return st.integers().filter(unsatisfiable), line_of(4)


def make_twice_filtered_integers():
    def satisfiable(x):
        return len(str(x)) >= 0

    def unsatisfiable(x):
        return len(str(x)) < 0

    s = st.integers().filter(satisfiable)
    return s.filter(unsatisfiable), line_of(8)


def make_partial_filtered_integers():
    unsatisfiable = partial(lambda x, s: len(str(x)) < s, s=0)
    return st.integers().filter(unsatisfiable), line_of(2)


def make_filtered_sampled_from():
    def unsatisfiable(x):
        return len(str(x)) < 0

    return st.sampled_from(range(10)).map(lambda x: x).filter(unsatisfiable), line_of(4)


def line_of(offset):
    # the line `offset` lines below the `def` statement of the calling function
    frame = inspect.currentframe().f_back
    return f"{__file__}:{frame.f_code.co_firstlineno + offset}"


@pytest.mark.skipif(
    settings.get_current_profile_name() == "crosshair",
    reason="takes ~10 minutes each",
)
@pytest.mark.parametrize(
    "make",
    [
        make_filtered_integers,
        # With several filter conditions, we blame the one which actually
        # rejected the last drawn value - not just whichever came first.
        make_twice_filtered_integers,
        # Predicates without a __code__ object still get a call-site location.
        make_partial_filtered_integers,
        make_filtered_sampled_from,
    ],
)
def test_filter_has_status_reason_location(make):
    strategy, expected = make()
    for gave_up in _get_filter_gave_ups(strategy):
        assert gave_up.metadata.status_reason_location == expected


@pytest.mark.skipif(
    settings.get_current_profile_name() == "crosshair", reason="takes ~10 minutes"
)
def test_assume_in_map_has_status_reason_location():
    def unsatisfiable(x):
        assume(len(str(x)) < 0)

    expected = line_of(5)
    for gave_up in _get_filter_gave_ups(st.integers().map(unsatisfiable)):
        assert gave_up.metadata.status_reason_location == expected


def test_sampled_from_transform_without_data_records_nothing():
    # covers the data=None branch of SampledFromStrategy._transform
    s = st.sampled_from([1, 2]).filter(lambda x: x == 2)
    assert s._invert(2) == (1,)


def test_status_reason_location_without_traceback():
    # An exception which was never raised has no traceback, so its origin has
    # no filename - we report no location rather than a bogus "None:None".
    data = ConjectureData(random=Random(0))
    with contextlib.suppress(StopTest):
        data.mark_interesting(InterestingOrigin.from_exception(AssertionError()))

    observation = make_testcase(
        run_start=0.0,
        property="test_status_reason_location_without_traceback",
        data=data,
        how_generated="test",
        timing={},
    )
    assert observation.status == "failed"
    assert observation.status_reason == "AssertionError at None:None"
    assert observation.metadata.status_reason_location is None


@pytest.mark.skipif(
    settings.get_current_profile_name() == "crosshair", reason="takes ~10 minutes"
)
def test_last_rejected_filter_location_fallbacks():
    data = ConjectureData(random=Random(0))
    # nothing was rejected on this data
    assert data.last_rejected_filter_location() is None

    def unsatisfiable(x):
        return len(str(x)) < 0

    # a FilteredStrategy built directly, rather than via .filter(), has no
    # call-site location - so we fall back to the predicate's definition
    strategy = FilteredStrategy(st.integers(), conditions=(unsatisfiable,))

    @settings(suppress_health_check=list(HealthCheck), max_examples=10)
    @given(strategy)
    def f(n):
        raise NotImplementedError("unreachable")

    with capture_observations() as ls, pytest.raises(Unsatisfiable):
        f()

    gave_ups = [t for t in ls if t.type == "test_case" and t.status == "gave_up"]
    assert gave_ups
    expected = f"{__file__}:{unsatisfiable.__code__.co_firstlineno}"
    for gave_up in gave_ups:
        assert gave_up.metadata.status_reason_location == expected


@needs_tracer
def test_minimal_failing_observation():
    @given(st.integers(), st.integers())
    @settings(database=None)
    def test_fails(x, y):
        if x:
            raise AssertionError

    with capture_observations() as observations, pytest.raises(AssertionError):
        test_fails()

    observation = [tc for tc in observations if tc.type == "test_case"][-1]
    expected_representation = textwrap.dedent(r"""
        test_fails(
            x=1,
            y=0,  # or any other generated value
        )
    """).strip()

    assert observation.type == "test_case"
    assert observation.property == "test_fails"
    assert observation.status == "failed"
    assert "AssertionError" in observation.status_reason
    assert set(observation.timing.keys()) == {
        "execute:test",
        "overall:gc",
        "generate:x",
        "generate:y",
    }
    assert observation.coverage is None
    assert observation.features == {}
    assert observation.how_generated == "minimal failing test case"
    assert "AssertionError" in observation.metadata.traceback
    assert "test_fails" in observation.metadata.traceback
    assert observation.metadata.reproduction_decorator.startswith("@reproduce_failure")
    assert observation.representation == expected_representation
    assert observation.arguments == {"x": 1, "y": 0}


@needs_tracer
def test_every_test_case_reports_the_lines_it_ran():
    lines = {}

    # bounded, because observations report very large integers as floats
    @given(st.integers(-1000, 1000))
    @settings(database=None, max_examples=20)
    def test(n):
        for _ in range(3):
            if n % 2:
                lines[1] = sys._getframe().f_lineno
            else:
                lines[0] = sys._getframe().f_lineno

    with capture_observations() as observations:
        test()

    testcases = [tc for tc in observations if tc.type == "test_case"]
    assert len(testcases) == 20
    assert {tc.arguments["n"] % 2 for tc in testcases} == {0, 1}
    for tc in testcases:
        odd = tc.arguments["n"] % 2
        assert lines[odd] in tc.coverage[__file__]
        assert lines[1 - odd] not in tc.coverage[__file__]


@needs_tracer
def test_explains_a_failure_while_reporting_lines():
    failing_line = None

    @given(st.integers())
    @settings(database=None)
    def test(n):
        nonlocal failing_line
        if n > 100:
            failing_line = sys._getframe().f_lineno
            raise AssertionError

    with capture_observations() as observations, pytest.raises(AssertionError) as err:
        test()

    assert f"{__file__}:{failing_line}" in "\n".join(err.value.__notes__)
    failed = [
        tc
        for tc in observations
        if tc.type == "test_case" and tc.status == "failed" and tc.coverage
    ]
    assert failed
    assert all(failing_line in tc.coverage[__file__] for tc in failed)


@needs_tracer
def test_all_failing_observations_have_reproduction_decorator():
    @given(st.integers())
    def test_fails(x):
        raise AssertionError

    with capture_observations() as observations, pytest.raises(AssertionError):
        test_fails()

    # all failed test case observations should have reprodution_decorator
    for observation in [
        tc for tc in observations if tc.type == "test_case" and tc.status == "failed"
    ]:
        decorator = observation.metadata.reproduction_decorator
        assert decorator is not None
        assert decorator.startswith("@reproduce_failure")


@settings(max_examples=20, stateful_step_count=5)
class UltraSimpleMachine(RuleBasedStateMachine):
    value = 0

    @rule()
    def inc(self):
        self.value += 1

    @rule()
    def dec(self):
        self.value -= 1

    @invariant()
    def limits(self):
        assert abs(self.value) <= 100


def test_observability_captures_stateful_reprs():
    with capture_observations() as ls:
        run_state_machine_as_test(UltraSimpleMachine)

    for x in ls:
        if x.type != "test_case" or x.status == "gave_up":
            continue
        r = x.representation
        assert "state.limits()" in r
        assert "state.inc()" in r or "state.dec()" in r  # or both

        t = x.timing
        assert "execute:invariant:limits" in t
        has_inc = "generate:rule:inc" in t and "execute:rule:inc" in t
        has_dec = "generate:rule:dec" in t and "execute:rule:dec" in t
        assert has_inc or has_dec


class SlowGCInInvariant(RuleBasedStateMachine):
    @rule()
    def do_nothing(self):
        pass

    @invariant()
    def collect(self):
        # our tests freeze time during a real gc, so pretend that we had one
        time.sleep(1)
        junkdrawer._gc_cumulative_time += 1


@skipif_threading  # the total gc time is shared between threads
def test_does_not_count_gc_as_part_of_invariants():
    with capture_observations() as ls:
        run_state_machine_as_test(
            SlowGCInInvariant,
            settings=settings(max_examples=5, stateful_step_count=5),
        )

    timings = [x.timing for x in ls if x.type == "test_case" and x.timing]
    assert timings
    for timing in timings:
        assert timing["overall:gc"] >= 1
        assert timing["execute:invariant:collect"] < 1
        assert timing["execute:test"] >= 0


# BytestringProvider.draw_boolean divides [0, 127] as False and [128, 255]
# as True
@pytest.mark.parametrize(
    "buffer, expected_status",
    [
        # Status.OVERRUN
        (b"", "gave_up"),
        # Status.INVALID
        (b"\x00" + bytes([255]), "gave_up"),
        # Status.VALID
        (b"\x00\x00", "passed"),
        # Status.INTERESTING
        (bytes([255]) + b"\x00", "failed"),
    ],
)
def test_fuzz_one_input_status(buffer, expected_status):
    @given(st.booleans(), st.booleans())
    def test_fails(should_fail, should_fail_assume):
        if should_fail:
            raise AssertionError
        if should_fail_assume:
            assume(False)

    with (
        capture_observations() as ls,
        pytest.raises(AssertionError) if expected_status == "failed" else nullcontext(),
    ):
        test_fails.hypothesis.fuzz_one_input(buffer)
    assert len(ls) == 1
    assert ls[0].status == expected_status
    assert ls[0].how_generated == "fuzz_one_input"


def test_fuzz_one_input_sets_interesting_origin():
    # fuzz_one_input calls execute_once directly, bypassing the engine code
    # which sets data.interesting_origin, so it must do so itself (see #4420).
    @given(st.booleans())
    def test_fails(b):
        raise AssertionError

    with capture_observations() as ls, pytest.raises(AssertionError):
        test_fails.hypothesis.fuzz_one_input(bytes([255]))

    (observation,) = ls
    assert observation.status == "failed"
    origin = observation.metadata.interesting_origin
    assert origin is not None
    assert origin.exc_type is AssertionError
    assert observation.status_reason == str(origin)
    assert (
        observation.metadata.status_reason_location
        == f"{origin.filename}:{origin.lineno}"
    )


def _decode_choice(value):
    if isinstance(value, list):
        if value[0] == "integer":
            # large integers get cast to string, stored as ["integer", str(value)]
            assert isinstance(value[1], str)
            return int(value[1])
        elif value[0] == "bytes":
            assert isinstance(value[1], str)
            return base64.b64decode(value[1])
        elif value[0] == "float":
            assert isinstance(value[1], int)
            choice = int_to_float(value[1])
            assert math.isnan(choice)
            return choice
        else:
            return value[1]

    return value


def _decode_choices(data):
    return [_decode_choice(value) for value in data]


def _decode_nodes(data):
    return [
        ChoiceNode(
            type=node["type"],
            value=_decode_choice(node["value"]),
            constraints=_decode_constraints(node["type"], node["constraints"]),
            was_forced=node["was_forced"],
        )
        for node in data
    ]


def _decode_constraints(choice_type, data):
    if choice_type == "integer":
        return {
            "min_value": _decode_choice(data["min_value"]),
            "max_value": _decode_choice(data["max_value"]),
            "weights": (
                None
                if data["weights"] is None
                else {_decode_choice(k): v for k, v in data["weights"]}
            ),
            "shrink_towards": _decode_choice(data["shrink_towards"]),
        }
    elif choice_type == "float":
        return {
            "min_value": _decode_choice(data["min_value"]),
            "max_value": _decode_choice(data["max_value"]),
            "allow_nan": data["allow_nan"],
            "smallest_nonzero_magnitude": data["smallest_nonzero_magnitude"],
        }
    elif choice_type == "string":
        return {
            "intervals": IntervalSet(tuple(data["intervals"])),
            "min_size": _decode_choice(data["min_size"]),
            "max_size": _decode_choice(data["max_size"]),
        }
    elif choice_type == "bytes":
        return {
            "min_size": _decode_choice(data["min_size"]),
            "max_size": _decode_choice(data["max_size"]),
        }
    elif choice_type == "boolean":
        return {"p": data["p"]}
    else:
        raise ValueError(f"unknown choice type {choice_type}")


def _has_surrogate(choice):
    return isinstance(choice, str) and any(0xD800 <= ord(c) <= 0xDFFF for c in choice)


@example([0.0])
@example([-0.0])
@example([SIGNALING_NAN])
@example([math.nan])
@example([math.inf])
@example([-math.inf])
# json.{loads, dumps} does not roundtrip for surrogate pairs; they are combined
# into the single code point by json.loads:
#   json.loads(json.dumps("\udbf4\udc00")) == '\U0010d000'
#
# Ignore this case with an `assume`, and add an explicit example to ensure we
# continue to do so.
@example(["\udbf4\udc00"])
@given(st.lists(choices()))
def test_choices_json_roundtrips(choices):
    assume(not any(_has_surrogate(choice) for choice in choices))
    choices2 = _decode_choices(json.loads(json.dumps(choices_to_json(choices))))
    assert choices_key(choices) == choices_key(choices2)


@given(st.lists(nodes()))
def test_nodes_json_roundtrips(nodes):
    assume(
        not any(
            _has_surrogate(node.value)
            or any(_has_surrogate(value) for value in node.constraints.values())
            for node in nodes
        )
    )
    nodes2 = _decode_nodes(json.loads(json.dumps(nodes_to_json(nodes))))
    assert nodes == nodes2


@pytest.mark.parametrize(
    "choice, expected",
    [
        (math.nan, ["float", float_to_int(math.nan)]),
        (SIGNALING_NAN, ["float", float_to_int(SIGNALING_NAN)]),
        (1, 1),
        (-1, -1),
        (2**63 + 1, ["integer", str(2**63 + 1)]),
        (-(2**63 + 1), ["integer", str(-(2**63 + 1))]),
        (1.0, 1.0),
        (-0.0, -0.0),
        (0.0, 0.0),
        (True, True),
        (False, False),
        (b"a", ["bytes", "YQ=="]),
    ],
)
def test_choices_to_json_explicit(choice, expected):
    assert choices_to_json([choice]) == [expected]


@pytest.mark.parametrize(
    "choice_node, expected",
    [
        (
            ChoiceNode(
                type="integer",
                value=2**63 + 1,
                constraints=integer_constr(),
                was_forced=False,
            ),
            {
                "type": "integer",
                "value": ["integer", str(2**63 + 1)],
                "constraints": integer_constr(),
                "was_forced": False,
            },
        ),
    ],
)
def test_choice_nodes_to_json_explicit(choice_node, expected):
    assert nodes_to_json([choice_node]) == [expected]


def test_metadata_to_json():
    # this is mostly a covering test than testing anything particular about
    # ObservationMetadata.
    @given(st.integers())
    def f(n):
        pass

    with capture_observations(choices=True) as observations:
        f()

    observations = [obs for obs in observations if obs.type == "test_case"]
    for observation in observations:
        assert set(
            to_jsonable(observation.metadata, avoid_realization=False).keys()
        ) == {
            "traceback",
            "reproduction_decorator",
            "notes",
            "predicates",
            "backend",
            "sys.argv",
            "os.getpid()",
            "imported_at",
            "data_status",
            "phase",
            "interesting_origin",
            "status_reason_location",
            "choice_nodes",
            "choice_spans",
        }
        assert observation.metadata.choice_nodes is not None

        for span in observation.metadata.choice_spans:
            assert isinstance(span, Span)
            assert 0 <= span.start <= len(observation.metadata.choice_nodes)
            assert 0 <= span.end <= len(observation.metadata.choice_nodes)


@contextlib.contextmanager
def restore_callbacks():
    callbacks = {thread_id: cs.copy() for thread_id, cs in _callbacks.items()}
    callbacks_all = _callbacks_all_threads.copy()
    try:
        yield
    finally:
        # restore in-place, so we also affect the references imported by other source
        # files
        _callbacks.clear()
        _callbacks.update(callbacks)
        _callbacks_all_threads[:] = callbacks_all


@contextlib.contextmanager
def with_collect_coverage(*, value: bool):
    original_value = hypothesis.internal.observability.OBSERVABILITY_COLLECT_COVERAGE
    hypothesis.internal.observability.OBSERVABILITY_COLLECT_COVERAGE = value
    try:
        yield
    finally:
        hypothesis.internal.observability.OBSERVABILITY_COLLECT_COVERAGE = (
            original_value
        )


@skipif_threading
def test_observability_callbacks():
    def f(observation):
        pass

    def g(observation):
        pass

    thread_id = threading.get_ident()

    with restore_callbacks():
        assert not observability_enabled()

        add_observability_callback(f)
        assert _callbacks == {thread_id: [f]}
        assert observability_enabled()

        add_observability_callback(g)
        assert _callbacks == {thread_id: [f, g]}
        assert observability_enabled()

        remove_observability_callback(g)
        assert _callbacks == {thread_id: [f]}
        assert observability_enabled()

        remove_observability_callback(g)
        assert _callbacks == {thread_id: [f]}
        assert observability_enabled()

        remove_observability_callback(f)
        assert _callbacks == {}
        assert not observability_enabled()


def test_observability_config_union():
    def f(observation):
        pass

    def g(observation):
        pass

    a = ObservabilityConfig(coverage=False, choices=True, callbacks=(f,))
    b = ObservabilityConfig(coverage=True, choices=False, callbacks=(f, g))
    union = ObservabilityConfig(coverage=True, choices=True, callbacks=(f, g))
    both = ObservabilityConfig(coverage=Coverage.BRANCHES) | ObservabilityConfig()
    assert both.coverage == Coverage.LINES | Coverage.BRANCHES

    assert a | None == a
    assert None | a == a
    assert a | b == union
    assert b | a == union

    with pytest.raises(TypeError):
        a | 42


def test_observability_config_accepts_list_of_callbacks():
    from_list = ObservabilityConfig(callbacks=[print])
    from_tuple = ObservabilityConfig(callbacks=(print,))
    assert from_list == from_tuple
    assert hash(from_list) == hash(from_tuple)

    default = ObservabilityConfig()
    assert (from_list | default).callbacks == (print, deliver_to_file)
    assert (default | from_list).callbacks == (deliver_to_file, print)


@skipif_threading
@pytest.mark.parametrize("all_threads", [False, True])
def test_deliver_observation_deduplicates_config_callbacks(all_threads):
    calls = []

    def f(observation, thread_id=None):
        calls.append(observation)

    observation = _info_observation("deduplicated")
    config = ObservabilityConfig(callbacks=(f,))

    with with_observability_callback(f, all_threads=all_threads):
        deliver_observation(observation, config)
    assert calls == [observation]

    deliver_observation(observation, config)
    assert calls == [observation, observation]


@skipif_threading
def test_current_observability_config():
    with restore_callbacks():
        _callbacks.clear()
        _callbacks_all_threads.clear()
        assert ObservabilityConfig.current() is None

        with with_observability_callback(lambda observation: None):
            assert ObservabilityConfig.current() == ObservabilityConfig(
                coverage=hypothesis.internal.observability.OBSERVABILITY_COLLECT_COVERAGE,
                choices=hypothesis.internal.observability.OBSERVABILITY_CHOICES,
                callbacks=(),
            )


def test_settings_observability_validation():
    assert settings(observability=True).observability == ObservabilityConfig()
    assert settings(observability=False).observability is None
    assert settings(observability=None).observability is None

    config = ObservabilityConfig(coverage=False, callbacks=(print,))
    assert settings(observability=config).observability == config

    with pytest.raises(InvalidArgument):
        settings(observability="an invalid value")
    with pytest.raises(InvalidArgument):
        # requires at least one callback when used in settings
        settings(observability=ObservabilityConfig(callbacks=()))


def test_public_observability_module():
    public = hypothesis.observability
    internal = hypothesis.internal.observability
    assert public.__all__
    for name in public.__all__:
        assert getattr(public, name) is getattr(internal, name)


def test_settings_observability_delivers_to_callbacks():
    observations = []

    @settings(
        observability=ObservabilityConfig(
            coverage=False, choices=True, callbacks=(observations.append,)
        ),
        database=None,
        max_examples=5,
    )
    @given(st.integers())
    def f(n):
        pass

    f()

    testcases = [o for o in observations if o.type == "test_case"]
    assert testcases
    # choices=True collects the choice sequence; coverage=False disables coverage
    assert all(o.metadata.choice_nodes is not None for o in testcases)
    assert all(o.coverage is None for o in testcases)
    assert [o.title for o in observations if o.type == "info"] == [
        "Hypothesis Statistics"
    ]


@skipif_threading
def test_observability_callbacks_all_threads():
    thread_id = threading.get_ident()

    def f(observation, thread_id):
        pass

    with restore_callbacks():
        assert not observability_enabled()

        add_observability_callback(f, all_threads=True)
        assert _callbacks_all_threads == [f]
        assert _callbacks == {}
        assert observability_enabled()

        add_observability_callback(f)
        assert _callbacks_all_threads == [f]
        assert _callbacks == {thread_id: [f]}
        assert observability_enabled()

        # remove_observability_callback removes it both from per-thread and
        # all_threads. The semantics of duplicated callbacks is weird enough
        # that I don't want to commit to anything here, so I'm leaving this as
        # somewhat undefined behavior, and recommending that users simply not
        # register a callback both normally and for all threads.
        remove_observability_callback(f)
        assert _callbacks_all_threads == []
        assert _callbacks == {}
        assert not observability_enabled()


@checks_deprecated_behaviour
def test_testcase_callbacks_deprecation_bool():
    bool(TESTCASE_CALLBACKS)


@checks_deprecated_behaviour
def test_testcase_callbacks_deprecation_append():
    with restore_callbacks():
        TESTCASE_CALLBACKS.append(lambda x: None)


@checks_deprecated_behaviour
def test_testcase_callbacks_deprecation_remove():
    with restore_callbacks():
        TESTCASE_CALLBACKS.remove(lambda x: None)


def test_testcase_callbacks():
    def f(observation):
        pass

    def g(observation):
        pass

    thread_id = threading.get_ident()

    with restore_callbacks(), warnings.catch_warnings():
        # ignore TESTCASE_CALLBACKS deprecation warnings
        warnings.simplefilter("ignore")

        assert not bool(TESTCASE_CALLBACKS)
        add_observability_callback(f)
        assert _callbacks == {thread_id: [f]}

        assert bool(TESTCASE_CALLBACKS)
        add_observability_callback(g)
        assert _callbacks == {thread_id: [f, g]}

        assert bool(TESTCASE_CALLBACKS)
        remove_observability_callback(g)
        assert _callbacks == {thread_id: [f]}

        assert bool(TESTCASE_CALLBACKS)
        remove_observability_callback(f)
        assert _callbacks == {}

        assert not bool(TESTCASE_CALLBACKS)


def test_only_receives_callbacks_from_this_thread():
    @given(st.integers())
    def g(n):
        pass

    def test():
        count_observations = 0

        def callback(observation):
            nonlocal count_observations
            count_observations += 1

        add_observability_callback(callback)

        with warnings.catch_warnings():
            g()

        # one per example, plus one for the overall run
        assert count_observations == settings().max_examples + 1

    with (
        restore_callbacks(),
        # Observability tries to record coverage, but we don't currently
        # support concurrent coverage collection, and issue a warning instead.
        #
        # I tried to fix this with:
        #
        #    warnings.filterwarnings(
        #        "ignore", message=r".*tool id \d+ is already taken by tool scrutineer.*"
        #    )
        #
        # but that had a race condition somehow and sometimes still didn't work?? The
        # warnings module is not thread-safe until 3.14, I think.
        with_collect_coverage(value=False),
    ):
        run_concurrently(test, n=5)


def test_all_threads_callback():
    n_threads = 5

    # thread_id: count
    calls = defaultdict(int)

    def global_callback(observation, thread_id):
        assert isinstance(observation, (TestCaseObservation, InfoObservation))
        assert isinstance(thread_id, int)

        calls[thread_id] += 1

    @given(st.integers())
    def f(n):
        pass

    with (
        with_collect_coverage(value=False),
        with_observability_callback(global_callback, all_threads=True),
    ):
        run_concurrently(f, n=n_threads)

    assert len(calls) == n_threads
    assert all(count == (settings().max_examples + 1) for count in calls.values())


@pytest.fixture
def observed_dir(tmp_path, monkeypatch):
    previous_home_dir = configuration.storage_directory().path
    configuration.set_hypothesis_home_dir(tmp_path)
    # don't report our temporary files at the end of the test session
    monkeypatch.setattr(hypothesis.internal.observability, "_WROTE_TO", set())
    try:
        yield tmp_path / "observed"
    finally:
        configuration.set_hypothesis_home_dir(previous_home_dir)


def _info_observation(title):
    return InfoObservation(
        type="info",
        property="test_deliver_to_file",
        run_start=0.0,
        title=title,
        content="x" * 1000,
    )


def _delivered_titles(observed_dir):
    lines = []
    for p in observed_dir.glob("*_info.jsonl"):
        lines.extend(p.read_text(encoding="utf-8").splitlines())
    return [json.loads(line)["title"] for line in lines]


def test_deliver_to_file_from_many_threads(observed_dir):
    n_threads = 8
    n_observations = 200

    def deliver():
        thread_id = threading.get_ident()
        for i in range(n_observations):
            deliver_to_file(_info_observation(f"{thread_id}-{i}"))

    run_concurrently(deliver, n=n_threads)

    titles = _delivered_titles(observed_dir)
    assert len(titles) == len(set(titles)) == n_threads * n_observations

    # observations from each thread are written in the order they were delivered
    by_thread = defaultdict(list)
    for title in titles:
        thread_id, i = title.split("-")
        by_thread[thread_id].append(int(i))
    assert all(ns == sorted(ns) for ns in by_thread.values())


class _LockWithReleaseHook:
    def __init__(self, on_release):
        self._lock = threading.Lock()
        self._on_release = on_release

    def acquire(self, *, blocking):
        return self._lock.acquire(blocking=blocking)

    def release(self):
        on_release, self._on_release = self._on_release, None
        if on_release is not None:
            on_release()
        self._lock.release()


@skipif_emscripten
def test_deliver_to_file_writes_observations_enqueued_while_finishing(
    observed_dir, monkeypatch
):
    # Another thread delivers an observation after the writer has emptied the
    # queue, but before it releases the lock.  That thread can't take the lock,
    # so the writer must notice the new observation and write it too.
    def deliver_from_another_thread():
        t = threading.Thread(
            target=deliver_to_file, args=(_info_observation("second"),)
        )
        t.start()
        t.join()

    path = observed_dir / f"{date.today().isoformat()}_info.jsonl"
    monkeypatch.setattr(
        hypothesis.internal.observability,
        "_deliver_to_file_queues",
        {path: (_LockWithReleaseHook(deliver_from_another_thread), deque())},
    )

    deliver_to_file(_info_observation("first"))

    assert _delivered_titles(observed_dir) == ["first", "second"]


def test_evicts_only_old_observations(tmp_path):
    old = tmp_path / f"{date.today() - timedelta(days=9)}_testcases.jsonl"
    recent = tmp_path / f"{date.today() - timedelta(days=7)}_testcases.jsonl"
    for p in (old, recent):
        p.touch()

    _evict_old_observations(tmp_path)

    assert not old.exists()
    assert recent.exists()


def test_failing_explicit_example_is_reported_as_failed():
    @example(1)
    @example(2)
    @settings(database=None)
    @given(st.integers())
    def f(x):
        assert x != 2

    with capture_observations() as observations, pytest.raises(AssertionError):
        f()

    passed, failed = (
        tc for tc in observations if tc.how_generated == "explicit example"
    )
    assert passed.status == "passed"
    assert failed.status == "failed"
    assert failed.status_reason.startswith("AssertionError at ")
    assert "assert x != 2" in failed.metadata.traceback
    assert failed.metadata.reproduction_decorator is None


class BadRepr:
    def __repr__(self):
        raise ValueError


def test_bad_repr_does_not_fail_the_test():
    @given(st.sampled_from([BadRepr(), BadRepr()]))
    def f(x):
        pass

    with capture_observations() as observations:
        f()

    test_cases = [tc for tc in observations if tc.type == "test_case"]
    assert {tc.status for tc in test_cases} == {"passed"}
    expected = {"f(...)"}
    if settings.get_current_profile_name() == "crosshair":
        expected.add("f(\n    x=<symbolic>,\n)")
    assert {tc.representation for tc in test_cases} == expected
