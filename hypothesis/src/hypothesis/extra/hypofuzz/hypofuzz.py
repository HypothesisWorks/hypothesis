# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Adaptive fuzzing for property-based tests using Hypothesis."""

import contextlib
import dataclasses
import inspect
import math
import os
import platform
import socket
import subprocess
import sys
import time
import traceback
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext, redirect_stdout
from functools import cache, partial
from multiprocessing import Manager, Process
from pathlib import Path
from random import Random
from typing import Any, NoReturn

import pytest
from _pytest.fixtures import FixtureRequest, FuncFixtureInfo
from _pytest.nodes import Item
from _pytest.python import Class
from _pytest.unittest import TestCaseFunction

import hypothesis
from hypothesis import HealthCheck, Verbosity, settings
from hypothesis.core import (
    StateForActualGivenExecution,
    failure_exceptions_to_catch,
    process_arguments_to_given,
    skip_exceptions_to_reraise,
)
from hypothesis.database import ListenerEventT
from hypothesis.errors import BackendCannotProceed, StopTest
from hypothesis.extra.hypofuzz import detection
from hypothesis.extra.hypofuzz.bayes import (
    BehaviorRate,
    Ewma,
    commitment,
    thompson_sample,
)
from hypothesis.extra.hypofuzz.collection import collect_tests
from hypothesis.extra.hypofuzz.corpus import Choices
from hypothesis.extra.hypofuzz.database import (
    ChoicesT,
    DatabaseEvent,
    FailureState,
    FatalFailure,
    HypofuzzDatabase,
    Observation,
    ObservationMetadata,
    ObservationStatus,
    Phase,
    WorkerIdentity,
    convert_db_key,
)
from hypothesis.extra.hypofuzz.provider import HypofuzzProvider, QueuePriority
from hypothesis.extra.hypofuzz.solver import Solver, solver_available
from hypothesis.extra.hypofuzz.utils import process_uuid
from hypothesis.internal.branches import Tracer
from hypothesis.internal.conjecture.data import (
    ConjectureData,
    ConjectureResult,
    Status,
    _Overrun,
)
from hypothesis.internal.conjecture.engine import ConjectureRunner, RunIsComplete
from hypothesis.internal.conjecture.shrinker import Shrinker, sort_key
from hypothesis.internal.escalation import InterestingOrigin, current_pytest_item
from hypothesis.internal.observability import (
    InfoObservation,
    TestCaseObservation,
    _imported_at,
)
from hypothesis.internal.reflection import (
    function_digest,
    get_pretty_function_description,
    get_signature,
)
from hypothesis.internal.scrutineer import explanatory_lines

# 1 hour
SHRINK_TIMEOUT = 60 * 60
# The least time in seconds for which we commit to a choice, beyond what it
# costs to switch to it. For a test without fixtures, switching costs so little
# that this is all which limits how often we choose.
MIN_COMMITMENT = 0.25
# Until we've run a solver on a test, we guess that it takes this many times as
# long for each input as fuzzing does, and we first replay only this many
# corpus inputs into it, to find out.
SOLVER_SLOWDOWN = 100
SOLVER_PROBE_SIZE = 3


@dataclasses.dataclass(slots=True, frozen=True)
class _Session:
    """A solver session which a target could run, see FuzzTarget._plan_session."""

    warm_start: Sequence[ChoicesT]
    # how many seconds of the session we expect not to spend exploring
    cost: float
    timeout: float
    # whether this is only to find out what replaying an input costs
    probe: bool


class HitShrinkTimeoutError(Exception):
    pass


def _failed_with(
    origin: InterestingOrigin, data: ConjectureData | ConjectureResult
) -> bool:
    return data.status is Status.INTERESTING and data.interesting_origin == origin


class FailedFatally(Exception):
    """
    Control-flow exception for FuzzTarget.failed_fatally
    """


class SkippedDuringSetup(Exception):
    """
    Control-flow exception for a test which was skipped while setting up its
    fixtures, before we could run it. Sets FuzzTarget.skipped_dynamically.
    """


# TODO move to target.py or core/target.py? (+ core/worker.py and core/hub.py)
class FuzzTarget:
    """
    FuzzTarget is a thin wrapper around HypofuzzProvider, which also handles
    shrinking failures in a way that saves observations correctly for Hypofuzz.
    """

    @classmethod
    def from_hypothesis_test(
        cls,
        wrapped_test: Any,
        *,
        database: HypofuzzDatabase,
        extra_kwargs: dict[str, object] | None = None,
        pytest_item: pytest.Function | None = None,
    ) -> "FuzzTarget":
        return cls(
            test_fn=wrapped_test.hypothesis.inner_test,
            extra_kwargs=extra_kwargs or {},
            database=database,
            database_key=function_digest(wrapped_test.hypothesis.inner_test),
            wrapped_test=wrapped_test,
            pytest_item=pytest_item,
        )

    def __init__(
        self,
        *,
        test_fn: Callable,
        extra_kwargs: dict[str, Any],
        database: HypofuzzDatabase,
        database_key: bytes,
        wrapped_test: Callable,
        pytest_item: pytest.Function | None = None,
    ) -> None:
        self.test_fn = test_fn
        self.extra_kwargs = extra_kwargs
        self.database = database
        self.database_key = database_key
        self.wrapped_test = wrapped_test
        self.pytest_item = pytest_item

        self.nodeid = getattr(
            pytest_item, "nodeid", None
        ) or get_pretty_function_description(test_fn)
        self.database_key_str = convert_db_key(self.database_key, to="str")
        self.fixtureinfo: FuncFixtureInfo | None = None
        if pytest_item is not None:
            manager = pytest_item._request._fixturemanager
            self.fixtureinfo = manager.getfixtureinfo(
                node=pytest_item, func=pytest_item.function, cls=None
            )

        self.random = Random()
        self.state: StateForActualGivenExecution | None = None
        self.provider = HypofuzzProvider(None, database_key=database_key)
        self.stop_shrinking_at = math.inf
        self.failed_fatally = False
        self.skipped_dynamically = False
        # if pytest_item is part of a class, either by subclassing unittest.TestCase
        # or just by using pytest's class-based testing, this stores the class
        # instance so it can be properly set up and torn down.
        self._pytest_item_instance = None
        # whether we have called unittest's setUp
        self._ran_set_up = False

        # Our posterior over how quickly mutation is discovering behaviors for
        # this target.
        self.rate = BehaviorRate()
        # ...and the same for exploring with a solver.
        self.solver_rate = BehaviorRate()
        self.solver = (
            Solver(partial(self._execute_once, fatal=False), self.random)
            if solver_available()
            else None
        )
        # whether a solver session should stop early, which is up to our worker
        self.should_stop: Callable[[], bool] = lambda: False
        self._choose_source_at = 0.0

    def _fail_fatally(self, exception: BaseException) -> NoReturn:
        cause: BaseException | None = exception
        while cause is not None:
            if isinstance(cause, KeyboardInterrupt):
                # We were interrupted part way through, and this is an error
                # from cleaning up after that rather than a problem with the test.
                raise KeyboardInterrupt from exception
            cause = cause.__context__

        self.failed_fatally = True
        tb = traceback.format_exception(
            type(exception), exception, exception.__traceback__
        )
        tb = "".join(tb)
        failure = FatalFailure(nodeid=self.nodeid, traceback=tb)
        self.database.fatal_failures.save(self.database_key, failure)
        raise FailedFatally

    def _skip_during_setup(self, exception: BaseException) -> NoReturn:
        self.skipped_dynamically = True
        # We save a skip from inside a test as a failure, which the dashboard
        # shows as "skipped dynamically". Here the test never ran, so there
        # is no observation, and we describe the skip with one of our own.
        origin = InterestingOrigin.from_exception(exception)
        observation = Observation(
            type="test_case",
            status=ObservationStatus.FAILED,
            status_reason=str(origin),
            representation="",
            arguments={},
            how_generated="skipped while setting up fixtures",
            features={},
            timing={},
            metadata=ObservationMetadata(
                traceback="".join(traceback.format_exception(exception)),
                reproduction_decorator=None,
                predicates={},
                backend={},
                sys_argv=sys.argv,
                os_getpid=os.getpid(),
                imported_at=_imported_at,
                data_status=Status.INTERESTING,
            ),
            property=self.nodeid,
            run_start=time.time(),
            stability=None,
        )
        self.database.failures(state=FailureState.SHRUNK).save(
            self.database_key, (), observation
        )
        raise SkippedDuringSetup

    def _new_state(
        self, *, extra_kwargs: dict[str, Any] | None = None
    ) -> StateForActualGivenExecution:
        arguments: list[Any] = []

        if (
            self.pytest_item is not None
            and isinstance(self.pytest_item.parent, Class)
            # don't get tricked by the .TestCase class in stateful tests;
            # that's already a standard @given test
            and not hasattr(self.pytest_item.obj, "_hypothesis_state_machine_class")
        ):
            assert self._pytest_item_instance is not None
            # if we're a class-based test, we need to provide the `self` instance
            # as the first argument.
            # per pytest, every test execution gets its own class instance.
            arguments.append(self._pytest_item_instance)

        try:
            _, _, stuff = process_arguments_to_given(
                self.wrapped_test,
                arguments=arguments,
                kwargs=(self.extra_kwargs or {}) | (extra_kwargs or {}),
                given_kwargs=self.wrapped_test.hypothesis._given_kwargs,  # type: ignore
                params=get_signature(self.wrapped_test).parameters,  # type: ignore
            )
        except Exception as e:
            self._fail_fatally(e)

        return StateForActualGivenExecution(
            stuff,
            self.test_fn,
            settings(
                database=self.database._db,
                deadline=None,
                suppress_health_check=list(HealthCheck),
                verbosity=Verbosity.quiet,
            ),
            self.random,
            self.wrapped_test,
        )

    def _enter_fixtures(self) -> None:
        # Fixtures and unittest's setUp methods are user code. Like pytest, a
        # skip there skips the test, and anything else is an error in the test.
        try:
            self._set_up()
        except (FailedFatally, SkippedDuringSetup):
            raise
        except skip_exceptions_to_reraise() as e:
            self._skip_during_setup(e)
        except failure_exceptions_to_catch() as e:
            self._fail_fatally(e)

    def _set_up(self) -> None:
        if self.pytest_item is None:
            self.state = self._new_state()
            return

        assert self.pytest_item is not None
        assert self.fixtureinfo is not None
        # The item's request remembers the fixtures it set up, even after they
        # were torn down, so we need a fresh one each time we come back.
        self.pytest_item._initrequest()
        # iter_parents is from function -> session, and listchain is from
        # session -> function. We want the latter here, as expected by
        # pytest.Session. (also, iter_parents only exists from pytest 8.1.1.)
        for parent in self.pytest_item.listchain():
            # TODO can parent ever not be an Item? .setup expects an Item, but
            # listchain returns Node. pytest seems to use the pytest_runtest_setup
            # hook to actually call SetupState.setup(item), so I'm not sure what
            # guarantees are made by listchain in this context.
            if not isinstance(parent, Item):
                continue
            self.pytest_item.session._setupstate.setup(parent)

        request: FixtureRequest = self.pytest_item._request
        extra_kwargs = {}
        for (
            name,
            fixturedefs,
        ) in self.fixtureinfo.name2fixturedefs.items():
            # If there are multiple fixtures with this name, pick the last one,
            # which is the closest one to us in scope.
            #
            # I'm not sure this is correct. More tightly scoped fixtures
            # override less tightly scoped fixtures in pytest, but I don't know
            # if this correctly handles interactions like dependent fixtures
            # higher up the scope stack being overridden.
            #
            # It *seems* like getfixturevalue handles this overriding behavior
            # for us correctly? `test_fixture_override` still passes even if
            # we change this to fixturedefs[0].
            fixturedef = fixturedefs[-1]
            assert name == fixturedef.argname
            fixturedef = request._get_active_fixturedef(name)
            if name in self.fixtureinfo.argnames:
                # note: FixtureRequest caches FixtureDef executions, so this
                # simply returns the cached value from _get_active_fixturedef.
                # It does not compute it twice.
                extra_kwargs[name] = request.getfixturevalue(name)

        if isinstance(self.pytest_item.parent, Class):
            self._pytest_item_instance = self.pytest_item.parent.newinstance()

        if isinstance(self.pytest_item, TestCaseFunction):
            assert self._pytest_item_instance is not None
            # we're a unittest TestCase instance. Mimic the unittest lifecycle;
            # setUpClass / tearDownClass called around the entire class, and
            # setUp / tearDown called around each test function.
            #
            # pytest calls setUpClass and tearDownClass from a class-scoped
            # fixture, which we have just set up along with the others, but
            # leaves setUp and tearDown to unittest.
            self._pytest_item_instance.setUp()
            self._ran_set_up = True

        self.state = self._new_state(extra_kwargs=extra_kwargs)

    def _exit_fixtures(self) -> None:
        if self.pytest_item is None:
            return

        # Like unittest, only tear down what was set up.
        instance, self._pytest_item_instance = self._pytest_item_instance, None
        ran_set_up, self._ran_set_up = self._ran_set_up, False
        try:
            if ran_set_up:
                assert instance is not None
                instance.tearDown()
        finally:
            # we're only working with a single item, so we can just teardown
            # everything in order by passing None.
            self.pytest_item.session._setupstate.teardown_exact(None)

    def new_conjecture_data(self, *, choices: ChoicesT | None = None) -> ConjectureData:
        if choices is not None:
            return ConjectureData.for_choices(
                choices, provider=self.provider, random=self.random
            )
        return ConjectureData(provider=self.provider, random=self.random)

    def save_report(self) -> None:
        """
        Tell the provider to save a report, of its current state.
        """
        self.provider._save_report(self.provider._report)

    def run_one(self) -> None:
        """Run a single input through the fuzz target, or maybe more.

        The "more" part is in cases where we discover a new behavior, and shrink
        to the minimal covering example.
        """
        self._maybe_use_solver()
        data = self.new_conjecture_data()
        self._execute_once(data)

        data.freeze()
        result = data.as_result()

        if result.status is Status.INTERESTING:
            assert not isinstance(result, _Overrun)
            self._shrink_failures(result)

    def _shrink_failures(self, found: ConjectureResult) -> None:
        """Shrink each distinct failure, including any we find along the way,
        and save an explained observation of each, since we'll stop after this."""
        assert self.state is not None
        assert found.interesting_origin is not None
        # _start_phase here is a horrible horrible hack, reporting and phase
        # logic needs to be extracted / unified somehow
        self.provider._start_phase(Phase.SHRINK)
        # The runner creates its own data without our provider, so these
        # executions are not observed. Nor do we give it our database: we write
        # failures there ourselves.
        runner = ConjectureRunner(
            self._execute_once, random=self.random, settings=settings(deadline=None)
        )
        shrinkers: dict[InterestingOrigin, Shrinker] = {}
        # The provider's elapsed_time does not advance for unobserved executions.
        self.stop_shrinking_at = time.perf_counter() + SHRINK_TIMEOUT
        with contextlib.suppress(HitShrinkTimeoutError, RunIsComplete):
            # so that the runner knows about this failure, if it isn't flaky
            runner.cached_test_function(found.choices)
            while todo := runner.interesting_test_cases.keys() - shrinkers.keys():
                origin = min(
                    todo, key=lambda o: sort_key(runner.interesting_test_cases[o].nodes)
                )
                shrinkers[origin] = runner.new_shrinker(
                    runner.interesting_test_cases[origin],
                    partial(_failed_with, origin),
                )
                shrinkers[origin].shrink()
        self.stop_shrinking_at = math.inf

        self.provider._start_phase(Phase.FAILED)
        # If we were out of time before we began, we still have what we found.
        failures = runner.interesting_test_cases or {found.interesting_origin: found}
        for origin, target in failures.items():
            # Run each failure again, for an observation to save, and for the
            # order in which it runs its lines, which the explanation needs.
            if origin in shrinkers:  # unless we ran out of time first
                target = shrinkers[origin].shrink_target
            data = ConjectureData.for_choices(target.choices)
            data.span_comments = target.span_comments
            observations: list[TestCaseObservation | InfoObservation] = []
            # We collect lines from this ourselves, so it needn't trace anything.
            data.observability = dataclasses.replace(
                self.provider.observability,
                coverage=False,
                callbacks=(observations.append,),
            )
            with Tracer(lines=True, all_files=True) as tracer:
                self._execute_once(data)
            if data.interesting_origin != origin:
                # The test is flaky. If this was the failure we found first, we
                # keep that unshrunk, since it has a traceback.
                continue
            explanation = explanatory_lines(
                self.state.explain_traces, origin, tracer.lines, self.state.settings
            )
            # We save before deleting, so that the failure is never missing if
            # we are stopped part way or the dashboard reads in between.
            observation = observations[-1]
            assert isinstance(observation, TestCaseObservation)
            self.database.failures(state=FailureState.SHRUNK).save(
                self.database_key,
                data.choices,
                Observation.from_hypothesis(
                    observation, explanation="\n".join(explanation) or None
                ),
            )
            if origin == found.interesting_origin:
                self.database.failures(state=FailureState.UNSHRUNK).delete(
                    self.database_key, found.choices
                )
        self.save_report()

    def _execute_once(self, data: ConjectureData, *, fatal: bool = True) -> None:
        # Who observes this test case is up to data.observability. Data from
        # new_conjecture_data is observed by our provider, because it was
        # created with the provider instance.
        assert self.state is not None
        # setting current_pytest_item lets us access it in HypofuzzProvider,
        # and lets observability's "property" attribute be the proper nodeid,
        # instead of just the function name
        with (
            (
                current_pytest_item.with_value(self.pytest_item)  # type: ignore
                if self.pytest_item is not None
                else nullcontext()
            ),
            # silence stdout from tests
            open(os.devnull, "w", encoding="utf-8") as null,
            redirect_stdout(null),
        ):
            try:
                self.state._execute_once_for_engine(data)
            except StopTest:
                pass
            except (BackendCannotProceed, *skip_exceptions_to_reraise()):
                # BackendCannotProceed is for the engine driving a solver-based
                # backend to handle, see hypothesis.extra.hypofuzz.solver.
                raise
            except Exception as e:
                # In case of a fatal error inside Hypothesis, because e.g. the
                # property defines too many parameters, or because HypoFuzz has
                # a bug in the args/kwargs we pass to self.state
                if not fatal:
                    # ...or in a solver, which is no reason to stop fuzzing.
                    raise
                self._fail_fatally(e)

        if time.perf_counter() > self.stop_shrinking_at:
            raise HitShrinkTimeoutError

    @property
    def age(self) -> float:
        """How many seconds we have spent looking for behaviors in this target."""
        return self.rate.total_seconds + self.solver_rate.total_seconds

    def _update_rates(self) -> None:
        by_origin = self.provider.behaviors_by_origin
        self.rate.observe(by_origin[None], self.provider.elapsed_time_mutated)
        # A session takes its time all at once, but we only see what it found
        # as we run that, so we wait to have both. Replaying our corpus into
        # the solver is a cost of switching to it, so this is its rate while
        # exploring.
        if self.solver is not None and not self.provider._choices_queue:
            self.solver_rate.observe(
                by_origin[QueuePriority.SOLVER], self.solver.explore_time
            )

    def _plan_session(self) -> "_Session | None":
        """The solver session which we would run now, if we chose to: what we
        would replay into the solver first, what that costs, and how long we
        would then commit to it for."""
        solver, corpus = self.solver, self.provider.corpus
        if (
            solver is None
            or solver.exhausted
            or solver.broken
            or corpus is None
            or self.provider._choices_queue
        ):
            return None
        solver.expect_inputs_to_take(
            SOLVER_SLOWDOWN * self.provider.elapsed_time / max(self.provider.ninputs, 1)
        )
        # A session starts by replaying the inputs in our corpus into the
        # solver, so that it explores from the paths we already know. That
        # generates nothing, and so is what switching to the solver costs.
        unreplayed = [
            choices
            for nodes in corpus.fingerprints.values()
            if Choices(choices := tuple(n.value for n in nodes)) not in solver.replayed
        ]
        if unreplayed and not solver.replay_cost.observed:
            # Until we know what replaying an input costs we replay just a few
            # to find out, as soon as we've spent as long on this target as
            # we guess that will take, and for no longer than we have spent.
            warm_start = unreplayed[:SOLVER_PROBE_SIZE]
            cost = solver.switch_cost(len(warm_start))
            return (
                _Session(warm_start, cost, self.age, True) if self.age >= cost else None
            )
        cost = solver.switch_cost(len(unreplayed))
        # The shortest session which achieves anything explores one input. If
        # we haven't yet spent even that long on this target then the time
        # isn't right: too much is still changing to commit for so long.
        shortest = cost + solver.seconds_per_input
        if self.age < shortest:
            return None
        timeout = max(
            commitment(switch_cost=cost, age=self.age), shortest, MIN_COMMITMENT
        )
        return _Session(unreplayed, cost, timeout, False)

    def _sample_rates(self, random: Random) -> "tuple[float, float, _Session | None]":
        """Draw from our posteriors over how quickly we would discover
        behaviors for this target by fuzzing it, and in the solver session
        which we would otherwise run - if any, and counting what that costs."""
        self._update_rates()
        session = self._plan_session()
        solve = 0.0
        if session is not None and not session.probe:
            exploring = 1 - session.cost / session.timeout
            solve = self.solver_rate.sample(random) * exploring
        return self.rate.sample(random), solve, session

    def sample_rate(self, random: Random) -> float:
        """Draw from our posterior over how quickly we would discover
        behaviors for this target."""
        fuzz, solve, _ = self._sample_rates(random)
        return max(fuzz, solve)

    def _maybe_use_solver(self) -> None:
        """Choose whether to spend the next while on a solver session, or on
        more fuzzing."""
        # This is on the clock of the time we've spent running this test,
        # which stops while our worker is elsewhere, or in a session.
        elapsed = self.provider.elapsed_time
        if (
            self.solver is None
            or elapsed < self._choose_source_at
            # we can't judge the solver until we've run what it last found
            or self.provider._choices_queue
        ):
            return
        fuzz, solve, session = self._sample_rates(self.random)
        if session is None:
            self._choose_source_at = elapsed + MIN_COMMITMENT
        elif fuzz >= solve and not session.probe:
            # we commit to fuzzing for as long as we would have to the solver
            self._choose_source_at = elapsed + session.timeout
        else:
            # ...and after a session, consider straight away whether to carry on.
            for choices in self.solver.explore(
                timeout=session.timeout,
                warm_start=session.warm_start,
                probe=session.probe,
                should_stop=self.should_stop,
            ):
                self.provider._enqueue(QueuePriority.SOLVER, choices)

    @property
    def has_found_failure(self) -> bool:
        """If we've already found a failing example we might reprioritize."""
        corpus = self.provider.corpus
        return corpus is not None and bool(corpus.interesting_examples)


class FuzzWorker:
    """
    Manages switching between several FuzzTargets, and also manages their
    associated higher-level state, like setting up and tearing down pytest
    fixtures.
    """

    def __init__(
        self,
        *,
        pytest_args: Sequence[str],
        shared_state: Mapping,
    ) -> None:
        self.pytest_args = pytest_args
        self.shared_state = shared_state

        self.random = Random()
        # The list of all collected fuzz targets. We collect this at the beginning
        # by running a pytest collection step.
        #
        # This is never modified or copied from after the initial collection.
        # When we need an actual target to fuzz, we create a new FuzzTarget
        # instance to put into self.targets.
        self.collected_targets: dict[str, FuzzTarget] = {}
        # the current pool of targets this worker can fuzz. This might change
        # based on directives from the hub.
        self.targets: dict[str, FuzzTarget] = {}
        # targets which we have previously started fuzzing, but have since been
        # told to drop by the hub. We keep the fuzz target in memory because we
        # might be told by the hub to pick this target up again in the future.
        #
        # When starting, dropping, and starting a target again, we cannot violate
        # the linear reports invariant that we do not write reports from the same
        # worker, on the same target, at two different fuzz campaigns for that
        # target. Once a worker starts fuzzing a target, it cannot restart fuzzing
        # that target from scratch without changing its uuid or wiping the previous
        # campaign, neither of which are feasible.
        self.dropped_targets: dict[str, FuzzTarget] = {}

        self._current_target: FuzzTarget | None = None
        # how long it takes to tear down one target's fixtures and set up
        # another's, and when we'll next consider doing so.
        self._switch_cost = Ewma()
        self._choose_target_at = -math.inf
        self.db: HypofuzzDatabase | None = None
        self.worker_identity: WorkerIdentity | None = None
        self.event_dispatch: dict[bytes, list[FuzzTarget]] = defaultdict(list)

    def _add_target(self, nodeid: str) -> None:
        # if this target was previously dropped, move it from `dropped_targets`
        # to `targets`, without creating a new FuzzTarget.
        if nodeid in self.dropped_targets:
            target = self.dropped_targets[nodeid]
            self.targets[nodeid] = target
            del self.dropped_targets[nodeid]
            return

        target = self.collected_targets[nodeid]
        # create a new FuzzTarget to put into self.targets, to avoid modifying
        # collected_fuzz_targets at all
        target = FuzzTarget(
            test_fn=target.test_fn,
            extra_kwargs=target.extra_kwargs,
            database=target.database,
            database_key=target.database_key,
            wrapped_test=target.wrapped_test,
            pytest_item=target.pytest_item,
        )
        assert nodeid not in self.targets
        self.targets[nodeid] = target
        self.event_dispatch[target.database_key].append(target)

    def _remove_target(self, nodeid: str) -> None:
        target = self.targets[nodeid]
        del self.targets[nodeid]

        assert nodeid not in self.dropped_targets
        self.dropped_targets[nodeid] = target
        # we intentionally do not remove our event_dispatch listener
        # here, because if we are ever told to pick up this dropped target
        # again in the future, we still want its corpus and failure replay
        # to be up to date from other workers.
        #
        # This is a tradeoff between memory usage and rescan time. It's
        # not clear what the optimal tradeoff strategy is. (purge dropped
        # targets after n large seconds?)

    def on_event(self, listener_event: ListenerEventT) -> None:
        event = DatabaseEvent.from_event(listener_event)
        if event is None or event.database_key not in self.event_dispatch:
            return

        for target in self.event_dispatch[event.database_key]:
            target.provider.on_event(event)

    @property
    def valid_targets(self) -> list[FuzzTarget]:
        # the targets we actually want to run/fuzz
        return [
            target
            for target in self.targets.values()
            if not (
                target.has_found_failure
                or target.failed_fatally
                or target.skipped_dynamically
            )
        ]

    def _update_targets(self, nodeids: Sequence[str]) -> None:
        # Update our nodeids and targets with new directives from the hub.
        # * Nodes in both nodeids and self.targets are kept as-is
        # * Nodes in nodeids but not self.targets are added to our available
        #   targets
        # * Nodes in self.targets but not nodeids are evicted from our targets.
        #   These are nodes that the hub has decided are better to hand off to
        #   another process.

        # we get passed unique nodeids
        assert len(set(nodeids)) == len(nodeids)
        added_nodeids = set(nodeids) - set(self.targets.keys())
        removed_nodeids = set(self.targets.keys()) - set(nodeids)

        for nodeid in added_nodeids:
            self._add_target(nodeid)

        for nodeid in removed_nodeids:
            self._remove_target(nodeid)

        assert set(self.targets.keys()) == set(nodeids)

    def _switch_to_target(self, target: FuzzTarget) -> None:
        # if we're sticking with our current target, then we don't need to
        # do anything expensive like cleaning up fixtures.
        if target == self._current_target:
            return

        start = time.perf_counter()
        if self._current_target is not None:
            # first, clean up any fixtures from the old target.
            previous, self._current_target = self._current_target, None
            previous.save_report()
            try:
                previous._exit_fixtures()
            except failure_exceptions_to_catch() as e:
                # an error in teardown is an error in that test, not this one.
                with contextlib.suppress(FailedFatally):
                    previous._fail_fatally(e)

        # then, set up any fixtures for the new target.
        try:
            target._enter_fixtures()
        except (FailedFatally, SkippedDuringSetup):
            # pytest won't set up another test until this one is torn down.
            with contextlib.suppress(*failure_exceptions_to_catch()):
                target._exit_fixtures()
            raise
        self._current_target = target
        self._switch_cost.update(time.perf_counter() - start)

    def _choose_target(self) -> FuzzTarget:
        """Choose the target which we expect to discover the most behaviors, if
        we fuzz it for long enough to make switching to it worthwhile."""
        targets = self.valid_targets
        current = self._current_target
        now = time.perf_counter()
        if current in targets and now < self._choose_target_at:
            assert current is not None
            return current

        cost = self._switch_cost.seconds
        if current in targets:
            assert current is not None
            age = current.age
            costs = [0.0 if target is current else cost for target in targets]
        else:
            # We have to switch to something, so what that costs is no reason
            # to prefer one target to another.
            age = sum(target.age for target in targets) / len(targets)
            costs = [0.0] * len(targets)
        # We commit for at least long enough to get something done after the
        # switch, which is longer than commitment() says while a campaign is
        # young - and then we rarely switch, having spent so little time on
        # what we're doing that it's too soon to give up on it.
        horizon = max(commitment(switch_cost=cost, age=age), cost + MIN_COMMITMENT)
        self._choose_target_at = now + horizon
        return thompson_sample(
            targets,
            [target.sample_rate(self.random) for target in targets],
            costs=costs,
            horizon=horizon,
        )

    def start(self) -> None:
        self.setup()
        # `shutdown` is set by the hub when it's about to tear down the Manager;
        # without breaking out here workers crash on the next shared_state access
        # (Zac-HD/hypofuzz#246).
        while not self.shared_state["hub_state"].get("shutdown", False):
            self.step()

    def setup(self) -> None:
        self.worker_start = time.perf_counter()

        collected = collect_tests(self.pytest_args)
        self.collected_targets = {
            target.nodeid: target for target in collected.fuzz_targets
        }

        # wait until after collect_tests to create the db, to pick up on any
        # setting profiles
        db = settings().database
        assert db is not None
        db.add_listener(self.on_event)
        self.db = HypofuzzDatabase(db)

        # we want to save one worker identity for the entire worker. We have to
        # pick a directory to start the search for the git repository from.
        # We'll arbitrarily pick the directory of one of the collected targets.
        #
        # If there are git submodules or other weird things then it matters which
        # target we pick here. I'm not going to worry too much about it yet.
        dir_target = next(iter(self.collected_targets.values()))
        self.worker_identity = worker_identity(
            in_directory=Path(inspect.getfile(dir_target.wrapped_test)).parent
        )
        self.db.worker_uuids.save(process_uuid().encode("ascii"))
        self.db.worker_identities.save(self.worker_identity)

    def _wanted_elsewhere(self, target: FuzzTarget, deadline: float) -> bool:
        """Whether we should stop what we're doing on this target, because we
        are out of time or the hub has other plans for us."""
        hub_state = self.shared_state["hub_state"]
        return (
            time.perf_counter() > deadline
            or hub_state.get("shutdown", False)
            or target.nodeid not in hub_state["nodeids"]
        )

    def step(self, *, budget: float = math.inf) -> None:
        """Fuzz one of our targets for a while, stopping early after ``budget``
        seconds."""
        deadline = time.perf_counter() + budget
        self._update_targets(self.shared_state["hub_state"]["nodeids"])

        # it's possible to go through an interim period where we have no nodeids,
        # but the hub still has nodeids to assign. We don't want the worker to
        # exit in this case, but rather keep waiting for nodeids. Even if n_workers
        # exceeds n_tests, we still want to keep all workers alive, because the
        # hub will assign the same test to multiple workers simultaneously.
        if self.valid_targets:
            target = self._choose_target()
            target.should_stop = partial(self._wanted_elsewhere, target, deadline)

            try:
                self._switch_to_target(target)
                # We come back to the hub this often, and stay on this target
                # for as long as _choose_target says.
                for _ in range(100):
                    if target.has_found_failure:
                        # stop as soon as we find a failure. We don't need to
                        # check target.failed_fatally, that's done by the
                        # try/except.
                        break
                    target.run_one()
                    if time.perf_counter() > deadline:
                        break
            except FailedFatally:
                assert target.failed_fatally
            except SkippedDuringSetup:
                assert target.skipped_dynamically
            except skip_exceptions_to_reraise() as e:
                # Hypothesis re-raises testing framework skip exceptions like
                # pytest.skip. Because hypofuzz *is* the testing framework here,
                # we catch and handle this here.
                #
                # The dashboard has special-cased ui for interesting_origin
                # strings which look like they are from a "skip exception":
                # a "dynamically skipped" status, and not showing it on the
                # failure card.
                observation = target.provider.most_recent_observation
                assert observation is not None
                origin = InterestingOrigin.from_exception(e)
                # hypothesis just reraises the skip exception; it doesn't
                # think that it failed. Update the required fields
                observation = dataclasses.replace(
                    observation,
                    status="failed",
                    status_reason=str(origin),
                    metadata=dataclasses.replace(
                        observation.metadata,
                        interesting_origin=origin,
                        traceback="".join(traceback.format_exception(e)),
                    ),
                )
                assert observation.metadata.choice_nodes is not None
                target.database.failures(state=FailureState.SHRUNK).save(
                    target.database_key,
                    tuple(n.value for n in observation.metadata.choice_nodes),
                    Observation.from_hypothesis(observation),
                )
                target.skipped_dynamically = True

            worker_state = self.shared_state["worker_state"]
            worker_state["nodeids"][target.nodeid] = {
                "behavior_rates": None,
            }
        else:
            time.sleep(0.1)

        # give the hub up-to-date estimator states
        current_lifetime = time.perf_counter() - self.worker_start
        worker_state = self.shared_state["worker_state"]
        worker_state["current_lifetime"] = current_lifetime
        worker_state["expected_lifetime"] = None

        worker_state["valid_nodeids"] = [target.nodeid for target in self.valid_targets]


def assign_nodeids(nodeids: Sequence[str], *, n_workers: int) -> list[set[str]]:
    """Share the tests between the workers. Returns the tests for each worker."""
    assignments = []
    for i in range(n_workers):
        # Round-robin for large test suites; all-on-all for tiny, etc.
        assigned: set[str] = set()
        for ix in range(n_workers):
            assigned.update(nodeids[(i + ix) % n_workers :: n_workers])
            if len(assigned) >= 10:  # enough to prioritize between
                break
        assignments.append(assigned)
    return assignments


class FuzzWorkerHub:
    # how often the hub wakes up to rebalance work across workers and to
    # check whether every worker has run out of things to fuzz.
    _rebalance_interval: float = 60.0

    def __init__(
        self,
        *,
        nodeids: Sequence[str],
        pytest_args: Sequence[str],
        n_processes: int,
    ) -> None:
        self.nodeids = nodeids
        self.pytest_args = pytest_args
        self.n_processes = n_processes

        self.shared_states: list[Mapping] = []
        self.processes: list[Process] = []
        self._reported_crashes: set[int | None] = set()

    def start(self) -> None:
        with Manager() as manager:
            for _ in range(self.n_processes):
                shared_state = manager.dict()
                shared_state["hub_state"] = manager.dict()
                shared_state["hub_state"]["shutdown"] = False
                shared_state["worker_state"] = manager.dict()
                shared_state["worker_state"]["nodeids"] = manager.dict()
                shared_state["worker_state"]["current_lifetime"] = 0.0
                shared_state["worker_state"]["expected_lifetime"] = 0.0
                # every test is valid until the worker first reports otherwise.
                shared_state["worker_state"]["valid_nodeids"] = list(self.nodeids)

                process = Process(
                    target=_start_worker,
                    kwargs={
                        "pytest_args": self.pytest_args,
                        "shared_state": shared_state,
                    },
                )
                self.processes.append(process)
                self.shared_states.append(shared_state)

            # rebalance once at the start to put the initial node assignments
            # in the shared state
            self._rebalance()
            for process in self.processes:
                process.start()

            # rebalance automatically on an interval.
            # We may want to check some condition more frequently than this,
            # like "a process has no more nodes" (due to e.g. finding a
            # failure). So we rebalance either once every n seconds, or whenever
            # some worker needs a rebalancing.
            # Exit once no live worker has anything left to do.
            crashed = False
            try:
                time.sleep(self._rebalance_interval)
                while any(
                    process.is_alive() and state["worker_state"]["valid_nodeids"]
                    for process, state in zip(
                        self.processes, self.shared_states, strict=True
                    )
                ):
                    self._rebalance()
                    time.sleep(self._rebalance_interval)
                crashed = not all(process.is_alive() for process in self.processes)
            finally:
                # Tell workers to exit, and wait for them to stop touching the
                # shared state before we leave this `with Manager()` block.
                # Otherwise they crash with BrokenPipeError / FileNotFoundError
                # when the Manager tears down its IPC sockets (Zac-HD/hypofuzz#246).
                self._shutdown_workers()
            if crashed:
                sys.exit("Exiting because a worker crashed")

    def _shutdown_workers(self) -> None:
        for state in self.shared_states:
            try:
                state["hub_state"]["shutdown"] = True
            except Exception:
                # the Manager may already be unreachable (e.g. if we got here
                # via an unexpected exception); fall through to terminate.
                pass

        def _join_all(processes: list[Process], timeout: float) -> list[Process]:
            # join() all processes within a single shared deadline, so one slow
            # worker doesn't make us wait N * timeout in the worst case.
            deadline = time.monotonic() + timeout
            for process in processes:
                process.join(timeout=max(0.0, deadline - time.monotonic()))
            return [p for p in processes if p.is_alive()]

        still_alive = _join_all(self.processes, timeout=5)
        for process in still_alive:
            process.terminate()
        still_alive = _join_all(still_alive, timeout=2)
        for process in still_alive:
            process.kill()
        for process in still_alive:
            process.join()

    def _rebalance(self) -> None:
        # rebalance the assignment of nodeids to workers, according to the
        # up-to-date estimators from our workers.
        # TODO actually defer starting up targets here, based on worker lifetime
        # and startup cost estimators. We should limit what we assign initially,
        # and only assign more as the estimator says it's worthwhile.

        assert len(self.shared_states) == self.n_processes
        # Share the tests between the workers which are still running, so that
        # a crashed worker doesn't take its tests with it.
        crashed = [process.exitcode is not None for process in self.processes]
        for process, has_crashed in zip(self.processes, crashed, strict=True):
            if has_crashed and process.pid not in self._reported_crashes:
                self._reported_crashes.add(process.pid)
                print(
                    f"A fuzz worker (pid {process.pid}) exited unexpectedly with "
                    f"code {process.exitcode}. Sharing its tests between the "
                    "remaining workers.",
                    file=sys.stderr,
                )
        states = [
            state
            for state, has_crashed in zip(self.shared_states, crashed, strict=True)
            if not has_crashed
        ]
        assignments = assign_nodeids(self.nodeids, n_workers=len(states))
        for state, nodeids in zip(states, assignments, strict=True):
            state["hub_state"]["nodeids"] = nodeids


@cache
def _git_head(*, in_directory: Path | None = None) -> str | None:
    if in_directory is not None:
        assert in_directory.is_dir()

    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            timeout=10,
            text=True,
            encoding="utf-8",
            cwd=in_directory,
            # stdout is captured by default; hide stderr too
            stderr=subprocess.PIPE,
        ).strip()
    except Exception:
        return None


@cache
def worker_identity(*, in_directory: Path | None = None) -> WorkerIdentity:
    """Returns a class identifying the machine running this code.

    This is intended to roughly represent the "unit of fuzz worker", so it includes
    the PID as well as hostname and (if in kubernetes) some pod identifiers.

    Tagging reports with this information makes it possible to tell when multiple
    runners have each contributed to a fuzzing campaign, more accurately count the
    total number of inputs, and so on.  In practice we don't care that much about
    precision here, because the code under test is likely to be changing too.
    """
    container_id = None
    with (
        contextlib.suppress(Exception),
        open("/proc/self/cgroup", encoding="utf-8") as f,
    ):
        for line in f:
            if "kubepods" in line:
                container_id = line.split("/")[-1].strip()

    python_version: Any = sys.version_info
    if python_version.releaselevel == "final":
        # drop releaselevel and serial for standard releases
        python_version = python_version[:3]

    return WorkerIdentity(
        uuid=process_uuid(),
        operating_system=platform.system(),
        python_version=".".join(map(str, python_version)),
        hypothesis_version=hypothesis.__version__,
        pid=os.getpid(),
        hostname=socket.gethostname(),  # In K8s, this is typically the pod name
        pod_name=os.getenv("HOSTNAME"),
        pod_namespace=os.getenv("POD_NAMESPACE"),
        node_name=os.getenv("NODE_NAME"),
        pod_ip=os.getenv("POD_IP"),
        container_id=container_id,
        git_hash=_git_head(in_directory=in_directory),
    )


def _start_worker(
    pytest_args: Sequence[str],
    shared_state: Mapping,
) -> None:
    """Collect and fuzz tests.

    Designed to be used inside a multiprocessing.Process started with the spawn()
    method - requires picklable arguments but works on Windows too.
    """
    # we set this in entrypoint.fuzz, but we're in a new process, so we have to
    # set it again.
    detection._in_hypofuzz_run = True
    worker = FuzzWorker(pytest_args=pytest_args, shared_state=shared_state)
    worker.start()
