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
import hashlib
import inspect
import math
import multiprocessing
import multiprocessing.connection
import os
import platform
import signal
import socket
import subprocess
import sys
import time
import traceback
import unittest
from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from contextlib import nullcontext, redirect_stdout
from functools import cache, partial
from multiprocessing.process import BaseProcess
from pathlib import Path
from random import Random
from typing import Any, NamedTuple, NoReturn

import pytest
from _pytest.fixtures import FixtureRequest, FuncFixtureInfo
from _pytest.nodes import Item
from _pytest.python import Class
from _pytest.unittest import TestCaseFunction

try:
    from _pytest.tmpdir import tmppath_result_key
except ImportError:  # pytest < 7.3
    tmppath_result_key = None  # type: ignore

import hypothesis
from hypothesis import HealthCheck, Verbosity, settings
from hypothesis.core import (
    StateForActualGivenExecution,
    failure_exceptions_to_catch,
    process_arguments_to_given,
    skip_exceptions_to_reraise,
)
from hypothesis.database import ListenerEventT
from hypothesis.errors import StopTest
from hypothesis.extra.hypofuzz import detection
from hypothesis.extra.hypofuzz.bayes import (
    BehaviorRate,
    Ewma,
    FirstLookPrior,
    commitment,
    crowding,
    thompson_sample,
)
from hypothesis.extra.hypofuzz.collection import collect_tests
from hypothesis.extra.hypofuzz.corpus import Choices
from hypothesis.extra.hypofuzz.database import (
    ChoicesT,
    DatabaseEvent,
    DatabaseEventKey,
    FailureState,
    FatalFailure,
    HypofuzzDatabase,
    Observation,
    ObservationMetadata,
    ObservationStatus,
    Phase,
    WorkerIdentity,
    WorkerProgress,
    convert_db_key,
)
from hypothesis.extra.hypofuzz.provider import HypofuzzProvider
from hypothesis.extra.hypofuzz.utils import (
    environment,
    new_process,
    perf_counter,
    process_uuid,
    wall_time,
)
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
from hypothesis.internal.pytest_helpers import inner_test_digest
from hypothesis.internal.reflection import (
    get_pretty_function_description,
    get_signature,
)
from hypothesis.internal.scrutineer import explanatory_lines

# 1 hour
SHRINK_TIMEOUT = 60 * 60
# While shrinking, how often in seconds to save the smallest failure so far. Other
# workers leave the test to us until we've been quiet for four times this long. Each
# then takes over at a random time in the next four, so that they don't all do so.
SHRINK_HEARTBEAT = 30
# The least time in seconds for which we commit to a choice, beyond what it
# costs to switch to it. For a test without fixtures, switching costs so little
# that this is all which limits how often we choose.
MIN_COMMITMENT = 0.25
# How often in seconds to look in the database for anything about a test which
# we weren't told about, since database events can be lost.
REFRESH_INTERVAL = 60.0
# How far apart in seconds the clocks of different workers might be
MAX_CLOCK_SKEW = 60.0
# How long in seconds we keep the progress of workers which have stopped
PROGRESS_EXPIRY = 24 * 60 * 60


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


class PeerSummary(NamedTuple):
    # The evidence from every worker which tested our version of the code, as if
    # they had taken turns in the order that they last saved it, and when the last
    # of them did.
    rate: BehaviorRate
    saved_at: float
    # about how long it would take us to catch up with them
    replay_seconds: float


class PeerProgress:
    """The progress which other workers have made on one test."""

    def __init__(self) -> None:
        self.by_worker: dict[str, WorkerProgress] = {}
        # when each will have done what it committed to
        self._busy_until: dict[str, float] = {}
        # We use this every time we choose a target, but there might be progress from
        # many workers, so keep it until something changes.
        self._version = 0
        self._summary: tuple[Any, PeerSummary] | None = None

    def update(self, progress: WorkerProgress) -> None:
        uuid = progress.worker_uuid
        known = self.by_worker.get(uuid)
        if uuid == process_uuid() or (
            known is not None and known.sequence >= progress.sequence
        ):
            return
        self.by_worker[uuid] = progress
        # It might be long since a worker which was killed saved this, and others
        # might disagree with us about the time.
        self._busy_until[uuid] = progress.committed_seconds + min(
            wall_time(), progress.timestamp + MAX_CLOCK_SKEW
        )
        self._version += 1

    @property
    def count_active(self) -> int:
        """How many other workers are fuzzing this test, going by how long each
        said that it would."""
        now = wall_time()
        # list(), because the database's listener thread calls update()
        return sum(now < until for until in list(self._busy_until.values()))

    def is_active(self, *, code_version: str) -> bool:
        """Whether anyone else is testing this version of the code."""
        now = wall_time()
        return any(
            now < until and self.by_worker[uuid].code_version == code_version
            for uuid, until in list(self._busy_until.items())
        )

    def summary(self, *, code_version: str) -> PeerSummary:
        key = (self._version, code_version)
        if self._summary is None or self._summary[0] != key:
            rate = BehaviorRate()
            saved_at = replay_seconds = 0.0
            for progress in sorted(self.by_worker.values(), key=lambda p: p.timestamp):
                replay_seconds = max(replay_seconds, progress.replay_seconds)
                if progress.code_version == code_version:
                    rate.extend(progress)
                    saved_at = progress.timestamp
            self._summary = (key, PeerSummary(rate, saved_at, replay_seconds))
        return self._summary[1]


# TODO move to target.py or core/target.py? (+ core/worker.py)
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
            database_key=inner_test_digest(
                wrapped_test.hypothesis.inner_test, item=pytest_item
            ),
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
        # the unittest.TestCase instance on which we have called setUp, if any.
        self._test_case: unittest.TestCase | None = None

        # Our posterior over how quickly new inputs are discovering behaviors for
        # this target, from what this worker has seen of it...
        self.rate = BehaviorRate()
        # ...and what others have, for the version of the code we're testing.
        self.peers = PeerProgress()
        self.provider.is_shared = lambda: self.peers.count_active > 0
        self.code_version = ""
        self._saved_progress: WorkerProgress | None = None
        # when a worker last saved an unshrunk failure, if there is one
        self.unshrunk_at = -math.inf
        # When we'll shrink that, if nobody else does first. This is infinite while
        # someone is shrinking it.
        self.take_over_at: float | None = None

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
                environment=environment(),
            ),
            property=self.nodeid,
            run_start=wall_time(),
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

        test = getattr(self.pytest_item, "obj", None)
        instance = getattr(test, "__self__", None)
        if (
            instance is not None
            # don't get tricked by the .TestCase class in stateful tests;
            # that's already a standard @given test
            and not hasattr(test, "_hypothesis_state_machine_class")
        ):
            # if we're a class-based test, we need to provide `self` as the first
            # argument. This is the instance which pytest has set up fixtures on.
            arguments.append(instance)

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
        if tmppath_result_key is not None:
            # Tearing down tmp_path requires the results of the test, which pytest
            # records in a hook that we don't call.
            self.pytest_item.stash.setdefault(tmppath_result_key, {})
        if isinstance(self.pytest_item.parent, Class):
            # Per pytest, every test execution gets its own class instance.
            self.pytest_item._obj = None
            vars(self.pytest_item).pop("_instance", None)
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

        if isinstance(self.pytest_item, TestCaseFunction):
            # we're a unittest TestCase instance. Mimic the unittest lifecycle;
            # setUpClass / tearDownClass called around the entire class, and
            # setUp / tearDown called around each test function.
            #
            # pytest calls setUpClass and tearDownClass from a class-scoped
            # fixture, which we have just set up along with the others, but
            # leaves setUp and tearDown to unittest.
            test_case = self.pytest_item.instance
            test_case.setUp()
            self._test_case = test_case

        self.state = self._new_state(extra_kwargs=extra_kwargs)

    def _exit_fixtures(self, *, next_target: "FuzzTarget | None" = None) -> None:
        if self.pytest_item is None:
            return

        # Like unittest, only tear down what was set up.
        test_case, self._test_case = self._test_case, None
        try:
            if test_case is not None:
                test_case.tearDown()
        finally:
            # This keeps any fixtures with a scope that the next item is also in.
            self.pytest_item.session._setupstate.teardown_exact(
                None if next_target is None else next_target.pytest_item
            )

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
        data = self.new_conjecture_data()
        self._execute_once(data)

        data.freeze()
        result = data.as_result()

        if result.status is Status.INTERESTING:
            assert not isinstance(result, _Overrun)
            if self.provider.reproduced_shrunk_failure:
                self.provider._start_phase(Phase.FAILED)
                self.save_report()
            else:
                self._shrink_failures(result)

    def _shrink_failures(self, found: ConjectureResult) -> None:
        """Shrink each distinct failure, including any we find along the way,
        and save an explained observation of each, since we'll stop after this."""
        assert self.state is not None
        assert found.interesting_origin is not None
        # _start_phase here is a horrible horrible hack, reporting and phase
        # logic needs to be extracted / unified somehow
        self.provider._start_phase(Phase.SHRINK)
        self.save_progress(committed_seconds=SHRINK_TIMEOUT)
        # wait until we've saved what we found, so that we can't delete it too early
        assert self.provider.db is not None
        self.provider.db.flush()
        unshrunk = self.database.failures(state=FailureState.UNSHRUNK)
        saved = {found.interesting_origin: found.choices}
        save_at = perf_counter() + SHRINK_HEARTBEAT

        def execute(data: ConjectureData) -> None:
            nonlocal save_at
            self._execute_once(data)
            if perf_counter() < save_at:
                return
            for origin, smallest in list(runner.interesting_test_cases.items()):
                observed, observation = self._execute_observed(smallest)
                if observed.interesting_origin != origin:
                    continue  # flaky, so what we saved before is as good
                unshrunk.save(
                    self.database_key,
                    smallest.choices,
                    Observation.from_hypothesis(observation),
                )
                previous = saved.get(origin, smallest.choices)
                saved[origin] = smallest.choices
                if Choices(previous) != Choices(smallest.choices):
                    unshrunk.delete(self.database_key, previous)
            save_at = perf_counter() + SHRINK_HEARTBEAT

        # The runner creates its own data without our provider, so these
        # executions are not observed. Nor do we give it our database: we write
        # failures there ourselves.
        runner = ConjectureRunner(
            execute, random=self.random, settings=settings(deadline=None)
        )
        shrinkers: dict[InterestingOrigin, Shrinker] = {}
        # The provider's elapsed_time does not advance for unobserved executions.
        self.stop_shrinking_at = perf_counter() + SHRINK_TIMEOUT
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
            with Tracer(lines=True, all_files=True) as tracer:
                data, observation = self._execute_observed(target)
            if data.interesting_origin != origin:
                # The test is flaky. If we have saved this failure, we keep that
                # unshrunk, since it has a traceback.
                continue
            explanation = explanatory_lines(
                self.state.explain_traces, origin, tracer.lines, self.state.settings
            )
            # We save before deleting, so that the failure is never missing if
            # we are stopped part way or the dashboard reads in between.
            self.database.failures(state=FailureState.SHRUNK).save(
                self.database_key,
                data.choices,
                Observation.from_hypothesis(
                    observation, explanation="\n".join(explanation) or None
                ),
            )
            if origin in saved:
                unshrunk.delete(self.database_key, saved[origin])
            # and any from a worker which we took over from
            for choices, known in self._unshrunk_failures():
                if known.status_reason == str(origin):
                    unshrunk.delete(self.database_key, choices)
        self.save_report()
        self.save_progress()

    def _unshrunk_failures(self) -> list[tuple[ChoicesT, Observation]]:
        state = FailureState.UNSHRUNK
        observations = self.database.failure_observations(state=state)
        return [
            (choices, observation)
            for choices in self.database.failures(state=state).fetch(self.database_key)
            if (observation := observations.fetch(self.database_key, choices))
        ]

    def _execute_observed(
        self, target: ConjectureData | ConjectureResult
    ) -> tuple[ConjectureData, TestCaseObservation]:
        """Run an input again, for an observation of it to save."""
        data = ConjectureData.for_choices(target.choices)
        data.span_comments = target.span_comments
        observations: list[TestCaseObservation | InfoObservation] = []
        # Our caller collects lines if it needs them, so this needn't trace anything.
        data.observability = dataclasses.replace(
            self.provider.observability,
            coverage=False,
            callbacks=(observations.append,),
        )
        self._execute_once(data)
        observation = observations[-1]
        assert isinstance(observation, TestCaseObservation)
        return data, dataclasses.replace(observation, run_start=wall_time())

    def _execute_once(self, data: ConjectureData) -> None:
        # Who observes this test case is up to data.observability. Data from
        # new_conjecture_data is observed by our provider, because it was
        # created with the provider instance.
        assert self.state is not None
        # setting current_pytest_item lets us access it in HypofuzzProvider,
        # and lets observability's "property" attribute be the proper nodeid,
        # instead of just the function name
        with (
            (
                current_pytest_item.with_value(self.pytest_item)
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
            except skip_exceptions_to_reraise():
                raise
            except Exception as e:
                # In case of a fatal error inside Hypothesis, because e.g. the
                # property defines too many parameters, or because HypoFuzz has
                # a bug in the args/kwargs we pass to self.state
                self._fail_fatally(e)

        if perf_counter() > self.stop_shrinking_at:
            raise HitShrinkTimeoutError

    def _update_rates(self) -> None:
        """Update our posterior with what we've discovered since last time."""
        by_origin = self.provider.behaviors_by_origin
        self.rate.observe(by_origin[None], self.provider.elapsed_time_mutated)

    def update_prior(self, prior: FirstLookPrior) -> None:
        """Update the prior for other targets, if this is our first look at this
        one, and nobody else got there before us."""
        first_look = self.rate.total_seconds == 0
        self._update_rates()
        if (
            first_look
            and self.pooled_rate(prior).total_seconds == self.rate.total_seconds
        ):
            prior.update(
                behaviors=self.rate.total_behaviors, seconds=self.rate.total_seconds
            )

    def pooled_rate(self, prior: FirstLookPrior) -> BehaviorRate:
        """Our posterior given the evidence from every worker."""
        peers = self.peers.summary(code_version=self.code_version)
        # the prior is worth one behavior, so it stops mattering soon after anyone
        # starts on this target.
        pooled = BehaviorRate(prior_seconds=prior.seconds_per_behavior)
        saved = self._saved_progress
        ours_is_older = saved is not None and saved.timestamp < peers.saved_at
        for rate in (
            (self.rate, peers.rate) if ours_is_older else (peers.rate, self.rate)
        ):
            pooled.extend(rate)
        return pooled

    @property
    def replay_cost(self) -> float:
        """How many seconds it would take to replay what others have found
        before we could look for new behaviors."""
        if self.provider.corpus is None:
            return self.peers.summary(code_version=self.code_version).replay_seconds
        return self._replay_seconds(self.provider.count_queued)

    def _replay_seconds(self, n: int) -> float:
        # each input which adds something is run again to check that it's stable
        return 2 * n * self.provider.elapsed_time / max(self.provider.ninputs, 1)

    def save_progress(self, *, committed_seconds: float = 0.0) -> None:
        """Tell other workers what we know about this target, and how long we're
        about to fuzz it for."""
        self._update_rates()
        previous = self._saved_progress
        if (
            previous is not None
            and not (committed_seconds or previous.committed_seconds)
            and self.rate.total_seconds < 2 * previous.total_seconds
            and previous.timestamp > wall_time() - PROGRESS_EXPIRY / 2
        ):
            # We might visit a target many times, and what we learn from each visit
            # soon isn't worth writing to the database.
            return
        corpus = self.provider.corpus
        replay_seconds = (
            self.peers.summary(code_version=self.code_version).replay_seconds
            if corpus is None
            else self._replay_seconds(len(corpus.corpus))
        )
        self._saved_progress = WorkerProgress(
            worker_uuid=process_uuid(),
            sequence=0 if previous is None else previous.sequence + 1,
            timestamp=wall_time(),
            code_version=self.code_version,
            committed_seconds=committed_seconds,
            behaviors=self.rate.behaviors,
            seconds=self.rate.seconds,
            total_behaviors=self.rate.total_behaviors,
            total_seconds=self.rate.total_seconds,
            replay_seconds=replay_seconds,
        )
        self.database.progress.save(
            self.database_key, self._saved_progress, replaces=previous
        )

    @property
    def has_commitment(self) -> bool:
        progress = self._saved_progress
        return progress is not None and progress.committed_seconds > 0

    def refresh(self) -> None:
        """Read what other workers have saved about this target, and save what
        they should know from us if we haven't switched away from it for a while."""
        saved = self._saved_progress
        if saved and saved.timestamp + saved.committed_seconds < wall_time():
            self.save_progress()
        for progress in self.database.progress.fetch(self.database_key):
            if progress.timestamp < wall_time() - PROGRESS_EXPIRY:
                self.database.progress.delete(self.database_key, progress)
            else:
                self.peers.update(progress)
        self.unshrunk_at = max(
            (failure.run_start for _, failure in self._unshrunk_failures()),
            default=-math.inf,
        )
        self.provider.refresh()

    @property
    def is_shrunk_by_peer(self) -> bool:
        """Whether another worker is shrinking a failure of this test. We don't wait
        for one with different code, where this might not have been fixed yet."""
        # abs(), because their clock might be ahead of ours
        return abs(
            wall_time() - self.unshrunk_at
        ) < 4 * SHRINK_HEARTBEAT and self.peers.is_active(
            code_version=self.code_version
        )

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

    Each worker collects the tests for itself, and decides for itself which of
    them to fuzz. Workers only communicate by what they save to the database, so
    it makes no difference whether they were started together, or are on the same
    machine. There are no locks: we can only ever make it unlikely that workers
    duplicate each other's work, so that has to be merely wasteful.
    """

    def __init__(self, *, pytest_args: Sequence[str]) -> None:
        self.pytest_args = pytest_args

        self.random = Random()
        # Every target we collected, by nodeid.
        #
        # Once we start fuzzing a target we keep it for as long as we run. We
        # cannot restart it from scratch, because the dashboard relies on all of
        # the reports from one worker on one target being from the same campaign.
        self.targets: dict[str, FuzzTarget] = {}

        self._current_target: FuzzTarget | None = None
        # how long it takes to tear down one target's fixtures and set up
        # another's, and when we'll next consider doing so.
        self._switch_cost = Ewma()
        self._prior = FirstLookPrior()
        self._choose_target_at = -math.inf
        # (when to refresh it, target), soonest first
        self._to_refresh: deque[tuple[float, FuzzTarget]] = deque()
        self.db: HypofuzzDatabase | None = None
        self.worker_identity: WorkerIdentity | None = None
        self.event_dispatch: dict[bytes, list[FuzzTarget]] = defaultdict(list)

    def on_event(self, listener_event: ListenerEventT) -> None:
        event = DatabaseEvent.from_event(listener_event)
        if event is None or event.database_key not in self.event_dispatch:
            return

        for target in self.event_dispatch[event.database_key]:
            if event.key is DatabaseEventKey.PROGRESS:
                if event.type == "save":
                    target.peers.update(event.value)
            elif event.key is DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION:
                if event.type == "save":
                    target.unshrunk_at = event.value.run_start
            else:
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

    def _switch_to_target(self, target: FuzzTarget) -> None:
        # if we're sticking with our current target, then we don't need to
        # do anything expensive like cleaning up fixtures.
        if target == self._current_target:
            return

        start = perf_counter()
        if self._current_target is not None:
            # first, clean up any fixtures from the old target.
            previous, self._current_target = self._current_target, None
            previous.save_report()
            previous.save_progress()
            try:
                previous._exit_fixtures(next_target=target)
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
            target.save_progress()
            raise
        self._current_target = target
        self._switch_cost.update(perf_counter() - start)

    def _choose_target(self) -> FuzzTarget | None:
        """Choose the target which we expect to discover the most behaviors, if
        we fuzz it for long enough to make switching to it worthwhile. This is None
        if other workers are shrinking a failure of every valid target."""
        now = perf_counter()
        targets = []
        for target in self.valid_targets:
            if target.is_shrunk_by_peer:
                target.take_over_at = math.inf
                continue
            if target.take_over_at == math.inf:
                # they've either finished, or were stopped before they could
                target.refresh()
                self._schedule_take_over(target)
            if target.take_over_at is None:
                targets.append(target)
            elif target.take_over_at <= now:
                # We'd rather shrink a known failure than look for others.
                target.take_over_at = None
                self._choose_target_at = now + MIN_COMMITMENT
                return target
        if not targets:
            return None
        current = self._current_target
        if current in targets and now < self._choose_target_at:
            assert current is not None
            return current

        for target in targets:
            target.update_prior(self._prior)
        rates = [target.pooled_rate(self._prior) for target in targets]

        switch_cost = self._switch_cost.seconds
        if current in targets:
            age = rates[targets.index(current)].total_seconds
        else:
            age = sum(rate.total_seconds for rate in rates) / len(rates)

        samples = []
        costs = []
        horizons = []
        for target, rate in zip(targets, rates, strict=True):
            replay_cost = target.replay_cost
            horizon_cost = switch_cost + replay_cost
            # We commit for at least long enough to get something done after the
            # switch, which is longer than commitment() says while a campaign is
            # young - and then we rarely switch, having spent so little time on
            # what we're doing that it's too soon to give up on it.
            horizon = max(
                commitment(switch_cost=horizon_cost, age=age),
                horizon_cost + MIN_COMMITMENT,
            )
            horizons.append(horizon)
            if not rate.total_seconds:
                # Nobody has fuzzed this version of the code, so replaying the corpus
                # is how we'd find out what has changed. It's worth the time.
                replay_cost = 0
            # If we have to switch to something, then what that costs is no
            # reason to prefer one target to another.
            costs.append(
                replay_cost
                + (switch_cost if current in targets and target is not current else 0)
            )
            samples.append(
                rate.sample(self.random)
                * crowding(
                    workers=target.peers.count_active,
                    age=rate.prior_seconds + rate.total_seconds,
                    horizon=horizon,
                )
            )
        chosen = thompson_sample(targets, samples, costs=costs, horizons=horizons)
        horizon = horizons[targets.index(chosen)]
        self._choose_target_at = perf_counter() + horizon
        if horizon > chosen.rate.total_seconds:
            # We'll spend longer on this than we have so far, so tell the other
            # workers, to make them less likely to choose it as well.
            chosen.save_progress(committed_seconds=horizon)
        return chosen

    def _schedule_take_over(self, target: FuzzTarget) -> None:
        target.take_over_at = None
        if target.unshrunk_at > -math.inf:
            delay = self.random.random() * 4 * SHRINK_HEARTBEAT
            target.take_over_at = perf_counter() + delay

    def _refresh(self) -> None:
        # At most one target each time, so that this is never slow for long.
        now = perf_counter()
        if self._to_refresh and self._to_refresh[0][0] <= now:
            _, target = self._to_refresh.popleft()
            target.refresh()
            self._to_refresh.append((now + REFRESH_INTERVAL, target))

    def start(self) -> None:
        self.setup()
        # If the command which started us was killed then it couldn't stop us.
        parent = multiprocessing.parent_process()
        try:
            while self.valid_targets and (parent is None or parent.is_alive()):
                self.step()
        finally:
            # Our process might exit without waiting for threads which are still
            # writing what we found.
            for target in self.targets.values():
                try:
                    # We might have been about to switch to a target, having already
                    # told other workers that we'd spend some time on it.
                    if target is self._current_target or target.has_commitment:
                        target.save_progress()
                    target.database.flush()
                    if target.provider.db is not None:
                        target.provider.db.flush()
                except Exception:
                    # there's still something to save for the other targets
                    traceback.print_exc()

    def setup(self) -> None:
        collected = collect_tests(self.pytest_args)
        self.targets = {target.nodeid: target for target in collected.fuzz_targets}

        # wait until after collect_tests to create the db, to pick up on any
        # setting profiles
        db = settings().database
        assert db is not None
        self.db = HypofuzzDatabase(db)

        # we want to save one worker identity for the entire worker. We have to
        # pick a directory to start the search for the git repository from.
        # We'll arbitrarily pick the directory of one of the collected targets.
        #
        # If there are git submodules or other weird things then it matters which
        # target we pick here. I'm not going to worry too much about it yet.
        dir_target = next(iter(self.targets.values()))
        directory = Path(inspect.getfile(dir_target.wrapped_test)).parent
        self.worker_identity = worker_identity(in_directory=directory)
        self.db.worker_uuids.save(process_uuid().encode("ascii"))
        self.db.worker_identities.save(self.worker_identity)

        code_version = _code_version(in_directory=directory)
        for target in self.targets.values():
            target.code_version = code_version
            self.event_dispatch[target.database_key].append(target)
        # listen before we first read each target, so that we don't miss anything
        # in between.
        db.add_listener(self.on_event)
        now = perf_counter()
        for target in self.targets.values():
            target.refresh()
            if len(self.targets) > 1:  # or we'd have nothing to do until then
                self._schedule_take_over(target)
            self._to_refresh.append((now + REFRESH_INTERVAL, target))

    def step(self, *, budget: float = math.inf) -> None:
        """Fuzz one of our targets for a while, stopping early after ``budget``
        seconds."""
        deadline = perf_counter() + budget
        target = self._choose_target()
        self._refresh()
        if target is not None:
            try:
                self._switch_to_target(target)
                # We come back to check on everything else at least this often, or
                # sooner if _choose_target only wanted to spend so long on this.
                deadline = min(deadline, self._choose_target_at)
                for _ in range(100):
                    if target.has_found_failure:
                        # stop as soon as we find a failure. We don't need to
                        # check target.failed_fatally, that's done by the
                        # try/except.
                        break
                    if target.is_shrunk_by_peer:
                        # We'd most likely find the same failure. Once they're done
                        # we'll replay it, and stop if it affects us too.
                        break
                    target.run_one()
                    if perf_counter() > deadline:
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
        else:
            time.sleep(0.1)


def run_workers(pytest_args: Sequence[str], *, n_processes: int) -> None:
    """Run some workers in processes of their own, until each has nothing left to
    fuzz. We don't communicate with them, only wait for them."""
    processes = [
        new_process(target=_start_worker, kwargs={"pytest_args": pytest_args})
        for _ in range(n_processes)
    ]
    crashed = False
    try:
        for process in processes:
            process.start()
        running = {process.sentinel: process for process in processes}
        while running:
            for sentinel in multiprocessing.connection.wait(list(running)):
                process = running.pop(sentinel)  # type: ignore
                process.join()
                if process.exitcode:
                    crashed = True
                    print(
                        f"A fuzz worker (pid {process.pid}) exited unexpectedly with "
                        f"code {process.exitcode}.",
                        file=sys.stderr,
                    )
    finally:
        _stop_processes([process for process in processes if process.pid is not None])
    if crashed:
        sys.exit("Exiting because a worker crashed")


def _stop_processes(processes: Sequence[BaseProcess]) -> None:
    def join_all(timeout: float) -> list[BaseProcess]:
        # join() all processes within a single shared deadline, so one slow
        # worker doesn't make us wait N * timeout in the worst case.
        deadline = time.monotonic() + timeout
        for process in processes:
            process.join(timeout=max(0.0, deadline - time.monotonic()))
        return [process for process in processes if process.is_alive()]

    # If we were interrupted then they probably were too, so let them finish. If
    # not then this interrupts them, except on Windows.
    for process in join_all(timeout=5):
        process.terminate()
    for process in join_all(timeout=5):
        process.kill()
        process.join()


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
def _code_version(*, in_directory: Path) -> str:
    """Identifies the code which we're testing, as best we can."""
    head = _git_head(in_directory=in_directory)
    if head is None:
        # We can't tell, so only share evidence with the workers which were
        # started by the same command as us.
        return f"{socket.gethostname()}-{os.getppid()}"
    try:
        changes = subprocess.check_output(
            ["git", "diff", "HEAD", "--no-ext-diff", "--binary", "--", ":/"]
            # which we change ourselves
            + [":(top,exclude,glob)**/.hypothesis/**"],
            timeout=10,
            cwd=in_directory,
            stderr=subprocess.PIPE,
        )
    except Exception:
        changes = b""
    return f"{head}-{hashlib.sha1(changes).hexdigest()}" if changes else head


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


def _start_worker(pytest_args: Sequence[str]) -> None:
    """Collect and fuzz tests.

    Designed to be used inside a multiprocessing.Process started with the spawn()
    method - requires picklable arguments but works on Windows too.
    """
    # we set this in entrypoint.fuzz, but we're in a new process, so we have to
    # set it again.
    detection._in_hypofuzz_run = True
    # Save what we've found before we exit. Unlike SystemExit, this can't be
    # mistaken for a failure of the test we're running.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    worker = FuzzWorker(pytest_args=pytest_args)
    worker.start()
