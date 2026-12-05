# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""This module provides support for a stateful style of testing, where tests
attempt to find a sequence of operations that cause a breakage rather than just
a single value.

Notably, the set of steps available at any point may depend on the
execution to date.
"""

import collections
import dataclasses
import inspect
import unittest
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from io import StringIO
from time import perf_counter
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Final,
    Literal,
    Never,
    TypeGuard,
    TypeVar,
    cast,
    overload,
)

from hypothesis import strategies as st
from hypothesis._settings import HealthCheck, Phase, Verbosity, settings as Settings
from hypothesis.control import _current_build_context, current_build_context
from hypothesis.core import TestFunc, given
from hypothesis.errors import (
    FlakyStrategyDefinition,
    InvalidArgument,
    InvalidDefinition,
)
from hypothesis.internal import locbias
from hypothesis.internal.compat import add_note, batched
from hypothesis.internal.conjecture.engine import BUFFER_SIZE
from hypothesis.internal.conjecture.junkdrawer import gc_cumulative_time
from hypothesis.internal.conjecture.utils import calc_label_from_name
from hypothesis.internal.healthcheck import fail_health_check
from hypothesis.internal.observability import PredicateCounts, observability_enabled
from hypothesis.internal.reflection import (
    function_digest,
    get_pretty_function_description,
    nicerepr,
    proxies,
)
from hypothesis.internal.validation import check_type
from hypothesis.reporting import current_verbosity, report
from hypothesis.statistics import collector
from hypothesis.strategies._internal.featureflags import FeatureFlags, FeatureStrategy
from hypothesis.strategies._internal.strategies import (
    Ex,
    OneOfStrategy,
    SampledFromStrategy,
    SearchStrategy,
    check_strategy,
    current_filter_call_site,
    filter_not_satisfied,
)
from hypothesis.utils.deprecation import note_deprecation
from hypothesis.vendor.pretty import RepresentationPrinter

if TYPE_CHECKING:
    from collections import defaultdict

    from hypothesis.internal.conjecture.data import ConjectureData

    # closure type returned by `RuleBasedStateMachine._to_test_case`
    class _StateMachineTestCase(unittest.TestCase):
        settings: ClassVar[Settings]

        def runTest(self) -> None: ...


T = TypeVar("T")
STATE_MACHINE_RUN_LABEL: Final[int] = calc_label_from_name("another state machine step")


def _is_singleton(obj: object) -> bool:
    """
    Returns True if two separately created instances of v will have the same id
    (due to interning).
    """
    # The range [-5, 256] is a cpython implementation detail. This may not work
    # well on other platforms.
    if isinstance(obj, int) and -5 <= obj <= 256:
        return True
    # cpython also interns compile-time strings, but let's just ignore those for
    # now.
    return isinstance(obj, bool) or obj is None


class _OmittedArgument:
    """Sentinel class to prevent overlapping overloads in type hints. See comments
    above the overloads of @rule."""


class TestCaseProperty:  # pragma: no cover
    def __get__(
        self,
        obj: "RuleBasedStateMachine | None",
        typ: type["RuleBasedStateMachine"] | None = None,
    ) -> type["_StateMachineTestCase"]:
        if obj is not None:
            typ = type(obj)
        assert typ is not None
        return typ._to_test_case()

    def __set__(self, obj: Never, value: Never) -> Never:
        raise AttributeError("Cannot set TestCase")

    def __delete__(self, obj: Never) -> Never:
        raise AttributeError("Cannot delete TestCase")


def get_state_machine_test(
    state_machine_factory: type["RuleBasedStateMachine"],
    *,
    settings: Settings | None = None,
    _min_steps: int = 0,
    _flaky_state: dict[str, bool] | None = None,
) -> Callable[..., None]:
    # This function is split out from run_state_machine_as_test so that
    # HypoFuzz can get and call the test function directly.
    settings = _resolve_settings(state_machine_factory, settings)
    check_type(int, _min_steps, "_min_steps")
    if _min_steps < 0:
        # Because settings can vary via e.g. profiles, settings.stateful_step_count
        # overrides this argument and we don't bother cross-validating.
        raise InvalidArgument(f"_min_steps={_min_steps} must be non-negative.")
    _flaky_state = _flaky_state or {}

    @settings
    @given(st.data())
    def run_state_machine(data):
        cd = data.conjecture_data
        machine: RuleBasedStateMachine = state_machine_factory()
        check_type(RuleBasedStateMachine, machine, "state_machine_factory()")
        cd.hypothesis_runner = machine
        machine._observability_predicates = cd._observability_predicates  # alias
        loc_probe = locbias.probing()
        if loc_probe is not None:
            loc_probe.machine_type = type(machine)

        print_steps = (
            current_build_context().is_final or current_verbosity() >= Verbosity.debug
        )
        cd._stateful_repr_parts = []

        def output(s):
            if print_steps:
                report(s)
            cd._stateful_repr_parts.append(s)

        try:
            output(f"state = {machine.__class__.__name__}()")
            machine.check_invariants(settings, output, cd._stateful_run_times)
            max_steps = settings.stateful_step_count
            steps_run = 0

            while True:
                # We basically always want to run the maximum number of steps,
                # but need to leave a small probability of terminating early
                # in order to allow for reducing the number of steps once we
                # find a failing test case, so we stop with probability of
                # 2 ** -16 during normal operation but force a stop when we've
                # generated enough steps.
                cd.start_span(STATE_MACHINE_RUN_LABEL)
                must_stop = None
                if steps_run >= max_steps:
                    must_stop = True
                elif steps_run <= _min_steps:
                    must_stop = False
                elif cd.length > (0.8 * BUFFER_SIZE):
                    # Better to stop after fewer steps, than always overrun and retry.
                    # See https://github.com/HypothesisWorks/hypothesis/issues/3618
                    must_stop = True

                start_draw = perf_counter()
                start_gc = gc_cumulative_time()
                if cd.draw_boolean(p=2**-16, forced=must_stop):
                    break
                steps_run += 1

                # Choose a rule to run, preferring an initialize rule if there are
                # any which have not been run yet.
                _flaky_state["selecting_rule"] = True
                if machine._initialize_rules_to_run:
                    init_rules = [
                        st.tuples(st.just(rule), st.fixed_dictionaries(rule.arguments))
                        for rule in machine._initialize_rules_to_run
                    ]
                    rule, data = cd.draw(st.one_of(init_rules))
                    machine._initialize_rules_to_run.remove(rule)
                else:
                    rule, data = cd.draw(machine._rules_strategy)
                _flaky_state["selecting_rule"] = False
                draw_label = f"generate:rule:{rule.function.__name__}"
                cd.draw_times.setdefault(draw_label, 0.0)
                in_gctime = gc_cumulative_time() - start_gc
                cd.draw_times[draw_label] += perf_counter() - start_draw - in_gctime

                # Pretty-print the values this rule was called with *before* calling
                # _add_results_to_targets, to avoid printing arguments which are also
                # a return value using the variable name they are assigned to.
                # See https://github.com/HypothesisWorks/hypothesis/issues/2341
                if print_steps or observability_enabled():
                    data_to_print = {
                        k: machine._pretty_print(v) for k, v in data.items()
                    }

                # Assign 'result' here in case executing the rule fails below
                result = multiple()
                try:
                    data = dict(data)
                    for k, v in list(data.items()):
                        if isinstance(v, VarReference):
                            data[k] = machine.names_to_values[v.name]
                        elif isinstance(v, list) and all(
                            isinstance(item, VarReference) for item in v
                        ):
                            data[k] = [machine.names_to_values[item.name] for item in v]

                    label = f"execute:rule:{rule.function.__name__}"
                    start = perf_counter()
                    start_gc = gc_cumulative_time()
                    if loc_probe is None:
                        result = rule.function(machine, **data)
                    else:
                        loc_probe.start()
                        try:
                            result = rule.function(machine, **data)
                        except BaseException:
                            # A rule that raised (most often a failed assume())
                            # tells us nothing about its size.
                            loc_probe.abort()
                            raise
                        loc_probe.stop(rule.function.__name__)
                    in_gctime = gc_cumulative_time() - start_gc
                    cd._stateful_run_times[label] += perf_counter() - start - in_gctime

                    if rule.targets:
                        if isinstance(result, MultipleResults):
                            machine._add_results_to_targets(rule.targets, result.values)
                        else:
                            machine._add_results_to_targets(rule.targets, [result])
                    elif result is not None:
                        fail_health_check(
                            settings,
                            "Rules should return None if they have no target bundle, "
                            f"but {rule.function.__qualname__} returned {result!r}",
                            HealthCheck.return_value,
                        )
                finally:
                    if print_steps or observability_enabled():
                        # 'result' is only used if the step has target bundles.
                        # If it does, and the result is a 'MultipleResult',
                        # then 'print_step' prints a multi-variable assignment.
                        output(machine._repr_step(rule, data_to_print, result))
                machine.check_invariants(settings, output, cd._stateful_run_times)
                cd.stop_span()
        finally:
            output("state.teardown()")
            machine.teardown()

    # Use a machine digest to identify stateful tests in the example database
    run_state_machine.hypothesis.inner_test._hypothesis_internal_add_digest = (  # type: ignore[attr-defined]
        function_digest(state_machine_factory)
    )
    # Copy some attributes so @seed and @reproduce_failure "just work"
    run_state_machine._hypothesis_internal_use_seed = getattr(  # type: ignore[attr-defined]
        state_machine_factory, "_hypothesis_internal_use_seed", None
    )
    run_state_machine._hypothesis_internal_use_reproduce_failure = getattr(  # type: ignore[attr-defined]
        state_machine_factory, "_hypothesis_internal_use_reproduce_failure", None
    )
    run_state_machine._hypothesis_internal_print_given_args = False  # type: ignore[attr-defined]
    return run_state_machine


def run_state_machine_as_test(
    state_machine_factory: type["RuleBasedStateMachine"],
    *,
    settings: Settings | None = None,
    _min_steps: int = 0,
) -> None:
    """Run a state machine definition as a test, either silently doing nothing
    or printing a minimal breaking program and raising an exception.

    state_machine_factory is anything which returns an instance of
    RuleBasedStateMachine when called with no arguments - it can be a class or a
    function. settings will be used to control the execution of the test.
    """
    settings = _resolve_settings(state_machine_factory, settings)
    if (
        Phase.generate in settings.phases
        # LOC weighting is a heuristic for random generation.  Other backends
        # (e.g. symbolic execution with crosshair) choose values themselves,
        # and may trace the code under test themselves.
        and settings.backend == "hypothesis"
        and not getattr(
            state_machine_factory, "_hypothesis_internal_use_reproduce_failure", None
        )
        and locbias.needs_probe(state_machine_factory, settings.max_examples)
    ):
        _run_loc_probe(state_machine_factory, settings)
    flaky_state = {"selecting_rule": False}
    state_machine_test = get_state_machine_test(
        state_machine_factory,
        settings=settings,
        _min_steps=_min_steps,
        _flaky_state=flaky_state,
    )
    try:
        state_machine_test()
    except FlakyStrategyDefinition as err:
        if flaky_state["selecting_rule"]:
            add_note(
                err,
                "while selecting a rule to run. This is usually caused by "
                "a flaky precondition, or a bundle that was unexpectedly empty.",
            )
        raise


def _resolve_settings(
    state_machine_factory: type["RuleBasedStateMachine"], settings: Settings | None
) -> Settings:
    if settings is None:
        try:
            settings = state_machine_factory.TestCase.settings
            check_type(Settings, settings, "state_machine_factory.TestCase.settings")
        except AttributeError:
            settings = Settings(deadline=None, suppress_health_check=list(HealthCheck))
    check_type(Settings, settings, "settings")
    return settings


def _run_loc_probe(
    state_machine_factory: type["RuleBasedStateMachine"], settings: Settings
) -> None:
    # See hypothesis.internal.locbias.  Run a few examples with the usual
    # uniform rule selection while measuring the code under each rule.
    # Nothing the probe finds is reported: any failure will be found again,
    # or not, by the real run on its own merits.
    probe_settings = Settings(
        settings,
        max_examples=locbias.PROBE_EXAMPLES,
        database=None,
        phases=(Phase.generate,),
        deadline=None,
        verbosity=Verbosity.quiet,
        suppress_health_check=list(HealthCheck),
        print_blob=False,
    )
    locbias.begin_probe(state_machine_factory)
    try:
        # The probe is not the user's test run: keep it out of statistics.
        with collector.with_value(None):
            get_state_machine_test(state_machine_factory, settings=probe_settings)()
    except (KeyboardInterrupt, SystemExit):  # pragma: no cover
        raise
    except BaseException:
        # Including e.g. pytest.fail() and pytest.skip(), which deliberately
        # do not derive from Exception.
        pass
    finally:
        locbias.end_probe()


class StateMachineMeta(type):
    def __setattr__(cls, name: str, value: Any) -> None:
        if name == "settings" and isinstance(value, Settings):
            descr = f"settings({value.show_changed()})"
            raise AttributeError(
                f"Assigning {cls.__name__}.settings = {descr} does nothing. Assign "
                f"to {cls.__name__}.TestCase.settings, or use @{descr} as a decorator "
                f"on the {cls.__name__} class."
            )
        return super().__setattr__(name, value)


@dataclass(slots=True, frozen=True)
class _SetupState:
    rules: list["Rule"]
    invariants: list["Invariant"]
    initializers: list["Rule"]


class RuleBasedStateMachine(metaclass=StateMachineMeta):
    """A RuleBasedStateMachine gives you a structured way to define state machines.

    The idea is that a state machine carries the system under test and some supporting
    data. This data can be stored in instance variables or
    divided into Bundles. The state machine has a set of rules which may read data
    from bundles (or just from normal strategies), push data onto
    bundles, change the state of the machine, or verify properties.
    At any given point a random applicable rule will be executed.
    """

    _setup_state_per_class: ClassVar[dict[type, _SetupState]] = {}
    _test_case: ClassVar[type["_StateMachineTestCase"]]

    rules: list["Rule"]
    invariants: list["Invariant"]
    bundles: dict[str, list["VarReference"]]
    names_counters: collections.Counter[str]
    names_list: list[str]
    names_to_values: dict[str, Any]

    _observability_predicates: "defaultdict[str, PredicateCounts]"

    def __init__(self) -> None:
        setup_state = self.setup_state()
        if not setup_state.rules:
            raise InvalidDefinition(
                f"State machine {type(self).__name__} defines no rules"
            )

        if isinstance(s := vars(type(self)).get("settings"), Settings):
            tname = type(self).__name__
            descr = f"settings({s.show_changed()})"
            raise InvalidDefinition(
                f"Assigning settings = {descr} as a class attribute does nothing. "
                f"Assign to {tname}.TestCase.settings, or use @{descr} as a decorator "
                f"on the {tname} class."
            )

        self.rules = setup_state.rules
        self.invariants = setup_state.invariants
        # copy since we pop from this as we run initialize rules.
        self._initialize_rules_to_run = setup_state.initializers.copy()

        self.bundles = {}
        self.names_counters = collections.Counter()
        self.names_list = []
        self.names_to_values = {}
        self.__stream = StringIO()
        self.__printer = RepresentationPrinter(
            self.__stream, context=_current_build_context.value
        )
        self._rules_strategy = RuleStrategy(self)

    def _pretty_print(self, value):
        if isinstance(value, VarReference):
            return value.name
        elif isinstance(value, list) and all(
            isinstance(item, VarReference) for item in value
        ):
            return "[" + ", ".join([item.name for item in value]) + "]"
        self.__stream.seek(0)
        self.__stream.truncate(0)
        self.__printer.output_width = 0
        self.__printer.buffer_width = 0
        self.__printer.buffer.clear()
        self.__printer.pretty(value)
        self.__printer.flush()
        return self.__stream.getvalue()

    def __repr__(self) -> str:
        return f"{type(self).__name__}({nicerepr(self.bundles)})"

    def _new_name(self, target):
        result = f"{target}_{self.names_counters[target]}"
        self.names_counters[target] += 1
        self.names_list.append(result)
        return result

    def _last_names(self, n: int) -> list[str]:
        len_ = len(self.names_list)
        assert len_ >= n
        return self.names_list[len_ - n :]

    def bundle(self, name: str) -> list["VarReference"]:
        return self.bundles.setdefault(name, [])

    @classmethod
    def setup_state(cls) -> _SetupState:
        try:
            return cls._setup_state_per_class[cls]
        except KeyError:
            pass

        rules: list[Rule] = []
        initializers: list[Rule] = []
        invariants: list[Invariant] = []

        for _name, f in inspect.getmembers(cls):
            rule = getattr(f, RULE_MARKER, None)
            initializer = getattr(f, INITIALIZE_RULE_MARKER, None)
            invariant = getattr(f, INVARIANT_MARKER, None)
            if rule is not None:
                rules.append(rule)
            if initializer is not None:
                initializers.append(initializer)
            if invariant is not None:
                invariants.append(invariant)

            if (
                getattr(f, PRECONDITIONS_MARKER, None) is not None
                and rule is None
                and invariant is None
            ):
                raise InvalidDefinition(
                    f"{_rule_qualname(f)} has been decorated with @precondition, "
                    "but not @rule (or @invariant), which is not allowed. A "
                    "precondition must be combined with a rule or an invariant, "
                    "since it has no effect alone."
                )

        state = _SetupState(
            rules=rules, initializers=initializers, invariants=invariants
        )
        cls._setup_state_per_class[cls] = state
        return state

    def _repr_step(self, rule: "Rule", data: Any, result: Any) -> str:
        output_assignment = ""
        extra_assignment_lines = []
        if rule.targets:
            number_of_results = (
                len(result.values) if isinstance(result, MultipleResults) else 1
            )
            number_of_last_names = len(rule.targets) * number_of_results
            last_names = self._last_names(number_of_last_names)
            if isinstance(result, MultipleResults):
                if len(result.values) == 1:
                    # len-1 tuples
                    output_per_target = [f"({name},)" for name in last_names]
                    output_assignment = " = ".join(output_per_target) + " = "
                elif result.values:
                    # multiple values, multiple targets -- use the first target
                    # for the assignment from function, and do the other target
                    # assignments on separate lines
                    names_per_target = list(batched(last_names, number_of_results))
                    first_target_output = ", ".join(names_per_target[0])
                    output_assignment = first_target_output + " = "
                    for other_target_names in names_per_target[1:]:
                        other_target_output = ", ".join(other_target_names)
                        extra_assignment_lines.append(
                            other_target_output + " = " + first_target_output
                        )
            else:
                output_assignment = " = ".join(last_names) + " = "
        args = ", ".join(f"{k}={v}" for k, v in data.items())
        output_line = f"{output_assignment}state.{rule.function.__name__}({args})"
        return "\n".join([output_line] + extra_assignment_lines)

    def _add_results_to_targets(self, targets, results):
        # Note, the assignment order here is reflected in _repr_step
        for target in targets:
            for result in results:
                name = self._new_name(target)

                def printer(obj, p, cycle, name=name):
                    return p.text(name)

                # see
                # https://github.com/HypothesisWorks/hypothesis/pull/4266#discussion_r1949619102
                if not _is_singleton(result):
                    self.__printer.singleton_pprinters.setdefault(id(result), printer)
                self.names_to_values[name] = result
                self.bundles.setdefault(target, []).append(VarReference(name))

    def check_invariants(
        self,
        settings: Settings,
        output: Callable[[str], object],
        runtimes: dict[str, float],
    ) -> None:
        for invar in self.invariants:
            if self._initialize_rules_to_run and not invar.check_during_init:
                continue
            if not all(precond(self) for precond in invar.preconditions):
                continue
            name = invar.function.__name__
            if (
                current_build_context().is_final
                or settings.verbosity >= Verbosity.debug
                or observability_enabled()
            ):
                output(f"state.{name}()")
            start = perf_counter()
            result = invar.function(self)
            runtimes[f"execute:invariant:{name}"] += perf_counter() - start
            if result is not None:
                fail_health_check(
                    settings,
                    "The return value of an @invariant is always ignored, but "
                    f"{invar.function.__qualname__} returned {result!r} "
                    "instead of None",
                    HealthCheck.return_value,
                )

    def teardown(self) -> None:
        """Called after a run has finished executing to clean up any necessary
        state.

        Does nothing by default.
        """

    TestCase = TestCaseProperty()

    @classmethod
    def _to_test_case(cls) -> type["_StateMachineTestCase"]:
        # Stored on the class itself (not inherited, hence __dict__) so that the
        # TestCase and any settings assigned to it live exactly as long as cls.
        try:
            return cls.__dict__["_test_case"]
        except KeyError:
            pass

        class StateMachineTestCase(unittest.TestCase):
            settings = Settings(deadline=None, suppress_health_check=list(HealthCheck))

            def runTest(self):
                run_state_machine_as_test(cls, settings=self.settings)

            runTest.is_hypothesis_test = True  # type: ignore[attr-defined]
            runTest._hypothesis_state_machine_class = cls  # type: ignore[attr-defined]

        StateMachineTestCase.__name__ = cls.__name__ + ".TestCase"
        StateMachineTestCase.__qualname__ = cls.__qualname__ + ".TestCase"
        cls._test_case = cast("type[_StateMachineTestCase]", StateMachineTestCase)
        return cls._test_case


@dataclass(slots=True, frozen=False)
class Rule:
    targets: Any
    function: Any
    arguments: Any
    preconditions: Any
    bundles: tuple["Bundle", ...] = field(init=False)
    _cached_hash: int | None = field(init=False, default=None)
    _cached_repr: str | None = field(init=False, default=None)
    arguments_strategies: dict[Any, Any] = field(init=False, default_factory=dict)

    def __post_init__(self):
        bundles = []
        for k, v in sorted(self.arguments.items()):
            if isinstance(v, Bundle):
                bundles.append(v)
                # We use a VarReference so that the printed reproduction refers to
                # values by their variable names, except when a map transform is
                # involved, in which case the value passed to the rule is not the one
                # stored on the machine and we want to draw the transformed value
                # directly instead of a reference.
                draw_references = all(
                    name == "filter" for name, *_ in v._transformations
                )
                v = Bundle(
                    v.name,
                    consume=v.consume,
                    draw_references=draw_references,
                    transformations=v._transformations,
                )
            self.arguments_strategies[k] = v
        self.bundles = tuple(bundles)

    def __repr__(self) -> str:
        if self._cached_repr is None:
            bits = [
                f"{field.name}="
                f"{get_pretty_function_description(getattr(self, field.name))}"
                for field in dataclasses.fields(self)
                if getattr(self, field.name)
            ]
            self._cached_repr = f"{self.__class__.__name__}({', '.join(bits)})"
        return self._cached_repr

    def __hash__(self):
        # sampled_from uses hash in calc_label, and we want this to be fast when
        # sampling stateful rules, so we cache here.
        if self._cached_hash is None:
            self._cached_hash = hash(
                (
                    self.targets,
                    self.function,
                    tuple(self.arguments.items()),
                    self.preconditions,
                    self.bundles,
                )
            )
        return self._cached_hash


self_strategy: Final[SearchStrategy[Any]] = st.runner()


class _BundleSampler(SampledFromStrategy):
    """A single draw from the current contents of a Bundle.

    A Bundle's elements are only known at draw time, so Bundle.do_draw
    constructs a throwaway instance of this strategy for each draw, passing
    (position, reference) pairs as the elements.

    The throwaway instance is also what makes bundle draws thread-safe:
    Bundle and its Rule-created copies are shared by every instance of the
    machine class, so per-draw state must live here and never on them.
    """

    def __init__(self, machine, elements, *, force_repr, transformations):
        super().__init__(
            elements, force_repr=force_repr, transformations=transformations
        )
        self.machine = machine

    def _transform(self, element, *, data):
        # Filter and map transformations apply to the value, which we look up
        # lazily so that untested elements cost nothing; the position and
        # reference ride along so that Bundle.do_draw can consume the chosen
        # element and refer to it by name.
        position, reference = element
        result = super()._transform(
            self.machine.names_to_values[reference.name], data=data
        )
        if result is filter_not_satisfied:
            return filter_not_satisfied
        return (position, reference, result)


class Bundle(SearchStrategy[Ex]):
    """A collection of values for use in stateful testing.

    Bundles are a kind of strategy where values can be added by rules,
    and (like any strategy) used as inputs to future rules.

    The ``name`` argument they are passed is the they are referred to
    internally by the state machine; no two bundles may have
    the same name. It is idiomatic to use the attribute
    being assigned to as the name of the Bundle::

        class MyStateMachine(RuleBasedStateMachine):
            keys = Bundle("keys")

    Bundles can contain the same value more than once; this becomes
    relevant when using :func:`~hypothesis.stateful.consumes` to remove
    values again.

    If the ``consume`` argument is set to True, then all values that are
    drawn from this bundle will be consumed (as above) when requested.

    Bundles may be used with |.filter| and |.map| like any other
    strategy, and this composes with :func:`~hypothesis.stateful.consumes` in
    either order - e.g. ``consumes(b.filter(fn))`` and ``consumes(b).filter(fn)``
    are equivalent, and only ever consume the value which was actually drawn.
    """

    name: str
    consume: bool
    draw_references: bool

    @overload
    def __init__(
        self: "Bundle[VarReference]",
        name: str,
        *,
        consume: bool = False,
        draw_references: Literal[True],
        transformations: tuple[
            tuple[Literal["filter", "map"], Callable[[Any], Any], str | None], ...
        ] = (),
    ) -> None: ...
    @overload
    def __init__(
        self,
        name: str,
        *,
        consume: bool = False,
        draw_references: Literal[False] = False,
        transformations: tuple[
            tuple[Literal["filter", "map"], Callable[[Ex], Any], str | None], ...
        ] = (),
    ) -> None: ...
    def __init__(
        self,
        name: str,
        *,
        consume: bool = False,
        draw_references: bool = False,
        transformations: tuple[
            tuple[Literal["filter", "map"], Callable[[Any], Any], str | None], ...
        ] = (),
    ) -> None:
        super().__init__()
        self.name = name
        self.consume = consume
        self.draw_references = draw_references
        self._transformations = transformations

    def do_draw(self, data: "ConjectureData") -> Ex:
        machine = data.draw(self_strategy)
        bundle = machine.bundle(self.name)
        if not bundle:
            data.mark_invalid(f"Cannot draw from empty bundle {self.name!r}")
        # Shrink towards the right rather than the left. This makes it easier
        # to delete data generated earlier, as when the error is towards the
        # end there can be a lot of hard to remove padding. do_filtered_draw
        # shrinks the index towards zero, so we list the elements newest-first.
        sampler = _BundleSampler(
            machine,
            list(enumerate(bundle))[::-1],
            force_repr=self._base_repr(),
            transformations=self._transformations,
        )
        result = sampler.do_filtered_draw(data)
        if result is filter_not_satisfied:
            data.mark_invalid(
                f"Aborted test because unable to satisfy {self!r}",
                location=data.last_rejected_filter_location(),
            )
        position, reference, value = cast("tuple[int, VarReference, Any]", result)
        if self.consume:
            bundle.pop(position)  # pragma: no cover  # coverage is flaky here
        return cast("Ex", reference) if self.draw_references else value

    # We intercept .filter and .map, rather than relying on the generic
    # FilteredStrategy and MappedStrategy wrappers, so that transformations
    # apply within a single draw: the generic wrappers instead retry the whole
    # draw when a filter fails, consuming rejected values from consuming
    # bundles, and are opaque to the reference-drawing logic in Rule.
    def __with_transform(self, name, f, *, location=None):
        return Bundle(
            self.name,
            consume=self.consume,
            draw_references=self.draw_references,
            transformations=(*self._transformations, (name, f, location)),
        )

    @overload
    def map(
        self: "Bundle[VarReference]", pack: Callable[[Any], Any]
    ) -> "Bundle[VarReference]": ...
    @overload
    def map(self, pack: Callable[[Ex], T]) -> "Bundle[T]": ...
    def map(self, pack: Callable[[Any], Any]) -> "Bundle[Any]":
        return self.__with_transform("map", pack)

    @overload
    def filter(
        self: "Bundle[VarReference]", condition: Callable[[Any], Any]
    ) -> "Bundle[VarReference]": ...
    @overload
    def filter(self, condition: Callable[[Ex], TypeGuard[T]]) -> "Bundle[T]": ...
    @overload
    def filter(self, condition: Callable[[Ex], Any]) -> "Bundle[Ex]": ...
    def filter(self, condition: Callable[[Ex], Any]) -> "Bundle[Any]":
        return self.__with_transform(
            "filter", condition, location=current_filter_call_site()
        )

    def _base_repr(self):
        consume = ", consume=True" if self.consume else ""
        return f"Bundle(name={self.name!r}{consume})"

    def __repr__(self) -> str:
        transforms = "".join(
            f".{name}({get_pretty_function_description(f)})"
            for name, f, _ in self._transformations
        )
        return self._base_repr() + transforms

    def calc_is_empty(self, recur: Callable[[Any], bool]) -> Literal[False]:
        # We assume that a bundle will grow over time
        return False

    def is_currently_empty(self, data: "ConjectureData") -> bool:
        # ``self_strategy`` is an instance of the ``st.runner()`` strategy.
        # Hence drawing from it only returns the current state machine without
        # modifying the underlying choice sequence.
        machine = data.draw(self_strategy)
        return not bool(machine.bundle(self.name))

    def __hash__(self) -> int:
        # Making this hashable means we hit the fast path of "everything is
        # hashable" in st.sampled_from label calculation when sampling which rule
        # to invoke next.

        # Mix in "Bundle" for collision resistance
        return hash(("Bundle", self.name))


def consumes(bundle: Bundle[Ex]) -> SearchStrategy[Ex]:
    """When introducing a rule in a RuleBasedStateMachine, this function can
    be used to mark bundles from which each value used in a step with the
    given rule should be removed. This function returns a strategy object
    that can be manipulated and combined like any other.

    For example, a rule declared with

    ``@rule(value1=b1, value2=consumes(b2), value3=lists(consumes(b3)))``

    will consume a value from Bundle ``b2`` and several values from Bundle
    ``b3`` to populate ``value2`` and ``value3`` each time it is executed.
    """
    if not isinstance(bundle, Bundle):
        raise TypeError("Argument to be consumed must be a bundle.")
    return Bundle(bundle.name, consume=True, transformations=bundle._transformations)


@dataclass(slots=True, frozen=True)
class MultipleResults(Iterable[Ex]):
    values: tuple[Ex, ...]

    def __iter__(self) -> Iterator[Ex]:
        return iter(self.values)


def multiple(*args: T) -> MultipleResults[T]:
    """This function can be used to pass multiple results to the target(s) of
    a rule. Just use ``return multiple(result1, result2, ...)`` in your rule.

    It is also possible to use ``return multiple()`` with no arguments in
    order to end a rule without passing any result.
    """
    return MultipleResults(args)


def _convert_targets(targets, target):
    """Single validator and converter for target arguments."""
    if target is not None:
        if targets:
            raise InvalidArgument(
                f"Passing both targets={targets!r} and target={target!r} is "
                f"redundant - pass targets={(*targets, target)!r} instead."
            )
        targets = (target,)

    converted_targets = []
    for t in targets:
        if not isinstance(t, Bundle):
            msg = "Got invalid target %r of type %r, but all targets must be Bundles."
            if isinstance(t, OneOfStrategy):
                msg += (
                    "\nIt looks like you passed `one_of(a, b)` or `a | b` as "
                    "a target.  You should instead pass `targets=(a, b)` to "
                    "add the return value of this rule to both the `a` and "
                    "`b` bundles, or define a rule for each target if it "
                    "should be added to exactly one."
                )
            raise InvalidArgument(msg % (t, type(t)))
        while isinstance(t, Bundle):
            if t.consume:
                note_deprecation(
                    f"Using consumes({t.name}) doesn't makes sense in this context.  "
                    "This will be an error in a future version of Hypothesis.",
                    since="2021-09-08",
                    has_codemod=False,
                    stacklevel=2,
                )
            t = t.name
        converted_targets.append(t)
    return tuple(converted_targets)


RULE_MARKER = "hypothesis_stateful_rule"
INITIALIZE_RULE_MARKER = "hypothesis_stateful_initialize_rule"
PRECONDITIONS_MARKER = "hypothesis_stateful_preconditions"
INVARIANT_MARKER = "hypothesis_stateful_invariant"


_RuleType = Callable[..., MultipleResults[Ex] | Ex]
_RuleWrapper = Callable[[_RuleType[Ex]], _RuleType[Ex]]


def _rule_qualname(f: Any) -> str:
    # we define rules / invariants / initializes inside of wrapper functions, which
    # makes f.__qualname__ look like:
    #   test_precondition.<locals>.BadStateMachine.has_precondition_but_no_rule
    # which is not ideal. This function returns just
    #   BadStateMachine.has_precondition_but_no_rule
    # instead.
    return f.__qualname__.rsplit("<locals>.")[-1]


# We cannot exclude `target` or `targets` from any of these signatures because
# otherwise they would be matched against the `kwargs`, either leading to
# overlapping overloads of incompatible return types, or a concrete
# implementation that does not accept all overloaded variant signatures.
# Although it is possible to reorder the variants to fix the former, it will
# always lead to the latter, as then the omitted parameter could be typed as
# a `SearchStrategy`, which the concrete implementation does not accept.
#
# Omitted `targets` parameters, where the default value is used, are typed with
# a special `_OmittedArgument` type. We cannot type them as `tuple[()]`, because
# `tuple[()]` is a subtype of `Sequence[Bundle[Ex]]`, leading to signature
# overlaps with incompatible return types. The `_OmittedArgument` type will never be
# encountered at runtime, and exists solely to annotate the default of `targets`.
# PEP 661 (Sentinel Values) might provide a more elegant alternative in the future.
#
# We could've also annotated `targets` as `tuple[_OmittedArgument]`, but then when
# both `target` and `targets` are provided, mypy describes the type error as an
# invalid argument type for `targets` (expected `tuple[_OmittedArgument]`, got ...).
# By annotating it as a bare `_OmittedArgument` type, mypy's error will warn that
# there is no overloaded signature matching the call, which is more descriptive.
#
# When `target` xor `targets` is provided, the function to decorate must return
# a value whose type matches the one stored in the bundle. When neither are
# provided, the function to decorate must return nothing. There is no variant
# for providing `target` and `targets`, as these parameters are mutually exclusive.
@overload
def rule(
    *,
    targets: Sequence[Bundle[Ex]],
    target: None = ...,
    **kwargs: SearchStrategy,
) -> _RuleWrapper[Ex]: ...


@overload
def rule(
    *, target: Bundle[Ex], targets: _OmittedArgument = ..., **kwargs: SearchStrategy
) -> _RuleWrapper[Ex]: ...


@overload
def rule(
    *,
    target: None = ...,
    targets: _OmittedArgument = ...,
    **kwargs: SearchStrategy,
) -> Callable[[Callable[..., None]], Callable[..., None]]: ...


def rule(
    *,
    targets: Sequence[Bundle[Ex]] | _OmittedArgument = (),
    target: Bundle[Ex] | None = None,
    **kwargs: SearchStrategy,
) -> _RuleWrapper[Ex] | Callable[[Callable[..., None]], Callable[..., None]]:
    """Decorator for RuleBasedStateMachine. Any Bundle present in ``target`` or
    ``targets`` will define where the end result of this function should go. If
    both are empty then the end result will be discarded.

    ``target`` must be a Bundle, or if the result should be replicated to multiple
    bundles you can pass a tuple of them as the ``targets`` argument.
    It is invalid to use both arguments for a single rule.  If the result
    should go to exactly one of several bundles, define a separate rule for
    each case.

    kwargs then define the arguments that will be passed to the function
    invocation. If their value is a Bundle, or if it is ``consumes(b)``
    where ``b`` is a Bundle, then values that have previously been produced
    for that bundle will be provided. If ``consumes`` is used, the value
    will also be removed from the bundle.

    Any other kwargs should be strategies and values from them will be
    provided.
    """
    converted_targets = _convert_targets(targets, target)
    for k, v in kwargs.items():
        check_strategy(v, name=k)

    def accept(f):
        if getattr(f, INVARIANT_MARKER, None):
            raise InvalidDefinition(
                f"{_rule_qualname(f)} is used with both @rule and @invariant, "
                "which is not allowed. A function may be either a rule or an "
                "invariant, but not both."
            )
        existing_rule = getattr(f, RULE_MARKER, None)
        existing_initialize_rule = getattr(f, INITIALIZE_RULE_MARKER, None)
        if existing_rule is not None:
            raise InvalidDefinition(
                f"{_rule_qualname(f)} has been decorated with @rule twice, which is "
                "not allowed."
            )
        if existing_initialize_rule is not None:
            raise InvalidDefinition(
                f"{_rule_qualname(f)} has been decorated with both @rule and "
                "@initialize, which is not allowed."
            )

        preconditions = getattr(f, PRECONDITIONS_MARKER, ())
        rule = Rule(
            targets=converted_targets,
            arguments=kwargs,
            function=f,
            preconditions=preconditions,
        )

        @proxies(f)
        def rule_wrapper(*args, **kwargs):
            return f(*args, **kwargs)

        setattr(rule_wrapper, RULE_MARKER, rule)
        return rule_wrapper

    return accept


# See also comments of `rule`'s overloads.
@overload
def initialize(
    *,
    targets: Sequence[Bundle[Ex]],
    target: None = ...,
    **kwargs: SearchStrategy,
) -> _RuleWrapper[Ex]: ...


@overload
def initialize(
    *, target: Bundle[Ex], targets: _OmittedArgument = ..., **kwargs: SearchStrategy
) -> _RuleWrapper[Ex]: ...


@overload
def initialize(
    *,
    target: None = ...,
    targets: _OmittedArgument = ...,
    **kwargs: SearchStrategy,
) -> Callable[[Callable[..., None]], Callable[..., None]]: ...


def initialize(
    *,
    targets: Sequence[Bundle[Ex]] | _OmittedArgument = (),
    target: Bundle[Ex] | None = None,
    **kwargs: SearchStrategy,
) -> _RuleWrapper[Ex] | Callable[[Callable[..., None]], Callable[..., None]]:
    """Decorator for RuleBasedStateMachine.

    An initialize decorator behaves like a rule, but all ``@initialize()`` decorated
    methods will be called before any ``@rule()`` decorated methods, in an arbitrary
    order.  Each ``@initialize()`` method will be called exactly once per run, unless
    one raises an exception - after which only the ``.teardown()`` method will be run.
    ``@initialize()`` methods may not have preconditions.
    """
    converted_targets = _convert_targets(targets, target)
    for k, v in kwargs.items():
        check_strategy(v, name=k)

    def accept(f):
        if getattr(f, INVARIANT_MARKER, None):
            raise InvalidDefinition(
                f"{_rule_qualname(f)} is used with both @initialize and @invariant, "
                "which is not allowed. A function may be either an initialization "
                "rule or an invariant, but not both."
            )
        existing_rule = getattr(f, RULE_MARKER, None)
        existing_initialize_rule = getattr(f, INITIALIZE_RULE_MARKER, None)
        if existing_rule is not None:
            raise InvalidDefinition(
                f"{_rule_qualname(f)} has been decorated with both @rule and "
                "@initialize, which is not allowed."
            )
        if existing_initialize_rule is not None:
            raise InvalidDefinition(
                f"{_rule_qualname(f)} has been decorated with @initialize twice, "
                "which is not allowed."
            )
        preconditions = getattr(f, PRECONDITIONS_MARKER, ())
        if preconditions:
            raise InvalidDefinition(
                f"{_rule_qualname(f)} has been decorated with both @initialize and "
                "@precondition, which is not allowed. An initialization rule "
                "runs unconditionally and may not have a precondition."
            )
        rule = Rule(
            targets=converted_targets,
            arguments=kwargs,
            function=f,
            preconditions=preconditions,
        )

        @proxies(f)
        def rule_wrapper(*args, **kwargs):
            return f(*args, **kwargs)

        setattr(rule_wrapper, INITIALIZE_RULE_MARKER, rule)
        return rule_wrapper

    return accept


@dataclass(slots=True, frozen=True)
class VarReference:
    name: str


# There are multiple alternatives for annotating the `precond` type, all of them
# have drawbacks. See https://github.com/HypothesisWorks/hypothesis/pull/3068#issuecomment-906642371
def precondition(precond: Callable[[Any], bool]) -> Callable[[TestFunc], TestFunc]:
    """Decorator to apply a precondition for rules in a RuleBasedStateMachine.
    Specifies a precondition for a rule to be considered as a valid step in the
    state machine, which is more efficient than using :func:`~hypothesis.assume`
    within the rule.  The ``precond`` function will be called with the instance of
    RuleBasedStateMachine and should return True or False. Usually it will need
    to look at attributes on that instance.

    For example::

        class MyTestMachine(RuleBasedStateMachine):
            state = 1

            @precondition(lambda self: self.state != 0)
            @rule(numerator=integers())
            def divide_with(self, numerator):
                self.state = numerator / self.state

    If multiple preconditions are applied to a single rule, it is only considered
    a valid step when all of them return True.  Preconditions may be applied to
    invariants as well as rules.
    """

    def decorator(f):
        @proxies(f)
        def precondition_wrapper(*args, **kwargs):
            return f(*args, **kwargs)

        existing_initialize_rule = getattr(f, INITIALIZE_RULE_MARKER, None)
        if existing_initialize_rule is not None:
            raise InvalidDefinition(
                f"{_rule_qualname(f)} has been decorated with both @initialize and "
                "@precondition, which is not allowed. An initialization rule "
                "runs unconditionally and may not have a precondition."
            )

        rule = getattr(f, RULE_MARKER, None)
        invariant = getattr(f, INVARIANT_MARKER, None)
        if rule is not None:
            assert invariant is None
            new_rule = dataclasses.replace(
                rule, preconditions=(*rule.preconditions, precond)
            )
            setattr(precondition_wrapper, RULE_MARKER, new_rule)
        elif invariant is not None:
            assert rule is None
            new_invariant = dataclasses.replace(
                invariant, preconditions=(*invariant.preconditions, precond)
            )
            setattr(precondition_wrapper, INVARIANT_MARKER, new_invariant)
        else:
            setattr(
                precondition_wrapper,
                PRECONDITIONS_MARKER,
                (*getattr(f, PRECONDITIONS_MARKER, ()), precond),
            )

        return precondition_wrapper

    return decorator


@dataclass(slots=True, frozen=True)
class Invariant:
    function: Any
    preconditions: Any
    check_during_init: bool

    def __repr__(self) -> str:
        parts = [
            f"function={get_pretty_function_description(self.function)}",
            f"{self.preconditions=}",
            f"{self.check_during_init=}",
        ]
        return f"Invariant({', '.join(parts)})"


def invariant(*, check_during_init: bool = False) -> Callable[[TestFunc], TestFunc]:
    """Decorator to apply an invariant for rules in a RuleBasedStateMachine.
    The decorated function will be run after every rule and can raise an
    exception to indicate failed invariants.

    For example::

        class MyTestMachine(RuleBasedStateMachine):
            state = 1

            @invariant()
            def is_nonzero(self):
                assert self.state != 0

    By default, invariants are only checked after all
    :func:`@initialize() <hypothesis.stateful.initialize>` rules have been run.
    Pass ``check_during_init=True`` for invariants which can also be checked
    during initialization.
    """
    check_type(bool, check_during_init, "check_during_init")

    def accept(f):
        if getattr(f, RULE_MARKER, None) or getattr(f, INITIALIZE_RULE_MARKER, None):
            raise InvalidDefinition(
                f"{_rule_qualname(f)} has been decorated with both @invariant and "
                "@rule, which is not allowed."
            )
        existing_invariant = getattr(f, INVARIANT_MARKER, None)
        if existing_invariant is not None:
            raise InvalidDefinition(
                f"{_rule_qualname(f)} has been decorated with @invariant twice, "
                "which is not allowed."
            )
        preconditions = getattr(f, PRECONDITIONS_MARKER, ())
        invar = Invariant(
            function=f,
            preconditions=preconditions,
            check_during_init=check_during_init,
        )

        @proxies(f)
        def invariant_wrapper(*args, **kwargs):
            return f(*args, **kwargs)

        setattr(invariant_wrapper, INVARIANT_MARKER, invar)
        return invariant_wrapper

    return accept


_LOC_WEIGHTED_RULE_LABEL: int = calc_label_from_name("LOC-weighted rule selection")


class RuleStrategy(SearchStrategy):
    machine: RuleBasedStateMachine
    rules: list["Rule"]
    rule_names: frozenset[str]
    rules_strategy: SearchStrategy[Rule]
    enabled_rules_strategy: SearchStrategy[FeatureFlags]

    def __init__(self, machine: RuleBasedStateMachine) -> None:
        super().__init__()
        self.machine = machine
        self.rules, rule_names, self.rules_strategy = self._setup_for(type(machine))

        self.enabled_rules_strategy = st.shared(
            FeatureStrategy(at_least_one_of=rule_names),
            key=("enabled rules", machine),
        )

        # Reuse a single filtered strategy across steps instead of rebuilding it
        # each time. Rebuilding forced a recompute of the (uncached) sampled_from
        # label, which is O(number of rules) per step. The filter predicate reads
        # the feature flags set by do_draw on each step.
        self._feature_flags: FeatureFlags | None = None
        self._enabled_rules_strategy = self.rules_strategy.filter(self._rule_is_enabled)

        # Weights for selecting rules by relative lines of code, if measured;
        # see hypothesis.internal.locbias.  They are frozen before the first
        # example of the real run, so the DataTree stays consistent.
        self._loc_weights = locbias.weights_for(
            type(machine), tuple(r.function.__name__ for r in self.rules)
        )

    @classmethod
    @lru_cache
    def _setup_for(
        cls, machine_type: type[RuleBasedStateMachine]
    ) -> tuple[list["Rule"], frozenset[str], SearchStrategy[Rule]]:
        # Cache (per machine class) the work of sorting the rules and building
        # the sampled_from strategy, which is O(number of rules) and would
        # otherwise be repeated every time the machine is instantiated; see
        # https://github.com/HypothesisWorks/hypothesis/issues/4465.
        rules = machine_type.setup_state().rules.copy()
        # The order is a bit arbitrary. Primarily we're trying to group rules
        # that write to the same location together, and to put rules with no
        # target first as they have less effect on the structure. We order from
        # fewer to more arguments on grounds that it will plausibly need less
        # data. This probably won't work especially well and we could be
        # smarter about it, but it's better than just doing it in definition
        # order.
        rules.sort(
            key=lambda rule: (
                sorted(rule.targets),
                len(rule.arguments),
                rule.function.__name__,
            )
        )
        rule_names = frozenset(r.function.__name__ for r in rules)
        return (rules, rule_names, st.sampled_from(rules))

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(machine={self.machine.__class__.__name__}({{...}}))"

    def _rule_is_enabled(self, r):
        # Note: The order of the filters here is actually quite important,
        # because checking is_enabled makes choices, so increases the size of
        # the choice sequence. This means that if we are in a case where many
        # rules are invalid we would make a lot more choices if we ask if they
        # are enabled before we ask if they are valid, so our test cases would
        # be artificially large.
        assert self._feature_flags is not None
        return self.is_valid(r) and self._feature_flags.is_enabled(r.function.__name__)

    def _draw_loc_weighted_rule(self, data: "ConjectureData") -> Rule:
        # Mirrors SampledFromStrategy.do_filtered_draw: rejection sampling on
        # the index into the full rule list (so that an index means the same
        # rule in every state, which helps shrinking), then an explicit choice
        # among the rules that are known to be allowed.
        weights = self._loc_weights
        assert weights is not None
        n = len(self.rules)
        bad: set[int] = set()
        for _ in range(3):
            data.start_span(_LOC_WEIGHTED_RULE_LABEL)
            i = data.draw_integer(0, n - 1, weights=weights)
            ok = i not in bad and self._rule_is_enabled(self.rules[i])
            data.stop_span(discard=not ok)
            if ok:
                return self.rules[i]
            bad.add(i)
        allowed = [
            i for i in range(n) if i not in bad and self._rule_is_enabled(self.rules[i])
        ]
        if not allowed:
            data.mark_invalid("No enabled rule (LOC-weighted selection)")
        if len(allowed) == 1:
            return self.rules[allowed[0]]
        # Stay weighted here too: this path is taken most often when swarm
        # testing has disabled the heaviest rules.  The allowed set is a
        # deterministic function of the choices so far, so these derived
        # weights are as stable as the frozen ones.
        total = sum(weights[i] for i in allowed)
        scale = (1.0 - locbias.UNIFORM_MIX) / total
        j = data.draw_integer(
            0,
            len(allowed) - 1,
            weights={j: weights[i] * scale for j, i in enumerate(allowed)},
        )
        return self.rules[allowed[j]]

    def do_draw(self, data: "ConjectureData") -> tuple[Rule, dict[Any, Any]]:
        if not any(self.is_valid(rule) for rule in self.rules):
            rules = ", ".join([rule.function.__name__ for rule in self.rules])
            msg = (
                f"No progress can be made from state {self.machine!r}, because no "
                f"available rule had a True precondition. rules: {rules}"
            )
            raise InvalidDefinition(msg) from None

        self._feature_flags = data.draw(self.enabled_rules_strategy)
        if self._loc_weights is None:
            rule = data.draw(self._enabled_rules_strategy)
        else:
            rule = self._draw_loc_weighted_rule(data)

        arguments = {}
        for k, strat in rule.arguments_strategies.items():
            try:
                arguments[k] = data.draw(strat)
            except Exception as err:
                rname = rule.function.__name__
                add_note(err, f"while generating {k!r} from {strat!r} for rule {rname}")
                raise
        return (rule, arguments)

    def is_valid(self, rule: Rule) -> bool:
        for b in rule.bundles:
            if not self.machine.bundle(b.name):
                return False

        predicates = self.machine._observability_predicates
        desc = f"{self.machine.__class__.__qualname__}, rule {rule.function.__name__},"
        for pred in rule.preconditions:
            meets_precond = pred(self.machine)
            where = f"{desc} precondition {get_pretty_function_description(pred)}"
            predicates[where].update_count(condition=meets_precond)
            if not meets_precond:
                return False

        return True
